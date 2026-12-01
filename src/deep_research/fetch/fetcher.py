"""Download a page, turn it into readable text, and record what happened.

Every outcome is a status, never an exception, so a searcher can move on:
ok, unavailable, needs_login, paywalled, blocked_by_robots, not_text, too_large,
and not_public (refused by the SSRF guard the hosted version uses, guard.py).

Redirects are followed here, one hop at a time (ten at most), so that a check
on the address (`check`) applies to every hop, not only the first. A fetch can
also have a time cap (`max_seconds`), so a server that sends a page slowly
cannot hold a searcher for long.
"""

from __future__ import annotations

import hashlib
import io
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from ..labels import PageSignals, label, page_signals
from .guard import not_public_reason
from .robots import RobotsCache

USER_AGENT = "deep-research-bot/0.1 (research agent; obeys robots.txt)"
MAX_BYTES = 8_000_000
MAX_REDIRECTS = 10
REDIRECTS = (301, 302, 303, 307, 308)
MIN_TEXT_CHARS = 60
LOGIN_HINTS = ("sign in to continue", "log in to continue", "please log in", "subscribe to continue", "create a free account to")
# trafilatura corrupts memory when it extracts from two pages at once in one process (measured 2026-12-01:
# "free(): invalid pointer" and "double free or corruption" with four threads, none with one), and the
# searchers and the draft check fetch in parallel threads. So pages are parsed one at a time; the downloads
# still overlap.
_PARSE = threading.Lock()


