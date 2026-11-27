"""Check and repair, then release: the steps after the writer.

Every fact is checked against its cited passages. Sentences that are not fully
supported go back to the writer to be rewritten or dropped, at most twice. What
still fails is removed from the report and listed under Could not confirm. Every
verdict of every round is stored, so the run can be audited and scored later.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

from langgraph.graph import END, StateGraph

from .agents.checker import check_all, repair
from .costs import RunStopped
from .graph import Deps, State, usage_row
from .options import RunOptions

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


def _unconfirmed(sentence: dict[str, Any], why: str) -> dict[str, Any]:
    check = sentence.get("check") or {}
    return {"text": sentence["text"], "claim": sentence["claim"], "passage_ids": sentence["passage_ids"], "verdict": check.get("verdict"), "reason": check.get("reason"), "why": why}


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

    for rnd in range(rounds + 1):
        if not pending:
            break
        if deps.stopping(run_id):
            raise RunStopped(run_id)
        claims = [(sentences[i]["claim"], {pid: texts[pid] for pid in sentences[i]["passage_ids"] if pid in texts}) for i in pending]
        verdicts = check_all(llm_for, claims)
        failed = []
        for i, v in zip(pending, verdicts, strict=True):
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
            deps.notify(run_id, "check", {"round": rnd, "checked": len(pending), "failed": len(failed)})
        if not failed or rnd == rounds:
            pending = failed
            break
        items = [{"index": i, "text": sentences[i]["text"], "passage_ids": sentences[i]["passage_ids"], **{k: sentences[i]["check"][k] for k in ("verdict", "reason")}} for i in failed]
        repairs, u = repair(llm_for("writer"), items, texts)
        usage.append(usage_row("writer", u))
        by_index = {r["index"]: r for r in repairs if r.get("index") in failed}
        pending = []
        for i in failed:
            r = by_index.get(i)
            if r and r.get("action") == "rewrite":
                ids = [pid for pid in dict.fromkeys(r.get("passage_ids", [])) if pid in texts][:MAX_CITATIONS]
                if ids and str(r.get("text", "")).strip():
                    sentences[i].update(text=r["text"].strip(), claim=(r.get("claim") or r["text"]).strip(), passage_ids=ids)
                    pending.append(i)
                    continue
            sentences[i]["dropped_by"] = "writer"
            could_not_confirm.append(_unconfirmed(sentences[i], "the writer dropped it after the check"))

    for i in pending:  # still failing after the last round
        could_not_confirm.append(_unconfirmed(sentences[i], f"not supported after {rounds} repair rounds"))
    removed = set(pending) | {i for i, s in enumerate(sentences) if s.get("dropped_by")}
    kept = [s for i, s in enumerate(sentences) if i not in removed]
    final = [s["check"]["verdict"] for s in kept if s["kind"] == "fact"]
    checked = {"rounds": rounds, "first_round": _rates(first_round), "released": _rates(final), "removed": len(could_not_confirm)}
    return {**draft, "sentences": kept, "could_not_confirm": could_not_confirm, "check": checked}, usage


def summarise_usage(rows: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], float | None]:
    """Tokens and cost per role, and the total; the total is None when any call's price is unknown."""
    by_role: dict[str, dict[str, Any]] = {}
    cost_known = True
    for u in rows:
        role = by_role.setdefault(u["role"], {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cost_usd": 0.0})
        for k in ("input_tokens", "output_tokens", "cache_read_tokens"):
            role[k] += u.get(k) or 0
        if u.get("cost_usd") is None:
            cost_known = False
        else:
            role["cost_usd"] += u["cost_usd"]
    total = sum(r["cost_usd"] for r in by_role.values()) if cost_known else None
    return by_role, total


def add_checking(deps: Deps, rounds: int = 2) -> Callable[[StateGraph], str]:
    def check_node(state: State) -> dict[str, Any]:
        run_id = state["run_id"]
        deps.check_stop(run_id)
        deps.store.update_run(run_id, status="checking")
        remap = {int(k): v for k, v in (state["draft"].get("remapped") or {}).items()}
        finding_passages = {remap.get(pid, pid) for r in state.get("reports", []) for f in r["findings"] for pid in f["passage_ids"]}
        draft, usage = check_and_repair(deps, run_id, state["draft"], finding_passages, rounds)
        return {"draft": draft, "usage": deps.spend(run_id, usage)}

    def release_node(state: State) -> dict[str, Any]:
        run_id = state["run_id"]
        deps.check_stop(run_id)
        by_role, total = summarise_usage(state.get("usage", []))
        draft = state["draft"]
        opts = RunOptions.from_dict(state.get("options"))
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
        }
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
