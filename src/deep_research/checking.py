"""Check and repair, then release: the steps after the writer.

Every fact is checked against its cited passages. Sentences that are not fully
supported go back to the writer to be rewritten or dropped, at most twice. What
still fails is removed from the report and listed under Could not confirm. Every
verdict of every round is stored, so the run can be audited and scored later.

A run stopped (by the person or its spend cap) once the first check round has
finished still releases its report, with what passed; it stays a stopped run.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from langgraph.graph import END, StateGraph

from .agents.checker import check_all, repair
from .costs import RunStopped
from .graph import Deps, State, usage_row
from .options import RunOptions, source_date

MAX_CITATIONS = 3


def _rates(verdicts: list[str]) -> dict[str, Any]:
    n = len(verdicts)
    c = Counter(verdicts)
    return {
        "facts": n,
        "supported": c["supported"],
        "partial": c["partial"],
        "unsupported": c["unsupported"],
        # Strict counts a partly supported sentence as unsupported; lenient counts it as supported.
        "support_rate_strict": c["supported"] / n if n else None,
        "support_rate_lenient": (c["supported"] + c["partial"]) / n if n else None,
    }


def _unconfirmed(sentence: dict[str, Any], why: str, *, stopped: bool = False, by_rule: bool = False) -> dict[str, Any]:
    """A sentence listed under Not confirmed. `by_rule`: code removed it for a rule the person set (their sources, their window, their constraints),
    not because its passage failed the check, so the checker's reason is not the reason shown."""
    check = sentence.get("check") or {}
    row = {"text": sentence["text"], "claim": sentence["claim"], "passage_ids": sentence["passage_ids"], "verdict": check.get("verdict"), "reason": check.get("reason"), "why": why}
    row = (row | {"stopped": True}) if stopped else row
    return (row | {"by_rule": True}) if by_rule else row


def not_repaired(by: str, *, rewritten: bool = False) -> str:
    """Why a fact that failed its check is under Not confirmed when the run stopped before it could be repaired."""
    cause = {
        "cap": "the run stopped at its spend cap",
        "time": "the run stopped at the hosted version's time limit",
    }.get(by, "the run stopped because you stopped it")
    return f"not repaired: {cause}" + (", so its rewrite was not checked" if rewritten else "")


