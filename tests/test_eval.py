"""Stage 7: the measurement machinery, exercised with scripted models so it runs with no key."""

from __future__ import annotations

import csv
import json

import httpx
import pytest
from scripted_roles import searcher_llm, supervisor_llm
from test_checking import oracle_checker, planting_writer
from test_graph import TOPICS, corpus  # noqa: F401  (fixture)

from deep_research.eval import audit
from deep_research.eval.calibrate import calibrate
from deep_research.eval.judge import ANSWER_SYSTEM, FACT_SYSTEM
from deep_research.eval.planted import make_pairs
from deep_research.eval.questions import Question, sample_frames
from deep_research.eval.run import ablate, judge_runs, run_questions
from deep_research.eval.stats import bootstrap_ci, cohen_kappa
from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps
from deep_research.llm import ScriptedLLM, Turn
from deep_research.search.providers import LocalSearch


def oracle_judge() -> ScriptedLLM:
    checker = oracle_checker()

    def turn(req):
        if req.system == FACT_SYSTEM:
            return Turn(text=json.dumps({"states_fact": not req.messages[0].text.startswith("Two sources")}))
        if req.system == ANSWER_SYSTEM:
            text = req.messages[0].text
            gold = text.split("Correct answer: ", 1)[1].split("\n", 1)[0]
            return Turn(text=json.dumps({"grade": "correct" if gold in text.split("Report:", 1)[1] else "not_attempted", "reason": ""}))
        return checker._fn(req)

    return ScriptedLLM(turn)


def test_kappa_and_bootstrap():
    assert cohen_kappa(["a", "b", "a", "b"], ["a", "b", "a", "b"]) == 1.0
    assert cohen_kappa(["a", "a", "b", "b"], ["a", "b", "a", "b"]) == 0.0
    lo, hi = bootstrap_ci([[1.0, 1.0], [0.0, 0.0], [1.0, 0.0]])
    assert 0.0 <= lo < 0.5 < hi <= 1.0


def test_planted_pairs_have_labels_by_construction():
    passages = {
        1: {"page_id": 10, "text": "The survey recorded 1,240 nesting pairs in spring 2025 at twelve sites. Counts rose from 1,117 pairs in spring 2023 at the same sites."},
        2: {"page_id": 11, "text": "The winter count found 3,050 birds on the lake in January 2026, which is close to the ten-year average."},
    }
    pairs = make_pairs(passages, n=40)
    assert len(pairs) >= 20
    for p in pairs:
        text = next(iter(p.passages.values()))
        if p.source == "copied":
            assert p.label == "supported" and p.claim in text
        else:
            assert p.label == "unsupported" and p.claim not in text or p.source == "other_page"
    assert {"copied", "number_changed"} <= {p.source for p in pairs}


def test_calibration_reports_accuracy_and_confusion():
    passages = {1: {"page_id": 1, "text": "Counts rose eleven percent between 2023 and 2025 at twelve survey sites. The method has not changed since 2015 at any site."}, 2: {"page_id": 2, "text": "Boat traffic in May reduced nesting near the jetty according to the study of the shoreline."}}
    pairs = make_pairs(passages, n=30)
    result = calibrate(lambda role: oracle_checker(), pairs, workers=2)
    assert result["pairs"] == len(pairs) and result["binary_accuracy"] == 1.0
    assert result["confusion"]["supported"]["supported"] == sum(p.label == "supported" for p in pairs)


@pytest.fixture
def research_deps(store, corpus):  # noqa: F811
    _, docs = corpus
    sup = supervisor_llm([f"What is known about {t}?" for t in TOPICS[:2]])
    roles = {"supervisor": lambda: sup, "searcher": searcher_llm, "writer": planting_writer, "checker": oracle_checker}
    return Deps(llm_for=lambda r: roles[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)


def test_run_judge_and_score_a_question_set(research_deps, tmp_path):
    questions = [Question("own-1", "How is the northern population changing?", "breeding sites", "own")]
    run_questions(questions, research_deps, tmp_path, log=lambda s: None)
    summary = judge_runs(questions, research_deps, lambda role: oracle_judge(), tmp_path)
    assert summary["questions"] == 1
    assert summary["support_rate_strict"]["value"] == 1.0  # released sentences survived the in-run check
    assert summary["coverage"]["value"] == 1.0
    assert summary["answers"]["correct"] == 1
    assert summary["checker_vs_judge"]["agreement"] == 1.0
    assert (tmp_path / "summary.json").exists()


def test_ablation_shows_what_the_check_adds(research_deps, tmp_path):
    questions = [Question("own-1", "How is the northern population changing?", None, "own")]
    run_questions(questions, research_deps, tmp_path, log=lambda s: None)
    result = ablate(research_deps, lambda role: oracle_judge(), tmp_path)
    unchecked = result["no check"]["support_rate_strict"]["value"]
    checked = result["check, 2 repair rounds"]["support_rate_strict"]["value"]
    assert unchecked < checked == 1.0  # the planted sentences are only removed when checking is on


def test_audit_export_and_compare(tmp_path):
    rows = [{"run_id": "r", "sentence": f"s{i}", "passages": "p", "checker": "supported", "judge": "supported" if i % 2 else "partial"} for i in range(10)]
    sample = audit.export(rows, tmp_path / "audit.csv", fraction=0.5)
    assert len(sample) == 5
    with (tmp_path / "audit.csv").open(encoding="utf-8") as fh:
        lines = list(csv.reader(fh))
    assert lines[0][-1].startswith("your_verdict") and all(r[-1] == "" for r in lines[1:])  # no verdicts shown to the reader
    lines = [lines[0]] + [r[:-1] + ["supported"] for r in lines[1:]]
    with (tmp_path / "filled.csv").open("w", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerows(lines)
    result = audit.compare(sample, tmp_path / "filled.csv")
    assert result["labelled"] == 5 and result["human_vs_checker"]["agreement"] == 1.0


def test_frames_sample_is_fixed_and_spread():
    qs = [Question(f"frames-{i}", f"q{i}", "a", "frames", [], ["Numerical", "Temporal", "Tabular"][i % 3]) for i in range(30)]
    a, b = sample_frames(qs, 9), sample_frames(qs, 9)
    assert [q.id for q in a] == [q.id for q in b]
    assert sorted(q.reasoning for q in a).count("Numerical") == 3
