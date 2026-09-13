"""
Plain-HTTP helpers shared by the non-Playwright stages.

Everything here is free and keyless: Google News RSS, publisher sitemaps,
DuckDuckGo's HTML endpoint and Bing HTML search. All confirmed reachable from
this machine with a normal desktop User-Agent.
"""

from __future__ import annotations

import gzip
import random
import time
import urllib.error
import urllib.parse
import urllib.request

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en;q=0.9",
    "Accept-Encoding": "gzip",
}


def fetch(url: str, timeout: int = 25, retries: int = 2, headers: dict | None = None) -> str:
    """
    GET a URL and return decoded text. Returns "" on any failure rather than
    raising — a single unreachable source must never kill a whole stage.
    """
    h = dict(DEFAULT_HEADERS)
    if headers:
        h.update(headers)
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    try:
                        raw = gzip.decompress(raw)
                    except OSError:
                        pass
                return raw.decode("utf-8", errors="replace")
        except Exception:
            if attempt < retries:
                time.sleep(1.5 + random.random() * 2)
            continue
    return ""


def polite_sleep(base: float = 1.2, jitter: float = 0.8) -> None:
    """Jittered pause between requests to the same host."""
    time.sleep(max(0.2, base + random.uniform(-jitter, jitter)))


def q(s: str) -> str:
    return urllib.parse.quote_plus(s)
