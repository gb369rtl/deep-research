"""The independent judge used for scoring, separate from the checker inside the run.

The checker already filtered the report, so scoring the report with the same
checker would be circular. The judge should be a model from a different family
(for example an OpenAI or Gemini model when the checker is Claude Haiku).
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from ..agents.checker import check_claim
from ..llm import LLM, UserMessage

FACT_SYSTEM = """\
Decide whether a sentence from a research report states a fact that would need a source: a number, a date, a finding, an event, an attribute of something. Sentences that only organise the text (introductions, transitions, "the sources disagree") do not."""

FACT_SCHEMA = {
    "type": "object",
    "properties": {"states_fact": {"type": "boolean"}},
    "required": ["states_fact"],
    "additionalProperties": False,
}

ANSWER_SYSTEM = """\
Grade a research report against a known correct answer.
- correct: the report states the correct answer, and nothing in it contradicts the answer.
- incorrect: the report states a different answer, or contradicts the correct one.
- not_attempted: the report does not state an answer to the question.
Judge the meaning, not the wording."""

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {"grade": {"type": "string", "enum": ["correct", "incorrect", "not_attempted"]}, "reason": {"type": "string"}},
    "required": ["grade", "reason"],
    "additionalProperties": False,
}


def states_fact(llm: LLM, sentence: str) -> bool:
    resp = llm.complete(system=FACT_SYSTEM, messages=[UserMessage(sentence)], json_schema=FACT_SCHEMA, effort="low", max_tokens=500)
    try:
        return bool(json.loads(resp.text or "{}").get("states_fact"))
    except json.JSONDecodeError:
        return True


def grade_answer(llm: LLM, question: str, gold: str, report_text: str) -> dict[str, str]:
    prompt = f"Question: {question}\n\nCorrect answer: {gold}\n\nReport:\n{report_text}"
    resp = llm.complete(system=ANSWER_SYSTEM, messages=[UserMessage(prompt)], json_schema=ANSWER_SCHEMA, effort="medium", max_tokens=2000)
    try:
        data = json.loads(resp.text or "{}")
    except json.JSONDecodeError:
        data = {}
    return {"grade": data.get("grade", "not_attempted"), "reason": data.get("reason", "")}


def judge_report(judge_for, report: dict[str, Any], passages: dict[int, str], gold: str | None = None, workers: int = 8) -> dict[str, Any]:
    """Score one finished report: support of each citation, coverage, and the answer if a gold answer exists."""
    sentences = report["sentences"]
    cited = [s for s in sentences if s["kind"] == "fact"]

    def support(s: dict[str, Any]) -> str:
        return check_claim(judge_for("judge"), s["claim"], {pid: passages[pid] for pid in s["passage_ids"] if pid in passages}, effort="medium").verdict

    with ThreadPoolExecutor(max_workers=workers) as pool:
        verdicts = list(pool.map(support, cited))
        fact_flags = list(pool.map(lambda s: states_fact(judge_for("judge"), s["text"]), sentences))

    stating = [s for s, f in zip(sentences, fact_flags) if f]
    covered = [s for s in stating if s["kind"] == "fact" and s["passage_ids"]]
    result: dict[str, Any] = {
        "cited_sentences": len(cited),
        "judge_verdicts": verdicts,
        "checker_verdicts": [s.get("check", {}).get("verdict") for s in cited],
        "support_strict": [v == "supported" for v in verdicts],
        "support_lenient": [v in ("supported", "partial") for v in verdicts],
        "fact_sentences": len(stating),
        "coverage": [s["kind"] == "fact" and bool(s["passage_ids"]) for s in stating],
        "uncited_fact_sentences": [s["text"] for s in stating if s not in covered],
    }
    if gold:
        text = " ".join(s["text"] for s in sentences)
        result["answer"] = grade_answer(judge_for("judge"), report.get("question", ""), gold, text)
    return result
