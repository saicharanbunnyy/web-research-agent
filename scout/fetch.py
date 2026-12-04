"""Web fetching with the guards a research agent needs.

- http/https only; the IP actually connected to must be public (stops SSRF and DNS rebinding)
- every redirect hop is re-validated; robots.txt is obeyed (also per hop)
- per-host rate limit, size cap, total time cap, content-type allow-list, no compression
- optional domain allow/deny lists
"""
import http.client
import ipaddress
import re
import socket
import threading
import time
import urllib.robotparser
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

USER_AGENT = "scout-research-bot/0.1 (+https://github.com/ - set your contact here)"
TEXT_TYPES = ("text/html", "text/plain", "text/markdown", "application/json",
              "application/xhtml+xml", "application/xml", "text/xml")
MAX_REDIRECTS = 3


class FetchError(Exception):
    pass


@dataclass
class Page:
    url: str
    text: str
    links: list = field(default_factory=list)   # [(anchor text, absolute url)]
    title: str = ""
    status: int = 200


def norm_url(url: str) -> str:
    """Canonical form for comparing URLs: no fragment, lower-case host, default port removed."""
    p = urlsplit(url.strip())
    host = (p.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"          # IPv6 literals need brackets
    port = f":{p.port}" if p.port and p.port not in (80, 443) else ""
    return urlunsplit((p.scheme.lower(), host + port, p.path or "/", p.query, ""))


def ip_is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip.split("%")[0])
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "head"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section",
             "article", "table", "ul", "ol", "pre", "header", "footer", "blockquote"}

    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.parts, self.links, self.title = base, [], [], ""
        self.skip, self.in_title, self.href, self.anchor = 0, False, None, []

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        if tag in self.SKIP and tag != "head":
            self.skip += 1
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.anchor = []

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag in self.SKIP and tag != "head" and self.skip:
            self.skip -= 1
        if tag in ("td", "th"):
            self.parts.append(" | ")
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "a" and self.href:
            self.links.append((" ".join("".join(self.anchor).split())[:80], urljoin(self.base, self.href)))
            self.href = None

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.skip:
            return
        self.parts.append(data)
        if self.href is not None:
            self.anchor.append(data)


