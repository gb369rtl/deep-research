"""Search within the pages a person listed for a run ("my sources").

The pages were fetched once at the start of the run (robots.txt obeyed) and
stored like any other page. Searching ranks them by the passage that best
matches the query, with the same rarity weighting as the offline search, and
opening one serves the stored copy instead of fetching it again. No key, no
network.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from ..fetch.fetcher import FetchResult
from .providers import SearchResult

_WORD = re.compile(r"[a-z0-9]+")


class ListedPages:
    """`pages`: stored rows with url, title, text, published_date, modified_date and passages (their texts, in order)."""

    name = "listed"

    def __init__(self, pages: list[dict[str, Any]]):
        self._pages = pages
        self._passages = [[Counter(_WORD.findall(t.lower())) for t in p["passages"]] or [Counter()] for p in pages]
        self._titles = [set(_WORD.findall((p.get("title") or "").lower())) for p in pages]
        df = Counter(w for page in self._passages for words in page for w in words)
        self._idf = {w: 1.0 / c for w, c in df.items()}

    def _score(self, i: int, terms: set[str]) -> tuple[float, int]:
        best, at = 0.0, 0
        for j, words in enumerate(self._passages[i]):
            s = sum(self._idf.get(t, 0.0) for t in terms if t in words)
            if s > best:
                best, at = s, j
        return best + 0.5 * sum(self._idf.get(t, 0.0) for t in terms if t in self._titles[i]), at

    def search(self, query: str, max_results: int = 8) -> list[SearchResult]:
        """Every listed page, best match first: the person chose them, so none is hidden for missing a word."""
        terms = set(_WORD.findall(query.lower()))
        scored = [(*self._score(i, terms), i) for i in range(len(self._pages))]
        out = []
        for _, at, i in sorted(scored, key=lambda x: (-x[0], x[2]))[:max_results]:
            p = self._pages[i]
            passages = p["passages"]
            snippet = " ".join((passages[at] if passages else "").split())[:300]
            out.append(SearchResult(p["url"], p.get("title") or p["url"], snippet, p.get("published_date")))
        return out


class StoredPages:
    """Opens a listed page from the store: the searcher reads exactly what was fetched at the start of the run."""

    def __init__(self, pages: list[dict[str, Any]]):
        self._by_url = {p["url"]: p for p in pages}

    def fetch(self, url: str) -> FetchResult:
        p = self._by_url.get(url)
        if p is None:
            return FetchResult(url, url, "unavailable", error="not one of the pages listed for this run")
        return FetchResult(
            p["url"], p["final_url"], "ok", p.get("content_type") or "", p.get("title") or "", p["text"],
            p.get("published_date"), p.get("modified_date"), source_type=p.get("source_type") or "", source_reason=p.get("source_reason") or "",
        )
