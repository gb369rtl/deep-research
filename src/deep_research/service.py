"""Runs research in the background for the API: start, pause for the plan, resume, finish."""

from __future__ import annotations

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

    def __init__(self, deps: Deps, *, rounds: int = 2, config: Config | None = None):
        self.deps = deps
        self.config = config or Config(mode="custom", search=getattr(deps.search, "name", "custom"))
        self.graph = build_research_graph(deps, review_plan=True, rounds=rounds)
        self._threads: dict[str, threading.Thread] = {}
        self._running: set[str] = set()
        self._lock = threading.RLock()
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
        if self.deps.store.stop_run(run_id, usage=by_role, cost_usd=total):
            self.deps.store.event(run_id, "stopped", data)

    def _background(self, run_id: str, work: Callable[[], Any]) -> None:
        def target() -> None:
            error: Exception | None = None
            try:
                work()
            except Exception as exc:  # the run records what happened; the server keeps going
                error = exc
            with self._lock:
                self._running.discard(run_id)
                if self.deps.stopping(run_id):
                    self._stopped(run_id, by="you")
                elif error is not None:
                    run = self.deps.store.run(run_id) or {}
                    stage = str(run.get("status") or "").replace("_", " ")
                    rows = self.deps.usage_so_far(run_id)
                    by_role, total = summarise_usage(rows) if rows else ({}, None)
                    self.deps.store.update_run(run_id, status="failed", error=explain(error, stage), usage=by_role or None, cost_usd=total)
                    self.deps.store.event(run_id, "failed", {"stage": stage, "detail": technical(error)})
                if (self.deps.store.run(run_id) or {}).get("status") in FINISHED:
                    self.deps.forget(run_id)

        t = threading.Thread(target=target, name=f"research-{run_id}", daemon=True)
        with self._lock:
            self._threads[run_id] = t
            self._running.add(run_id)
        t.start()

    def start(self, question: str) -> str:
        if not self.config.ready:
            raise NotReady(self.config.problems)
        run_id = new_run_id()

        def work() -> None:
            start(self.graph, self.deps, question, run_id=run_id)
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

    def stop(self, run_id: str) -> str:
        """Ask a run to stop. Returns "stopping" while steps under way finish, or "stopped" at once when none are."""
        with self._lock:
            run = self.deps.store.run(run_id)
            if run is None:
                raise KeyError(run_id)
            if run["status"] in FINISHED:
                raise AlreadyFinished(run["status"])
            self.deps.stops.add(run_id)
            self.deps.store.event(run_id, "stop_requested", {"stage": run["status"]})
            if run_id in self._running:
                return "stopping"
            self._stopped(run_id, by="you")
            self.deps.forget(run_id)
            return "stopped"

    def wait(self, run_id: str, timeout: float = 60) -> None:
        t = self._threads.get(run_id)
        if t:
            t.join(timeout)
