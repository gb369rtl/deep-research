"""Syndicated copies: pages a run read whose stored text is the same, or nearly, count as one source, and the report cites the original.

Two pages are copies when their texts share at least 80% of their five-word
sequences (Jaccard similarity of the sets of word 5-grams); or when 85% of the
shorter text's sequences are in the longer one and the shorter is at least half
as long (a republished story with a note added); or when one names the other as
its original (<link rel="canonical">) and half the shorter text's sequences are
in the other. Identical text always qualifies. Within a group of copies the original is, in this order: the
page the others name as canonical (<link rel="canonical">), the one with the
earliest published date, or the one fetched first. Every finding that cites a
copy's passage is moved to the original's passage with the most words in
common, before the writer sees anything, so the citation check then reads the
original.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .store import Store

SHINGLE = 5
THRESHOLD = 0.8  # Jaccard
CONTAINED = 0.85  # share of the shorter text's sequences found in the longer
CONTAINED_NAMED = 0.5  # the same, when one page names the other as its original
MIN_RATIO = 0.5  # the shorter text is at least this share of the longer
_WORD = re.compile(r"\w+")


def _sequences(words: list[str], n: int = SHINGLE) -> set[int]:
    return {hash(tuple(words[i : i + n])) for i in range(max(len(words) - n + 1, 1))}


def shingles(text: str, n: int = SHINGLE) -> set[int]:
    return _sequences(_WORD.findall(text.lower()), n)


def similarity(a: set[int], b: set[int]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def are_copies(a: set[int], b: set[int], named: bool = False) -> bool:
    """`named`: one of the two pages names the other as its original."""
    if not a or not b:
        return False
    small, large = sorted((a, b), key=len)
    share = len(small & large) / len(small)
    if named and share >= CONTAINED_NAMED:
        return True
    return (share >= CONTAINED and len(small) / len(large) >= MIN_RATIO) or similarity(a, b) >= THRESHOLD


def names(page: dict, other: dict) -> bool:
    """`page` names `other` as its original."""
    return same_address(page.get("canonical_url"), other["url"]) or same_address(page.get("canonical_url"), other["final_url"])


def same_address(a: str | None, b: str | None) -> bool:
    """Addresses equal apart from the fragment, a trailing slash, the scheme and a leading www."""
    def norm(u: str) -> str:
        p = urlsplit(u.strip())
        return urlunsplit(("", (p.hostname or "").removeprefix("www.") + (f":{p.port}" if p.port else ""), p.path.rstrip("/"), p.query, ""))

    return bool(a and b) and norm(a) == norm(b)  # type: ignore[arg-type]


def groups(pages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Groups of two or more pages that are copies of each other (transitively)."""
    sets = [shingles(p["text"] or "") for p in pages]
    parent = list(range(len(pages)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(pages)):
        for j in range(i + 1, len(pages)):
            same = pages[i]["text_hash"] == pages[j]["text_hash"]
            named = names(pages[i], pages[j]) or names(pages[j], pages[i])
            if same or are_copies(sets[i], sets[j], named):
                parent[root(j)] = root(i)
    out: dict[int, list[dict[str, Any]]] = {}
    for i, p in enumerate(pages):
        out.setdefault(root(i), []).append(p)
    return [g for g in out.values() if len(g) > 1]


def original(group: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """The page to cite for a group of copies, and why it was chosen."""
    named = [p for p in group if any(q is not p and names(q, p) for q in group)]
    if named:
        return named[0], "the other copies name it as the original (rel=canonical)"
    dated = sorted((p for p in group if p.get("published_date")), key=lambda p: p["published_date"])
    if dated and (len(dated) == 1 or dated[0]["published_date"] < dated[1]["published_date"]):
        return dated[0], f"it was published first ({dated[0]['published_date']})"
    first = min(group, key=lambda p: p["id"])
    return first, "it was read first; no copy names an original or an earlier date"


class _Passages:
    """An original's passages, each tokenised once, to find the one a copy's passage matches.

    Matching every passage of a copy against every passage of the original
    re-read the whole original for each one (80 s for two identical 2 MB
    files). Now a passage with the same text maps straight to it; any other
    is compared only with the few passages that share the most five-word
    sequences with it, and with all of them only when it shares none.
    """

    CANDIDATES = 5  # passages compared word by word
    COMMON = 32  # a sequence found in more passages than this (boilerplate) does not point to one

    def __init__(self, texts: dict[int, str]):
        self.exact: dict[str, int] = {}
        self.words: dict[int, frozenset[str]] = {}
        self.where: dict[int, list[int]] = {}
        for pid, text in texts.items():
            self.exact.setdefault(text, pid)
            tokens = _WORD.findall(text.lower())
            self.words[pid] = frozenset(tokens)
            for h in _sequences(tokens):
                self.where.setdefault(h, []).append(pid)

    def closest(self, text: str) -> int:
        """The passage with the same text; failing that, the one with the most words in common among those sharing the most sequences."""
        if text in self.exact:
            return self.exact[text]
        tokens = _WORD.findall(text.lower())
        words = set(tokens)
        votes: Counter[int] = Counter()
        for h in _sequences(tokens):
            ids = self.where.get(h, ())
            if len(ids) <= self.COMMON:
                votes.update(ids)
        candidates = sorted(pid for pid, _ in votes.most_common(self.CANDIDATES)) or list(self.words)
        return max(candidates, key=lambda pid: len(words & self.words[pid]))


def merge_copies(store: Store, run_id: str) -> tuple[dict[int, int], list[dict[str, Any]]]:
    """Map each copy's passages to the original's, for one run's pages. Returns the passage map and, per original, its copies."""
    remap: dict[int, int] = {}
    found: list[dict[str, Any]] = []
    for group in groups(store.run_page_texts(run_id)):
        keep, why = original(group)
        keep_texts = {r["id"]: r["text"] for r in store.passages(store.passages_of_page(keep["id"])).values()}
        if not keep_texts:
            continue
        target = _Passages(keep_texts)
        for p in group:
            if p is keep:
                continue
            for pid, row in store.passages(store.passages_of_page(p["id"])).items():
                remap[pid] = target.closest(row["text"])
        found.append({
            "page_id": keep["id"], "url": keep["url"], "why": why,
            "copies": [{"page_id": p["id"], "url": p["url"], "title": p.get("title") or p["url"]} for p in group if p is not keep],
        })
    return remap, found


def remap_findings(findings: list[dict[str, Any]], remap: dict[int, int]) -> list[dict[str, Any]]:
    """Findings citing the original instead of a copy; a finding left the same as another is kept once."""
    out, seen = [], set()
    for f in findings:
        ids = list(dict.fromkeys(remap.get(int(p), int(p)) for p in f["passage_ids"]))
        key = (f["claim"], tuple(ids))
        if key not in seen:
            seen.add(key)
            out.append({**f, "passage_ids": ids})
    return out
