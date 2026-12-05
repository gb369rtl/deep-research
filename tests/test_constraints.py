"""The constraint check: the question's requirements ("remote", "under $20") tested against every fact, after the citation check.

A model judges and must quote; code confirms the quote is in the sentence or a passage it cites, and that the constraint is
one of the person's. A violation it cannot confirm is a doubt and moves nothing; a confirmed one moves the sentence under Not confirmed.
"""

from __future__ import annotations

import json
import re

import httpx
import pytest
from scripted_roles import searcher_llm, supervisor_llm
from test_api import wait_for
from test_checking import oracle_checker
from web import LONG, Site, article

from deep_research.agents import supervisor as sup
from deep_research.agents.constraints import BATCH, SYSTEM, check_constraints
from deep_research.checking import apply_constraints
from deep_research.costs import RunStopped
from deep_research.fetch.fetcher import Fetcher
from deep_research.llm import ScriptedLLM, Turn
from deep_research.options import OptionsError, RunOptions, parse_options
from deep_research.search.providers import LocalSearch, SearchResult

CONSTRAINTS = ["remote", "under $20"]


def judge(violations):
    """A model that answers every call with `violations(prompt)`; the prompts it saw are kept."""
    seen = []

    def turn(req):
        assert req.system == SYSTEM
        seen.append(req.messages[0].text)
        return Turn(text=json.dumps({"violations": violations(req.messages[0].text)}))

    return (lambda: ScriptedLLM(turn)), seen


SENTENCES = [
    ("Acme Notes is a remote-first note app that costs 12 dollars a month.", {1: "Acme Notes is remote-first. Price: 12 dollars a month."}),
    ("Beta Desk is a standing desk that costs $45 a month.", {2: "Beta Desk standing desk, $45 a month, delivered to your office."}),
    ("Gamma Jobs lists on-site roles in Leeds.", {3: "Gamma Jobs lists roles at its Leeds office. Attendance on site is required."}),
]


def test_a_violation_is_confirmed_by_words_in_the_sentence_or_its_passages_and_a_doubt_moves_nothing():
    found = lambda prompt: [  # noqa: E731
        {"sentence": 1, "constraint": "under $20", "quote": "costs $45 a month", "reason": "It costs $45."},  # in the sentence
        {"sentence": 2, "constraint": "REMOTE", "quote": "Attendance on site is required", "reason": "The role is on site."},  # in its passage, other case
        {"sentence": 0, "constraint": "remote", "quote": "a quote that is not anywhere", "reason": "Made up."},  # not confirmable
        {"sentence": 1, "constraint": "has a nice logo", "quote": "$45", "reason": "Not a constraint of the person's."},
        {"sentence": 9, "constraint": "remote", "quote": "x", "reason": "No such sentence."},
    ]
    llm, seen = judge(found)
    result = check_constraints(llm, CONSTRAINTS, SENTENCES)
    assert [(v.index, v.constraint, v.where) for v in result.violations] == [(1, "under $20", "sentence"), (2, "remote", "3")]
    assert [d["why"][:20] for d in result.doubts] == ["the words it quoted ", "it named a sentence "] + ["it named a sentence "]
    assert result.calls == 1 and len(result.usage) == 1 and not result.skipped
    assert "Constraints:\n- remote\n- under $20" in seen[0] and '1. "Beta Desk is a standing desk' in seen[0] and '<passage id="2">' in seen[0]


def test_sentences_are_tested_in_batches_and_numbered_across_them():
    sentences = [(f"Sentence number {i} is about something.", {i: f"Passage {i}."}) for i in range(BATCH * 2 + 3)]
    hit = lambda prompt: [{"sentence": n, "constraint": "remote", "quote": f"number {n}", "reason": "r"} for n in map(int, re.findall(r'^(\d+)\. "', prompt, re.M)) if n in (0, BATCH, BATCH * 2 + 2)]  # noqa: E731
    llm, seen = judge(hit)
    result = check_constraints(llm, ["remote"], sentences)
    assert len(seen) == 3 and [v.index for v in sorted(result.violations, key=lambda v: v.index)] == [0, BATCH, BATCH * 2 + 2]


def test_a_stop_or_the_cap_ends_the_pass_and_says_so_without_losing_what_was_found():
    calls = {"n": 0}

    def turn(req):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RunStopped("r")
        return Turn(text=json.dumps({"violations": []}))

    result = check_constraints(lambda: ScriptedLLM(turn), ["remote"], [(f"Sentence {i}.", {}) for i in range(BATCH * 2)], workers=1)
    assert result.calls == 1 and "stopped" in result.skipped and result.violations == []
    garbage = check_constraints(lambda: ScriptedLLM(lambda req: Turn(text="not json")), ["remote"], SENTENCES)
    assert garbage.violations == [] and garbage.doubts == [] and garbage.calls == 1

    def breaks(req):
        raise ValueError("the provider said no")

    failed = check_constraints(lambda: ScriptedLLM(breaks), ["remote"], SENTENCES)  # a failing call is a sentence in the receipt, not a failed run
    assert failed.violations == [] and failed.calls == 0 and "a model call failed (ValueError)" in failed.skipped


