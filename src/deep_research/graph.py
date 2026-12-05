"""The research run as a LangGraph graph.

scope -> plan -> review (the user may edit the plan and choose the sources) ->
sources (fetch the pages the user listed, if the run reads only those) ->
searchers, one per sub-question, all at once (dynamic fan-out with Send) -> gap
check (at most one follow-up wave) -> write -> [later stages: check and repair, release] -> end.

Nodes are closures over the run's dependencies (models, search, fetcher, store),
so the graph state holds only plain data and can be checkpointed.
"""

from __future__ import annotations

import operator
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Send, interrupt

from .agents import supervisor
from .agents.searcher import Searcher
from .agents.writer import Draft, write_report
from .copies import merge_copies, remap_findings
from .costs import Meter, MeteredLLM, RunStopped
from .fetch.fetcher import Fetcher
from .llm import LLM, Usage
from .options import RunOptions
from .search.listed import ListedPages, StoredPages
from .search.providers import SearchProvider
from .store import Store

LISTED = "your list"  # the register's name for the fetch of the pages a person listed
FILES = "your files"  # and for the uploaded files a run reads


@dataclass
class Roles:
    """Which model plays which part. The checker is small on purpose: its job is narrow."""

    supervisor: str = "anthropic:claude-opus-5-5"
    searcher: str = "anthropic:claude-opus-5-5"
    writer: str = "anthropic:claude-opus-5-5"
    checker: str = "anthropic:claude-haiku-5-5"


__all__ = ["Deps", "Roles", "RunProblem", "RunStopped", "State", "build_graph", "resume", "start"]


class RunProblem(RuntimeError):
    """A run cannot go on for a reason the person can act on; the message is that sentence."""


