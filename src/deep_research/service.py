"""Runs research in the background for the API: start, pause for the plan, resume, finish."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

import httpx

from .checking import build_research_graph
from .fetch.fetcher import Fetcher
from .graph import Deps, Roles, new_run_id, resume, start
from .llm import make_llm
from .search.providers import make_search
from .store import Store


def deps_from_env(roles: Roles | None = None) -> Deps:
    """Build the run's dependencies from the environment: DEEP_RESEARCH_DSN, DEEP_RESEARCH_SEARCH and the model keys."""
    roles = roles or Roles()
    dsn = os.environ.get("DEEP_RESEARCH_DSN", "postgresql://postgres:research@127.0.0.1:5432/research")
    by_role = asdict(roles)
    return Deps(
        llm_for=lambda role: make_llm(by_role[role]),
        search=make_search(os.environ.get("DEEP_RESEARCH_SEARCH", "tavily")),
        fetcher=Fetcher(httpx.Client(timeout=20.0, follow_redirects=True)),
        store=Store(dsn),
    )


class ResearchService:
    def __init__(self, deps: Deps, *, rounds: int = 2):
        self.deps = deps
        self.graph = build_research_graph(deps, review_plan=True, rounds=rounds)
        self._threads: dict[str, threading.Thread] = {}

    def _background(self, run_id: str, work: Callable[[], Any]) -> None:
        def target() -> None:
            try:
                work()
            except Exception as exc:  # the run records its failure; the server keeps going
                self.deps.store.update_run(run_id, status="failed", error=f"{type(exc).__name__}: {exc}"[:2000])
                self.deps.store.event(run_id, "failed", {"error": str(exc)[:500]})

        t = threading.Thread(target=target, name=f"research-{run_id}", daemon=True)
        self._threads[run_id] = t
        t.start()

    def start(self, question: str) -> str:
        run_id = new_run_id()

        def work() -> None:
            start(self.graph, self.deps, question, run_id=run_id)
            run = self.deps.store.run(run_id)
            if run and run["status"] == "planning":
                self.deps.store.update_run(run_id, status="awaiting_plan")
                self.deps.store.event(run_id, "awaiting_plan", {"plan": run["plan"]})

        self.deps.store.create_run(run_id, question, {})
        self._background(run_id, work)
        return run_id

    def approve(self, run_id: str, plan: list[str]) -> None:
        self.deps.store.update_run(run_id, status="searching")
        self._background(run_id, lambda: resume(self.graph, self.deps, run_id, plan))

    def wait(self, run_id: str, timeout: float = 60) -> None:
        t = self._threads.get(run_id)
        if t:
            t.join(timeout)
