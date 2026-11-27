"""Research only within sources the person chooses: site lists for a web run, or only the pages they list.

"My sources" needs no search key, so these runs use a configuration with a
model key (the scripted models) and no search key at all, and a search provider
that fails the test if anything calls it.
"""

from __future__ import annotations

import re

import httpx
import pytest
from fastapi.testclient import TestClient
from scripted_roles import searcher_llm, supervisor_llm
from test_api import wait_for
from test_checking import oracle_checker, planting_writer
from test_config import ALL_KEYS, app_with
from test_graph import TOPICS, corpus  # noqa: F401  (fixture)
from web import LONG, Site, article

from deep_research import cli
from deep_research.agents.searcher import Searcher, pick_passages
from deep_research.api import create_app
from deep_research.config import live_config
from deep_research.fetch.fetcher import Fetcher, FetchResult
from deep_research.graph import Deps, Roles
from deep_research.llm import ScriptedLLM, ToolResultsMessage, Turn
from deep_research.options import OptionsError, RunOptions, normalise_domain, on_domain, parse_options
from deep_research.search.providers import LocalSearch, SearchResult
from deep_research.service import ResearchService

SCRIPTED = Roles(supervisor="scripted:supervisor", searcher="scripted:searcher", writer="scripted:writer", checker="scripted:checker")


class NoWebSearch:
    """Stands in for a missing search key: any web search is a test failure."""

    name = "none"

    def __init__(self):
        self.calls = 0

    def search(self, query, max_results=8):
        self.calls += 1
        raise AssertionError("a run that reads only listed pages searched the web")


def test_site_names_and_lists_are_checked():
    assert normalise_domain("https://www.WHO.int/news/item") == "who.int"
    assert normalise_domain("*.gov.uk") == "gov.uk" and normalise_domain(".gov") == "gov"
    assert normalise_domain("not a site!") is None
    assert on_domain("news.who.int", "who.int") and on_domain("www.ons.gov.uk", "gov.uk")
    assert not on_domain("notwho.int", "who.int")

    opts = parse_options({"sources": {"allow": "who.int, gov", "deny": ["cdc.gov"]}})
    assert opts.allow == ("who.int", "gov") and opts.deny == ("cdc.gov",)
    assert opts.permits("https://www.who.int/a") and opts.permits("https://data.census.gov/b")
    assert not opts.permits("https://www.cdc.gov/c")  # a denied site loses even when a suffix allows it
    assert not opts.permits("https://example.com/d")
    assert RunOptions().permits("https://example.com/d")  # no lists: the whole web

    with pytest.raises(OptionsError, match="not site names"):
        parse_options({"sources": {"allow": ["who int!"]}})
    with pytest.raises(OptionsError, match="both allowed and denied: who.int"):
        parse_options({"sources": {"allow": ["who.int"], "deny": ["www.who.int"]}})
    with pytest.raises(OptionsError, match="List at least one page address"):
        parse_options({"sources": {"mode": "mine", "urls": []}})
    with pytest.raises(OptionsError, match="not web addresses: ftp://x"):
        parse_options({"sources": {"mode": "mine", "urls": ["https://a.example/1", "ftp://x"]}})
    with pytest.raises(OptionsError, match="no search key"):
        parse_options({"sources": {"mode": "web"}}, web_search=False)


def test_search_results_outside_the_chosen_sites_are_removed(store):
    store.create_run("run-p", "What does the WHO say?", {})
    docs = [
        SearchResult("https://www.who.int/fact-sheet", "WHO fact sheet on the northern population", "northern population"),
        SearchResult("https://blog.example.com/post", "A blog on the northern population", "northern population"),
        SearchResult("https://data.ons.gov.uk/table", "ONS table on the northern population", "northern population"),
    ]
    script = iter([
        Turn(tool_calls=[("web_search", {"query": "northern population"})]),
        Turn(tool_calls=[("fetch_page", {"url": "https://blog.example.com/post"})]),
        Turn(tool_calls=[("finish", {"findings": [], "gaps": []})]),
    ])
    llm = ScriptedLLM(script)
    policy = parse_options({"sources": {"allow": ["who.int", "gov.uk"]}})
    searcher = Searcher(llm=llm, search=LocalSearch(docs), fetcher=Fetcher(httpx.Client()), store=store, run_id="run-p", policy=policy)
    searcher.run("What is the trend?", "What does the WHO say?")

    shown = [m for m in llm.requests[1].messages if isinstance(m, ToolResultsMessage)][-1].results[0].content
    assert "who.int" in shown and "ons.gov.uk" in shown and "blog.example.com" not in shown
    refused = [m for m in llm.requests[2].messages if isinstance(m, ToolResultsMessage)][-1].results[0]
    assert refused.is_error and "Only addresses returned by web_search" in refused.content
    assert "This run reads only pages on these sites: who.int, gov.uk." in llm.requests[0].system
    [search] = [e for e in store.events("run-p") if e["kind"] == "search"]
    assert search["data"]["results"] == 2 and search["data"]["removed"] == 1


