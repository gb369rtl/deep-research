"""Runs research in the background for the API: start, pause for the plan, resume, finish."""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

import httpx

from .checking import build_research_graph, summarise_usage
from .config import Config, search_name
from .explain import explain, technical
from .fetch.fetcher import Fetcher
from .graph import Deps, Roles, new_run_id, resume, start
from .llm import make_llm
from .options import RunOptions
from .search.providers import PROVIDERS, SearchResult, make_search
from .store import FINISHED, open_store

DEFAULT_DSN = "postgresql://postgres:research@127.0.0.1:5432/research"
log = logging.getLogger(__name__)


class NotReady(RuntimeError):
    """The server is missing a key or a setting; the message says which, in sentences."""

    def __init__(self, problems: tuple[str, ...]):
        super().__init__(" ".join(problems))
        self.problems = problems


class MissingSearch:
    """Stands in when DEEP_RESEARCH_SEARCH names no provider, so the server can start and say so."""

    def __init__(self, name: str):
        self.name = name

    def search(self, query: str, max_results: int = 8) -> list[SearchResult]:
        raise RuntimeError(f"Set DEEP_RESEARCH_SEARCH to tavily, exa or brave (it is “{self.name}”).")


def dsn_from_env() -> str:
    """PostgreSQL by default; `sqlite:///path/to/file.db` keeps the runs in one SQLite file instead."""
    return os.environ.get("DEEP_RESEARCH_DSN") or DEFAULT_DSN


def deps_from_env(roles: Roles | None = None) -> Deps:
    """Build the run's dependencies from the environment: DEEP_RESEARCH_DSN, DEEP_RESEARCH_SEARCH and the model keys."""
    roles = roles or Roles()
    by_role = asdict(roles)
    name = search_name()
    return Deps(
        llm_for=lambda role: make_llm(by_role[role]),
        search=make_search(name) if name in PROVIDERS else MissingSearch(name),
        fetcher=Fetcher(httpx.Client(timeout=20.0, follow_redirects=True)),
        store=open_store(dsn_from_env()),
    )


class AlreadyFinished(RuntimeError):
    def __init__(self, status: str):
        super().__init__(f"the run is already {status}")
        self.status = status


