"""The supervisor: scope the question, plan sub-questions, and check coverage once after the first wave."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from ..llm import LLM, Usage, UserMessage
from ..options import MAX_CONSTRAINT_CHARS, MAX_CONSTRAINTS
from .searcher import SearchBudget


@dataclass(frozen=True)
class Tier:
    name: str
    sub_questions: tuple[int, int]
    budget: SearchBudget


# Effort scales with the question instead of a fixed budget for everything.
TIERS = {
    "simple": Tier("simple", (3, 3), SearchBudget(searches=3, pages=4, turns=10)),
    "comparative": Tier("comparative", (4, 5), SearchBudget(searches=4, pages=6, turns=14)),
    "complex": Tier("complex", (5, 7), SearchBudget(searches=5, pages=8, turns=18)),
}
MAX_FOLLOW_UPS = 3

SCOPE_SYSTEM = """\
You plan research. Restate the user's question precisely, then decide how much research it needs:
- simple: one fact or a short answer with a clear source
- comparative: comparing a few things, or one topic from a few angles
- complex: many parts, conflicting evidence, or a judgement across many sources
If the question is ambiguous in a way that would change the research, write one clarifying question; otherwise leave it empty.

Decide whether the question is contested: informed sources disagree on the answer, or it asks for a judgement on a disputed matter (policy, health, economic or social effects, safety, "is X good or bad", "does X work"). A plain factual lookup is not contested.
Whatever you decide, write one sub-question that would find the strongest evidence against the most likely answer, specific enough for a searcher to act on. If the question is contested, that sub-question is searched too.

List the constraints the question states: requirements an answer must meet, as short phrases in the question's own words ("remote", "under $20", "available in the UK", "published this year"). A constraint is a condition on the answer, not the topic and not a preference. Leave the list empty when the question states none."""

SCOPE_SCHEMA = {
    "type": "object",
    "properties": {
        "restated": {"type": "string"},
        "tier": {"type": "string", "enum": list(TIERS)},
        "clarifying_question": {"type": "string"},
        "contested": {"type": "boolean"},
        "against": {"type": "string"},
        "constraints": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["restated", "tier", "clarifying_question", "contested", "against", "constraints"],
    "additionalProperties": False,
}

PLAN_SYSTEM = """\
You split a research question into sub-questions, one per searcher. Each sub-question must be answerable from public web pages, must not overlap the others, and together they must cover the question. Write {low} to {high} sub-questions."""

PLAN_SCHEMA = {
    "type": "object",
    "properties": {"sub_questions": {"type": "array", "items": {"type": "string"}}},
    "required": ["sub_questions"],
    "additionalProperties": False,
}

GAP_SYSTEM = """\
You check whether the research so far covers the question. You see the plan, the findings (claims only) and the gaps the searchers reported. If something the question needs is missing, write up to {n} new sub-questions that would find it. If coverage is good enough, return an empty list. Do not repeat sub-questions already searched."""


@dataclass
class Scope:
    restated: str
    tier: str
    clarifying_question: str
    usage: Usage
    contested: bool = False  # informed sources disagree on the answer
    against: str = ""  # a sub-question that looks for the strongest evidence against the likely answer
    constraints: list[str] = field(default_factory=list)  # what the question requires of an answer ("remote", "under $20")


def default_against(question: str) -> str:
    return f"What is the strongest evidence against the most likely answer to: {question.strip().rstrip('?')}?"


def scope(llm: LLM, question: str, effort: str | None = "medium") -> Scope:
    resp = llm.complete(system=SCOPE_SYSTEM, messages=[UserMessage(question)], json_schema=SCOPE_SCHEMA, effort=effort)
    data = json.loads(resp.text or "{}")
    tier = data.get("tier") if data.get("tier") in TIERS else "comparative"
    restated = str(data.get("restated") or question)
    against = str(data.get("against") or "").strip() or default_against(restated)
    raw = data.get("constraints")
    constraints = list(dict.fromkeys(" ".join(str(c).split())[:MAX_CONSTRAINT_CHARS] for c in raw if str(c).strip()))[:MAX_CONSTRAINTS] if isinstance(raw, list) else []
    return Scope(restated, tier, str(data.get("clarifying_question") or ""), resp.usage, data.get("contested") is True, against, constraints)


def plan(llm: LLM, question: str, tier: str, effort: str | None = "medium") -> tuple[list[str], Usage]:
    low, high = TIERS[tier].sub_questions
    resp = llm.complete(
        system=PLAN_SYSTEM.format(low=low, high=high), messages=[UserMessage(question)], json_schema=PLAN_SCHEMA, effort=effort
    )
    subs = [s.strip() for s in json.loads(resp.text or "{}").get("sub_questions", []) if str(s).strip()]
    return clamp_plan(subs, low, high, question), resp.usage


def clamp_plan(subs: list[str], low: int, high: int, question: str) -> list[str]:
    subs = list(dict.fromkeys(subs))[:high]
    if not subs:
        subs = [question]
    return subs


def gap_check(llm: LLM, question: str, plan_: list[str], reports: list[dict[str, Any]], effort: str | None = "medium") -> tuple[list[str], Usage]:
    claims = [f["claim"] for r in reports for f in r["findings"]]
    gaps = [g for r in reports for g in r["gaps"]]
    prompt = (
        f"Question: {question}\n\nPlan:\n" + "\n".join(f"- {q}" for q in plan_)
        + "\n\nFindings so far:\n" + ("\n".join(f"- {c}" for c in claims) or "- none")
        + "\n\nGaps the searchers reported:\n" + ("\n".join(f"- {g}" for g in gaps) or "- none")
    )
    resp = llm.complete(
        system=GAP_SYSTEM.format(n=MAX_FOLLOW_UPS), messages=[UserMessage(prompt)], json_schema=PLAN_SCHEMA, effort=effort
    )
    follow = [s.strip() for s in json.loads(resp.text or "{}").get("sub_questions", []) if str(s).strip() and s.strip() not in plan_]
    return follow[:MAX_FOLLOW_UPS], resp.usage
