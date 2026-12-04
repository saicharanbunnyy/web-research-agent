import socket
import time

import pytest

from scout.fetch import FetchError, Fetcher, html_to_text, ip_is_public, norm_url


@pytest.mark.parametrize("ip,public", [("8.8.8.8", True), ("127.0.0.1", False), ("10.1.2.3", False), ("192.168.0.1", False),
                                       ("172.16.5.5", False), ("169.254.169.254", False), ("100.64.0.1", False), ("::1", False),
                                       ("::ffff:127.0.0.1", False), ("fe80::1", False), ("0.0.0.0", False)])
def test_ip_classification(ip, public):
    assert ip_is_public(ip) is public


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x", "http://127.0.0.1:9/", "http://localhost/",
                                 "http://2130706433/", "http://[::1]/", "http://169.254.169.254/latest/meta-data/", "http://0.0.0.0/",
                                 "gopher://x/", "javascript:alert(1)"])
def test_ssrf_and_bad_schemes_blocked_before_any_request(url):
    f = Fetcher()
    with pytest.raises(FetchError):
        f.fetch(url)
    assert f.requests == 0


def test_hostname_that_resolves_to_private_address_is_blocked(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.0.0.7", 80))])
    f = Fetcher()
    with pytest.raises(FetchError, match="non-public"):
        f.fetch("http://looks-public.example/")
    assert f.requests == 0


def test_domain_lists():
    with pytest.raises(FetchError, match="allow-list"):
        Fetcher(allow_domains=["example.com"]).fetch("http://evil.org/")
    with pytest.raises(FetchError, match="deny-list"):
        Fetcher(deny_domains=["evil.org"]).fetch("http://sub.evil.org/")


def test_robots_txt_is_obeyed_and_never_contacted_for_disallowed_paths(site, fetcher):
    for path in ("/admin/secret", "/private/zephyrdb-draft"):
        with pytest.raises(FetchError, match="robots"):
            fetcher.fetch(site.base + path)
    assert [p for _, p in site.log if p.startswith(("/admin", "/private"))] == []
    assert fetcher.fetch(site.base + "/projects/zephyrdb/releases").text.startswith("# Zephyrdb")


def test_robots_can_be_disabled_explicitly(site):
    f = Fetcher(allow_private=True, min_delay=0, respect_robots=False)
    assert "TOP SECRET" in f.fetch(site.base + "/admin/secret").text


@pytest.mark.parametrize("path,msg", [("/loop", "redirects"), ("/bin", "not allowed"), ("/big", "larger"), ("/nope", "404")])
def test_bad_responses(site, fetcher, path, msg):
    with pytest.raises(FetchError, match=msg):
        fetcher.fetch(site.base + path)


def test_redirects_are_followed_within_limits(site, fetcher):
    assert "Zephyrdb" in fetcher.fetch(site.base + "/redir").text


def test_slow_server_times_out(site):
    f = Fetcher(allow_private=True, min_delay=0, timeout=0.5, total_timeout=1)
    with pytest.raises(FetchError):
        f.fetch(site.base + "/slow")


def test_per_host_rate_limit(site):
    f = Fetcher(allow_private=True, min_delay=0.2, respect_robots=False)
    start = time.monotonic()
    for i in range(3):
        f.fetch(site.base + f"/news/{i}")
    assert time.monotonic() - start >= 0.38


def test_pages_are_cached(site, fetcher):
    fetcher.fetch(site.base + "/news/0")
    n = fetcher.requests
    fetcher.fetch(site.base + "/news/0#fragment")
    assert fetcher.requests == n


def test_html_to_text_strips_scripts_and_keeps_tables_and_links():
    text, links, title = html_to_text("<head><title>T</title></head><script>evil()</script><style>x{}</style>"
                                      "<table><tr><td>1.0.0</td><td>5 Jan 2026</td></tr></table><a href='/x'>go</a>", "http://h/p")
    assert "evil" not in text and "x{}" not in text and "1.0.0 | 5 Jan 2026" in text
    assert links == [("go", "http://h/x")] and title == "T"


def test_norm_url():
    assert norm_url("HTTP://Example.com:80/a#frag") == "http://example.com/a"
    assert norm_url("http://[::1]:8080/x") == "http://[::1]:8080/x"