def test_a_page_that_redirects_outside_the_sources_is_not_read(store):
    class Redirecting:
        def fetch(self, url):
            return FetchResult(url, "https://tracker.example.net/landing", "ok", "text/html", "Elsewhere", LONG * 3)

    store.create_run("run-r", "q", {})
    script = iter([
        Turn(tool_calls=[("web_search", {"query": "survey"})]),
        Turn(tool_calls=[("fetch_page", {"url": "https://www.who.int/survey"})]),
        Turn(tool_calls=[("finish", {"findings": [], "gaps": []})]),
    ])
    llm = ScriptedLLM(script)
    docs = [SearchResult("https://www.who.int/survey", "Survey", "survey")]
    searcher = Searcher(llm=llm, search=LocalSearch(docs), fetcher=Redirecting(), store=store, run_id="run-r", policy=parse_options({"sources": {"allow": ["who.int"]}}))
    report = searcher.run("q", "q")
    result = [m for m in llm.requests[2].messages if isinstance(m, ToolResultsMessage)][-1].results[0].content
    assert "led to tracker.example.net, outside this run's sources" in result
    assert report.pages == [] and store.run_pages("run-r") == []


def test_a_long_page_shows_the_passages_that_match_the_search(store):
    # Distinct paragraphs: the extractor drops repeated ones.
    filler = [" ".join(f"The count at site {i} in year {2000 + j} was recorded by observer {i * 31 + j}." for j in range(16)) for i in range(24)]
    filler[19] = "The marsh harrier nests in reed beds along the northern shore, the survey found. " * 8
    site = Site({"/robots.txt": (404, "text/plain", b""), "/long": (200, "text/html", article("A long survey", filler))})
    try:
        store.create_run("run-l", "q", {})
        script = iter([
            Turn(tool_calls=[("web_search", {"query": "marsh harrier reed beds"})]),
            Turn(tool_calls=[("fetch_page", {"url": site.url("/long")})]),
            Turn(tool_calls=[("finish", {"findings": [], "gaps": []})]),
        ])
        llm = ScriptedLLM(script)
        docs = [SearchResult(site.url("/long"), "A long survey of marsh birds", "the marsh harrier and other birds")]
        Searcher(llm=llm, search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(), per_host_delay=0.0), store=store, run_id="run-l").run("Where does the marsh harrier nest?", "q")
        page = [m for m in llm.requests[2].messages if isinstance(m, ToolResultsMessage)][-1].results[0].content
        assert "marsh harrier nests in reed beds" in page  # passage 20 of 24, past the first 15
        assert re.search(r"\(\d+ other passages of this page are not shown", page)
    finally:
        site.close()
    texts = {i: ("harrier" if i == 30 else "filler") for i in range(40)}
    picked = pick_passages(texts, list(range(40)), {"harrier"})
    assert len(picked) == 15 and picked[:2] == [0, 1] and 30 in picked and picked == sorted(picked)


@pytest.fixture
def no_search_server(store, corpus):  # noqa: F811
    _, docs = corpus
    sup = supervisor_llm([f"What is known about {t}?" for t in TOPICS[:2]])
    roles = {"supervisor": lambda: sup, "searcher": searcher_llm, "writer": planting_writer, "checker": oracle_checker}
    web = NoWebSearch()
    deps = Deps(llm_for=lambda r: roles[r](), search=web, fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)
    config = live_config(SCRIPTED, env={})
    assert config.ready and not config.web_search
    service = ResearchService(deps, config=config)
    return TestClient(create_app(service)), service, web


