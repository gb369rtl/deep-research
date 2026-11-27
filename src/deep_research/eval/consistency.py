"""Run-to-run consistency: run each question k times and measure how much the runs agree.

For every pair of runs of the same question three overlaps are counted, each
from 0 (nothing in common) to 1 (the same):

- sources: the pages cited (by address), as a Jaccard overlap;
- passages: the passages cited, as a Jaccard overlap;
- findings: the facts released in the reports. Two facts count as the same when
  they state the same numbers and share at least 60% of their content words
  (a lexical match, made one to one). It is a rough measure: two wordings of
  one fact with different vocabulary count as different.

A question's figure is the mean over its pairs of runs; the summary gives the
mean over questions and the lowest question, and "variation" as 1 minus the
overlap, the 0-to-1 scale on which Zhai et al. (arXiv 2602.23271, 2026) report
run-to-run variance. Like the other eval steps it writes JSON Lines into one
directory and resumes where it stopped.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from itertools import combinations
from pathlib import Path
from statistics import mean
from typing import Any

from ..checking import build_research_graph
from ..costs import RunStopped
from ..graph import Deps, start
from ..options import RunOptions
from ..store import Store
from .questions import Question

SAME_FACT = 0.6
_NUMBER = re.compile(r"\d[\d,.]*\d|\d")
_WORD = re.compile(r"[a-z]+")
_STOP = frozenset(
    "a an the and or but of to in on at by for with from as is are was were be been being has have had it its this that these those "
    "which who whom what when where how than then there their they them he she his her we our you your not no also about into over "
    "under after before between during per while".split()
)


def jaccard(a: set[Any], b: set[Any]) -> float:
    return 1.0 if not a and not b else len(a & b) / len(a | b)


def numbers(text: str) -> frozenset[str]:
    return frozenset(n.replace(",", "").rstrip(".") for n in _NUMBER.findall(text))


def content_words(text: str) -> frozenset[str]:
    return frozenset(w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1)


def same_fact(a: str, b: str) -> bool:
    return numbers(a) == numbers(b) and jaccard(set(content_words(a)), set(content_words(b))) >= SAME_FACT


def fact_overlap(a: list[str], b: list[str]) -> float:
    """Facts matched one to one, over all distinct facts of the two runs."""
    if not a and not b:
        return 1.0
    unmatched = list(b)
    matched = 0
    for fact in a:
        hit = next((i for i, other in enumerate(unmatched) if same_fact(fact, other)), None)
        if hit is not None:
            unmatched.pop(hit)
            matched += 1
    return matched / (len(a) + len(b) - matched)


def profile(store: Store, run_id: str) -> dict[str, Any]:
    """What a finished run released: its facts, and the pages and passages they cite."""
    report = (store.run(run_id) or {}).get("report") or {}
    facts = [s for s in report.get("sentences", []) if s["kind"] == "fact"]
    passages = {pid for s in facts for pid in s["passage_ids"]}
    urls = {p["url"] for p in store.passages(passages).values()}
    return {"facts": [s["claim"] for s in facts], "sources": urls, "passages": passages}


def compare(profiles: list[dict[str, Any]]) -> dict[str, float] | None:
    """Mean overlaps over every pair of runs of one question; None with fewer than two runs."""
    pairs = list(combinations(profiles, 2))
    if not pairs:
        return None
    return {
        "sources": mean(jaccard(a["sources"], b["sources"]) for a, b in pairs),
        "passages": mean(jaccard(a["passages"], b["passages"]) for a, b in pairs),
        "findings": mean(fact_overlap(a["facts"], b["facts"]) for a, b in pairs),
    }


def _rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


def repeat_runs(
    questions: list[Question], deps: Deps, out: Path, k: int = 3, *, options: RunOptions | None = None, log: Callable[[str], None] = print,
) -> Path:
    """Run each question k times (no plan review), recording each run in consistency.jsonl."""
    out.mkdir(parents=True, exist_ok=True)
    path = out / "consistency.jsonl"
    done = {(r["question_id"], r["repeat"]) for r in _rows(path)}
    graph = build_research_graph(deps, review_plan=False)
    for q in questions:
        for repeat in range(1, k + 1):
            if (q.id, repeat) in done:
                continue
            log(f"{q.id} run {repeat}/{k}: {q.text[:70]}")
            run_id = None
            try:
                run_id, _ = start(graph, deps, q.text, settings={"question_id": q.id, "repeat": repeat, "eval": "consistency"}, options=options)
                status = deps.store.run(run_id)["status"]
            except RunStopped:
                status = "stopped"
            except Exception as exc:  # recorded, and the next run goes on
                status = f"failed: {type(exc).__name__}: {exc}"[:300]
            row = {"question_id": q.id, "repeat": repeat, "run_id": run_id, "status": status, "cost_usd": (deps.store.run(run_id) or {}).get("cost_usd") if run_id else None}
            with path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(row) + "\n")
    return path


def summarize_consistency(store: Store, out: Path) -> dict[str, Any]:
    """Overlap per question and overall, from the finished runs in consistency.jsonl; written to consistency-summary.json."""
    by_question: dict[str, list[str]] = {}
    for r in _rows(out / "consistency.jsonl"):
        if r["status"] == "done" and r["run_id"]:
            by_question.setdefault(r["question_id"], []).append(r["run_id"])
    per_question = {}
    for qid, runs in by_question.items():
        overlap = compare([profile(store, run_id) for run_id in runs])
        if overlap is not None:
            per_question[qid] = {"runs": len(runs), **{key: round(v, 4) for key, v in overlap.items()}}
    summary: dict[str, Any] = {"questions": len(per_question), "per_question": per_question}
    for key in ("sources", "passages", "findings"):
        values = [q[key] for q in per_question.values()]
        summary[key] = {"mean_overlap": round(mean(values), 4), "lowest": round(min(values), 4), "mean_variation": round(1 - mean(values), 4)} if values else None
    (out / "consistency-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary
