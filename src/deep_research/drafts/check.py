"""Check my draft: every citation in a draft read against the words of the source it cites.

    result = check_draft(parse_text(text), fetcher=..., store=..., options=CheckOptions(...))

1. Every cited address is fetched once (through the caller's fetcher: the hosted
   version's is guarded against private addresses and capped in size and time),
   and stored with its passages, its text's hash and its fetch time.
2. For each claim and each source it cites, code finds the claim's words in the
   source (locate.py): the quoted words exactly, else the closest one- or
   two-sentence window. With no model this word match is the verdict, and the
   result says so.
3. With a model (`options.judge`), the checker that checks the research runs'
   sentences reads the claim against the source's three closest passages and
   answers supported, partial or unsupported with the words it rests on; code
   confirms those words are in the passage, and a quote the draft makes that is
   not in the source is reported whatever the model says.

Each citation ends as one of:

    supported     the source states it (judged), or its words were found together (word match)
    partial       the source states some of it
    not_found     the source does not state it, or its quoted words are not there
    unreadable    the source could not be read: a login, a paywall, robots.txt, an error, not a public address
    no_address    the reference gives no web address
    not_checked   over the limits, or the check was stopped first

and a sentence that states a figure or reports a finding with no citation is
marked `uncited_fact`. The result is plain JSON and carries every highlighted
passage, so pages and exports need no store.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .. import labels
from ..agents.checker import check_claim
from ..costs import RunStopped
from ..fetch.fetcher import Fetcher, FetchResult
from ..llm import LLM
from .locate import Located, find_quote, locate, word_verdict
from .parse import Draft

log = logging.getLogger(__name__)

FORMAT = "deep-research draft check"
VERSION = 1
VERDICTS = ("supported", "partial", "not_found", "unreadable", "no_address", "not_checked")

# What each verdict is called, by how it was reached.
NAMES = {
    "model": {"supported": "Supported", "partial": "Partly supported", "not_found": "Not supported by the source"},
    "words": {"supported": "Words found", "partial": "Partly found", "not_found": "Not found in the source"},
    "quote": {"supported": "Quote found", "partial": "Quote partly found", "not_found": "Quote not in the source"},
    "": {"unreadable": "Could not read the source", "no_address": "No web address", "not_checked": "Not checked"},
}
SHORT = {"supported": "✓", "partial": "≈", "not_found": "✕", "unreadable": "?", "no_address": "–", "not_checked": "…"}

# Why a source could not be read, from the fetcher's status.
UNREAD = {
    "needs_login": "The source needs a login",
    "paywalled": "The source is behind a paywall",
    "unavailable": "The source could not be reached",
    "blocked_by_robots": "The site's robots.txt does not allow reading this page",
    "not_text": "The source has no readable text (it may be an image, a script-only page or an empty document)",
    "too_large": "The source is too large to read",
    "not_public": "Not fetched: the address is not a public web page",
}
MODEL_NOTE = "Judged by a model that read the claim against the source's closest passages; code confirmed the words it quoted."
WORDS_NOTE = (
    "Word match only: code found where the claim's words are in each source, but no model judged whether the source "
    "supports the claim. A figure the source does not contain, or a quote that is not in it, is reliable; "
    "“words found” is a strong hint, not a verdict."
)


@dataclass
class CheckOptions:
    max_sources: int = 30  # addresses fetched; the rest are listed as not checked
    max_citations: int = 300  # claim-and-source pairs checked
    judge: Callable[[], LLM] | None = None  # a model client for the judgement; None for the word match only
    judge_name: str = ""  # who judged, as the page says it ("Claude Haiku 5.5")
    workers: int = 4  # fetches and model calls at once


def new_check_id() -> str:
    return "c" + secrets.token_hex(6)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def verdict_name(verdict: str, method: str = "") -> str:
    return NAMES.get(method, {}).get(verdict) or NAMES[""].get(verdict) or verdict


def _unread_why(result: FetchResult) -> str:
    base = UNREAD.get(result.status, "The source could not be read")
    detail = (result.error or "").strip()
    if result.status == "unavailable" and detail:
        return f"{base} ({detail})."
    if result.status == "not_public" and detail:
        return f"{base} ({detail})."
    return base + "."


def check_draft(
    draft: Draft,
    *,
    fetcher: Fetcher,
    store: Any,
    options: CheckOptions | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
    stopping: Callable[[], bool] = lambda: False,
    check_id: str | None = None,
    name: str = "",
) -> dict[str, Any]:
    """Check every citation in `draft`. Returns the result as plain JSON data (see the module's docstring)."""
    options = options or CheckOptions()
    say = progress or (lambda data: None)
    started = _now()
    addresses = draft.sources
    read_now, over = addresses[: options.max_sources], set(addresses[options.max_sources:])
    numbers = {url: n for n, url in enumerate(addresses, start=1)}
    sources: dict[str, dict[str, Any]] = {}
    page_passages: dict[str, dict[int, str]] = {}
    stopped = False

    # 1. Read every cited source once.
    done = 0
    say({"stage": "reading", "done": 0, "total": len(read_now)})

    def read(url: str) -> tuple[str, FetchResult | None, Any]:
        if stopping():
            return url, None, None
        result = fetcher.fetch(url)
        page = store.save_page(result)
        return url, result, page

    with ThreadPoolExecutor(max_workers=max(1, options.workers)) as pool:
        for url, result, page in pool.map(read, read_now):
            done += 1
            if result is None:
                stopped = True
                continue
            kind = labels.Label(result.source_type, result.source_reason) if result.ok and result.source_type else None
            sources[url] = {
                "n": numbers[url], "url": url, "final_url": result.final_url, "status": result.status, "title": result.title,
                "fetched_at": _now(), "published": result.published, "modified": result.modified,
                "hash": result.text_hash if result.ok else None, "page_id": page.id if page else None,
                "type": kind.kind if kind else None, "type_name": kind.name if kind else None, "type_rule": kind.reason if kind else None,
                "error": "" if result.ok else _unread_why(result),
            }
            if result.ok and page is not None:
                rows = store.passages(page.passage_ids)
                page_passages[url] = {pid: rows[pid]["text"] for pid in page.passage_ids if pid in rows}
            say({"stage": "reading", "done": done, "total": len(read_now), "url": url, "status": result.status})
    for url in addresses:
        if url not in sources:
            sources[url] = {"n": numbers[url], "url": url, "final_url": url, "status": "not_read", "title": "", "fetched_at": None,
                            "published": None, "modified": None, "hash": None, "page_id": None, "type": None, "type_name": None,
                            "type_rule": None, "error": ""}

    # 2. Locate each claim's words in each source it cites; 3. judge, with a model, if there is one.
    sentences: list[dict[str, Any]] = []
    jobs: list[tuple[dict[str, Any], dict[str, Any], Located, dict[int, str]]] = []
    passages_out: dict[str, dict[str, Any]] = {}
    pairs = 0
    for s in draft.sentences:
        row = {
            "index": s.index, "block": s.block, "heading": s.heading, "claim": s.claim, "quotes": s.quotes,
            "uncited_fact": s.uncited_fact, "citations": [],
        }
        for c in s.citations:
            cite: dict[str, Any] = {"ref": c.ref, "url": c.url, "label": c.label, "source": numbers.get(c.url or ""), "method": "",
                                    "passage_id": None, "start": None, "end": None, "model_verdict": None, "model_reason": None}
            src = sources.get(c.url or "")
            if c.url is None:
                cite |= {"verdict": "no_address", "why": c.note or "The reference gives no web address, so it cannot be checked."}
            elif c.url in over:
                cite |= {"verdict": "not_checked", "why": f"The draft cites more than {options.max_sources} sources; only the first {options.max_sources} are read."}
            elif src is None or src["status"] == "not_read":
                cite |= {"verdict": "not_checked", "why": "The check was stopped before this source was read."}
            elif src["status"] != "ok":
                cite |= {"verdict": "unreadable", "why": src["error"]}
            elif pairs >= options.max_citations:
                cite |= {"verdict": "not_checked", "why": f"Only the first {options.max_citations} citations are checked."}
            else:
                pairs += 1
                texts = page_passages.get(c.url, {})
                found = locate(s.claim, s.quotes, texts)
                verdict, why = word_verdict(found)
                cite |= {"verdict": verdict, "why": why, "method": "quote" if found.quoted else "words",
                         "passage_id": found.passage_id, "start": found.start, "end": found.end, "share": found.share}
                jobs.append((cite, row, found, texts))
            row["citations"].append(cite)
        sentences.append(row)

    method = "words"
    if options.judge is not None and jobs and not stopped:
        method = "model"
        say({"stage": "judging", "done": 0, "total": len(jobs)})
        judged = 0

        def judge(job: tuple[dict[str, Any], dict[str, Any], Located, dict[int, str]]) -> None:
            cite, row, found, texts = job
            if stopping():
                cite["why"] = "The model check was stopped before this citation; this is a word match. " + cite["why"]
                return
            closest = {pid: texts[pid] for pid in found.ranked[:3] if pid in texts}
            try:
                v = check_claim(options.judge(), row["claim"], closest)  # type: ignore[misc]
            except RunStopped:
                cite["why"] = "The model check stopped (a stop or the spend cap) before this citation; this is a word match. " + cite["why"]
                return
            except Exception as exc:  # the word match stands, and says why
                log.warning("the model check failed: %s", type(exc).__name__)
                cite["why"] = f"The model check failed ({type(exc).__name__}), so this is a word match. " + cite["why"]
                return
            _combine(cite, found, v, closest)

        with ThreadPoolExecutor(max_workers=max(1, options.workers)) as pool:
            for _ in pool.map(judge, jobs):
                judged += 1
                if judged % 5 == 0 or judged == len(jobs):
                    say({"stage": "judging", "done": judged, "total": len(jobs)})

    for cite, _row, _found, texts in jobs:
        pid = cite.get("passage_id")
        if pid is not None and str(pid) not in passages_out and pid in texts:
            passages_out[str(pid)] = {"text": texts[pid], "source": cite["source"]}
        cite["name"] = verdict_name(cite["verdict"], cite["method"])
    for row in sentences:
        for cite in row["citations"]:
            cite.setdefault("name", verdict_name(cite["verdict"], cite["method"]))

    stopped = stopped or stopping()
    result = {
        "format": FORMAT, "version": VERSION, "id": check_id or new_check_id(),
        "status": "stopped" if stopped else "done",
        "started_at": started, "finished_at": _now(),
        "method": method, "judge": options.judge_name or None if method == "model" else None,
        "method_note": MODEL_NOTE if method == "model" else WORDS_NOTE,
        "draft": {"title": draft.title or name or "Your draft", "name": name, "format": draft.format, "chars": draft.chars, "notes": draft.notes},
        "limits": {"max_sources": options.max_sources, "max_citations": options.max_citations},
        "sentences": sentences,
        "sources": sorted(sources.values(), key=lambda x: x["n"]),
        "passages": passages_out,
    }
    result["summary"] = summarise(result)
    return result


def _combine(cite: dict[str, Any], found: Located, v: Any, closest: dict[int, str]) -> None:
    """The model's judgement, held to what code can confirm."""
    cite["model_verdict"], cite["model_reason"] = v.verdict, v.reason
    if found.quoted and any(not q["found"] for q in found.quotes):
        cite["why"] = cite["why"] + f" (The model said {v.verdict}: {v.reason})"
        return  # the draft's own quote is not in the source: that stands
    quote_pid, start, end = find_quote(v.quote, closest) if v.quote else (None, None, None)
    cite["method"] = "model"
    if v.verdict == "supported" and quote_pid is not None:
        cite |= {"verdict": "supported", "why": v.reason, "passage_id": quote_pid, "start": start, "end": end}
    elif v.verdict == "supported":
        cite |= {"verdict": "partial", "why": f"The model said it is supported, but the words it quoted are not in the passage, so this is not confirmed. {v.reason}"}
    elif v.verdict == "partial":
        cite |= {"verdict": "partial", "why": v.reason}
        if quote_pid is not None:
            cite |= {"passage_id": quote_pid, "start": start, "end": end}
    else:
        cite |= {"verdict": "not_found", "why": v.reason}


def summarise(result: dict[str, Any]) -> dict[str, Any]:
    cites = [c for s in result["sentences"] for c in s["citations"]]
    counts = {v: sum(1 for c in cites if c["verdict"] == v) for v in VERDICTS}
    return {
        "sentences": len(result["sentences"]),
        "cited_sentences": sum(1 for s in result["sentences"] if s["citations"]),
        "citations": len(cites),
        **counts,
        "no_citation": sum(1 for s in result["sentences"] if s["uncited_fact"]),
        "sources": len(result["sources"]),
        "sources_read": sum(1 for s in result["sources"] if s["status"] == "ok"),
    }