def html_to_text(html: str, base: str):
    p = _Text(base)
    p.feed(html)
    text = "".join(p.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text, p.links, " ".join(p.title.split())


class Fetcher:
    def __init__(self, allow_private=False, allow_domains=None, deny_domains=None, max_bytes=1_500_000,
                 timeout=10.0, total_timeout=20.0, min_delay=1.0, respect_robots=True,
                 user_agent=USER_AGENT):
        self.allow_private, self.max_bytes = allow_private, max_bytes
        self.allow_domains = [d.lower() for d in allow_domains or []]
        self.deny_domains = [d.lower() for d in deny_domains or []]
        self.timeout, self.total_timeout, self.min_delay = timeout, total_timeout, min_delay
        self.respect_robots, self.user_agent = respect_robots, user_agent
        self._last, self._lock = {}, threading.Lock()
        self._robots, self._cache = {}, {}
        self.requests = 0

    # ---------- validation ----------
    def check_host(self, host: str):
        host = host.lower()
        if self.allow_domains and not any(host == d or host.endswith("." + d) for d in self.allow_domains):
            raise FetchError(f"Domain {host} is not on the allow-list")
        if any(host == d or host.endswith("." + d) for d in self.deny_domains):
            raise FetchError(f"Domain {host} is on the deny-list")
        if self.allow_private:
            return
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except socket.gaierror as e:
            raise FetchError(f"Cannot resolve {host}") from e
        for info in infos:
            if not ip_is_public(info[4][0]):
                raise FetchError(f"{host} resolves to a non-public address; blocked")

    def validate(self, url):
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            raise FetchError("Only http and https URLs are allowed")
        self.check_host(p.hostname)

    def _wait(self, host):
        with self._lock:
            now = time.monotonic()
            at = max(now, self._last.get(host, 0) + self.min_delay)
            self._last[host] = at
        if at > now:
            time.sleep(at - now)

    # ---------- one HTTP request, no redirects ----------
    def _request(self, url):
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            raise FetchError("Only http and https URLs are allowed")
        self.check_host(p.hostname)
        self._wait(p.hostname)
        cls = http.client.HTTPSConnection if p.scheme == "https" else http.client.HTTPConnection
        conn = cls(p.hostname, p.port, timeout=self.timeout)
        deadline = time.monotonic() + self.total_timeout
        try:
            try:
                conn.connect()
            except (OSError, http.client.HTTPException) as e:
                raise FetchError(f"Connection failed: {type(e).__name__}") from e
            peer = conn.sock.getpeername()[0]
            if not self.allow_private and not ip_is_public(peer):   # rebinding: check what we really hit
                raise FetchError("Connected address is not public; blocked")
            self.requests += 1
            path = (p.path or "/") + (f"?{p.query}" if p.query else "")
            conn.request("GET", path, headers={"User-Agent": self.user_agent, "Accept": "text/html,text/plain,application/json;q=0.9",
                                               "Accept-Encoding": "identity"})
            resp = conn.getresponse()
            if resp.getheader("Content-Encoding") not in (None, "identity"):
                raise FetchError("Compressed responses are not accepted")
            ctype = (resp.getheader("Content-Type") or "text/plain").split(";")[0].strip().lower()
            if resp.status < 300 and ctype not in TEXT_TYPES:
                raise FetchError(f"Content type {ctype} is not allowed")
            body = b""
            while len(body) <= self.max_bytes:
                if time.monotonic() > deadline:
                    raise FetchError("Download took too long")
                chunk = resp.read(65536)
                if not chunk:
                    break
                body += chunk
            if len(body) > self.max_bytes:
                raise FetchError(f"Page is larger than {self.max_bytes} bytes")
            return resp.status, resp.getheader("Location"), ctype, body, resp.getheader("Content-Type") or ""
        except (OSError, http.client.HTTPException) as e:
            raise FetchError(f"Request failed: {type(e).__name__}: {e}"[:160]) from e
        finally:
            conn.close()

    # ---------- robots.txt ----------
    def robots_allows(self, url) -> bool:
        if not self.respect_robots:
            return True
        p = urlsplit(url)
        key = f"{p.scheme}://{p.netloc}"
        with self._lock:
            rp = self._robots.get(key)
        if rp is None:
            rp = urllib.robotparser.RobotFileParser()
            try:
                status, _, _, body, ct = self._request(f"{key}/robots.txt")
                if status == 200:
                    rp.parse(body.decode("utf-8", "replace").splitlines())
                elif 400 <= status < 500:
                    rp.allow_all = True
                else:
                    rp.disallow_all = True
            except FetchError:
                rp.disallow_all = True            # cannot read the rules: stay away
            with self._lock:
                self._robots[key] = rp
        return rp.can_fetch(self.user_agent.split("/")[0], url)

    # ---------- public ----------
    def fetch(self, url: str) -> Page:
        url = norm_url(url)
        if url in self._cache:
            return self._cache[url]
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            self.validate(current)                      # scheme, domain lists, public address
            if not self.robots_allows(current):
                raise FetchError("Blocked by robots.txt")
            status, location, ctype, body, raw_ct = self._request(current)
            if 300 <= status < 400 and location:
                current = norm_url(urljoin(current, location))
                continue
            if status >= 400:
                raise FetchError(f"HTTP {status}")
            charset = re.search(r"charset=([\w-]+)", raw_ct)
            try:
                raw = body.decode(charset.group(1) if charset else "utf-8", "replace")
            except LookupError:
                raw = body.decode("utf-8", "replace")
            if "html" in ctype:
                text, links, title = html_to_text(raw, current)
            else:
                text, links, title = raw.strip(), [], ""
            page = Page(current, text, [(a, norm_url(u)) for a, u in links if u.startswith(("http://", "https://"))],
                        title, status)
            self._cache[url] = self._cache[current] = page
            return page
        raise FetchError("Too many redirects")
