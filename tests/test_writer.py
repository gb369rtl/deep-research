"""Stage 3: the writer, limited to passage numbers. Every citation in a report resolves to a stored passage."""

from __future__ import annotations

import json
import re

import httpx

from deep_research.agents.writer import REPORT_SCHEMA, to_markdown, validate, write_report
from deep_research.fetch.fetcher import Fetcher
from deep_research.llm import ScriptedLLM, Turn


def seeded(store, sites):
    store.create_run("run-w", "How did the northern population change?", {})
    fetcher = Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0)
    survey = store.save_page(fetcher.fetch(sites["a"].url("/survey")), run_id="run-w")
    pdf = store.save_page(fetcher.fetch(sites["a"].url("/report.pdf")), run_id="run-w")
    findings = [
        {"claim": "Counts were taken at twelve sites each spring.", "passage_ids": survey.passage_ids[:1]},
        {"claim": "Counts rose eleven percent between the last two surveys.", "passage_ids": pdf.passage_ids},
    ]
    return survey, pdf, findings


def test_every_citation_resolves_to_a_stored_passage(store, sites):
    survey, pdf, findings = seeded(store, sites)
    answer = {
        "title": "The northern population, 2023 to 2025",
        "sections": [
            {
                "heading": "What the surveys show",
                "sentences": [
                    {"text": "Two sources describe the trend.", "kind": "framing", "claim": "", "passage_ids": []},
                    {"text": "Counts are taken at twelve sites each spring.", "kind": "fact", "claim": "The northern survey counts at twelve sites each spring.", "passage_ids": [survey.passage_ids[0]]},
                    {"text": "Counts rose eleven percent.", "kind": "fact", "claim": "Northern counts rose 11% between the two most recent spring surveys.", "passage_ids": [pdf.passage_ids[0], 987654]},
                    {"text": "The species is the most common bird in the region.", "kind": "fact", "claim": "x", "passage_ids": [987654]},
                    {"text": "Numbers are expected to keep rising.", "kind": "fact", "claim": "x", "passage_ids": []},
                ],
            }
        ],
        "disagreements": [],
        "not_found": ["Counts before 2023."],
    }
    llm = ScriptedLLM([Turn(text=json.dumps(answer))])
    draft = write_report(llm=llm, store=store, question="How did the northern population change?", plan=["What do the counts show?"], findings=findings)

    request = llm.requests[0]
    assert request.json_schema == REPORT_SCHEMA
    prompt = request.messages[0].text
    assert f'<passage id="{survey.passage_ids[0]}"' in prompt and "twelve sites" in prompt

    stored = store.run_passage_ids("run-w")
    cited = [pid for s in draft.facts for pid in s.passage_ids]
    assert cited and set(cited) <= stored  # every citation resolves to a stored passage
    assert len(draft.facts) == 2 and [d["text"] for d in draft.dropped] == [
        "The species is the most common bird in the region.",
        "Numbers are expected to keep rising.",
    ]
    assert draft.facts[1].passage_ids == [pdf.passage_ids[0]]  # the invented id was removed

    md = to_markdown(draft, store.passages(cited))
    numbers = [int(n) for n in re.findall(r"\[(\d+)\]", md)]
    sources = re.findall(r"^(\d+)\. .* \(passage (\d+), fetched \d{4}-\d{2}-\d{2}\)$", md, re.M)
    assert set(numbers) == {int(n) for n, _ in sources}
    assert {int(pid) for _, pid in sources} == set(cited)
    assert "Searched, not found: Counts before 2023." in md


def test_disagreements_need_two_cited_sides():
    raw = {
        "title": "t",
        "sections": [],
        "not_found": [],
        "disagreements": [
            {"topic": "trend", "positions": [{"claim": "up", "passage_ids": [1]}, {"claim": "down", "passage_ids": [2]}]},
            {"topic": "one-sided", "positions": [{"claim": "up", "passage_ids": [1]}, {"claim": "down", "passage_ids": [99]}]},
        ],
    }
    draft = validate(raw, {1, 2})
    assert [d["topic"] for d in draft.disagreements] == ["trend"]
