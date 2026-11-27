"""Run the question set, score it with the independent judge, and run the ablation.

Each step writes JSON Lines into one directory and resumes where it stopped, so
a long evaluation can be interrupted without losing paid-for work.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..agents.writer import write_report
from ..checking import build_research_graph, check_and_repair
from ..graph import Deps, draft_to_dict, start
from ..llm import LLM
from ..options import RunOptions
from .judge import judge_report
from .questions import Question
from .score import summarize


def _append(path: Path, row: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def _rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.exists() else []


def run_questions(
    questions: list[Question], deps: Deps, out: Path, rounds: int = 2, log: Callable[[str], None] = print, options: RunOptions | None = None,
) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    runs = out / "runs.jsonl"
    done = {r["question_id"] for r in _rows(runs)}
    graph = build_research_graph(deps, review_plan=False, rounds=rounds)
    for i, q in enumerate(questions, start=1):
        if q.id in done:
            continue
        log(f"[{i}/{len(questions)}] {q.id}: {q.text[:80]}")
        t0 = time.monotonic()
        try:
            run_id, _ = start(graph, deps, q.text, settings={"question_id": q.id}, options=options)
            run = deps.store.run(run_id)
            row = {"question_id": q.id, "run_id": run_id, "status": run["status"], "cost_usd": run["cost_usd"], "minutes": round((time.monotonic() - t0) / 60, 2)}
        except Exception as exc:  # keep going; the failure is recorded
            row = {"question_id": q.id, "run_id": None, "status": "failed", "error": f"{type(exc).__name__}: {exc}"[:500], "minutes": round((time.monotonic() - t0) / 60, 2)}
        _append(runs, row)
    return runs


def judge_runs(questions: list[Question], deps: Deps, judge_for: Callable[[str], LLM], out: Path) -> dict[str, Any]:
    by_id = {q.id: q for q in questions}
    judged_path = out / "judged.jsonl"
    already = {r["question_id"] for r in _rows(judged_path)}
    for r in _rows(out / "runs.jsonl"):
        if r["question_id"] in already or not r.get("run_id") or r["status"] != "done":
            continue
        report = deps.store.run(r["run_id"])["report"]
        ids = {pid for s in report["sentences"] for pid in s["passage_ids"]}
        passages = {pid: p["text"] for pid, p in deps.store.passages(ids).items()}
        verdict = judge_report(judge_for, report, passages, gold=by_id[r["question_id"]].gold_answer)
        _append(judged_path, {**r, "judge": verdict})
    summary = summarize(_rows(judged_path))
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


ABLATION = {"no check": None, "check, no repair": 0, "check, 1 repair round": 1, "check, 2 repair rounds": 2}


def ablate(deps: Deps, judge_for: Callable[[str], LLM], out: Path) -> dict[str, Any]:
    """Re-write each report once from its stored findings, then compare the checking conditions on that same draft."""
    path = out / "ablation.jsonl"
    already = {(r["question_id"], r["condition"]) for r in _rows(path)}
    for r in _rows(out / "runs.jsonl"):
        if not r.get("run_id") or r["status"] != "done":
            continue
        run = deps.store.run(r["run_id"])
        findings = [{"claim": f["claim"], "passage_ids": list(f["passage_ids"])} for f in deps.store.findings(r["run_id"])]
        if not findings:
            continue
        draft = None
        for name, rounds in ABLATION.items():
            if (r["question_id"], name) in already:
                continue
            if draft is None:
                draft = draft_to_dict(write_report(llm=deps.llm_for("writer"), store=deps.store, question=run["question"], plan=run["plan"] or [], findings=findings))
            checked, _ = check_and_repair(deps, r["run_id"], draft, {pid for f in findings for pid in f["passage_ids"]}, rounds, record=False)
            ids = {pid for s in checked["sentences"] for pid in s["passage_ids"]}
            passages = {pid: p["text"] for pid, p in deps.store.passages(ids).items()}
            verdict = judge_report(judge_for, {**checked, "question": run["question"]}, passages)
            _append(path, {"question_id": r["question_id"], "condition": name, "judge": verdict})
    rows = _rows(path)
    return {name: summarize([x for x in rows if x["condition"] == name]) for name in ABLATION}
