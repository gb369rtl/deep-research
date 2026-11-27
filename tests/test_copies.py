"""Syndicated copies: pages with the same (or nearly the same) stored text count once, and the report cites the original."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from scripted_roles import searcher_llm, supervisor_llm
from test_api import wait_for
from test_checking import oracle_checker, planting_writer
from web import Site

from deep_research.api import create_app
from deep_research.copies import are_copies, groups, original, remap_findings, same_address, shingles, similarity
from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps
from deep_research.search.providers import LocalSearch, SearchResult
from deep_research.service import ResearchService

STORY = [
    "The regional water board said on Tuesday that reservoir levels in the northern catchment stood at 61 percent of capacity at the end of October.",
    "Engineers at the board attributed the fall to a dry September and to higher demand from farms that had expanded irrigated land since 2023.",
    "The board said it would review abstraction licences in the spring and publish a revised drought plan before the summer.",
    "Key fact about reservoirs for the northern population.",
]


def page(title: str, paragraphs: list[str], head: str = "") -> bytes:
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return f"<!doctype html><html><head><title>{title}</title>{head}</head><body><article><h1>{title}</h1>{body}</article></body></html>".encode()


def test_copies_are_found_by_shared_word_sequences():
    a = shingles(" ".join(STORY))
    assert similarity(a, shingles(" ".join(STORY))) == 1.0
    assert are_copies(a, shingles(" ".join(STORY + ["This story first appeared in the Valley Courier and is republished with permission."])))
    assert not are_copies(a, shingles("A different story about reservoirs, written from scratch by another newsroom with its own words."))
    assert not are_copies(shingles(STORY[0]), a)  # one quoted paragraph is not a copy of the story
    assert same_address("https://www.example.org/a/", "http://example.org/a#top") and not same_address("https://example.org/a", "https://example.org/b")


def test_the_original_is_the_canonical_then_the_earliest_then_the_first_read():
    def p(i, url, text="same text " * 20, published=None, canonical=None):
        return {"id": i, "url": url, "final_url": url, "text": text, "text_hash": str(hash(text)), "published_date": published, "canonical_url": canonical}

    a, b, c = p(1, "https://wire.example/a", published="2025-03-02"), p(2, "https://paper.example/b", published="2025-03-01", canonical="https://wire.example/a"), p(3, "https://other.example/c", text="entirely different words " * 20)
    [group] = groups([a, b, c])
    assert {x["id"] for x in group} == {1, 2}
    assert original(group) == (a, "the other copies name it as the original (rel=canonical)")
    assert original([a, p(2, "https://paper.example/b", published="2025-03-01")])[1] == "it was published first (2025-03-01)"
    assert original([p(5, "https://x.example/5"), p(4, "https://y.example/4")])[0]["id"] == 4

    findings = [{"claim": "A.", "passage_ids": [20, 21]}, {"claim": "A.", "passage_ids": [10, 21]}, {"claim": "B.", "passage_ids": [21]}]
    assert remap_findings(findings, {20: 10, 21: 11}) == [{"claim": "A.", "passage_ids": [10, 11]}, {"claim": "B.", "passage_ids": [11]}]


@pytest.fixture(scope="module")
def syndicated():
    republished = STORY + ["This story first appeared on the water board's news site and is republished with permission."]
    site = Site({
        "/robots.txt": (404, "text/plain", b""),
        "/board/reservoirs": (200, "text/html", page("Reservoirs at 61 percent", STORY, '<meta property="article:published_time" content="2025-11-04">')),
        "/aggregator/reservoir-story": (200, "text/html", page(
            "Reservoirs at 61 percent (republished)", republished,
            '<meta property="article:published_time" content="2025-11-05"><link rel="canonical" href="/board/reservoirs">',
        )),
    })
    yield site
    site.close()


def test_a_report_cites_the_original_and_lists_the_copy(store, syndicated):
    original_url, copy_url = syndicated.url("/board/reservoirs"), syndicated.url("/aggregator/reservoir-story")
    docs = [SearchResult(copy_url, "Reservoir copy story", "copy reservoir"), SearchResult(original_url, "Reservoir board story", "board reservoir")]
    plan = ["What does the copy say about the reservoir?", "What does the board say about the reservoir?"]
    sup = supervisor_llm(plan)
    roles = {"supervisor": lambda: sup, "searcher": searcher_llm, "writer": planting_writer, "checker": oracle_checker}
    deps = Deps(llm_for=lambda r: roles[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)
    service = ResearchService(deps)
    http = TestClient(create_app(service))
    run_id = service.start("What do we know about the northern reservoirs?")
    wait_for(http, run_id, {"awaiting_plan"})
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": plan}).status_code == 200
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed"}) == "done"

    assert {p["url"] for p in store.run_pages(run_id)} == {original_url, copy_url}  # both were read
    report = http.get(f"/api/runs/{run_id}").json()["report"]
    cited = {pid for s in report["sentences"] for pid in s["passage_ids"]}
    assert cited and {p["url"] for p in store.passages(cited).values()} == {original_url}  # only the original is cited
    [group] = report["copies"]
    assert group["url"] == original_url and [c["url"] for c in group["copies"]] == [copy_url]
    assert group["why"] == "the other copies name it as the original (rel=canonical)"
    # The searcher that read the copy cited the copy; its finding now stands on the original's passage.
    assert {f["claim"] for f in store.findings(run_id)} == {f"Finding for: {q}" for q in plan}

    page = http.get(f"/runs/{run_id}").text
    sources = page.split('id="sources"', 1)[1].split('id="receipt"', 1)[0]
    assert f'Also found at <span class="addr">{copy_url}</span>, with the same text; cited here because the other copies name it as the original' in sources
    assert sources.count("<li value=") == 1
    assert "Copies</th><td>1 page was a copy of another page's text; the report cites the original" in page
    md = http.get(f"/runs/{run_id}/report.md").text
    assert f"Also found at {copy_url}, with the same text" in md


def test_a_page_that_names_another_as_its_original_needs_only_half_its_words_there():
    story = shingles(" ".join(STORY))
    rewritten = shingles(" ".join(STORY[:2] + ["A paragraph the aggregator wrote itself, about its own readers and their views on water.", "Another paragraph of its own, longer than the first, on reservoirs elsewhere in the country and their levels."]))
    assert not are_copies(story, rewritten) and are_copies(story, rewritten, named=True)
    assert not are_copies(story, shingles("A home page with a list of headlines and nothing else in common."), named=True)
