"""Re-check a saved report: is it still true, a month later?

    result = recheck(export, fetcher=..., store=..., options=RecheckOptions(...))

`export` is a run saved as JSON (`deep-research export RUN_ID --out run.json`, or
the run page's `run.json`). Every page its report cites is read again, and each
cited passage is marked

    unchanged   the passage's words are still on the page, verbatim (or the page's
                text hash is the same)
    changed     the page is readable but the passage's words are not on it any more
    gone        the page cannot be read now: gone, a login, a paywall, robots.txt
    not read    a file you uploaded, or over the limit, or the re-check was stopped

and each cited sentence ends as one of

    unchanged            every source it cites is unchanged: its earlier check stands, and no model is asked
    still supported      a source changed or went, and the claim is still supported by what the readable
                         sources say now (the words the check quoted before, if they are still there;
                         else the word match or, with a model, the checker's judgement)
    weaker               only partly supported now
    no longer supported  not supported by what the sources say now
    source gone          every source it cites is gone
    not re-checked       its sources could not be read again (uploaded files), or the re-check stopped

Only the sentences whose sources changed or went are re-checked, so a report whose
pages have not changed costs nothing but the fetches. The result is plain JSON, a
new record each time and never an overwrite of the report or an earlier re-check:
`version` counts from 2 (the report is version 1). It does not search again, so
evidence that appeared since is not found: that needs a new run.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .agents.checker import check_claim
from .costs import RunStopped
from .drafts.check import UNREAD, combine, verdict_name
from .drafts.locate import find_quote, locate, word_verdict
from .export import esc
from .fetch.fetcher import Fetcher
from .files import is_upload
from .llm import LLM

log = logging.getLogger(__name__)

FORMAT = "deep-research recheck"
VERSION = 1
CHANGES = ("unchanged", "still_supported", "weaker", "no_longer_supported", "source_gone", "not_rechecked")
CHANGE_WORDS = {
    "unchanged": "Unchanged: every source it cites is as it was",
    "still_supported": "Still supported",
    "weaker": "Now only partly supported",
    "no_longer_supported": "No longer supported",
    "source_gone": "Source gone",
    "not_rechecked": "Not re-checked",
}
SOURCE_WORDS = {"unchanged": "unchanged", "changed": "changed", "gone": "gone", "not_read": "not read"}
_SPACE = re.compile(r"\s+")


class RecheckError(ValueError):
    """A saved run that cannot be re-checked; the message is a sentence for the person."""


@dataclass
class RecheckOptions:
    max_sources: int = 30  # addresses read again; the rest are listed as not read
    max_claims: int = 300  # cited sentences checked again; the rest are listed as not re-checked
    judge: Callable[[], LLM] | None = None  # a model client for sentences whose sources changed; None for the word match
    judge_name: str = ""
    workers: int = 4


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm(text: str) -> str:
    return _SPACE.sub(" ", text).strip()


def new_recheck_id() -> str:
    import secrets

    return "r" + secrets.token_hex(6)


def check_export(data: Any) -> dict[str, Any]:
    """The saved run if it can be re-checked, else a RecheckError with a sentence. The file is a stranger's: its shape is checked."""
    damaged = RecheckError("That run file is damaged or was not made by deep-research: its report or its passages are not in the form `deep-research export` writes.")
    if not isinstance(data, dict) or data.get("format") != "deep-research run":
        raise RecheckError("That is not a run saved by deep-research: choose the run.json from a report's page, or the file `deep-research export` wrote.")
    run = data.get("run")
    if not isinstance(run, dict) or not isinstance(run.get("id"), str) or not isinstance(run.get("question"), str):
        raise damaged
    report = run.get("report")
    if not report:
        raise RecheckError("That run ended without a report, so there is nothing to re-check.")
    sentences, passages = (report.get("sentences") if isinstance(report, dict) else None), data.get("passages")
    if not isinstance(sentences, list) or not isinstance(passages, list):
        raise damaged
    for s in sentences:
        if not isinstance(s, dict) or not isinstance(s.get("text"), str) or not isinstance(s.get("passage_ids", []), list) \
                or not all(isinstance(i, int) and not isinstance(i, bool) for i in s.get("passage_ids", [])):
            raise damaged
        if not isinstance(s.get("check") or {}, dict) or not isinstance(s.get("claim") or "", str) or not isinstance(s.get("section") or "", str):
            raise damaged
    for p in passages:
        if not isinstance(p, dict) or not isinstance(p.get("id"), int) or not all(isinstance(p.get(k), str) for k in ("url", "text")) \
                or not isinstance(p.get("title") or "", str) or not isinstance(p.get("text_hash") or "", str):
            raise damaged
    if not any(s.get("passage_ids") for s in sentences):
        raise RecheckError("That report cites no passages, so there is nothing to re-check.")
    return data


