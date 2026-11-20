"""Stage 5: the checker and the repair loop. False sentences planted in the draft are caught and removed.

The checker here is a deterministic stand-in (a claim is supported when its words
appear in a cited passage), so the loop's behaviour is tested exactly; how well a
real model checks is measured separately against labelled pairs.
"""

from __future__ import annotations

import json
import re

import httpx
import pytest
from scripted_roles import searcher_llm, supervisor_llm
from test_graph import TOPICS, corpus  # noqa: F401  (fixture)

from deep_research.agents.checker import locate_quote
from deep_research.checking import build_research_graph
from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps, start
from deep_research.llm import ScriptedLLM, Turn
from deep_research.search.providers import LocalSearch

FACT = re.compile(r"Key fact about ([a-z ]+) for the northern population\.")
PLANTED_FIXABLE = "The northern population doubled in a year."
PLANTED_STUBBORN = "Predators were removed from all twelve sites."


def oracle_checker() -> ScriptedLLM:
    def turn(req):
        text = req.messages[0].text
        claim = text.split("Claim: ", 1)[1].split("\n\nPassages:", 1)[0].strip()
        passages = text.split("\n\nPassages:", 1)[1]
        found = claim.rstrip(".") in passages
        return Turn(text=json.dumps({"verdict": "supported" if found else "unsupported", "quote": claim.rstrip(".") if found else "", "reason": "stated" if found else "not stated"}))

    return ScriptedLLM(turn)


def planting_writer() -> ScriptedLLM:
    """Writes the true facts it finds in the passages, plus two planted false ones; repairs one of them."""

    def turn(req):
        text = req.messages[0].text
        if req.system.startswith("Some sentences of a research report failed"):
            repairs = []
            for index, sentence in re.findall(r'^(\d+)\. "(.+?)" cites', text, re.M):
                if sentence == PLANTED_FIXABLE:
                    pid, topic = next((int(p), t) for p, t in re.findall(r'<passage id="(\d+)">\n.*?Key fact about ([a-z ]+) for', text, re.S))
                    fixed = f"Key fact about {topic} for the northern population."
                    repairs.append({"index": int(index), "action": "rewrite", "text": fixed, "claim": fixed, "passage_ids": [pid]})
                else:  # stays wrong: rewritten but still unsupported
                    repairs.append({"index": int(index), "action": "rewrite", "text": sentence, "claim": sentence, "passage_ids": [1]})
            return Turn(text=json.dumps({"repairs": repairs}))
        sentences = []
        for pid, topic in re.findall(r'<passage id="(\d+)"[^>]*>\n.*?Key fact about ([a-z ]+) for', text, re.S):
            s = f"Key fact about {topic} for the northern population."
            sentences.append({"text": s, "kind": "fact", "claim": s, "passage_ids": [int(pid)]})
        any_pid = sentences[0]["passage_ids"]
        sentences += [
            {"text": PLANTED_FIXABLE, "kind": "fact", "claim": PLANTED_FIXABLE, "passage_ids": any_pid},
            {"text": PLANTED_STUBBORN, "kind": "fact", "claim": PLANTED_STUBBORN, "passage_ids": any_pid},
        ]
        return Turn(text=json.dumps({"title": "Report", "sections": [{"heading": "Findings", "sentences": sentences}], "disagreements": [], "not_found": []}))

    return ScriptedLLM(turn)


@pytest.fixture
def research(store, corpus):  # noqa: F811
    _, docs = corpus
    plan = [f"What is known about {t}?" for t in TOPICS[:3]]
    sup = supervisor_llm(plan)
    roles = {"supervisor": lambda: sup, "searcher": searcher_llm, "writer": planting_writer, "checker": oracle_checker}
    deps = Deps(
        llm_for=lambda role: roles[role](),
        search=LocalSearch(docs),
        fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0),
        store=store,
    )
    return deps


def test_planted_false_sentences_are_caught_and_removed(research, store):
    graph = build_research_graph(research, review_plan=False, rounds=2)
    run_id, _ = start(graph, research, "How is the northern population changing?")
    report = store.run(run_id)["report"]

    texts = [s["text"] for s in report["sentences"]]
    assert PLANTED_STUBBORN not in texts and PLANTED_FIXABLE not in texts
    assert [c["text"] for c in report["could_not_confirm"]] == [PLANTED_STUBBORN]
    assert report["could_not_confirm"][0]["why"] == "not supported after 2 repair rounds"
    assert all(s["check"]["verdict"] == "supported" for s in report["sentences"])
    assert all(s["check"]["quote_found"] for s in report["sentences"])

    check = report["check"]
    assert check["first_round"]["facts"] == 5 and check["first_round"]["unsupported"] == 2
    assert check["first_round"]["support_rate_strict"] == pytest.approx(0.6)
    assert check["released"]["support_rate_strict"] == 1.0 and check["released"]["facts"] == 4

    rounds = [(c["round"], c["verdict"]) for c in store.claims(run_id) if c["sentence"] == PLANTED_STUBBORN]
    assert rounds == [(0, "unsupported"), (1, "unsupported"), (2, "unsupported")]
    run = store.run(run_id)
    assert run["status"] == "done" and set(run["usage"]) == {"supervisor", "searcher", "writer", "checker"}


def test_quote_location_ignores_case_and_spacing():
    passages = {7: "Counts rose\n eleven  percent between the two surveys.", 8: "Other text."}
    pid, start, end = locate_quote("counts rose eleven percent", passages)
    assert pid == 7 and passages[7][start:end] == "Counts rose\n eleven  percent"
    assert locate_quote("not there", passages) == (None, None, None)
    assert locate_quote("", passages) == (None, None, None)
