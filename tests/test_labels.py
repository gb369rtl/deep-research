"""Source quality made visible: every source is labelled by type from transparent rules, and a plan can prefer or avoid types."""

from __future__ import annotations

import re

import httpx
import pytest
from fastapi.testclient import TestClient
from scripted_roles import searcher_llm, supervisor_llm
from test_api import wait_for
from test_checking import oracle_checker, planting_writer
from web import LONG, Site

from deep_research.agents.searcher import Searcher
from deep_research.api import create_app
from deep_research.fetch.fetcher import Fetcher, FetchResult, extract
from deep_research.graph import Deps
from deep_research.labels import label, page_signals
from deep_research.llm import ScriptedLLM, ToolResultsMessage, Turn
from deep_research.options import OptionsError, parse_options
from deep_research.search.providers import LocalSearch, SearchResult
from deep_research.service import ResearchService

ADDRESSES = {
    "https://www.ons.gov.uk/peoplepopulationandcommunity": "official",
    "https://data.census.gov/table": "official",
    "https://www.who.int/news-room/fact-sheets": "official",
    "https://eur-lex.europa.eu/legal-content": "official",
    "https://www.oecd.org/en/data": "official",
    "https://arxiv.org/abs/2509.04499": "research",
    "https://pubmed.ncbi.nlm.nih.gov/12345/": "research",  # research before .gov: PubMed is papers
    "https://www.nature.com/articles/x": "research",
    "https://cs.stanford.edu/people/x/paper.pdf": "research",
    "https://www.ox.ac.uk/research": "research",
    "https://en.wikipedia.org/wiki/Tide": "reference",
    "https://www.reuters.com/world/": "news",
    "https://www.bbc.co.uk/news/articles/x": "news",
    "https://www.reddit.com/r/birding/comments/x": "forum",
    "https://news.ycombinator.com/item?id=1": "forum",
    "https://github.com/org/repo/issues/12": "forum",
    "https://forum.example.org/topic/1": "forum",
    "https://example.org/forums/birds/1": "forum",
    "https://someone.substack.com/p/post": "blog",
    "https://medium.com/@x/post": "blog",
    "https://example.com/blog/ten-tips": "blog",
    "https://vendor.example.com/pricing": "company",
    "https://vendor.io/": "company",
    "https://github.com/org/repo": "unknown",
    "https://seo-best-picks-2026.example.net/top-10-birds": "unknown",
}


def test_addresses_are_labelled_by_transparent_rules():
    got = {url: label(url).kind for url in ADDRESSES}
    assert got == ADDRESSES
    assert label("https://www.ons.gov.uk/x").reason == "a government or intergovernmental domain (.gov.uk)"
    assert label("https://en.wikipedia.org/wiki/Tide").reason == "on wikipedia.org, an encyclopedia"
    assert label("https://seo-best-picks-2026.example.net/x").reason == "no rule matched"


ARTICLE = "<p>" + LONG * 3 + "</p>"


@pytest.mark.parametrize(
    ("head", "kind", "reason"),
    [
        ('<meta name="citation_title" content="A study"><meta name="citation_doi" content="10.1/x">', "research", "the page carries scholarly citation tags (citation_*)"),
        ('<script type="application/ld+json">{"@context": "https://schema.org", "@type": "NewsArticle"}</script>', "news", "the page declares itself a NewsArticle"),
        ('<script type="application/ld+json">{"@graph": [{"@type": "WebPage"}, {"@type": ["DiscussionForumPosting"]}]}</script>', "forum", "the page declares itself a DiscussionForumPosting"),
        ('<script type="application/ld+json">{"@type": "Report", "publisher": {"@type": "GovernmentOrganization"}}</script>', "official", "the page names a GovernmentOrganization as its publisher or subject"),
        ('<script type="application/ld+json">{"@type": "BlogPosting"}</script>', "blog", "the page declares itself a BlogPosting"),
        ('<script type="application/ld+json">{not json</script>', "unknown", "no rule matched"),
    ],
)
def test_pages_are_labelled_by_what_they_declare(head, kind, reason):
    html = f"<!doctype html><html><head><title>T</title>{head}</head><body><article><h1>T</h1>{ARTICLE}</article></body></html>"
    page = extract("https://site.example.org/a/b", "https://site.example.org/a/b", "text/html", html.encode())
    assert page.ok and (page.source_type, page.source_reason) == (kind, reason)


def test_the_address_rule_wins_over_what_a_page_declares():
    html = '<link rel="canonical" href="https://www.cdc.gov/x"><script type="application/ld+json">{"@type": "NewsArticle"}</script>'
    signals = page_signals(html)
    assert signals.canonical == "https://www.cdc.gov/x" and signals.types == ("NewsArticle",)
    assert label("https://www.cdc.gov/x", signals).kind == "official"  # a government press release is a primary source


def test_type_preferences_are_checked():
    opts = parse_options({"prefer": ["official", "research"], "avoid": ["forum"]})
    assert opts.prefer == ("official", "research") and opts.avoid == ("forum",)
    assert opts.avoids("forum") and not opts.avoids("news")
    with pytest.raises(OptionsError, match="both preferred and avoided: forum or social"):
        parse_options({"prefer": ["forum"], "avoid": ["forum"]})
    with pytest.raises(OptionsError, match="Unknown source types to avoid: tabloid"):
        parse_options({"avoid": ["tabloid"]})
    listed = parse_options({"sources": {"mode": "mine", "urls": ["https://www.reddit.com/r/x"]}, "avoid": ["forum"]})
    assert not listed.avoids("forum")  # pages a person lists are always read


