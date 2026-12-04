"""Search backends. The endpoint is chosen by the operator, never by the model."""
import json
import os
import urllib.parse
import urllib.request
from dataclasses import dataclass


@dataclass
class Hit:
    title: str
    url: str
    snippet: str = ""


def _get_json(url, headers=None, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "scout-research-bot/0.1", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


class FixtureSearch:
    """Talks to the offline fixture site's /search endpoint."""
    def __init__(self, base):
        self.base = base.rstrip("/")

    def search(self, query, n=8):
        data = _get_json(f"{self.base}/search?q={urllib.parse.quote(query)}")
        return [Hit(h["title"], h["url"], h.get("snippet", "")) for h in data["results"][:n]]


class SearxSearch:
    """A SearXNG instance (JSON output must be enabled). Not tested against a live server here."""
    def __init__(self, base):
        self.base = base.rstrip("/")

    def search(self, query, n=8):
        data = _get_json(f"{self.base}/search?q={urllib.parse.quote(query)}&format=json")
        return [Hit(h.get("title", ""), h["url"], h.get("content", "")) for h in data.get("results", [])[:n]]


class BraveSearch:
    """Brave Search API (key in BRAVE_API_KEY). Not tested against the live API here."""
    def __init__(self, key=None):
        self.key = key or os.environ.get("BRAVE_API_KEY", "")
        if not self.key:
            raise ValueError("Set BRAVE_API_KEY")

    def search(self, query, n=8):
        data = _get_json("https://api.search.brave.com/res/v1/web/search?q=" + urllib.parse.quote(query),
                         {"X-Subscription-Token": self.key, "Accept": "application/json"})
        return [Hit(h.get("title", ""), h["url"], h.get("description", "")) for h in data.get("web", {}).get("results", [])[:n]]


def make_search(spec: str):
    kind, _, rest = spec.partition(":")
    if kind == "brave":
        return BraveSearch()
    if kind == "searx":
        return SearxSearch(rest)
    if kind == "fixture":
        return FixtureSearch(rest)
    raise ValueError("Unknown search backend. Use brave, searx:<url> or fixture:<url>")
