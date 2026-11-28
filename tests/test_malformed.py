"""What a real run hit on 2026-11-28: a searcher sent its findings as plain strings.

Claude Haiku 5.5, as a searcher, called `finish` with findings that were not
objects with a claim and passage numbers. The searcher crashed on them, and
`ask` let the exception out: the run stayed "searching" with no cost recorded.
Now a malformed finding is rejected, and any unexpected error ends the run as
failed, with a sentence and what it cost.
"""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
from scripted_roles import searcher_llm, supervisor_llm
from test_checking import oracle_checker, planting_writer
from test_config import ALL_KEYS
from test_costs import Costed
from test_graph import TOPICS, corpus  # noqa: F401  (fixture)

from deep_research import cli
from deep_research import service as service_module
from deep_research.agents.searcher import Searcher
from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps
from deep_research.llm import ScriptedLLM, Turn
from deep_research.search.providers import LocalSearch

QUESTION = "How is the northern population changing?"
PLAN = [f"What is known about {t}?" for t in TOPICS[:2]]


def plain_strings(turn: Turn) -> Turn:
    """The searcher's `finish` call, with each finding sent as a bare sentence instead of an object."""
    calls = [(name, args | {"findings": [f["claim"] for f in args["findings"]]}) if name == "finish" else (name, args) for name, args in turn.tool_calls]
    return replace(turn, tool_calls=calls)


def deps_with(store, docs, *, searcher=None, writer=None) -> Deps:
    """Stand-ins billed as Claude Opus 5.5 and Haiku 5.5; `searcher` and `writer` change what those roles return."""
    sup, search, write = supervisor_llm(PLAN, tier="comparative"), searcher_llm()._fn, planting_writer()._fn
    make = {
        "supervisor": lambda: Costed(sup._fn, model="claude-opus-5-5"),
        "searcher": lambda: Costed(searcher(search) if searcher else search, model="claude-haiku-5-5"),
        "writer": lambda: Costed(writer(write) if writer else write, model="claude-opus-5-5"),
        "checker": lambda: Costed(oracle_checker()._fn, model="claude-haiku-5-5"),
    }
    return Deps(llm_for=lambda r: make[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)


def ask(monkeypatch, deps, site):
    for var in ALL_KEYS + ["DEEP_RESEARCH_SEARCH"]:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "placeholder")  # never used: the stand-ins answer
    monkeypatch.setattr(service_module, "deps_from_env", lambda roles: deps)
    return cli.main(["ask", QUESTION, "--sources", site.url("/0"), site.url("/1"), "--spend-cap", "1.60", "--yes"])


def test_a_searcher_that_sends_plain_strings_does_not_crash_the_run(store, corpus, monkeypatch, capsys):  # noqa: F811
    # The crash as it happened: `ask --sources ... --yes`, and one searcher's findings were bare sentences.
    site, docs = corpus
    one_bad = {"done": False}

    def searcher(search):
        def turn(req):
            out = search(req)
            if any(name == "finish" for name, _ in out.tool_calls) and not one_bad["done"]:
                one_bad["done"] = True
                return plain_strings(out)
            return out

        return turn

    code = ask(monkeypatch, deps_with(store, docs, searcher=searcher), site)
    out, err = capsys.readouterr()
    assert code == 0, err
    [run] = store.runs()
    assert store.run(run["id"])["status"] == "done" and "Traceback" not in err
    # The bare sentences cite nothing, so they were rejected; the other searcher's finding was kept and written up.
    done = [e["data"] for e in store.events(run["id"]) if e["kind"] == "searcher_done"]
    assert sorted((d["findings"], d["rejected"]) for d in done) == [(0, 1), (1, 0)]
    assert out.startswith("# Report\n") and "Key fact about" in out


def test_findings_sent_as_one_json_string_are_read(store, corpus):  # noqa: F811
    site, docs = corpus
    calls = {"n": 0}

    def turn(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return Turn(tool_calls=[("fetch_page", {"url": site.url("/0")})])
        pid = int(req.messages[-1].results[0].content.split('<passage id="', 2)[1].split('"', 1)[0])
        findings = json.dumps([{"claim": "A claim with its passage.", "passage_ids": str(pid)}, "A bare sentence."])
        return Turn(tool_calls=[("finish", {"findings": findings, "gaps": "Nothing on winter range."})])

    store.create_run("run-m", QUESTION, {})
    searcher = Searcher(
        llm=ScriptedLLM(turn), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0),
        store=store, run_id="run-m", user_urls={site.url("/0")},
    )
    report = searcher.run(PLAN[0], QUESTION)
    assert [f["claim"] for f in report.findings] == ["A claim with its passage."]
    assert report.rejected == [{"claim": "A bare sentence.", "passage_ids": [], "reason": "not a claim with passage numbers"}]
    assert report.gaps == ["Nothing on winter range."]  # one sentence, not a list of its letters


def test_ask_records_an_unexpected_failure_with_its_cost(store, corpus, monkeypatch, capsys):  # noqa: F811
    site, docs = corpus

    def writer(write):
        def turn(req):
            raise RuntimeError("the writer broke")

        return turn

    code = ask(monkeypatch, deps_with(store, docs, writer=writer), site)
    _, err = capsys.readouterr()
    assert code == 1 and "Traceback" not in err
    [row] = store.runs()
    run = store.run(row["id"])
    assert run["status"] == "failed" and run["finished_at"] is not None
    assert run["error"] == "The run stopped on an unexpected error while writing. The technical detail below says what it was."
    assert run["cost_usd"] > 0 and set(run["usage"]) == {"supervisor", "searcher"}
    [failed] = [e["data"] for e in store.events(row["id"]) if e["kind"] == "failed"]
    assert failed == {"stage": "writing", "detail": "RuntimeError: the writer broke"}
    assert f"Run {row['id']} failed: The run stopped on an unexpected error while writing." in err and "RuntimeError: the writer broke" in err
