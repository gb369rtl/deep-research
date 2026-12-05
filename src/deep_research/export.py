"""A run as Markdown: the report (finished, or released by a stop during checking), or what a stopped or failed run had gathered.

Citations are numbered by first appearance, exactly as on the run page, and
each number is listed under Sources with the page's address, fetch time and
published date, so the file stands on its own.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from . import labels
from .options import RunOptions

_SPECIAL = re.compile(r"([\\`*_\[\]<>|])")


def number_citations(report: dict[str, Any]) -> dict[int, int]:
    """Number each cited passage by its first appearance in the report."""
    numbers: dict[int, int] = {}
    for s in report.get("sentences", []):
        for pid in s.get("passage_ids", []):
            numbers.setdefault(pid, len(numbers) + 1)
    for d in report.get("disagreements", []):
        for p in d.get("positions", []):
            for pid in p["passage_ids"]:
                numbers.setdefault(pid, len(numbers) + 1)
    return numbers


def number_findings(findings: list[dict[str, Any]]) -> dict[int, int]:
    numbers: dict[int, int] = {}
    for f in findings:
        for pid in f["passage_ids"]:
            numbers.setdefault(pid, len(numbers) + 1)
    return numbers


def esc(text: str) -> str:
    """Escape what Markdown would read as markup, so page and model text stays text."""
    return _SPECIAL.sub(r"\\\1", " ".join(str(text).split()))


def _url(url: str) -> str:
    return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def _when(at: datetime | None) -> str:
    return f"{at:%Y-%m-%d %H:%M} UTC" if at else ""


def _marks(pids: list[int], numbers: dict[int, int]) -> str:
    return "".join(f"[{numbers[pid]}]" for pid in pids if pid in numbers)


def _source_line(n: int, pid: int, p: dict[str, Any]) -> str:
    title = esc(p.get("title") or p["url"])
    bits = [urlsplit(p["url"]).netloc, f"fetched {_when(p.get('fetched_at'))}" if p.get("fetched_at") else ""]
    if p.get("published_date"):
        bits.append(f"published {p['published_date']}")
    return f"{n}. [{title}]({_url(p['url'])}) — {'; '.join(b for b in bits if b)}. Passage {pid}."


def _flags(report: dict[str, Any]) -> dict[str, str]:
    """A note for each page the report cites whose date is a problem: old on a question about now, or missing under a recency window."""
    out = {s["url"]: f"Dated {s['date']}: more than two years old, and the question asks for what is true now." for s in report.get("stale") or []}
    after = (report.get("recency") or {}).get("after")
    for u in (report.get("recency") or {}).get("undated", []):
        out[u["url"]] = f"No date found on this page, so the recency window ({after}) could not be applied to it."
    return out


def _sources(numbers: dict[int, int], passages: dict[int, dict[str, Any]], copies: list[dict[str, Any]] | None = None, flags: dict[str, str] | None = None) -> list[str]:
    out = ["## Sources", "", "Source types come from simple rules on each address and page, not from a model: a guide, not a verdict.", ""]
    for pid, n in sorted(numbers.items(), key=lambda kv: kv[1]):
        p = passages.get(pid)
        if p is None:
            out.append(f"{n}. Passage {pid} (no longer in the store).")
            continue
        kind = labels.of(p)
        pad = " " * (len(str(n)) + 2)
        out += [_source_line(n, pid, p), f"{pad}Type: {kind.name} ({esc(kind.reason)})."]
        if flags and p["url"] in flags:
            out.append(f"{pad}{esc(flags[p['url']])}")
        group = next((c for c in copies or [] if c["page_id"] == p.get("page_id")), None)
        if group:
            out.append(f"{pad}Also found at {', '.join(_url(c['url']) for c in group['copies'])}, with the same text; cited here because {esc(group['why'])}.")
    return out + [""]


def _made_with(settings: dict[str, Any], listed_pages: bool = False) -> str:
    """Which search and models made the report. A run over listed pages used no web search, whatever is configured."""
    if settings.get("mode") == "demo":
        return "Made with the demo: an invented corpus and scripted models. It shows how the pipeline works; it is not research."
    models = settings.get("models") or {}
    if not models:
        return ""
    roles = "; ".join(f"{role} {spec}" for role, spec in models.items())
    search = "none (only the pages you listed were read)" if listed_pages else settings.get("search", "unknown")
    return f"Search: {search}. Models: {roles}."


def local_note(usage: dict[str, Any] | None) -> str:
    """"local model, no API cost" when every role ran on the person's own model; the roles that did, when only some did; else nothing."""
    roles = {r: (u or {}).get("billing") for r, u in (usage or {}).items()}
    if roles and all(b == "local" for b in roles.values()):
        return "local model, no API cost"
    some = [r for r, b in roles.items() if b == "local"]
    return f"the {', '.join(some)} ran on a local model, with no API cost" if some else ""


