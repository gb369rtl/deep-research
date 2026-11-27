"""Honest configuration: the page says what the server researches with, and what to set when a key is missing."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from scripted_roles import searcher_llm, supervisor_llm
from test_checking import oracle_checker, planting_writer
from test_graph import TOPICS, corpus  # noqa: F401  (fixture)

from deep_research import cli
from deep_research.api import create_app
from deep_research.config import Config, any_key_set, demo_config, live_config, roles_from
from deep_research.explain import explain
from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps, Roles
from deep_research.search.providers import LocalSearch
from deep_research.service import ResearchService

ALL_KEYS = ["TAVILY_API_KEY", "EXA_API_KEY", "BRAVE_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY"]


@pytest.fixture
def no_keys(monkeypatch):
    for var in ALL_KEYS + ["DEEP_RESEARCH_SEARCH"]:
        monkeypatch.delenv(var, raising=False)


def scripted_deps(store, docs) -> Deps:
    sup = supervisor_llm([f"What is known about {t}?" for t in TOPICS[:2]])
    roles = {"supervisor": lambda: sup, "searcher": searcher_llm, "writer": planting_writer, "checker": oracle_checker}
    return Deps(llm_for=lambda r: roles[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)


def app_with(store, corpus, config: Config) -> TestClient:  # noqa: F811
    return TestClient(create_app(ResearchService(scripted_deps(store, corpus[1]), config=config)))


def test_missing_keys_are_named_as_variables_to_set():
    cfg = live_config(Roles(), env={})
    assert not cfg.ready
    assert cfg.problems[0].startswith("Set TAVILY_API_KEY to search with Tavily")
    assert cfg.problems[1] == "Set ANTHROPIC_API_KEY: the supervisor, searchers, writer and checker use Anthropic models."


def test_each_provider_names_its_own_variable():
    roles = Roles(checker="openai:gpt-test", writer="gemini:gemini-test")
    cfg = live_config(roles, env={"DEEP_RESEARCH_SEARCH": "brave", "BRAVE_API_KEY": "x", "ANTHROPIC_API_KEY": "y"})
    assert cfg.problems == (
        "Set GEMINI_API_KEY (or GOOGLE_API_KEY): the writer uses Gemini models.",
        "Set OPENAI_API_KEY: the checker uses OpenAI models.",
    )
    assert live_config(Roles(), env={"DEEP_RESEARCH_SEARCH": "bing"}).problems[0].startswith("DEEP_RESEARCH_SEARCH is set to “bing”")
    assert "not in the form provider:model" in live_config(Roles(supervisor="opus"), env={}).problems[1]


def test_configured_server_is_ready_and_never_shows_a_key():
    env = {"DEEP_RESEARCH_SEARCH": "exa", "EXA_API_KEY": "exa-secret-123", "ANTHROPIC_API_KEY": "sk-ant-secret-456"}
    cfg = live_config(Roles(), env=env)
    assert cfg.ready and cfg.search == "exa"
    assert {r.role: r.spec for r in cfg.roles} == {
        "supervisor": "anthropic:claude-opus-5-5", "searcher": "anthropic:claude-opus-5-5",
        "writer": "anthropic:claude-opus-5-5", "checker": "anthropic:claude-haiku-5-5",
    }
    dumped = json.dumps(cfg.public())
    assert "secret" not in dumped


def test_roles_come_from_flags_then_environment():
    env = {"DEEP_RESEARCH_CHECKER": "openai:gpt-test", "DEEP_RESEARCH_WRITER": "gemini:g"}
    r = roles_from({"writer": "openrouter:x/y"}, env=env)
    assert (r.supervisor, r.writer, r.checker) == ("anthropic:claude-opus-5-5", "openrouter:x/y", "openai:gpt-test")
    assert not any_key_set({}) and any_key_set({"BRAVE_API_KEY": "k"})


def test_errors_become_sentences():
    req = httpx.Request("POST", "https://api.tavily.com/search")
    refused = httpx.HTTPStatusError("401", request=req, response=httpx.Response(401, request=req))
    assert explain(refused) == "Tavily refused the key in TAVILY_API_KEY (HTTP 401). Check the key, then start a new run."
    no_key = TypeError('"Could not resolve authentication method. Expected one of api_key, auth_token"')
    assert explain(no_key).startswith("Set ANTHROPIC_API_KEY")
    assert explain(RuntimeError("Set EXA_API_KEY to search with this provider.")) == "Set EXA_API_KEY to search with this provider."
    assert "unexpected error while searching" in explain(KeyError("x"), "searching")


def test_the_form_says_what_to_set_and_will_not_start(store, corpus, no_keys):  # noqa: F811
    http = app_with(store, corpus, live_config(Roles(), env={}))
    page = http.get("/").text
    assert "Not ready to research yet" in page and "Set <code>TAVILY_API_KEY</code> to search" in page and "Set <code>ANTHROPIC_API_KEY</code>:" in page
    assert "<button type=\"submit\" disabled>" in page
    resp = http.post("/runs", data={"question": "Will this run?"}, follow_redirects=False)
    assert resp.status_code == 503 and "Set <code>TAVILY_API_KEY</code>" in resp.text and "Will this run?" in resp.text
    assert store.runs() == []


def test_the_form_names_the_search_provider_and_models(store, corpus):  # noqa: F811
    cfg = live_config(Roles(checker="openai:gpt-test"), env={"TAVILY_API_KEY": "t", "ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "o"})
    page = app_with(store, corpus, cfg).get("/").text
    assert "This server researches with" in page and "Tavily" in page
    assert "claude-opus-5-5 <span class=\"meta\">(anthropic)</span>" in page and "gpt-test <span class=\"meta\">(openai)</span>" in page
    assert "Demo:" not in page


def test_the_demo_says_it_is_invented_and_scripted(store, corpus):  # noqa: F811
    http = app_with(store, corpus, demo_config("No model or search key was set."))
    page = http.get("/").text
    assert "Demo: invented corpus, scripted models" in page and "An invented corpus" in page and "Scripted for every role" in page
    assert "No model or search key was set." in page


def test_healthz_reports_mode_and_database(store, corpus):  # noqa: F811
    body = app_with(store, corpus, demo_config()).get("/healthz").json()
    assert body["status"] == "ok" and body["database"] == "ok" and body["mode"] == "demo" and body["ready"] is True
    assert body["models"]["checker"] == "scripted:demo-checker"


def test_a_failed_run_shows_a_sentence_not_a_traceback(store, corpus):  # noqa: F811
    class RefusingSearch(LocalSearch):
        def search(self, query, max_results=8):
            req = httpx.Request("POST", "https://api.tavily.com/search")
            httpx.Response(401, request=req).raise_for_status()

    deps = scripted_deps(store, corpus[1])
    deps.search = RefusingSearch([])
    service = ResearchService(deps)
    http = TestClient(create_app(service))
    run_id = service.start("Does a refused key fail kindly?")
    service.wait(run_id)
    service.approve(run_id, ["What is known about predators?"])
    service.wait(run_id)
    run = http.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "failed"
    page = http.get(f"/runs/{run_id}").text
    assert "<strong>Failed while searching.</strong> Tavily refused the key in TAVILY_API_KEY (HTTP 401)." in page
    assert "Traceback" not in page and "HTTPStatusError" in page.split("Technical detail", 1)[1]


def test_ask_says_what_to_set_instead_of_failing(no_keys, capsys):
    assert cli.main(["ask", "anything", "--yes"]) == 2
    err = capsys.readouterr().err
    assert "Not ready to research" in err and "Set TAVILY_API_KEY" in err and "Traceback" not in err
