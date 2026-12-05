"""Scripted models for each role, so a whole research run can execute with no key.

Each is a pure function of the request, so it is safe to share across the
searcher threads that LangGraph runs in parallel.
"""

from __future__ import annotations

import json
import re

from deep_research.agents import supervisor as sup
from deep_research.llm import ScriptedLLM, ToolResultsMessage, Turn


def supervisor_llm(plan: list[str], follow_ups: list[str] | None = None, tier: str = "complex", contested: bool | None = None, against: str = "", constraints: list[str] | None = None) -> ScriptedLLM:
    """`contested` None leaves the judgement out of the answer, as an older model reply would."""

    def turn(req):
        if req.system == sup.SCOPE_SYSTEM:
            scope = {"restated": req.messages[0].text, "tier": tier, "clarifying_question": ""}
            if contested is not None:
                scope |= {"contested": contested, "against": against}
            if constraints is not None:
                scope |= {"constraints": constraints}
            return Turn(text=json.dumps(scope))
        if req.system.startswith("You split a research question"):
            return Turn(text=json.dumps({"sub_questions": plan}))
        return Turn(text=json.dumps({"sub_questions": follow_ups or []}))

    return ScriptedLLM(turn)


def searcher_llm() -> ScriptedLLM:
    """Searches its sub-question, opens the first result, and cites that page's last passage."""

    def turn(req):
        results = [m for m in req.messages if isinstance(m, ToolResultsMessage)]
        sub_q = req.messages[0].text.split("Your sub-question:", 1)[1].strip()
        if not results:
            return Turn(tool_calls=[("web_search", {"query": sub_q})])
        last = results[-1].results[0].content
        if len(results) == 1:
            urls = re.findall(r'url="([^"]+)"', last)
            if urls:
                return Turn(tool_calls=[("fetch_page", {"url": urls[0]})])
            return Turn(tool_calls=[("finish", {"findings": [], "gaps": [sub_q]})])
        ids = [int(x) for x in re.findall(r'<passage id="(\d+)">', last)]
        claim = f"Finding for: {sub_q}"
        return Turn(tool_calls=[("finish", {"findings": [{"claim": claim, "passage_ids": ids[-1:]}] if ids else [], "gaps": []})])

    return ScriptedLLM(turn)


def writer_llm() -> ScriptedLLM:
    """Writes one fact per finding, citing the finding's passages."""

    def turn(req):
        prompt = req.messages[0].text
        sentences = []
        for claim, ids in re.findall(r"^- (.+) \(passages ([\d, ]+)\)$", prompt, re.M):
            sentences.append({"text": claim + ".", "kind": "fact", "claim": claim + ".", "passage_ids": [int(i) for i in ids.split(",")]})
        return Turn(text=json.dumps({"title": "Report", "sections": [{"heading": "Findings", "sentences": sentences}], "disagreements": [], "not_found": []}))

    return ScriptedLLM(turn)