@dataclass(frozen=True)
class FetchResult:
    url: str
    final_url: str
    status: str
    content_type: str = ""
    title: str = ""
    text: str = ""
    published: str | None = None
    modified: str | None = None
    error: str = ""
    source_type: str = ""  # see labels.py: a rule on the address and the page, never a model
    source_reason: str = ""
    canonical: str | None = None  # the address the page names as its original (<link rel="canonical">)

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def text_hash(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


class Fetcher:
    """Thread-safe: searchers running in parallel share one fetcher and its per-host pacing."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        user_agent: str = USER_AGENT,
        per_host_delay: float = 1.0,
        max_bytes: int = MAX_BYTES,
        respect_robots: bool = True,
        max_seconds: float | None = None,
        check: Callable[[str], str | None] | None = None,
    ):
        """`check(url)` returns None when an address may be fetched, else why not (the SSRF guard's `check_url`)."""
        self._client = client or httpx.Client(timeout=20.0, follow_redirects=True)
        self._agent = user_agent
        self._delay = per_host_delay
        self._max = max_bytes
        self._seconds = max_seconds
        self._check = check or (lambda url: None)
        self._robots = RobotsCache(self._client, user_agent) if respect_robots else None
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def _pace(self, host: str) -> None:
        with self._lock:
            wait = self._last.get(host, 0.0) + self._delay - time.monotonic()
            self._last[host] = time.monotonic() + max(wait, 0.0)
        if wait > 0:
            time.sleep(wait)

    def fetch(self, url: str) -> FetchResult:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return FetchResult(url, url, "unavailable", error="only http and https addresses are fetched")
        refused = self._check(url)
        if refused:
            return FetchResult(url, url, "not_public", error=refused)
        if self._robots is not None and not self._robots.allowed(url):
            return FetchResult(url, url, "blocked_by_robots")
        self._pace(parts.netloc)
        deadline = time.monotonic() + self._seconds if self._seconds else None
        current = url
        try:
            for _ in range(MAX_REDIRECTS + 1):
                with self._client.stream("GET", current, headers={"User-Agent": self._agent}, follow_redirects=False) as resp:
                    final = str(resp.url)
                    if resp.status_code in REDIRECTS and resp.headers.get("location"):
                        current = urljoin(final, resp.headers["location"])
                        refused = self._check(current)
                        if refused:
                            return FetchResult(url, current, "not_public", error=f"redirected to an address that is not fetched: {refused}")
                        continue
                    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    if resp.status_code in (401, 403, 407):
                        return FetchResult(url, final, "needs_login", ctype, error=f"HTTP {resp.status_code}")
                    if resp.status_code == 402:
                        return FetchResult(url, final, "paywalled", ctype, error="HTTP 402")
                    if resp.status_code >= 400:
                        return FetchResult(url, final, "unavailable", ctype, error=f"HTTP {resp.status_code}")
                    body = bytearray()
                    for chunk in resp.iter_bytes():
                        body += chunk
                        if len(body) > self._max:
                            return FetchResult(url, final, "too_large", ctype, error=f"over {self._max} bytes")
                        if deadline is not None and time.monotonic() > deadline:
                            return FetchResult(url, final, "unavailable", ctype, error=f"took longer than {self._seconds:g} s")
                    return extract(url, final, ctype, bytes(body))
            return FetchResult(url, current, "unavailable", error=f"more than {MAX_REDIRECTS} redirects")
        except httpx.HTTPError as exc:
            reason = not_public_reason(exc)
            if reason:
                return FetchResult(url, current, "not_public", error=reason)
            return FetchResult(url, current, "unavailable", error=f"{type(exc).__name__}: {exc}"[:300])


def extract(url: str, final_url: str, content_type: str, body: bytes) -> FetchResult:
    """Readable text and dates from a response body (HTML or PDF)."""
    if content_type == "application/pdf" or body[:5] == b"%PDF-":
        return _from_pdf(url, final_url, body)
    if content_type and not content_type.startswith(("text/html", "application/xhtml", "text/plain")):
        return FetchResult(url, final_url, "not_text", content_type)
    html = body.decode("utf-8", errors="replace")
    if content_type == "text/plain":
        return _finish(url, final_url, content_type, "", html.strip(), None, None)
    signals = page_signals(html)

    import trafilatura
    from htmldate import find_date

    with _PARSE:
        text = trafilatura.extract(html, output_format="txt", include_comments=False, include_tables=True, favor_precision=True) or ""
        meta = trafilatura.extract_metadata(html)
        # Published and modified are different facts; htmldate gives the modified
        # date unless asked for the original one, so both are taken and kept apart.
        published = find_date(html, original_date=True, outputformat="%Y-%m-%d", extensive_search=False)
        modified = find_date(html, original_date=False, outputformat="%Y-%m-%d", extensive_search=False)
    title = (meta.title if meta and meta.title else "") or ""
    low = text.lower()
    if len(text) < MIN_TEXT_CHARS and (any(h in low for h in LOGIN_HINTS) or 'type="password"' in html.lower()):
        return FetchResult(url, final_url, "needs_login", content_type, title)
    return _finish(url, final_url, content_type, title, text, published, None if modified == published else modified, signals)


def _from_pdf(url: str, final_url: str, body: bytes) -> FetchResult:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(body))
        text = "\n\n".join((page.extract_text() or "").strip() for page in reader.pages)
        title = (reader.metadata.title if reader.metadata and reader.metadata.title else "") or ""
    except Exception as exc:  # malformed PDFs raise many kinds of errors
        return FetchResult(url, final_url, "not_text", "application/pdf", error=f"PDF: {exc}"[:300])
    return _finish(url, final_url, "application/pdf", title, text.strip(), None, None)


def _finish(url, final_url, ctype, title, text, published, modified, signals: PageSignals | None = None) -> FetchResult:
    if len(text) < MIN_TEXT_CHARS:
        return FetchResult(url, final_url, "not_text", ctype, title, text, error="too little readable text")
    kind = label(final_url, signals)
    return FetchResult(
        url, final_url, "ok", ctype, title.strip(), text, published, modified,
        source_type=kind.kind, source_reason=kind.reason, canonical=urljoin(final_url, signals.canonical) if signals and signals.canonical else None,
    )