def _cost(run: dict[str, Any]) -> str:
    cost = run.get("cost_usd")
    note = local_note(run.get("usage"))
    if note == "local model, no API cost":
        return note
    if cost is None:
        return "not known"
    base = "<$0.01" if 0 < cost < 0.01 else f"${cost:.2f}"
    return f"{base} ({note})" if note else base


def stop_where(stop: dict[str, Any]) -> str:
    """Where in checking and repair a run stopped, for a report released by the stop."""
    k = stop.get("repairs", 0)
    if stop.get("at") == "recheck":
        return f"after repair round {k}, before its rewrites had been checked"
    if k == 0:
        return "after the first check round, before the writer could repair what failed it"
    return f"after repair round {k} and its check, before repair round {k + 1}"


def released_note(report: dict[str, Any]) -> str:
    """What a report released by a stop during checking holds, and what that means for it."""
    stop = (report.get("check") or {}).get("stopped") or {}
    n = stop.get("not_repaired", 0)
    failed = "the fact that failed and was not repaired is" if n == 1 else f"the {n} facts that failed and were not repaired are"
    return (
        f"This is the report as far as checking had got: the run stopped {stop_where(stop)}, and made no further model call. "
        f"Every fact in it passed its citation check; {failed} listed under Not confirmed, so it may say less than a finished run would have."
    )


def gathered_note(stage: str) -> str:
    """What a run that ended without a report shows instead: the searchers' findings, unchecked."""
    if stage == "checking":
        return (
            "No report was released: the run ended before the citation check had finished its first round, so nothing in the draft had been checked. "
            "Below are only the searchers' findings, which have not been through the citation check."
        )
    return "No report was written. Below are only the searchers' findings, which have not been through the citation check."


def released_words(check: dict[str, Any]) -> str:
    """The receipt's line on what the check released and removed."""
    r, stop = check["released"], check.get("stopped")
    if stop:
        return (
            f"{r['facts']} facts, all supported by their cited passages; {check['removed']} removed, "
            f"{stop.get('not_repaired', 0)} of them not repaired because the run stopped {stop_where(stop)}"
        )
    return f"{r['facts']} facts, all supported by their cited passages; {check['removed']} removed after {check['rounds']} repair rounds"