class ResearchService:
    """Runs research in background threads: one per run while it plans, and again once the plan is approved.

    The graph's checkpoints live in memory, so a run cannot outlive the server.
    Runs left unfinished by an earlier server are marked stopped when this one
    starts; what they stored is kept. One server per database.
    """

    time_limit_s: int | None = None  # the hosted version's limit on one run's work, recorded when it stops a run

    def __init__(
        self, deps: Deps, *, rounds: int = 2, config: Config | None = None, recover: bool = True,
        on_finish: Callable[[str], None] | None = None, describe: Callable[[Exception, str], tuple[str, str]] | None = None,
    ):
        """`recover=False` leaves unfinished runs alone (a second service on a store another one is using).

        `on_finish(run_id)` is called when a run's work in the background ends, however it ended.
        `describe(exc, stage)` gives the sentence and the technical detail recorded for a failure
        (the hosted version words them for a visitor and removes their key).
        """
        self.deps = deps
        self.config = config or Config(mode="custom", search=getattr(deps.search, "name", "custom"))
        self.graph = build_research_graph(deps, review_plan=True, rounds=rounds)
        self._threads: dict[str, threading.Thread] = {}
        self._running: set[str] = set()
        self._lock = threading.RLock()
        self._on_finish = on_finish
        self._describe = describe or (lambda exc, stage: (explain(exc, stage), technical(exc)))
        if recover:
            for run in deps.store.unfinished_runs():
                if deps.store.stop_run(run["id"]):
                    deps.store.event(run["id"], "stopped", {"stage": run["status"], "by": "restart"})

    def _stopped(self, run_id: str, by: str) -> None:
        """Mark the run stopped with what it spent so far. Called with the lock held."""
        run = self.deps.store.run(run_id) or {}
        rows = self.deps.usage_so_far(run_id)
        by_role, total = summarise_usage(rows) if rows else ({}, None)
        data: dict[str, Any] = {"stage": run.get("status", ""), "by": by}
        hit = self.deps.meters[run_id].hit if run_id in self.deps.meters else None
        if hit is not None:  # the spend cap stopped it, not the person
            data |= {"by": "cap", "cap": hit.cap, "spent": hit.spent, "next": hit.next_call, "role": hit.role}
        elif by == "time":
            data |= {"limit_s": self.time_limit_s}
        if self.deps.store.stop_run(run_id, usage=by_role, cost_usd=total):
            self.deps.store.event(run_id, "stopped", data)

    def _background(self, run_id: str, work: Callable[[], Any]) -> None:
        def target() -> None:
            error: Exception | None = None
            try:
                work()
            except Exception as exc:  # the run records what happened; the server keeps going
                error = exc
            try:
                with self._lock:
                    self._running.discard(run_id)
                    if self.deps.stopping(run_id):
                        self._stopped(run_id, by=self.deps.stop_reasons.get(run_id, "you"))
                    elif error is not None:
                        run = self.deps.store.run(run_id) or {}
                        stage = str(run.get("status") or "").replace("_", " ")
                        rows = self.deps.usage_so_far(run_id)
                        by_role, total = summarise_usage(rows) if rows else ({}, None)
                        sentence, detail = self._describe(error, stage)
                        self.deps.store.update_run(run_id, status="failed", error=sentence, usage=by_role or None, cost_usd=total)
                        self.deps.store.event(run_id, "failed", {"stage": stage, "detail": detail})
                    if (self.deps.store.run(run_id) or {}).get("status") in FINISHED:
                        self.deps.forget(run_id)
            except Exception:  # the store went away under the run (a hosted session that ended): nothing left to record
                log.warning("run %s: could not record how it ended", run_id, exc_info=True)
            finally:
                if self._on_finish is not None:
                    self._on_finish(run_id)

        t = threading.Thread(target=target, name=f"research-{run_id}", daemon=True)
        with self._lock:
            self._threads[run_id] = t
            self._running.add(run_id)
        t.start()

    def start(self, question: str, options: RunOptions | None = None, *, run_id: str | None = None) -> str:
        """Plan a run in the background; `options` may set a spend cap that covers planning too."""
        if not self.config.ready:
            raise NotReady(self.config.problems)
        run_id = run_id or new_run_id()

        def work() -> None:
            start(self.graph, self.deps, question, run_id=run_id, options=options)
            run = self.deps.store.run(run_id)
            if run and run["status"] == "planning" and not self.deps.stopping(run_id):
                self.deps.store.update_run(run_id, status="awaiting_plan")
                self.deps.store.event(run_id, "awaiting_plan", {"plan": run["plan"]})

        self.deps.store.create_run(run_id, question, self.config.public())
        self._background(run_id, work)
        return run_id

    def approve(self, run_id: str, plan: list[str], options: RunOptions | None = None, estimate: dict[str, Any] | None = None) -> None:
        """Start the search with the person's plan and their choice of sources (checked by the caller), and the estimate they saw."""
        with self._lock:
            self.deps.store.update_run(run_id, status="searching")
            self._background(run_id, lambda: resume(self.graph, self.deps, run_id, plan, options or RunOptions(), estimate))

    def stop(self, run_id: str, by: str = "you") -> str:
        """Ask a run to stop. Returns "stopping" while steps under way finish, or "stopped" at once when none are.

        `by` is who asked: "you" (the person), or "time" (the hosted version's limit on one run).
        """
        with self._lock:
            run = self.deps.store.run(run_id)
            if run is None:
                raise KeyError(run_id)
            if run["status"] in FINISHED:
                raise AlreadyFinished(run["status"])
            if by != "you":
                self.deps.stop_reasons[run_id] = by
            self.deps.stops.add(run_id)
            self.deps.store.event(run_id, "stop_requested", {"stage": run["status"], **({"by": by} if by != "you" else {})})
            if run_id in self._running:
                return "stopping"
            self._stopped(run_id, by=by)
            self.deps.forget(run_id)
            return "stopped"

    def working(self, run_id: str) -> bool:
        """The run's work is under way in the background (planning, or searching to checking)."""
        with self._lock:
            return run_id in self._running

    def wait(self, run_id: str, timeout: float = 60) -> None:
        t = self._threads.get(run_id)
        if t:
            t.join(timeout)
