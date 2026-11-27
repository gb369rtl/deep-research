"""One-sided answers: when a question is contested, the plan gets a search for evidence against, and the report a section for it."""

from __future__ import annotations

import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient
from scripted_roles import searcher_llm, supervisor_llm
from test_api import wait_for
from test_checking import oracle_checker
from test_graph import corpus  # noqa: F401  (fixture)

from deep_research.agents import supervisor as sup
from deep_research.api import create_app
from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps
from deep_research.llm import ScriptedLLM, Turn
from deep_research.options import OptionsError, RunOptions, parse_options
from deep_research.search.providers import LocalSearch
from deep_research.service import ResearchService

QUESTION = "Is the northern population declining?"
PLAN = ["What is known about breeding sites?"]


def against_writer() -> ScriptedLLM:
    """Writes one fact per passage; facts from the search for evidence against go under `against`."""

    def turn(req):
        text = req.messages[0].text
        if req.system.startswith("Some sentences of a research report failed"):
            return Turn(text=json.dumps({"repairs": []}))
        opposing = text.partition("Findings from the search for evidence against:")[2].split("\n\nThe passages:", 1)[0]
        against_ids = {int(i) for ids in re.findall(r"\(passages ([\d, ]+)\)", opposing) for i in ids.split(",")}
        body, against = [], []
        for pid, topic in re.findall(r'<passage id="(\d+)"[^>]*>\n.*?Key fact about ([a-z ]+) for', text, re.S):
            fact = f"Key fact about {topic} for the northern population."
            (against if int(pid) in against_ids else body).append({"text": fact, "kind": "fact", "claim": fact, "passage_ids": [int(pid)]})
        return Turn(text=json.dumps({"title": "Report", "sections": [{"heading": "Findings", "sentences": body}], "disagreements": [], "not_found": [], "against": against}))

    return ScriptedLLM(turn)


def server(store, docs, *, contested, against=""):
    sup_llm = supervisor_llm(PLAN, contested=contested, against=against)
    roles = {"supervisor": lambda: sup_llm, "searcher": searcher_llm, "writer": against_writer, "checker": oracle_checker}
    deps = Deps(llm_for=lambda r: roles[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)
    service = ResearchService(deps)
    return TestClient(create_app(service)), service


def run_to_end(http, service, body):
    run_id = service.start(QUESTION)
    wait_for(http, run_id, {"awaiting_plan"})
    plan_page = http.get(f"/runs/{run_id}").text
    assert http.post(f"/api/runs/{run_id}/plan", json=body).status_code == 200
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed"}) == "done"
    return run_id, plan_page, http.get(f"/api/runs/{run_id}").json()["report"]


def test_a_question_judged_contested_gets_a_search_and_a_section_against(store, corpus):  # noqa: F811
    http, service = server(store, corpus[1], contested=True, against="What is known about predators?")
    run_id, plan_page, report = run_to_end(http, service, {"plan": PLAN})

    assert '<input type="checkbox" id="contested" checked>' in plan_page and "The supervisor judged this question contested" in plan_page
    assert 'value="What is known about predators?"' in plan_page
    assert [(s["sub_question"], s["against"]) for s in report["searchers"]] == [(PLAN[0], False), ("What is known about predators?", True)]
    assert report["contested"] and report["contested_by"] == "supervisor"
    against = [s for s in report["sentences"] if s["part"] == "against"]
    assert [s["text"] for s in against] == ["Key fact about predators for the northern population."]
    assert against[0]["check"]["verdict"] == "supported"  # checked like every other sentence

    page = http.get(f"/runs/{run_id}").text
    section = page.split('id="against"', 1)[1].split("</section>", 1)[0]
    assert "The supervisor judged this question contested" in section and "Key fact about predators" in section
    assert re.search(r'aria-label="Show passage \d+">\d+</button><span class="kind"', section)
    assert '<a href="#against">Evidence against</a>' in page
    body = page.split('id="sec-1"', 1)[1].split("</section>", 1)[0]
    assert "predators" not in body  # the evidence against is not mixed into the findings
    md = http.get(f"/runs/{run_id}/report.md").text
    assert "## Evidence against" in md and re.search(r"Key fact about predators for the northern population\.\[\d+\]", md)


def test_a_question_marked_contested_by_the_person_says_when_nothing_was_found(store, corpus):  # noqa: F811
    http, service = server(store, corpus[1], contested=False, against="What is known about predators?")
    run_id, plan_page, report = run_to_end(http, service, {"plan": PLAN, "contested": True, "against": "Is there anything at all against zzzz?"})

    assert '<input type="checkbox" id="contested">' in plan_page and "The supervisor did not judge this question contested" in plan_page
    assert report["contested"] and report["contested_by"] == "you" and report["against_question"] == "Is there anything at all against zzzz?"
    assert not [s for s in report["sentences"] if s["part"] == "against"]
    section = http.get(f"/runs/{run_id}").text.split('id="against"', 1)[1].split("</section>", 1)[0]
    assert "You marked this question contested" in section
    assert "Nothing found argues against the main finding" in section and "The searcher reported: Is there anything at all against zzzz?" in section
    assert "Nothing found argues against the main finding" in http.get(f"/runs/{run_id}/report.md").text


def test_the_person_can_turn_the_search_against_off(store, corpus):  # noqa: F811
    http, service = server(store, corpus[1], contested=True, against="What is known about predators?")
    run_id, _, report = run_to_end(http, service, {"plan": PLAN, "contested": False})
    assert [s["against"] for s in report["searchers"]] == [False] and not report["contested"]
    assert 'id="against"' not in http.get(f"/runs/{run_id}").text
    assert http.get(f"/api/runs/{run_id}").json()["options"]["judged"] is True  # the judgement stays on record


def test_contested_choices_are_checked():
    judged = RunOptions(judged=True, against="What argues against it?")
    assert parse_options({}, judged=judged).is_contested  # no choice: the supervisor's judgement
    assert not parse_options({"contested": False}, judged=judged).is_contested
    assert parse_options({"contested": True, "against": "  Who disagrees?  "}).against == "Who disagrees?"
    assert parse_options({"contested": True}, judged=judged).against == "What argues against it?"
    with pytest.raises(OptionsError, match="true or false"):
        parse_options({"contested": "yes"})
    scope = sup.scope(ScriptedLLM([Turn(text=json.dumps({"restated": "Does X work?", "tier": "simple", "clarifying_question": "", "contested": True, "against": ""}))]), "Does X work?")
    assert scope.contested and scope.against == "What is the strongest evidence against the most likely answer to: Does X work?"