def test_my_sources_works_with_only_a_model_key(no_search_server, corpus, sites):  # noqa: F811
    http, service, web = no_search_server
    site = corpus[0]
    home = http.get("/").text
    assert "This server reads only pages you list" in home and "Set <code>TAVILY_API_KEY</code>" in home
    assert '<button type="submit">Plan the research</button>' in home

    resp = http.post("/runs", data={"question": "How is the northern population changing?"}, follow_redirects=False)
    assert resp.status_code == 303
    run_id = resp.headers["location"].rsplit("/", 1)[-1]
    wait_for(http, run_id, {"awaiting_plan"})
    page = http.get(f"/runs/{run_id}").text
    assert re.search(r'<input type="radio" name="mode" value="web" disabled>', page)
    assert re.search(r'<input type="radio" name="mode" value="mine" checked>', page)

    plan = ["What is known about predators?", "What is known about breeding sites?"]
    assert "List at least one page address" in http.post(f"/api/runs/{run_id}/plan", json={"plan": plan}).json()["detail"]
    web_run = http.post(f"/api/runs/{run_id}/plan", json={"plan": plan, "sources": {"mode": "web"}})
    assert web_run.status_code == 400 and "no search key" in web_run.json()["detail"]

    listed = [site.url("/3"), site.url("/0"), sites["a"].url("/private/secret"), site.url("/missing")]
    resp = http.post(f"/api/runs/{run_id}/plan", json={"plan": plan, "sources": {"mode": "mine", "urls": listed}})
    assert resp.status_code == 200
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed"}) == "done"

    run = http.get(f"/api/runs/{run_id}").json()
    assert run["options"]["mode"] == "mine" and run["options"]["urls"] == listed
    pages = {p["url"]: p["status"] for p in service.deps.store.run_pages(run_id)}
    assert pages == {listed[0]: "ok", listed[1]: "ok", listed[2]: "blocked_by_robots", listed[3]: "unavailable"}
    report = run["report"]
    cited = {pid for s in report["sentences"] for pid in s["passage_ids"]}
    sources = {p["url"] for p in service.deps.store.passages(cited).values()}
    assert cited and sources <= {listed[0], listed[1]}
    assert {f["claim"] for f in service.deps.store.findings(run_id)} == {f"Finding for: {q}" for q in plan}
    assert web.calls == 0
    page = http.get(f"/runs/{run_id}").text
    assert "only the 4 pages you listed" in page
    unread = page.split("Could not read</th>", 1)[1].split("</tr>", 1)[0]
    assert f"{listed[2]}</span> <span class=\"meta\">blocked by robots" in unread and f"{listed[3]}</span> <span class=\"meta\">unavailable" in unread


def test_when_no_listed_page_can_be_read_the_run_says_so(no_search_server, sites):
    http, service, _ = no_search_server
    run_id = service.start("Where do the birds winter?")
    wait_for(http, run_id, {"awaiting_plan"})
    urls = [sites["a"].url("/private/secret"), sites["b"].url("/page"), sites["a"].url("/paid")]
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": ["Where?"], "sources": {"mode": "mine", "urls": urls}}).status_code == 200
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed"}) == "failed"
    page = http.get(f"/runs/{run_id}").text
    assert "None of the pages you listed could be read (2 blocked by robots, 1 paywalled)." in page


def test_a_model_key_without_a_search_key_can_still_research(store, corpus):  # noqa: F811
    cfg = live_config(Roles(), env={"ANTHROPIC_API_KEY": "x"})
    assert cfg.ready and not cfg.web_search and cfg.problems[0].startswith("Set TAVILY_API_KEY")
    body = app_with(store, corpus, cfg).get("/healthz").json()
    assert body["ready"] is True and body["web_search"] is False and "TAVILY_API_KEY" in body["problems"][0]


def test_ask_with_listed_pages_needs_only_the_model_key(monkeypatch, capsys):
    for var in ALL_KEYS + ["DEEP_RESEARCH_SEARCH"]:
        monkeypatch.delenv(var, raising=False)
    assert cli.main(["ask", "anything", "--sources", "https://en.wikipedia.org/wiki/Tide", "--yes"]) == 2
    err = capsys.readouterr().err
    assert "Set ANTHROPIC_API_KEY" in err and "TAVILY_API_KEY" not in err  # listed pages need no search key
    monkeypatch.setenv("ANTHROPIC_API_KEY", "placeholder")
    assert cli.main(["ask", "anything", "--sources", "not-a-url", "--yes"]) == 2
    assert "not web addresses: not-a-url" in capsys.readouterr().err
