"""Aggregate judged runs into the published numbers, with intervals over questions.

Names follow the citation literature: "support rate" is the share of cited
sentences whose cited passages support them (ALCE calls this citation recall;
DeepResearch Bench calls it citation accuracy). "Coverage" is the share of
fact-stating sentences that carry a citation.
"""

from __future__ import annotations

from statistics import median
from typing import Any

from .stats import bootstrap_ci, cohen_kappa


def _rate(clusters: list[list[bool]]) -> dict[str, Any]:
    flat = [x for c in clusters for x in c]
    if not flat:
        return {"value": None, "n": 0, "ci95": None}
    return {"value": sum(flat) / len(flat), "n": len(flat), "ci95": bootstrap_ci([[float(x) for x in c] for c in clusters])}


def summarize(judged: list[dict[str, Any]]) -> dict[str, Any]:
    """`judged` items: {question_id, judge (from judge_report), cost_usd, minutes, checker_first_round}."""
    strict = [j["judge"]["support_strict"] for j in judged]
    lenient = [j["judge"]["support_lenient"] for j in judged]
    coverage = [j["judge"]["coverage"] for j in judged]
    graded = [j["judge"]["answer"]["grade"] for j in judged if "answer" in j["judge"]]
    checker = [v for j in judged for v in j["judge"]["checker_verdicts"]]
    judge = [v for j in judged for v in j["judge"]["judge_verdicts"]]
    costs = [j["cost_usd"] for j in judged if j.get("cost_usd") is not None]
    minutes = [j["minutes"] for j in judged if j.get("minutes") is not None]
    out = {
        "questions": len(judged),
        "support_rate_strict": _rate(strict),
        "support_rate_lenient": _rate(lenient),
        "coverage": _rate(coverage),
        "answers": {
            "graded": len(graded),
            "correct": graded.count("correct"),
            "incorrect": graded.count("incorrect"),
            "not_attempted": graded.count("not_attempted"),
            "accuracy_ci95": bootstrap_ci([[1.0 if g == "correct" else 0.0] for g in graded]) if graded else None,
        },
        "checker_vs_judge": {
            "agreement": sum(a == b for a, b in zip(checker, judge)) / len(judge) if judge else None,
            "kappa": cohen_kappa(checker, judge),
        },
        "cost_per_report_usd": {"median": median(costs), "mean": sum(costs) / len(costs)} if costs else None,
        "minutes_per_report": {"median": median(minutes)} if minutes else None,
    }
    return out
