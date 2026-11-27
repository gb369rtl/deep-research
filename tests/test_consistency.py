"""Run-to-run consistency: each question runs k times, and the overlap of findings and citations between runs is reported."""

from __future__ import annotations

import itertools
import json
import re

import httpx
import pytest
from scripted_roles import searcher_llm, supervisor_llm
from test_checking import oracle_checker, planting_writer
from test_graph import TOPICS, corpus  # noqa: F401  (fixture)

from deep_research.eval.consistency import compare, fact_overlap, repeat_runs, same_fact, summarize_consistency
from deep_research.eval.questions import Question
from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps
from deep_research.llm import ScriptedLLM, ToolResultsMessage, Turn
from deep_research.search.providers import LocalSearch

QUESTIONS = [Question("own-1", "How is the northern population changing?", None, "own"), Question("own-2", "What threatens the northern population?", None, "own")]


def test_facts_match_on_their_numbers_and_most_of_their_words():
    assert same_fact("The survey recorded 1,240 nesting pairs in spring 2025.", "In spring 2025, 1240 nesting pairs were recorded by the survey.")
    assert not same_fact("The survey recorded 1,240 nesting pairs in spring 2025.", "The survey recorded 1,117 nesting pairs in spring 2023.")
    assert not same_fact("Key fact about predators for the northern population.", "Key fact about breeding sites for the northern population.")
    assert fact_overlap(["A b c d.", "Counts rose 11 percent."], ["Counts rose 11 percent."]) == 0.5
    assert fact_overlap([], []) == 1.0
    same = {"facts": ["x y z"], "sources": {"u"}, "passages": {1}}
    assert compare([same, same, same]) == {"sources": 1.0, "passages": 1.0, "findings": 1.0} and compare([same]) is None


def deps_with(store, docs, searcher) -> Deps:
    sup = supervisor_llm([f"What is known about {TOPICS[3]}?"])
    roles = {"supervisor": lambda: sup, "searcher": searcher, "writer": planting_writer, "checker": oracle_checker}
    return Deps(llm_for=lambda r: roles[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)


def test_identical_runs_overlap_fully_and_the_step_resumes(store, corpus, tmp_path):  # noqa: F811
    deps = deps_with(store, corpus[1], searcher_llm)
    repeat_runs(QUESTIONS, deps, tmp_path, k=3, log=lambda s: None)
    rows = [json.loads(line) for line in (tmp_path / "consistency.jsonl").read_text().splitlines()]
    assert [(r["question_id"], r["repeat"], r["status"]) for r in rows] == [(q.id, i, "done") for q in QUESTIONS for i in (1, 2, 3)]
    assert len({r["run_id"] for r in rows}) == 6

    summary = summarize_consistency(store, tmp_path)
    assert summary["questions"] == 2 and summary["per_question"]["own-1"]["runs"] == 3
    assert summary["sources"] == {"mean_overlap": 1.0, "lowest": 1.0, "mean_variation": 0.0}
    assert summary["findings"]["mean_overlap"] == 1.0 and summary["passages"]["mean_overlap"] == 1.0
    assert json.loads((tmp_path / "consistency-summary.json").read_text()) == summary

    repeat_runs(QUESTIONS, deps, tmp_path, k=3, log=lambda s: None)  # nothing left to run
    assert len((tmp_path / "consistency.jsonl").read_text().splitlines()) == 6


def test_runs_that_read_different_pages_show_it(store, corpus, tmp_path):  # noqa: F811
    turns = itertools.count()

    def wobbly() -> ScriptedLLM:
        """Opens the first result on one run, the second on the next, and so on: a searcher that varies between runs."""
        pick = next(turns) % 2

        def turn(req):
            results = [m for m in req.messages if isinstance(m, ToolResultsMessage)]
            if not results:
                return Turn(tool_calls=[("web_search", {"query": req.messages[0].text.split("Your sub-question:", 1)[1].strip()})])
            if len(results) == 1:
                urls = re.findall(r'url="([^"]+)"', results[0].results[0].content)
                return Turn(tool_calls=[("fetch_page", {"url": urls[pick]})])
            ids = [int(x) for x in re.findall(r'<passage id="(\d+)">', results[-1].results[0].content)]
            return Turn(tool_calls=[("finish", {"findings": [{"claim": "A finding.", "passage_ids": ids[-1:]}], "gaps": []})])

        return ScriptedLLM(turn)

    deps = deps_with(store, corpus[1], wobbly)
    repeat_runs(QUESTIONS[:1], deps, tmp_path, k=3, log=lambda s: None)
    summary = summarize_consistency(store, tmp_path)
    # Runs 1 and 3 read the same page, run 2 another: one pair of three agrees.
    assert summary["sources"]["mean_overlap"] == pytest.approx(1 / 3, abs=1e-3)
    assert summary["findings"]["mean_overlap"] == pytest.approx(1 / 3, abs=1e-3)
    assert summary["sources"]["mean_variation"] == pytest.approx(2 / 3, abs=1e-3)
