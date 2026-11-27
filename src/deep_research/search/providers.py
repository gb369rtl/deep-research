"""Search providers behind one interface.

The model provider's own search tools are deliberately not used: they return
encrypted or shortened page content, so pages could not be stored and hashed,
and each model provider would search with a different engine. Here every model
searches through the same provider, and the runner fetches the pages itself.

Request shapes follow each provider's API reference (checked 2026-11-20).
"""

from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass
from typing import Protocol

import httpx


@dataclass(frozen=True)
class SearchResult:
    url: str
    title: str
    snippet: str
    published: str | None = None


class SearchProvider(Protocol):
    name: str

    def search(self, query: str, max_results: int = 8) -> list[SearchResult]: ...


def _key(var: str) -> str:
    key = os.environ.get(var)
    if not key:
        raise RuntimeError(f"Set {var} to search with this provider.")
    return key


class Tavily:
    name = "tavily"

    def __init__(self, client: httpx.Client | None = None):
        self._client = client or httpx.Client(timeout=30.0)

    def search(self, query: str, max_results: int = 8) -> list[SearchResult]:
        resp = self._client.post(
            "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {_key('TAVILY_API_KEY')}"},
            json={"query": query, "max_results": min(max_results, 20), "search_depth": "basic", "include_published_date": True},
        )
        resp.raise_for_status()
        return [
            SearchResult(r["url"], r.get("title") or "", r.get("content") or "", r.get("published_date"))
            for r in resp.json().get("results", [])
        ]


class Exa:
    name = "exa"

    def __init__(self, client: httpx.Client | None = None):
        self._client = client or httpx.Client(timeout=30.0)

    def search(self, query: str, max_results: int = 8) -> list[SearchResult]:
        resp = self._client.post(
            "https://api.exa.ai/search",
            headers={"x-api-key": _key("EXA_API_KEY")},
            json={"query": query, "numResults": min(max_results, 100), "contents": {"highlights": True}},
        )
        resp.raise_for_status()
        return [
            SearchResult(r["url"], r.get("title") or "", " ".join(r.get("highlights") or [])[:600], r.get("publishedDate"))
            for r in resp.json().get("results", [])
        ]


class Brave:
    name = "brave"

    def __init__(self, client: httpx.Client | None = None):
        self._client = client or httpx.Client(timeout=30.0)

    def search(self, query: str, max_results: int = 8) -> list[SearchResult]:
        resp = self._client.get(
            "https://api.search.brave.com/res/v1/web/search",
            headers={"X-Subscription-Token": _key("BRAVE_API_KEY"), "Accept": "application/json"},
            params={"q": query, "count": min(max_results, 20)},
        )
        resp.raise_for_status()
        return [
            SearchResult(r["url"], r.get("title") or "", r.get("description") or "")
            for r in (resp.json().get("web") or {}).get("results", [])
        ]


_WORD = re.compile(r"[a-z0-9]+")


class LocalSearch:
    """Keyword search over a fixed list of documents, for offline tests and demos.

    Scores documents by how many query words they contain, weighted by rarity.
    It needs no key and never touches the internet.
    """

    name = "local"

    def __init__(self, documents: list[SearchResult]):
        self._docs = documents
        self._words = [Counter(_WORD.findall(f"{d.title} {d.snippet}".lower())) for d in documents]
        df = Counter(w for words in self._words for w in words)
        self._idf = {w: 1.0 / c for w, c in df.items()}

    @property
    def documents(self) -> list[SearchResult]:
        return list(self._docs)

    def search(self, query: str, max_results: int = 8) -> list[SearchResult]:
        terms = set(_WORD.findall(query.lower()))
        scored = [
            (sum(self._idf.get(t, 0.0) for t in terms if t in words), i)
            for i, words in enumerate(self._words)
        ]
        ranked = [i for score, i in sorted(scored, key=lambda x: (-x[0], x[1])) if score > 0]
        return [self._docs[i] for i in ranked[:max_results]]


PROVIDERS = {"tavily": Tavily, "exa": Exa, "brave": Brave}


def make_search(name: str) -> SearchProvider:
    if name not in PROVIDERS:
        raise ValueError(f"unknown search provider {name!r}; choose one of {', '.join(PROVIDERS)}")
    return PROVIDERS[name]()