def check_and_repair(
    deps: Deps,
    run_id: str,
    draft: dict[str, Any],
    finding_passages: set[int],
    rounds: int | None = 2,
    *,
    record: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Check every fact, repair up to `rounds` times, and remove what still fails.

    `rounds=None` skips checking entirely and returns the draft as written; the
    ablation uses that to measure what the check adds. Returns the new draft and
    the usage rows.

    A stop (the person's, or the spend cap's) before the first check round has
    finished raises RunStopped: nothing has been checked, so there is no report.
    A stop after it makes no further model call and finishes the report from
    the latest verdicts: what passed stays; what failed and was not repaired,
    or was rewritten but not checked again, goes under Could not confirm. The
    returned check summary then says where it stopped (`check["stopped"]`).
    """
    sentences = [dict(s) for s in draft["sentences"]]
    # In a run, every call is metered and capped; the ablation re-checks finished runs off the books.
    llm_for = (lambda role: deps.model(run_id, role)) if record else deps.llm_for
    if rounds is None:
        return {**draft, "sentences": sentences, "could_not_confirm": [], "check": None}, []
    cited = {pid for s in sentences for pid in s["passage_ids"]}
    texts = {pid: r["text"] for pid, r in deps.store.passages(cited | finding_passages).items()}
    usage: list[dict[str, Any]] = []
    could_not_confirm: list[dict[str, Any]] = []
    first_round: list[str] = []
    pending = [i for i, s in enumerate(sentences) if s["kind"] == "fact"]
    checked_as: dict[int, dict[str, Any]] = {}  # a rewritten sentence as it was when last checked
    stop: dict[str, Any] | None = None  # where the run stopped, once a check round had finished
    unrepaired: list[int] = []  # failed a check; the run stopped before the writer could repair them
    unchecked: list[int] = []  # rewritten after a failed check; the run stopped before they were checked again
    repairs_made = 0

    def stopped_at(at: str) -> dict[str, Any]:
        return {"by": deps.stopped_by(run_id), "at": at, "repairs": repairs_made}

    for rnd in range(rounds + 1):
        if not pending:
            break
        if deps.stopping(run_id):
            if rnd == 0:
                raise RunStopped(run_id)  # nothing checked yet: the run ends with its findings
            stop, unchecked, pending = stopped_at("recheck"), pending, []
            break
        claims = [(sentences[i]["claim"], {pid: texts[pid] for pid in sentences[i]["passage_ids"] if pid in texts}) for i in pending]
        # The first round must finish for there to be a report; in a later one, a refused call leaves that rewrite unchecked.
        verdicts = check_all(llm_for, claims, partial=rnd > 0)
        failed = []
        for i, v in zip(pending, verdicts, strict=True):
            if v is None:
                unchecked.append(i)
                continue
            s = sentences[i]
            s["check"] = {
                "verdict": v.verdict, "quote": v.quote, "reason": v.reason, "round": rnd, "quote_found": v.quote_found,
                "quote_passage": v.quote_passage, "quote_start": v.quote_start, "quote_end": v.quote_end,
            }
            if record:
                deps.store.add_claim(
                    run_id, section=s["section"], ord=s["order"], round=rnd, sentence=s["text"], claim=s["claim"],
                    passage_ids=s["passage_ids"], verdict=v.verdict, quote=v.quote, reason=v.reason, judge="checker",
                )
            usage.append(usage_row("checker", v.usage))
            if rnd == 0:
                first_round.append(v.verdict)
            if not v.supported:
                failed.append(i)
        if record:
            deps.notify(run_id, "check", {"round": rnd, "checked": len(pending) - len(unchecked), "failed": len(failed)})
        if unchecked:  # the run stopped during this round
            stop = stopped_at("recheck")
        if not failed or rnd == rounds:
            pending = failed
            break
        if stop or deps.stopping(run_id):
            stop, unrepaired, pending = stop or stopped_at("repair"), failed, []
            break
        items = [{"index": i, "text": sentences[i]["text"], "passage_ids": sentences[i]["passage_ids"], **{k: sentences[i]["check"][k] for k in ("verdict", "reason")}} for i in failed]
        try:
            repairs, u = repair(llm_for("writer"), items, texts)
        except RunStopped:  # the repair could pass the spend cap, or the run is stopping
            stop, unrepaired, pending = stopped_at("repair"), failed, []
            break
        repairs_made += 1
        usage.append(usage_row("writer", u))
        by_index = {r["index"]: r for r in repairs if r.get("index") in failed}
        pending = []
        for i in failed:
            r = by_index.get(i)
            if r and r.get("action") == "rewrite":
                ids = [pid for pid in dict.fromkeys(r.get("passage_ids", [])) if pid in texts][:MAX_CITATIONS]
                if ids and str(r.get("text", "")).strip():
                    checked_as[i] = {k: sentences[i][k] for k in ("text", "claim", "passage_ids")}
                    sentences[i].update(text=r["text"].strip(), claim=(r.get("claim") or r["text"]).strip(), passage_ids=ids)
                    pending.append(i)
                    continue
            sentences[i]["dropped_by"] = "writer"
            could_not_confirm.append(_unconfirmed(sentences[i], "the writer dropped it after the check"))

    for i in pending:  # still failing after the last round
        could_not_confirm.append(_unconfirmed(sentences[i], f"not supported after {rounds} repair rounds"))
    if stop:
        for i in unrepaired:
            could_not_confirm.append(_unconfirmed(sentences[i], not_repaired(stop["by"]), stopped=True))
        for i in unchecked:
            # Its latest verdict is about the sentence before the rewrite, so that is the one listed; the rewrite was never checked.
            sentences[i].update(checked_as[i])
            could_not_confirm.append(_unconfirmed(sentences[i], not_repaired(stop["by"], rewritten=True), stopped=True))
        stop["not_repaired"] = len(unrepaired) + len(unchecked)
    removed = set(pending) | set(unrepaired) | set(unchecked) | {i for i, s in enumerate(sentences) if s.get("dropped_by")}
    kept = [s for i, s in enumerate(sentences) if i not in removed]
    final = [s["check"]["verdict"] for s in kept if s["kind"] == "fact"]
    checked = {"rounds": rounds, "first_round": _rates(first_round), "released": _rates(final), "removed": len(could_not_confirm)}
    if stop:
        checked["stopped"] = stop
    return {**draft, "sentences": kept, "could_not_confirm": could_not_confirm, "check": checked}, usage


def summarise_usage(rows: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], float | None]:
    """Tokens and cost per role, and the total; the total is None when any call's price is unknown."""
    by_role: dict[str, dict[str, Any]] = {}
    cost_known = True
    for u in rows:
        role = by_role.setdefault(u["role"], {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cost_usd": 0.0})
        # "local": every call of the role ran on a model the person hosts (no API cost); "mixed": some did; "api": none did.
        role["billing"] = u.get("billing", "api") if "billing" not in role or role["billing"] == u.get("billing", "api") else "mixed"
        for k in ("input_tokens", "output_tokens", "cache_read_tokens"):
            role[k] += u.get(k) or 0
        if u.get("cost_usd") is None:
            cost_known = False
        else:
            role["cost_usd"] += u["cost_usd"]
    total = sum(r["cost_usd"] for r in by_role.values()) if cost_known else None
    return by_role, total


def enforce_sources(store: Any, draft: dict[str, Any], allowed_pages: list[int], *, files: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    """In a run that may read only chosen sources, remove what cites anything else. Code, after every model.

    The searchers could only search and open the chosen sources, and the writer
    could only cite passages it was given; this is the last gate, independent of
    both: a fact citing a passage outside the chosen pages or files leaves the
    report and is listed under Not confirmed, and so does a disagreement with a
    side outside them. With files, a framing sentence that states a figure or
    reports a finding (cited to nothing) is removed too, so the report cannot
    carry the model's own knowledge in its connecting sentences.
    """
    from .drafts.parse import _is_fact

    allowed = {pid for page in allowed_pages for pid in store.passages_of_page(page)}
    kept, removed = [], list(draft.get("could_not_confirm") or [])
    rejected = uncited = 0
    where = "your files" if files else "the pages you listed"
    for s in draft["sentences"]:
        if s.get("kind") == "fact" and not set(s.get("passage_ids") or []) <= allowed:
            rejected += 1
            removed.append(_unconfirmed(s, f"it cited something outside {where}, so code removed it", by_rule=True))
            continue
        if files and s.get("kind") != "fact" and _is_fact(s.get("text", "")):
            uncited += 1
            removed.append(_unconfirmed({**s, "claim": s.get("text", "")}, "it states a figure or a finding but cites none of your files, so code removed it", by_rule=True))
            continue
        kept.append(s)
    disagreements = [d for d in draft.get("disagreements") or [] if all(set(p["passage_ids"]) <= allowed for p in d.get("positions", []))]
    rule = {"mode": "files" if files else "mine", "sources": len(allowed_pages), "rejected_citations": rejected + (len(draft.get("disagreements") or []) - len(disagreements))}
    if files:
        rule["uncited_facts_removed"] = uncited
    return {**draft, "sentences": kept, "could_not_confirm": removed, "disagreements": disagreements}, rule


def enforce_recency(store: Any, draft: dict[str, Any], after: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """In a run with a recency window, remove what rests only on sources dated before it. Code, after every model.

    A source counts as dated by the later of its published and modified dates. A fact leaves the report, and is listed
    under Not confirmed, when every passage it cites is on a dated page older than `after`; a fact that also cites a
    newer or undated source stays. A disagreement loses a side that rests only on older sources, so it goes. A page
    with no date cannot be judged: it is flagged (`undated`), not removed.
    """
    ids = {int(p) for s in draft["sentences"] for p in s.get("passage_ids") or []}
    ids |= {int(p) for d in draft.get("disagreements") or [] for pos in d.get("positions", []) for p in pos["passage_ids"]}
    rows = store.passages(ids)
    day = {pid: source_date(r.get("published_date"), r.get("modified_date")) for pid, r in rows.items()}
    old = lambda pids: bool(pids) and all(day.get(int(p)) is not None and day[int(p)] < after for p in pids)  # noqa: E731
    kept, removed, n = [], list(draft.get("could_not_confirm") or []), 0
    for s in draft["sentences"]:
        if s.get("kind") == "fact" and old(s.get("passage_ids") or []):
            n += 1
            oldest = min(day[int(p)] for p in s["passage_ids"])
            removed.append(_unconfirmed(s, f"every source it cites is older than your window (dated {oldest}, before {after}), so code removed it", by_rule=True))
            continue
        kept.append(s)
    disagreements = [d for d in draft.get("disagreements") or [] if not any(old(pos["passage_ids"]) for pos in d.get("positions", []))]
    n += len(draft.get("disagreements") or []) - len(disagreements)
    cited = {int(p) for s in kept for p in s.get("passage_ids") or []} | {int(p) for d in disagreements for pos in d.get("positions", []) for p in pos["passage_ids"]}
    pages: dict[int, dict[str, Any]] = {}
    for pid in sorted(cited):
        r = rows.get(pid)
        if r is not None:
            pages.setdefault(r["page_id"], {"url": r["url"], "title": r.get("title") or r["url"], "date": day[pid]})
    rule = {
        "after": after, "removed": n, "dated": sum(1 for p in pages.values() if p["date"]),
        "undated": [{"url": p["url"], "title": p["title"]} for p in pages.values() if not p["date"]],
        "old_cited": sum(1 for p in pages.values() if p["date"] and p["date"] < after),
    }
    return {**draft, "sentences": kept, "could_not_confirm": removed, "disagreements": disagreements}, rule


def apply_constraints(draft: dict[str, Any], tested: list[int], constraints: list[str], result: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Move the sentences the constraint pass confirmed as breaking a constraint under Not confirmed. `tested` holds the draft positions of the sentences it read, in order."""
    first: dict[int, Any] = {}
    for v in result.violations:
        first.setdefault(v.index, v)
    moved = {tested[i]: v for i, v in first.items() if 0 <= i < len(tested)}
    kept, removed = [], list(draft.get("could_not_confirm") or [])
    for i, s in enumerate(draft["sentences"]):
        if i in moved:
            v = moved[i]
            removed.append(_unconfirmed(s, f"it conflicts with your constraint “{v.constraint}”: {v.reason.rstrip('.')} (the words: “{v.quote}”)", by_rule=True))
            continue
        kept.append(s)
    rule = {"list": list(constraints), "tested": len(tested), "removed": len(moved), "doubts": len(result.doubts), "calls": result.calls, "skipped": result.skipped}
    return {**draft, "sentences": kept, "could_not_confirm": removed, "constraints": rule}, rule


def constraint_pass(deps: Deps, run_id: str, draft: dict[str, Any], constraints: tuple[str, ...]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """After the citation check: test every fact of the main report against the question's constraints. Its usage is the checker's."""
    from .agents.constraints import ConstraintResult, check_constraints

    sentences = draft["sentences"]
    tested = [i for i, s in enumerate(sentences) if s.get("kind") == "fact" and s.get("part") != "against" and s.get("passage_ids")]
    rows = deps.store.passages({int(p) for i in tested for p in sentences[i]["passage_ids"]})
    items = [(sentences[i]["text"], {int(p): rows[int(p)]["text"] for p in sentences[i]["passage_ids"] if int(p) in rows}) for i in tested]
    if not items:
        result = ConstraintResult()
    elif deps.stopping(run_id):
        result = ConstraintResult(skipped="the run was stopped before the constraint pass")
    else:
        result = check_constraints(lambda: deps.model(run_id, "checker"), list(constraints), items)
    draft, _ = apply_constraints(draft, tested, list(constraints), result)
    return draft, [usage_row("checker", u) for u in result.usage]


_NOW = re.compile(
    r"\b(latest|current|currently|recent|recently|today|now|nowadays|up[- ]to[- ]date|this (?:year|month|week|quarter)|as of|newest|right now|these days)\b", re.I,
)
STALE_DAYS = 730  # two years


def time_sensitive(question: str, today: date | None = None) -> bool:
    """The question asks for what is true now: it says so, or names this year or the one before."""
    today = today or date.today()
    if _NOW.search(question):
        return True
    return any(int(y) >= today.year - 1 for y in re.findall(r"\b(20\d\d)\b", question))


def stale_sources(store: Any, question: str, sentences: list[dict[str, Any]], today: date | None = None) -> list[dict[str, Any]]:
    """On a question that asks for what is true now, the cited pages dated more than two years back. Nothing is removed: they are flagged."""
    if not time_sensitive(question, today):
        return []
    cutoff = ((today or date.today()) - timedelta(days=STALE_DAYS)).isoformat()
    ids = {int(p) for s in sentences if s.get("kind") == "fact" for p in s.get("passage_ids") or []}
    out: dict[str, dict[str, Any]] = {}
    for pid, r in sorted(store.passages(ids).items()):
        d = source_date(r.get("published_date"), r.get("modified_date"))
        if d and d < cutoff:
            out.setdefault(r["url"], {"url": r["url"], "title": r.get("title") or r["url"], "date": d})
    return list(out.values())


def add_checking(deps: Deps, rounds: int = 2) -> Callable[[StateGraph], str]:
    def check_node(state: State) -> dict[str, Any]:
        run_id = state["run_id"]
        deps.check_stop(run_id)
        deps.store.update_run(run_id, status="checking")
        remap = {int(k): v for k, v in (state["draft"].get("remapped") or {}).items()}
        finding_passages = {remap.get(pid, pid) for r in state.get("reports", []) for f in r["findings"] for pid in f["passage_ids"]}
        draft, usage = check_and_repair(deps, run_id, state["draft"], finding_passages, rounds)
        opts = RunOptions.from_dict(state.get("options"))
        if opts.constraints and not (draft.get("check") or {}).get("stopped"):
            # The citation check says each sentence is supported; this asks whether what it recommends meets what the question required.
            draft, more = constraint_pass(deps, run_id, draft, opts.constraints)
            usage = usage + more
        return {"draft": draft, "usage": deps.spend(run_id, usage)}

    def release_node(state: State) -> dict[str, Any]:
        # No model call is left, so a stop asked for now does not hold back a report that has been checked.
        run_id = state["run_id"]
        by_role, total = summarise_usage(state.get("usage", []))
        draft = state["draft"]
        opts = RunOptions.from_dict(state.get("options"))
        rule = recency = None
        if opts.mine:
            draft, rule = enforce_sources(deps.store, draft, state.get("source_pages") or [], files=opts.own_files)
        if opts.published_after:
            draft, recency = enforce_recency(deps.store, draft, opts.published_after)
        report = {
            "question": state["question"],
            "restated": state.get("restated"),
            "tier": state.get("tier"),
            "plan": state.get("plan"),
            "title": draft["title"],
            "sentences": draft["sentences"],
            "disagreements": draft.get("disagreements", []),
            "not_found": draft.get("not_found", []),
            "could_not_confirm": draft.get("could_not_confirm", []),
            "copies": draft.get("copies", []),  # syndicated copies, each under the original the report cites
            "dropped_without_citation": draft.get("dropped", []),
            "check": draft.get("check"),
            "searchers": [
                {k: r[k] for k in ("sub_question", "searcher", "wave", "searches_used", "finished")}
                | {"pages": len(r["pages"]), "findings": len(r["findings"]), "against": r.get("against", False)}
                for r in state.get("reports", [])
            ],
            # Whether the run looked for evidence against its main finding, who decided, and what that searcher could not find.
            "contested": bool(draft.get("against_question")),
            "contested_by": "you" if opts.contested is True and not opts.judged else "supervisor",
            "against_question": draft.get("against_question"),
            "against_gaps": [g for r in state.get("reports", []) if r.get("against") for g in r["gaps"]],
            "sources_rule": rule,  # in a run on chosen pages or files: how many sources, and what code removed for citing others
            "constraints": draft.get("constraints"),  # the question's constraints, what was tested against them and what code moved under Not confirmed
            "recency": recency,  # in a run with a recency window: what code removed for resting on older sources, and which cited pages have no date
            "stale": stale_sources(deps.store, state["question"], draft["sentences"]),  # on a "what is true now" question: cited pages over two years old
        }
        if (draft.get("check") or {}).get("stopped"):
            # Stopped after a check round: release what passed, then end the run as stopped, as any stop does
            # (whoever started the run marks it, with the cap's figures when the cap stopped it).
            deps.store.update_run(run_id, report=report)
            raise RunStopped(run_id)
        deps.store.update_run(run_id, report=report, usage=by_role, cost_usd=total, status="done")
        deps.notify(run_id, "done", {"cost_usd": total})
        return {"status": "done"}

    def extend(g: StateGraph) -> str:
        g.add_node("check", check_node)
        g.add_node("release", release_node)
        g.add_edge("check", "release")
        g.add_edge("release", END)
        return "check"

    return extend


def build_research_graph(deps: Deps, *, review_plan: bool = True, rounds: int = 2, checkpointer=None):
    """The whole run: plan, search, write, check and repair, release."""
    from .graph import build_graph

    return build_graph(deps, review_plan=review_plan, extend=add_checking(deps, rounds), checkpointer=checkpointer)