def test_the_stand_in_models_answer_the_constraint_pass_with_no_violation(store):
    from deep_research.checking import build_research_graph
    from deep_research.demo import standin_deps
    from deep_research.graph import resume, start

    deps = standin_deps(store)
    graph = build_research_graph(deps, review_plan=True)
    run_id, _ = start(graph, deps, "How is the northern population changing?", options=RunOptions())
    resume(graph, deps, run_id, None, RunOptions(constraints=("counted at twelve sites",), constraints_set=True))
    run = store.run(run_id)
    assert run["status"] == "done" and run["report"]["constraints"]["removed"] == 0 and run["report"]["constraints"]["tested"] > 0


def test_a_confirmed_violation_moves_the_sentence_under_not_confirmed_with_the_constraint_and_the_words():
    from deep_research.agents.constraints import ConstraintResult, Violation

    facts = [{"kind": "fact", "part": "body", "text": t, "claim": t, "passage_ids": list(p), "section": "S", "check": {"verdict": "supported"}} for t, p in SENTENCES]
    framing = {"kind": "framing", "part": "body", "text": "Intro.", "passage_ids": []}
    draft = {"sentences": [framing, *facts], "could_not_confirm": [{"text": "Earlier.", "claim": "Earlier.", "passage_ids": [9], "why": "x"}]}
    tested = [1, 2, 3]  # the draft's positions of the sentences that were tested, in order
    result = ConstraintResult(violations=[Violation(1, "under $20", "costs $45 a month", "It costs $45.", "sentence")], doubts=[{"index": 2}], calls=1)
    out, rule = apply_constraints(draft, tested, CONSTRAINTS, result)
    assert [s["text"] for s in out["sentences"]] == ["Intro.", SENTENCES[0][0], SENTENCES[2][0]]
    moved = out["could_not_confirm"][-1]
    assert moved["text"] == SENTENCES[1][0] and "conflicts with your constraint “under $20”" in moved["why"] and "costs $45 a month" in moved["why"] and "It costs $45 (the words" in moved["why"]
    assert out["could_not_confirm"][0]["text"] == "Earlier."
    assert rule == {"list": CONSTRAINTS, "tested": 3, "removed": 1, "doubts": 1, "calls": 1, "skipped": ""}


def test_the_supervisor_lists_the_questions_constraints_and_the_person_may_replace_them():
    def scope(constraints):
        body = {"restated": "Q", "tier": "simple", "clarifying_question": "", "contested": False, "against": "A"} | ({} if constraints is None else {"constraints": constraints})
        return sup.scope(ScriptedLLM(lambda req: Turn(text=json.dumps(body))), "Q")

    assert scope(["remote", " under $20 ", "remote", ""]).constraints == ["remote", "under $20"] and scope(None).constraints == [] and scope([]).constraints == []
    assert scope(["x" * 500, *[f"c{i}" for i in range(20)]]).constraints[0] == "x" * 200 and len(scope([f"c{i}" for i in range(20)]).constraints) == 8
    assert "constraints" in sup.SCOPE_SCHEMA["properties"] and "constraint" in sup.SCOPE_SYSTEM.lower()
    held = RunOptions(constraints=("remote",))
    assert parse_options({}, judged=held).constraints == ("remote",) and not parse_options({}, judged=held).constraints_set  # the supervisor's stand
    own = parse_options({"constraints": "under $20\n\nremote, in the UK\nunder $20"}, judged=held)
    assert own.constraints == ("under $20", "remote, in the UK") and own.constraints_set  # a line each; commas stay inside one
    assert parse_options({"constraints": []}, judged=held).constraints == () and parse_options({"constraints": []}, judged=held).constraints_set
    assert RunOptions.from_dict(own.to_dict()) == own
    with pytest.raises(OptionsError, match="at most 8"):
        parse_options({"constraints": [f"c{i}" for i in range(9)]})
    with pytest.raises(OptionsError, match="under 200 characters"):
        parse_options({"constraints": ["x" * 201]})


# ---- a whole run ---------------------------------------------------------------------------------------------------


@pytest.fixture
def shop():
    site = Site({
        "/robots.txt": (404, "text/plain", b""),
        "/alpha": (200, "text/html", article("Notes apps: alpha", [LONG * 3, "Key fact about alpha for the northern population."])),
        "/beta": (200, "text/html", article("Notes apps: beta", [LONG * 3, "Key fact about beta for the northern population. It costs $45 a month."])),
    })
    docs = [SearchResult(site.url("/alpha"), "Notes apps: alpha", "Everything about alpha"), SearchResult(site.url("/beta"), "Notes apps: beta", "Everything about beta")]
    yield site, docs
    site.close()


def checker_with_constraints(violate, seen):
    """The claim check (as the oracle does it) and the constraint pass in one scripted checker, told apart by the prompt."""
    claims = oracle_checker()

    def turn(req):
        if req.system == SYSTEM:
            seen.append(req.messages[0].text)
            return Turn(text=json.dumps({"violations": violate(req.messages[0].text)}))
        return claims._fn(req)

    return ScriptedLLM(turn)