def _pages(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The pages the report cites, in order of first citation, with the passages cited from each."""
    passages = {int(p["id"]): p for p in data.get("passages", [])}
    pages: dict[str, dict[str, Any]] = {}
    for s in data["run"]["report"]["sentences"]:
        for pid in s.get("passage_ids", []):
            p = passages.get(int(pid))
            if p is None:
                continue
            page = pages.setdefault(p["url"], {"url": p["url"], "title": p.get("title") or p["url"], "hash": p.get("text_hash"),
                                               "fetched_at": p.get("fetched_at"), "passages": {}})
            page["passages"][int(pid)] = p["text"]
    return list(pages.values())


def recheck(
    data: dict[str, Any],
    *,
    fetcher: Fetcher,
    store: Any,
    options: RecheckOptions | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
    stopping: Callable[[], bool] = lambda: False,
    check_id: str | None = None,
    version: int = 2,
) -> dict[str, Any]:
    """Read every cited page again and compare. Returns the result as plain JSON data (see the module's docstring)."""
    options = options or RecheckOptions()
    say = progress or (lambda d: None)
    data = check_export(data)
    run, report = data["run"], data["run"]["report"]
    started = _now()
    pages = _pages(data)
    readable = [p for p in pages if not is_upload(p["url"])]
    read_now, over = readable[: options.max_sources], {p["url"] for p in readable[options.max_sources:]}
    state: dict[str, dict[str, Any]] = {}
    fresh: dict[str, dict[int, str]] = {}  # url -> the page's passages as stored now (store id -> text)
    stopped = False
    done = 0
    say({"stage": "reading", "done": 0, "total": len(read_now)})

    def read(page: dict[str, Any]) -> tuple[dict[str, Any], Any, Any]:
        if stopping():
            return page, None, None
        result = fetcher.fetch(page["url"])
        return page, result, store.save_page(result)

    with ThreadPoolExecutor(max_workers=max(1, options.workers)) as pool:
        for page, result, stored in pool.map(read, read_now):
            done += 1
            url = page["url"]
            if result is None:
                stopped = True
                continue
            entry: dict[str, Any] = {"url": url, "title": page["title"], "old_hash": page["hash"], "new_hash": result.text_hash if result.ok else None,
                                     "fetched_at": _now(), "http": result.status}
            if not result.ok:
                detail = (result.error or "").strip()
                entry |= {"status": "gone", "reason": UNREAD.get(result.status, "The source could not be read") + (f" ({detail})" if detail else "") + "."}
            else:
                text = _norm(result.text)
                missing = [pid for pid, old in page["passages"].items() if _norm(old) not in text]
                if page["hash"] and page["hash"] == entry["new_hash"]:
                    entry |= {"status": "unchanged", "reason": "The page's text is exactly what it was."}
                elif not missing:
                    entry |= {"status": "unchanged", "reason": "The page has changed elsewhere, but every passage cited from it is still there word for word."
                              if page["hash"] else "Every passage cited from it is still there word for word."}
                else:
                    entry |= {"status": "changed", "reason": f"{len(missing)} of the {len(page['passages'])} passages cited from it are no longer on the page word for word."}
                rows = store.passages(stored.passage_ids)
                fresh[url] = {pid: rows[pid]["text"] for pid in stored.passage_ids if pid in rows}
            state[url] = entry
            say({"stage": "reading", "done": done, "total": len(read_now), "url": url, "status": entry["status"]})
    for page in pages:
        url = page["url"]
        if url not in state:
            why = ("A file you uploaded: it cannot be read again here." if is_upload(url)
                   else f"Not read: one re-check reads {options.max_sources} sources." if url in over
                   else "The re-check was stopped before this source was read.")
            state[url] = {"url": url, "title": page["title"], "old_hash": page["hash"], "new_hash": None, "fetched_at": None, "http": None, "status": "not_read", "reason": why}

    # Each cited sentence: unchanged when its sources are; else its claim is checked again against what the readable ones say now.
    passages_by_id = {int(p["id"]): p for p in data.get("passages", [])}
    sentences: list[dict[str, Any]] = []
    for i, s in enumerate(report["sentences"]):
        if not s.get("passage_ids"):
            continue
        urls = list(dict.fromkeys(passages_by_id[int(pid)]["url"] for pid in s["passage_ids"] if int(pid) in passages_by_id))
        statuses = [state[u]["status"] for u in urls]
        check = s.get("check") or {}
        row: dict[str, Any] = {
            "index": i, "section": "Evidence against" if s.get("part") == "against" else s.get("section"), "text": s["text"],
            "claim": s.get("claim") or s["text"], "before": {"verdict": check.get("verdict") or "supported", "quote": check.get("quote") or ""},
            "sources": urls, "source_status": dict(zip(urls, statuses, strict=True)), "now": {}, "change": "pending",
        }
        texts: dict[int, str] = {}
        for u in urls:
            texts.update(fresh.get(u, {}))
        if len(sentences) >= options.max_claims:
            row |= {"change": "not_rechecked", "now": {"why": f"Not re-checked: one re-check covers {options.max_claims} claims."}}
        elif statuses and all(x == "unchanged" for x in statuses):
            row |= {"change": "unchanged", "now": {"verdict": row["before"]["verdict"], "why": "Every source it cites is as it was, so its earlier check stands."}}
        elif not statuses or all(x == "not_read" for x in statuses):
            row |= {"change": "not_rechecked", "now": {"why": state[urls[0]]["reason"] if urls else "It cites no passage that was saved with the run."}}
        elif all(x == "gone" for x in statuses):
            row |= {"change": "source_gone", "now": {"why": " ".join(dict.fromkeys(state[u]["reason"] for u in urls))}}
        elif not texts:
            row |= {"change": "not_rechecked", "now": {"why": "None of the sources it cites could be read again."}}
        else:
            row["_texts"] = texts
        sentences.append(row)

    todo = [r for r in sentences if "_texts" in r]
    for row in todo:
        texts = row["_texts"]
        # The words the check quoted before, if they are still on a page, are the evidence: nothing needs judging.
        # (Only when it can all be read: a quote evidences one source, and a sentence citing two cannot lean on it if the other is gone.)
        pid, start, end = find_quote(row["before"]["quote"], texts) if row["before"]["quote"] and not _unread_note(row, state) else (None, None, None)
        if pid is not None:
            row |= {"change": "still_supported", "now": {
                "verdict": "supported", "method": "quote", "name": "Quote still there", "passage_id": pid, "start": start, "end": end,
                "why": "The words the check quoted before are still on the page." + _unread_note(row, state)}}
            continue
        found = locate(row["claim"], [], texts)
        verdict, why = word_verdict(found)
        row["_found"], row["_cite"] = found, {"verdict": verdict, "why": why, "method": "words", "passage_id": found.passage_id, "start": found.start, "end": found.end}
    pending = [r for r in todo if "_cite" in r]
    method = "words"
    if options.judge is not None and pending and not stopped:
        method = "model"
        say({"stage": "judging", "done": 0, "total": len(pending)})

        def judge(row: dict[str, Any]) -> None:
            cite, found, texts = row["_cite"], row["_found"], row["_texts"]
            if stopping():
                cite["why"] = "The model check was stopped before this sentence; this is a word match. " + cite["why"]
                return
            closest = {pid: texts[pid] for pid in found.ranked[:3] if pid in texts}
            try:
                v = check_claim(options.judge(), row["claim"], closest)  # type: ignore[misc]
            except RunStopped:
                cite["why"] = "The model check stopped (a stop or the spend cap) before this sentence; this is a word match. " + cite["why"]
                return
            except Exception as exc:  # the word match stands, and says why
                log.warning("the model check failed: %s", type(exc).__name__)
                cite["why"] = f"The model check failed ({type(exc).__name__}), so this is a word match. " + cite["why"]
                return
            combine(cite, found, v, closest)

        with ThreadPoolExecutor(max_workers=max(1, options.workers)) as pool:
            list(pool.map(judge, pending))
    for row in pending:
        cite = row["_cite"]
        change = {"supported": "still_supported", "partial": "weaker"}.get(cite["verdict"], "no_longer_supported")
        row |= {"change": change, "now": {**cite, "name": verdict_name(cite["verdict"], cite["method"]), "why": cite["why"] + _unread_note(row, state)}}
    passages_out: dict[str, dict[str, Any]] = {}
    for row in sentences:
        pid = row["now"].get("passage_id")
        if pid is not None and "_texts" in row and pid in row["_texts"]:
            passages_out[str(pid)] = {"text": row["_texts"][pid]}
        for private in ("_texts", "_found", "_cite"):
            row.pop(private, None)
    stopped = stopped or stopping()
    summary = {
        "claims": len(sentences), **{c: sum(1 for r in sentences if r["change"] == c) for c in CHANGES},
        "sources": len(state), **{f"sources_{k}": sum(1 for e in state.values() if e["status"] == k) for k in SOURCE_WORDS},
    }
    summary["changed"] = summary["weaker"] + summary["no_longer_supported"] + summary["source_gone"]
    summary["citations"], summary["supported"] = summary["claims"], summary["unchanged"] + summary["still_supported"]  # as the history lists read them
    title = report.get("title") or run["question"]
    return {
        "format": FORMAT, "version": VERSION, "id": check_id or new_recheck_id(), "status": "stopped" if stopped else "done",
        "report_version": version,
        "of": {"run_id": run["id"], "question": run["question"], "title": title, "report_started_at": run.get("started_at")},
        "started_at": started, "finished_at": _now(),
        "method": method, "judge": options.judge_name or None if method == "model" else None,
        "draft": {"title": f"Re-check: {title}", "name": "", "format": "run"},
        "limits": {"max_sources": options.max_sources, "max_claims": options.max_claims},
        "sentences": sentences, "sources": list(state.values()), "passages": passages_out, "summary": summary,
    }


def _unread_note(row: dict[str, Any], state: dict[str, dict[str, Any]]) -> str:
    """When some of a sentence's sources could not be read again, the check stands on the others, and says so."""
    out = [u for u in row["sources"] if state[u]["status"] in ("gone", "not_read")]
    return f" It was checked against the sources that can still be read; {len(out)} of its {len(row['sources'])} cannot be." if out else ""


# ---- what to show and keep -------------------------------------------------------------------------------------------


def to_json(result: dict[str, Any]) -> str:
    import json

    return json.dumps(result, ensure_ascii=False, indent=1) + "\n"


def summary_line(summary: dict[str, Any]) -> str:
    parts = [f"{summary['claims']} claims", f"{summary['unchanged']} unchanged", f"{summary['still_supported']} still supported after a change"]
    for key, word in (("weaker", "now only partly supported"), ("no_longer_supported", "no longer supported"), ("source_gone", "with their source gone"), ("not_rechecked", "not re-checked")):
        if summary[key]:
            parts.append(f"{summary[key]} {word}")
    return ", ".join(parts) + "."


def has_changes(result: dict[str, Any]) -> bool:
    """Whether anything the report rests on is different: a claim now weaker, unsupported or without its source."""
    return result["summary"]["changed"] > 0


def to_markdown(result: dict[str, Any], previous: dict[str, Any] | None = None) -> str:
    """The digest: what changed first, then every claim's before and now, then the sources.

    `previous` is the last re-check of the same report, if any: claims that were already in this state are marked as such.
    """
    of, s = result["of"], result["summary"]
    lines = [f"# Re-check, version {result['report_version']}: {esc(of['title'])}", ""]
    who = f"judged by {result['judge']}" if result["method"] == "model" and result.get("judge") else "word match only (no model)"
    lines += [f"Checked {result['finished_at'][:16].replace('T', ' ')} UTC against the live pages, {who}. "
              f"The report answers: {esc(of['question'])} (run {of['run_id']}; version 1 is the report itself, and this does not change it).", "",
              summary_line(s), ""]
    if result["status"] == "stopped":
        lines += ["**The re-check was stopped before it finished; claims it did not reach are marked “Not re-checked”.**", ""]
    before = {r["index"]: r["change"] for r in (previous or {}).get("sentences", [])}
    changed = [r for r in result["sentences"] if r["change"] in ("weaker", "no_longer_supported", "source_gone")]
    lines += ["## What changed", ""]
    if not changed:
        lines += ["Nothing the report rests on is different: no claim is weaker, unsupported or without its source.", ""]
    for r in changed:
        again = " (as at the last re-check)" if before.get(r["index"]) == r["change"] else ""
        lines.append(f"- **{CHANGE_WORDS[r['change']]}**{again}: {esc(r['text'])}")
        lines.append(f"  - Before: {r['before']['verdict']}" + (f", on “{esc(r['before']['quote'])}”" if r["before"]["quote"] else ""))
        lines.append(f"  - Now: {esc(r['now'].get('why') or '')}")
        for u in r["sources"]:
            e = next((x for x in result["sources"] if x["url"] == u), None)
            if e:
                lines.append(f"  - {u}: {SOURCE_WORDS[e['status']]}. {esc(e['reason'])}")
    lines.append("")
    recovered = [r for r in result["sentences"] if r["change"] == "still_supported"]
    if recovered:
        lines += ["## Changed sources, claim still supported", ""]
        lines += [f"- {esc(r['text'])} — {esc(r['now'].get('why') or '')}" for r in recovered] + [""]
    lines += ["## Sources", ""]
    for n, e in enumerate(result["sources"], 1):
        hashes = f" Text SHA-256 {e['old_hash'] or 'not recorded'} then, {e['new_hash'] or 'none'} now." if e["old_hash"] or e["new_hash"] else ""
        lines.append(f"{n}. [{esc(e['title'])}]({e['url']}) — {SOURCE_WORDS[e['status']]}: {esc(e['reason'])}{hashes}")
    lines.append("")
    lines.append("A re-check reads the pages the report cited; it does not search again, so evidence that appeared since is not found.")
    return "\n".join(lines) + "\n"


def to_csv(result: dict[str, Any]) -> str:
    import csv
    import io

    from .exportpack import _cell

    cols = ("claim_no", "section", "sentence", "before", "change", "now", "why", "sources", "source_status")
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols, lineterminator="\r\n")
    writer.writeheader()
    for r in result["sentences"]:
        writer.writerow({k: _cell(v) for k, v in {
            "claim_no": r["index"] + 1, "section": r["section"], "sentence": r["text"], "before": r["before"]["verdict"], "change": CHANGE_WORDS[r["change"]],
            "now": r["now"].get("name") or r["now"].get("verdict") or "", "why": r["now"].get("why"), "sources": " | ".join(r["sources"]),
            "source_status": " | ".join(SOURCE_WORDS[r["source_status"].get(u, "not_read")] for u in r["sources"]),
        }.items()})
    return buf.getvalue()


STAGES = {"reading": "Reading the sources again", "judging": "Reading each changed claim against its sources"}


def is_recheck(data: dict[str, Any] | None) -> bool:
    return bool(data) and data.get("format") == FORMAT


def recheck_context(record: dict[str, Any]) -> dict[str, Any]:
    """The template's context for a re-check's record (progress while it works, the result once it ends)."""
    data = record.get("data") or {}
    status = record["status"]
    context: dict[str, Any] = {
        "check": data, "id": record["id"], "status": status, "finished": status in ("done", "stopped", "failed"), "standalone": False,
        "title": (data.get("of") or {}).get("title") or (data.get("draft") or {}).get("title") or "Your report",
        "stage_words": STAGES, "words": CHANGE_WORDS, "source_words": SOURCE_WORDS,
        "order": ("unchanged", "still_supported", "weaker", "no_longer_supported", "source_gone", "not_rechecked"),
    }
    if status in ("done", "stopped") and data.get("sentences") is not None:
        context |= {
            "summary": data["summary"], "line": summary_line(data["summary"]),
            "changed": [r for r in data["sentences"] if r["change"] in ("weaker", "no_longer_supported", "source_gone")],
        }
    return context