def split_unconfirmed(report: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """What is under Not confirmed: the sentences whose passage did not support them, and those code removed for a rule the person set."""
    rows = report.get("could_not_confirm") or []
    return [c for c in rows if not c.get("by_rule")], [c for c in rows if c.get("by_rule")]


def unconfirmed_why(c: dict[str, Any]) -> str:
    """Why a sentence is under Not confirmed: the checker's reason, and, when the run stopped first, that it was not repaired."""
    if c.get("by_rule"):
        return c.get("why") or ""
    if c.get("stopped"):
        return "; ".join(x for x in (str(c.get("reason") or "").strip().rstrip("."), c.get("why")) if x)
    return c.get("reason") or c.get("why") or ""


def outcome(run: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, str] | None:
    """For a run that did not finish: how it ended, and whether it shows its report (checked as far as it got) or only the findings."""
    if run["status"] not in ("stopped", "failed"):
        return None
    if run["status"] == "stopped" and run.get("report"):
        return {"shows": "report", "ending": ending(run, events), "note": released_note(run["report"])}
    kind = "stopped" if run["status"] == "stopped" else "failed"
    stage = next((e["data"].get("stage") for e in reversed(events) if e["kind"] == kind), "") or ""
    return {"shows": "findings", "ending": ending(run, events), "note": gathered_note(stage)}


def report_markdown(run: dict[str, Any], passages: dict[int, dict[str, Any]], stopped: dict[str, str] | None = None) -> str:
    """A report: its sections with numbered citations, what was not confirmed, the sources and the receipt.

    `stopped` is the run's `outcome` when a stop released the report early; it is said at the top.
    """
    report = run["report"]
    numbers = number_citations(report)
    settings = run.get("settings") or {}
    out = [f"# {esc(report.get('title') or run['question'])}", ""]
    if stopped:
        out += [f"> {esc(stopped['ending'])}", ">", f"> {esc(stopped['note'])}", ">"]
    out += [f"> Question: {esc(run['question'])}", ">"]
    out += [f"> Researched {_when(run.get('started_at'))} with deep-research. Every fact cites a stored passage and was checked against it."]
    if settings.get("mode") == "demo":
        out += [">", f"> {_made_with(settings)}"]
    out.append("")

    sections: dict[str, list[dict[str, Any]]] = {}
    for s in report.get("sentences", []):
        if s.get("part") != "against":
            sections.setdefault(s["section"], []).append(s)
    for heading, sentences in sections.items():
        out += [f"## {esc(heading)}", ""]
        out += [" ".join(esc(s["text"]) + _marks(s.get("passage_ids", []), numbers) for s in sentences), ""]
    if not sections:
        out += ["No sentence survived the check; see Not confirmed.", ""]

    if report.get("contested"):
        who = "You marked this question contested" if report.get("contested_by") == "you" else "The supervisor judged this question contested"
        out += ["## Evidence against", "", f"{who}, so one searcher looked for the strongest evidence against the main finding: {esc(report.get('against_question') or '')}", ""]
        against = [s for s in report.get("sentences", []) if s.get("part") == "against"]
        if against:
            out += [" ".join(esc(s["text"]) + _marks(s.get("passage_ids", []), numbers) for s in against), ""]
        else:
            out += ["Nothing found argues against the main finding: no passage that this run read and checked says otherwise.", ""]

    if report.get("disagreements"):
        out += ["## Where sources disagree", ""]
        for d in report["disagreements"]:
            sides = " By contrast, ".join(esc(p["claim"]) + _marks(p["passage_ids"], numbers) for p in d["positions"])
            out.append(f"- **{esc(d['topic'])}.** {sides}")
        out.append("")

    out += ["## Not confirmed", ""]
    if report.get("not_found"):
        out += ["Searched for, not found:", ""] + [f"- {esc(x)}" for x in report["not_found"]] + [""]
    failed, by_rule = split_unconfirmed(report)
    if failed:
        out += ["Found, but the cited passage did not support it:", ""]
        out += [f"- ~~{esc(c['text'])}~~ ({esc(unconfirmed_why(c))})" for c in failed] + [""]
    if by_rule:
        out += ["Taken out by code because of a rule you set (your sources, your dates or your constraints):", ""]
        out += [f"- ~~{esc(c['text'])}~~ ({esc(unconfirmed_why(c))})" for c in by_rule] + [""]
    if not report.get("not_found") and not report.get("could_not_confirm"):
        out += ["Nothing: every planned point was found, and every sentence passed its check.", ""]

    out += _sources(numbers, passages, report.get("copies"), _flags(report))

    out += ["## How this was made", ""]
    plan = report.get("plan") or []
    out.append(f"- Question judged {report.get('tier') or 'unknown'}; {len(plan)} sub-questions, {len(report.get('searchers') or [])} searchers.")
    check = report.get("check") or {}
    if check.get("first_round"):
        f = check["first_round"]
        out.append(f"- First draft: {f['supported']} of {f['facts']} facts fully supported, {f['partial']} partly, {f['unsupported']} not.")
        out.append(f"- Released: {esc(released_words(check))}.")
    opts = RunOptions.from_dict(run.get("options"))
    out.append(f"- Read {esc(opts.describe())}.")
    if opts.estimate:
        out.append(f"- Estimated before the search: about {money(opts.estimate[0])}, up to {money(opts.estimate[1])} at the full budget.")
    if opts.spend_cap_usd:
        out.append(f"- Spend cap: {money(opts.spend_cap_usd)}.")
    if report.get("constraints"):
        c = report["constraints"]
        doubts = f"; {c['doubts']} doubts left where the model could not quote the words, so nothing was moved" if c["doubts"] else ""
        unfinished = f". Not finished: {c['skipped']}" if c["skipped"] else ""
        out.append(f"- Constraints: tested against {'; '.join(esc(x) for x in c['list'])}: {c['tested']} sentences tested, {c['removed']} moved under Not confirmed for conflicting with one (a model judged, and code confirmed the words it quoted){doubts}{unfinished}.")
    if report.get("recency"):
        r = report["recency"]
        undated = f", and {len(r['undated'])} cited {'page has' if len(r['undated']) == 1 else 'pages have'} no date, so the window could not be applied" if r["undated"] else ""
        out.append(f"- Recency: only sources published or updated since {r['after']}, checked by code; {r['removed']} sentences or disagreements that rested only on older sources removed{undated}.")
    if report.get("stale"):
        out.append(f"- Possibly out of date: the question asks for what is true now, and {len(report['stale'])} cited pages are more than two years old.")
    made = _made_with(settings, listed_pages=opts.mine)
    if made and settings.get("mode") != "demo":
        out.append(f"- {made}")
    out.append(f"- Cost: {_cost(run)}.")
    return "\n".join(out).rstrip() + "\n"


def gathered_markdown(
    run: dict[str, Any], findings: list[dict[str, Any]], pages: list[dict[str, Any]], passages: dict[int, dict[str, Any]], ending: str,
    note: str | None = None,
) -> str:
    """What a stopped or failed run had gathered: its unchecked findings, the passages they cite and the pages read."""
    numbers = number_findings(findings)
    out = [f"# {esc(run['question'])}", "", f"> {esc(ending)}", ">"]
    out += [f"> {esc(note or gathered_note(''))}"]
    made = _made_with(run.get("settings") or {})
    if made and (run.get("settings") or {}).get("mode") == "demo":
        out += [">", f"> {made}"]
    out.append("")

    out += ["## Findings so far", ""]
    by_question: dict[str, list[dict[str, Any]]] = {}
    for f in findings:
        by_question.setdefault(f["sub_question"], []).append(f)
    for sub_question, items in by_question.items():
        out += [f"### {esc(sub_question)}", ""] + [f"- {esc(f['claim'])}{_marks(f['passage_ids'], numbers)}" for f in items] + [""]
    if not by_question:
        out += ["None: no searcher had finished.", ""]

    if numbers:
        out += _sources(numbers, passages)
    read = [p for p in pages if p["status"] == "ok"]
    out += ["## Pages read", ""]
    out += [f"- [{esc(p.get('title') or p['url'])}]({_url(p['url'])}) — fetched {_when(p.get('fetched_at'))}" for p in read] or ["None."]
    unread = len(pages) - len(read)
    if unread:
        out += ["", f"{unread} more {'address was' if unread == 1 else 'addresses were'} tried and could not be read."]
    out += ["", f"Cost so far: {_cost(run)}."]
    return "\n".join(out).rstrip() + "\n"


STAGE_WORDS = {"planning": "planning", "awaiting_plan": "waiting for your plan", "searching": "searching", "writing": "writing", "checking": "checking"}


def money(value: float | None) -> str:
    """Cost as a reader wants it: unknown is a dash, and a fraction of a cent is not rounded to nothing."""
    if value is None:
        return "—"
    if 0 < value < 0.01:
        return "<$0.01"
    return f"${value:.2f}"


def ending(run: dict[str, Any], events: list[dict[str, Any]]) -> str:
    """One sentence on how a run that did not finish ended."""
    if run["status"] == "failed":
        stage = next((e["data"].get("stage") for e in reversed(events) if e["kind"] == "failed"), "")
        return f"Failed{' while ' + stage if stage else ''}: {run.get('error') or 'an error'}"
    stop = next((e["data"] for e in reversed(events) if e["kind"] == "stopped"), {})
    stage = STAGE_WORDS.get(stop.get("stage", ""), stop.get("stage", ""))
    when = f", {run['finished_at']:%Y-%m-%d %H:%M} UTC" if run.get("finished_at") else ""
    if stop.get("by") == "restart":
        return f"Stopped: the server restarted while this run was {stage}{when}."
    if stop.get("by") == "time":
        minutes = round((stop.get("limit_s") or 0) / 60)
        limit = f"{minutes}-minute " if minutes else ""
        return f"Stopped at the hosted version's {limit}limit for one run{' while ' + stage if stage else ''}{when}."
    if stop.get("by") == "cap":
        return (
            f"Stopped at the spend cap{' while ' + stage if stage else ''}{when}: the next {stop.get('role', 'model')} call could have cost "
            f"up to {money(stop.get('next'))}, which would have taken the run past its {money(stop.get('cap'))} cap ({money(stop.get('spent'))} spent)."
        )
    return f"Stopped at your request{' while ' + stage if stage else ''}{when}."


def filename(run: dict[str, Any]) -> str:
    title = (run.get("report") or {}).get("title") or run["question"]
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60].rstrip("-") or "report"
    return f"{slug}-{run['id']}.md"