def test_avoided_types_are_removed_and_preferred_types_come_first(store):
    store.create_run("run-t", "q", {})
    docs = [
        SearchResult("https://www.reddit.com/r/birds/1", "Northern population thread", "northern population"),
        SearchResult("https://best-birds.example.net/top", "Northern population top ten", "northern population"),
        SearchResult("https://arxiv.org/abs/1", "Northern population paper", "northern population"),
        SearchResult("https://www.ons.gov.uk/t", "Northern population statistics", "northern population"),
    ]

    class DeclaresForum:
        def fetch(self, url):  # the address looked unknown, but the page says it is a forum post
            return FetchResult(url, url, "ok", "text/html", "Top ten", LONG * 3, source_type="forum", source_reason="the page declares itself a QAPage")

    script = iter([
        Turn(tool_calls=[("web_search", {"query": "northern population"})]),
        Turn(tool_calls=[("fetch_page", {"url": "https://best-birds.example.net/top"})]),
        Turn(tool_calls=[("finish", {"findings": [], "gaps": []})]),
    ])
    llm = ScriptedLLM(script)
    policy = parse_options({"prefer": ["official", "research"], "avoid": ["forum"]})
    Searcher(llm=llm, search=LocalSearch(docs), fetcher=DeclaresForum(), store=store, run_id="run-t", policy=policy).run("q", "q")

    shown = [m for m in llm.requests[1].messages if isinstance(m, ToolResultsMessage)][-1].results[0].content
    order = re.findall(r'url="([^"]+)" type="(\w+)"', shown)
    assert order == [("https://arxiv.org/abs/1", "research"), ("https://www.ons.gov.uk/t", "official"), ("https://best-birds.example.net/top", "unknown")]
    refused = [m for m in llm.requests[2].messages if isinstance(m, ToolResultsMessage)][-1].results[0].content
    assert "labelled forum or social (the page declares itself a QAPage), a type this run avoids" in refused
    assert store.run_pages("run-t") == []
    assert "The person avoids these types" in llm.requests[0].system and "Treat it as a hint, not a verdict." in llm.requests[0].system


@pytest.fixture(scope="module")
def typed_site():
    def page(title, head, fact):
        return f"<!doctype html><html><head><title>{title}</title>{head}</head><body><article><h1>{title}</h1><p>{LONG * 4}</p><p>{fact}</p></article></body></html>".encode()

    site = Site({
        "/robots.txt": (404, "text/plain", b""),
        "/study": (200, "text/html", page("Northern population: predators", '<meta name="citation_title" content="Predators">', "Key fact about predators for the northern population.")),
        "/report": (200, "text/html", page("Northern population: diet changes", '<script type="application/ld+json">{"@type": "NewsArticle"}</script>', "Key fact about diet changes for the northern population.")),
    })
    yield site
    site.close()


def test_every_citation_and_source_shows_its_label(store, typed_site):
    docs = [SearchResult(typed_site.url("/study"), "Northern population: predators", "predators"), SearchResult(typed_site.url("/report"), "Northern population: diet changes", "diet changes")]
    sup = supervisor_llm(["What is known about predators?", "What is known about diet changes?"])
    roles = {"supervisor": lambda: sup, "searcher": searcher_llm, "writer": planting_writer, "checker": oracle_checker}
    deps = Deps(llm_for=lambda r: roles[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)
    service = ResearchService(deps)
    http = TestClient(create_app(service))
    run_id = service.start("How is the northern population changing?")
    wait_for(http, run_id, {"awaiting_plan"})
    plan_page = http.get(f"/runs/{run_id}").text
    assert 'aria-label="Avoid forum or social"' in plan_page and 'aria-label="Prefer official or primary"' in plan_page
    assert "not by a model" in plan_page

    body = {"plan": ["What is known about predators?", "What is known about diet changes?"], "prefer": ["research"], "avoid": ["forum"]}
    assert http.post(f"/api/runs/{run_id}/plan", json=body).status_code == 200
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed"}) == "done"
    assert http.get(f"/api/runs/{run_id}").json()["options"]["avoid"] == ["forum"]

    page = http.get(f"/runs/{run_id}").text
    text = page.split('<article class="text">', 1)[1].split('id="errata"', 1)[0]
    marks = re.findall(r'aria-label="Show passage (\d+)">\d+</button>(<span class="kind" title="([^"]+)">(\w+)</span>)?', text)
    assert marks and all(m[1] for m in marks), "a citation without its label"
    assert {m[3] for m in marks} == {"paper", "news"}
    assert "research paper: the page carries scholarly citation tags (citation_*)" in {m[2] for m in marks}
    sources = page.split('id="sources"', 1)[1].split('id="receipt"', 1)[0]
    assert '<span class="kind-name">research paper</span>: the page carries scholarly citation tags' in sources
    assert '<span class="kind-name">news</span>: the page declares itself a NewsArticle' in sources
    assert "Sources cited</th><td>1 research paper, 1 news</td>" in page and "prefers research paper; avoids forum or social" in page

    pid = int(re.search(r'data-passage="(\d+)"', text).group(1))
    p = http.get(f"/api/passages/{pid}").json()
    assert p["source_type"] in ("research", "news") and p["source_reason"]
    md = http.get(f"/runs/{run_id}/report.md").text
    assert "   Type: research paper (the page carries scholarly citation tags (citation\\_\\*))." in md
    assert "   Type: news (the page declares itself a NewsArticle)." in md
