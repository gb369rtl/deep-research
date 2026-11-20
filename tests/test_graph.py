"""Stage 4: the supervisor and the parallel fan-out. One question runs five searchers at once."""

from __future__ import annotations

import threading
import time

import httpx
import pytest
from scripted_roles import searcher_llm, supervisor_llm, writer_llm
from web import LONG, Site, article

from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps, build_graph, resume, start
from deep_research.search.providers import LocalSearch, SearchResult

TOPICS = ["breeding sites", "winter range", "diet changes", "predators", "survey method", "climate effects"]


@pytest.fixture(scope="module")
def corpus():
    site = Site(
        {"/robots.txt": (404, "text/plain", b"")}
        | {f"/{i}": (200, "text/html", article(f"Northern population: {t}", [LONG * 4, f"Key fact about {t} for the northern population."])) for i, t in enumerate(TOPICS)}
    )
    docs = [SearchResult(site.url(f"/{i}"), f"Northern population: {t}", f"Everything about {t}") for i, t in enumerate(TOPICS)]
    yield site, docs
    site.close()


class SlowSearch(LocalSearch):
    """Records how many searches run at the same moment."""

    def __init__(self, docs):
        super().__init__(docs)
        self.active = 0
        self.peak = 0
        self._lock = threading.Lock()

    def search(self, query, max_results=8):
        with self._lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        time.sleep(0.6)
        try:
            return super().search(query, max_results)
        finally:
            with self._lock:
                self.active -= 1


def deps_for(store, docs, plan, follow_ups=None):
    sup = supervisor_llm(plan, follow_ups)
    llms = {"supervisor": lambda: sup, "searcher": searcher_llm, "writer": writer_llm}
    search = SlowSearch(docs)
    deps = Deps(
        llm_for=lambda role: llms[role](),
        search=search,
        fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0),
        store=store,
    )
    return deps, search


def test_one_question_runs_five_searchers_at_once(store, corpus):
    _, docs = corpus
    plan = [f"What is known about {t}?" for t in TOPICS[:5]]
    deps, search = deps_for(store, docs, plan)
    graph = build_graph(deps, review_plan=False)
    run_id, result = start(graph, deps, "How is the northern population changing?")

    assert search.peak == 5, f"only {search.peak} searchers overlapped"
    assert len(result["reports"]) == 5 and all(r["finished"] for r in result["reports"])
    assert {r["sub_question"] for r in result["reports"]} == set(plan)
    facts = [s for s in result["draft"]["sentences"] if s["kind"] == "fact"]
    assert len(facts) == 5 and all(set(f["passage_ids"]) <= store.run_passage_ids(run_id) for f in facts)
    assert {u["role"] for u in result["usage"]} == {"supervisor", "searcher", "writer"}
    assert store.run(run_id)["tier"] == "complex"


def test_the_plan_can_be_edited_before_the_search_starts(store, corpus):
    _, docs = corpus
    deps, _ = deps_for(store, docs, [f"What is known about {t}?" for t in TOPICS[:4]])
    graph = build_graph(deps, review_plan=True)
    run_id, paused = start(graph, deps, "How is the northern population changing?")
    [pause] = paused["__interrupt__"]
    assert len(pause.value["plan"]) == 4
    assert not paused.get("reports")  # nothing searched before the plan is approved

    edited = ["What is known about predators?", "What is known about diet changes?"]
    result = resume(graph, deps, run_id, edited)
    assert [r["sub_question"] for r in sorted(result["reports"], key=lambda r: r["searcher"])] == edited
    assert store.run(run_id)["plan"] == edited


def test_one_follow_up_wave_at_most(store, corpus):
    _, docs = corpus
    deps, _ = deps_for(store, docs, ["What is known about breeding sites?"], follow_ups=["What is known about climate effects?"])
    graph = build_graph(deps, review_plan=False)
    _, result = start(graph, deps, "How is the northern population changing?")
    waves = sorted((r["wave"], r["sub_question"]) for r in result["reports"])
    assert waves == [(1, "What is known about breeding sites?"), (2, "What is known about climate effects?")]