def whole_run(store, docs, constraints, violate, body=None, seen=None):
    from fastapi.testclient import TestClient
    from test_checking import planting_writer

    from deep_research.api import create_app
    from deep_research.graph import Deps
    from deep_research.service import ResearchService

    seen = seen if seen is not None else []
    plan = [f"What is known about {t}?" for t in ("alpha", "beta")]
    sup_llm = supervisor_llm(plan, constraints=constraints)
    roles = {"supervisor": lambda: sup_llm, "searcher": searcher_llm, "writer": planting_writer, "checker": lambda: checker_with_constraints(violate, seen)}
    deps = Deps(llm_for=lambda r: roles[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)
    service = ResearchService(deps)
    http = TestClient(create_app(service))
    run_id = service.start("Which notes app is remote-first and under $20 a month?")
    wait_for(http, run_id, {"awaiting_plan"})
    page = http.get(f"/runs/{run_id}").text
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": plan} | (body or {})).status_code == 200
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed"}) == "done"
    return http, run_id, page, seen


def test_a_run_moves_a_sentence_that_breaks_a_constraint_and_says_what_it_tested(store, shop):
    site, docs = shop
    violate = lambda prompt: [{"sentence": n, "constraint": "under $20", "quote": "It costs $45 a month.", "reason": "$45 is over $20."} for n in map(int, re.findall(r'^(\d+)\. "Key fact about beta', prompt, re.M))]  # noqa: E731
    http, run_id, plan_page, seen = whole_run(store, docs, ["remote", "under $20"], violate)
    # The plan offered the supervisor's constraints to edit, and said what testing them costs.
    assert re.search(r'<textarea id="constraints"[^>]*>remote\nunder \$20</textarea>', plan_page) and "about one checker call for every eight sentences" in plan_page
    report = store.run(run_id)["report"]
    texts = [s["text"] for s in report["sentences"]]
    assert "Key fact about alpha for the northern population." in texts and not any("beta" in t for t in texts)
    # (The scripted writer's planted sentence, once repaired, repeats one of the facts: how many copies of the beta fact there are depends on the order of its passages.)
    moved = [c for c in report["could_not_confirm"] if "beta" in c["text"]]
    assert moved and all("conflicts with your constraint “under $20”" in c["why"] and "It costs $45 a month." in c["why"] and c["by_rule"] for c in moved)
    assert report["constraints"]["list"] == ["remote", "under $20"] and report["constraints"]["removed"] == len(moved) and report["constraints"]["doubts"] == 0
    assert report["constraints"]["tested"] == len(texts) + len(moved) and report["constraints"]["skipped"] == ""
    full = http.get(f"/runs/{run_id}").text
    errata = full.split('id="errata"', 1)[1].split('id="sources"', 1)[0]
    assert "Taken out by code because of a rule you set" in errata and "conflicts with your constraint “under $20”" in errata and "Found, but the cited passage did not support it" in errata
    assert "stated" not in errata.split("Taken out by code", 1)[1].split("</ul>", 1)[0]  # the reason shown is the rule's, not the checker's "supported" reason
    page = full.split('id="receipt"', 1)[1]
    assert "Tested against: remote; under $20" in page and f"{len(moved)} moved under Not confirmed" in page
    md = http.get(f"/runs/{run_id}/report.md").text
    assert "- Constraints: tested against remote; under $20" in md and "conflicts with your constraint" in md
    assert seen and all(("Constraints:\n- remote\n- under $20" in p) for p in seen)
    assert store.run(run_id)["usage"]["checker"]["input_tokens"] > 0  # the pass is metered with the rest of the checker's calls


def test_no_constraints_means_no_extra_model_call_and_the_person_can_clear_the_supervisors(store, shop):
    site, docs = shop
    none = lambda prompt: pytest.fail("the constraint pass ran with no constraints")  # noqa: E731
    _, run_id, _, seen = whole_run(store, docs, None, none)
    assert not seen and store.run(run_id)["report"]["constraints"] is None
    cleared = []
    _, run_id2, _, _ = whole_run(store, docs, ["remote"], lambda p: cleared.append(1) or [], body={"constraints": []})
    assert not cleared and store.run(run_id2)["report"]["constraints"] is None


def test_a_doubt_the_model_cannot_quote_keeps_the_sentence_and_is_counted(store, shop):
    site, docs = shop
    unprovable = lambda prompt: [{"sentence": 0, "constraint": "remote", "quote": "no such words anywhere", "reason": "Seems on site."}]  # noqa: E731
    _, run_id, _, _ = whole_run(store, docs, ["remote"], unprovable)
    report = store.run(run_id)["report"]
    assert report["constraints"]["removed"] == 0 and report["constraints"]["doubts"] >= 1
    assert any("alpha" in s["text"] for s in report["sentences"]) and any("beta" in s["text"] for s in report["sentences"])
