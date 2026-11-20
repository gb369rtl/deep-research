"""robots.txt, following RFC 9309.

- A 2xx robots.txt is parsed and obeyed (longest matching rule wins).
- A 4xx means there are no rules: everything is allowed.
- A 5xx or a network failure means the site is unreachable for crawling:
  everything is disallowed, as section 2.3.1.4 of the RFC requires.
- A result is cached for at most 24 hours.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from protego import Protego

CACHE_SECONDS = 24 * 3600


@dataclass
class _Entry:
    rules: Protego | None
    allow_all: bool
    fetched: float


class RobotsCache:
    def __init__(self, client: httpx.Client, user_agent: str, now=time.time):
        self._client = client
        self._agent = user_agent
        self._now = now
        self._cache: dict[str, _Entry] = {}
        self._lock = threading.Lock()

    def _origin(self, url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}"

    def _load(self, origin: str) -> _Entry:
        try:
            resp = self._client.get(f"{origin}/robots.txt", headers={"User-Agent": self._agent}, follow_redirects=True)
        except httpx.HTTPError:
            return _Entry(None, False, self._now())
        if 200 <= resp.status_code < 300:
            return _Entry(Protego.parse(resp.text), False, self._now())
        if 400 <= resp.status_code < 500:
            return _Entry(None, True, self._now())
        return _Entry(None, False, self._now())

    def allowed(self, url: str) -> bool:
        origin = self._origin(url)
        with self._lock:
            entry = self._cache.get(origin)
            if entry is None or self._now() - entry.fetched > CACHE_SECONDS:
                entry = self._load(origin)
                self._cache[origin] = entry
        if entry.rules is not None:
            return bool(entry.rules.can_fetch(url, self._agent))
        return entry.allow_all