@dataclass
class Deps:
    llm_for: Callable[[str], LLM]  # role name -> a fresh model client
    search: SearchProvider
    fetcher: Fetcher
    store: Store
    emit: Callable[[str, dict[str, Any]], None] = field(default=lambda kind, data: None)
    max_concurrency: int = 8
    stops: set[str] = field(default_factory=set)  # runs asked to stop
    stop_reasons: dict[str, str] = field(default_factory=dict)  # who asked, when not the person: "time" (the hosted version's limit)
    meters: dict[str, Meter] = field(default_factory=dict)  # each run's spending so far, call by call
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def notify(self, run_id: str, kind: str, data: dict[str, Any]) -> None:
        """Record a progress event (the page and the stream read these) and pass it to `emit`."""
        self.store.event(run_id, kind, data)
        self.emit(kind, data)

    def stopping(self, run_id: str) -> bool:
        return run_id in self.stops

    def check_stop(self, run_id: str) -> None:
        """Called between steps: a stopped run ends at the next step instead of starting it."""
        if run_id in self.stops:
            raise RunStopped(run_id)

    def stopped_by(self, run_id: str) -> str:
        """Who stopped the run: "cap" when its spend cap refused a call, "time" at the hosted version's time limit, else "you"."""
        meter = self.meters.get(run_id)
        if meter is not None and meter.hit is not None:
            return "cap"
        return self.stop_reasons.get(run_id, "you")

    def spend(self, run_id: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """A node's usage, for the run's totals; the meter has already recorded each call as it was made."""
        return rows

    def meter(self, run_id: str) -> Meter:
        with self._lock:
            if run_id not in self.meters:
                self.meters[run_id] = Meter(run_id, on_cap=lambda: self.stops.add(run_id))
            return self.meters[run_id]

    def model(self, run_id: str, role: str) -> MeteredLLM:
        """A fresh model client for `role` in this run: every call is costed as it happens and kept under the run's cap."""
        return MeteredLLM(self.llm_for(role), role, self.meter(run_id), lambda: self.stopping(run_id))

    def usage_so_far(self, run_id: str) -> list[dict[str, Any]]:
        """Every call's usage so far, so a run that stops part-way still knows what it cost."""
        meter = self.meters.get(run_id)
        return list(meter.rows) if meter else []

    def forget(self, run_id: str) -> None:
        with self._lock:
            self.meters.pop(run_id, None)
        self.stops.discard(run_id)
        self.stop_reasons.pop(run_id, None)


class State(TypedDict, total=False):
    run_id: str
    question: str
    restated: str
    tier: str
    clarifying_question: str
    plan: list[str]
    options: dict[str, Any]
    source_pages: list[int]
    follow_ups: list[str]
    reports: Annotated[list[dict[str, Any]], operator.add]
    usage: Annotated[list[dict[str, Any]], operator.add]
    draft: dict[str, Any]
    status: str


class SearchTask(TypedDict):
    run_id: str
    question: str
    sub_question: str
    tier: str
    wave: int
    index: int
    options: dict[str, Any]
    source_pages: list[int]
    against: bool  # this searcher looks for evidence against the likely answer


def usage_row(role: str, u: Usage) -> dict[str, Any]:
    return {"role": role, **asdict(u)}


def draft_to_dict(draft: Draft) -> dict[str, Any]:
    return {
        "title": draft.title,
        "sentences": [asdict(s) for s in draft.sentences],
        "disagreements": draft.disagreements,
        "not_found": draft.not_found,
        "dropped": draft.dropped,
        "against_question": draft.against_question,
    }


def build_graph(
    deps: Deps,
    *,
    review_plan: bool = True,
    extend: Callable[[StateGraph], str] | None = None,
    checkpointer=None,
):
    """`extend` lets a later stage add nodes after the writer and returns the name of its first node."""

    def scope_node(state: State) -> dict[str, Any]:
        deps.check_stop(state["run_id"])
        s = supervisor.scope(deps.model(state["run_id"], "supervisor"), state["question"])
        # The supervisor's judgement of whether the question is contested, and its sub-question against the likely answer.
        held = RunOptions.from_dict(state.get("options"))
        opts = replace(
            held, judged=s.contested, against=held.against or s.against,
            # The constraints the supervisor read in the question, unless the person already chose theirs (the command line does).
            constraints=held.constraints if held.constraints_set else tuple(s.constraints),
        ).to_dict()
        deps.store.update_run(state["run_id"], tier=s.tier, status="planning", options=opts)
        deps.notify(state["run_id"], "scope", {"tier": s.tier, "restated": s.restated, "contested": s.contested})
        usage = deps.spend(state["run_id"], [usage_row("supervisor", s.usage)])
        return {"restated": s.restated, "tier": s.tier, "clarifying_question": s.clarifying_question, "usage": usage, "options": opts}

    def plan_node(state: State) -> dict[str, Any]:
        deps.check_stop(state["run_id"])
        subs, u = supervisor.plan(deps.model(state["run_id"], "supervisor"), state["restated"], state["tier"])
        deps.store.update_run(state["run_id"], plan=subs)
        deps.notify(state["run_id"], "plan", {"plan": subs})
        return {"plan": subs, "usage": deps.spend(state["run_id"], [usage_row("supervisor", u)])}

    def review_node(state: State) -> dict[str, Any]:
        deps.check_stop(state["run_id"])
        if not review_plan:
            return {}
        edited = interrupt({"plan": state["plan"], "tier": state["tier"], "clarifying_question": state.get("clarifying_question", ""), "options": state.get("options") or {}})
        deps.check_stop(state["run_id"])
        # The person sends back the plan, or the plan and the run's options (checked by the API or the CLI).
        plan, options = (edited.get("plan"), edited.get("options")) if isinstance(edited, dict) else (edited, None)
        subs = [str(s).strip() for s in (plan or []) if str(s).strip()] or state["plan"]
        held = RunOptions.from_dict(state.get("options"))
        chosen = RunOptions.from_dict(options) if options is not None else held
        # The supervisor's judgement stays on record; the person's choice of whether to look for evidence against wins.
        opts = replace(chosen, judged=held.judged, against=chosen.against or held.against, constraints=chosen.constraints if chosen.constraints_set else held.constraints)
        deps.meter(state["run_id"]).cap = opts.spend_cap_usd
        deps.store.update_run(state["run_id"], plan=subs, options=opts.to_dict())
        return {"plan": subs, "options": opts.to_dict()}

    def sources_node(state: State) -> dict[str, Any]:
        """For a run that reads only the person's pages: fetch each one once (robots.txt obeyed) and store it."""
        run_id = state["run_id"]
        deps.check_stop(run_id)
        opts = RunOptions.from_dict(state.get("options"))
        if not opts.mine:
            return {"source_pages": []}
        deps.store.update_run(run_id, status="searching")
        if opts.own_files:
            # The files were stored when they were uploaded: nothing is fetched, they are only counted as read.
            rows = {r["id"]: r for r in deps.store.listed_pages(opts.files)}
            missing = [f for f in opts.files if f not in rows]
            if missing:
                raise RunProblem(f"{len(missing)} of your files could not be found or read on this server. Upload them again and start a new run.")
            for page_id in opts.files:
                deps.store.link_page(run_id, page_id, searcher=FILES)
                deps.notify(run_id, "fetch", {"searcher": FILES, "url": rows[page_id]["title"] or rows[page_id]["url"], "status": "ok", "passages": len(rows[page_id]["passages"])})
            return {"source_pages": list(opts.files)}
        with ThreadPoolExecutor(max_workers=4) as pool:  # the fetcher paces each host itself
            fetched = list(pool.map(deps.fetcher.fetch, opts.urls))
        pages, unread = [], []
        for url, page in zip(opts.urls, fetched, strict=True):
            stored = deps.store.save_page(page, run_id=run_id, searcher=LISTED, query="")
            deps.notify(run_id, "fetch", {"searcher": LISTED, "url": url, "status": page.status, "passages": len(stored.passage_ids)})
            if page.ok:
                pages.append(stored.id)
            else:
                unread.append(page.status.replace("_", " "))
        deps.check_stop(run_id)
        if not pages:
            why = ", ".join(f"{n} {s}" for s, n in sorted({s: unread.count(s) for s in unread}.items()))
            raise RunProblem(f"None of the pages you listed could be read ({why}). List other pages, or search the web.")
        return {"source_pages": pages}

    def tasks(state: State, questions: list[str], wave: int, against: str = "") -> list[Send]:
        jobs = [(q, False) for q in questions] + ([(against, True)] if against else [])
        return [
            Send("searcher", SearchTask(
                run_id=state["run_id"], question=state["restated"], sub_question=q, tier=state["tier"], wave=wave, index=i,
                options=state.get("options") or {}, source_pages=state.get("source_pages") or [], against=is_against,
            ))
            for i, (q, is_against) in enumerate(jobs, start=1)
        ]

    def fan_out(state: State) -> list[Send]:
        deps.store.update_run(state["run_id"], status="searching")
        return tasks(state, state["plan"], 1, against_question(state))

    def searcher_node(task: SearchTask) -> dict[str, Any]:
        deps.check_stop(task["run_id"])
        policy = RunOptions.from_dict(task.get("options"))
        search, fetcher, listed = deps.search, deps.fetcher, set()
        if policy.mine:
            # Search and read only the pages the person listed, from the store.
            rows = deps.store.listed_pages(task.get("source_pages") or [])
            search, fetcher, listed = ListedPages(rows), StoredPages(rows), {r["url"] for r in rows}
        searcher = Searcher(
            llm=deps.model(task["run_id"], "searcher"),
            search=search,
            fetcher=fetcher,
            store=deps.store,
            run_id=task["run_id"],
            name=f"searcher-{task['wave']}.{task['index']}",
            budget=supervisor.TIERS[task["tier"]].budget,
            user_urls=listed,
            policy=policy,
            against=task.get("against", False),
            emit=deps.emit,
            should_stop=lambda: deps.stopping(task["run_id"]),
        )
        r = searcher.run(task["sub_question"], task["question"])
        usage = deps.spend(task["run_id"], [usage_row("searcher", r.usage)])
        deps.check_stop(task["run_id"])
        report = {
            "sub_question": r.sub_question,
            "searcher": r.searcher,
            "wave": task["wave"],
            "findings": r.findings,
            "rejected": r.rejected,
            "gaps": r.gaps,
            "searches_used": r.searches_used,
            "pages": r.pages,
            "finished": r.finished,
            "against": task.get("against", False),
        }
        return {"reports": [report], "usage": usage}

    def gap_node(state: State) -> dict[str, Any]:
        deps.check_stop(state["run_id"])
        # One follow-up wave at most: once wave 2 has reported, go on to writing.
        if any(r["wave"] == 2 for r in state.get("reports", [])):
            return {"follow_ups": []}
        searched = state["plan"] + ([against_question(state)] if against_question(state) else [])
        follow, u = supervisor.gap_check(deps.model(state["run_id"], "supervisor"), state["restated"], searched, state.get("reports", []))
        deps.notify(state["run_id"], "gap_check", {"follow_ups": follow})
        return {"follow_ups": follow, "usage": deps.spend(state["run_id"], [usage_row("supervisor", u)])}

    def after_gap(state: State) -> list[Send] | str:
        follow = state.get("follow_ups") or []
        return tasks(state, follow, 2) if follow else "write"

    def write_node(state: State) -> dict[str, Any]:
        deps.check_stop(state["run_id"])
        deps.store.update_run(state["run_id"], status="writing")
        reports = state.get("reports", [])
        # Syndicated copies count once: findings citing a copy now cite the original's passages.
        remap, copies = merge_copies(deps.store, state["run_id"])
        findings = remap_findings([f for r in reports if not r.get("against") for f in r["findings"]], remap)
        opposing = remap_findings([f for r in reports if r.get("against") for f in r["findings"]], remap)
        if copies:
            deps.notify(state["run_id"], "copies", {"originals": len(copies), "copies": sum(len(c["copies"]) for c in copies)})
        plan_all = state["plan"] + [r["sub_question"] for r in reports if r["wave"] == 2]
        draft = write_report(
            llm=deps.model(state["run_id"], "writer"), store=deps.store, question=state["restated"], plan=plan_all, findings=findings,
            against=opposing, against_question=against_question(state) or None,
        )
        deps.notify(state["run_id"], "draft", {"facts": len(draft.facts), "dropped": len(draft.dropped)})
        done = draft_to_dict(draft) | {"copies": copies, "remapped": {str(k): v for k, v in remap.items()}}
        return {"draft": done, "usage": deps.spend(state["run_id"], [usage_row("writer", draft.usage)])}

    g = StateGraph(State)
    g.add_node("scope", scope_node)
    g.add_node("plan", plan_node)
    g.add_node("review", review_node)
    g.add_node("sources", sources_node)
    g.add_node("searcher", searcher_node)
    g.add_node("gap_check", gap_node)
    g.add_node("write", write_node)
    g.add_edge(START, "scope")
    g.add_edge("scope", "plan")
    g.add_edge("plan", "review")
    g.add_edge("review", "sources")
    g.add_conditional_edges("sources", fan_out, ["searcher"])
    g.add_edge("searcher", "gap_check")
    g.add_conditional_edges("gap_check", after_gap, ["searcher", "write"])
    g.add_edge("write", extend(g) if extend else END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())


def against_question(state: State) -> str:
    """The sub-question that looks for evidence against the likely answer, when the run is contested; else empty."""
    opts = RunOptions.from_dict(state.get("options"))
    if not opts.is_contested:
        return ""
    return opts.against or supervisor.default_against(state.get("restated") or state["question"])


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


def _config(run_id: str, deps: Deps) -> dict[str, Any]:
    return {"configurable": {"thread_id": run_id}, "max_concurrency": deps.max_concurrency, "recursion_limit": 60}


def start(
    graph, deps: Deps, question: str, *, run_id: str | None = None, settings: dict[str, Any] | None = None,
    options: RunOptions | None = None,
) -> tuple[str, dict[str, Any]]:
    """Create a run and go as far as the plan review (or to the end, without review)."""
    run_id = run_id or new_run_id()
    deps.store.create_run(run_id, question, settings or {})
    deps.meter(run_id).cap = (options or RunOptions()).spend_cap_usd
    opts = (options or RunOptions()).to_dict()
    deps.store.update_run(run_id, options=opts)
    result = graph.invoke({"run_id": run_id, "question": question, "reports": [], "usage": [], "options": opts}, _config(run_id, deps))
    return run_id, result


def resume(
    graph, deps: Deps, run_id: str, plan: list[str] | None = None, options: RunOptions | None = None, estimate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Continue after the plan review with the user's edited plan (or the proposed one when `plan` is None) and options.

    The run keeps a record of what was approved: the proposed plan, the plan as
    approved, and the cost estimate shown with it (`Estimate.to_dict`), so the
    plan can be shown later as it was when the search started.
    """
    proposed = (deps.store.run(run_id) or {}).get("plan")
    deps.store.event(run_id, "approved", {"proposed": proposed, "plan": plan or proposed, "estimate": estimate})
    value: Any = {"plan": plan, "options": options.to_dict()} if options is not None else plan
    return graph.invoke(Command(resume=value), _config(run_id, deps))
