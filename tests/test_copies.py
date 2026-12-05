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


def long_document(seed: int, paragraphs: int) -> str:
    """A long text of distinct paragraphs, about 200 words each, so it splits into one passage per paragraph."""
    import random

    rng = random.Random(seed)
    vocab = [f"term{i}" for i in range(4000)]
    return "\n\n".join(" ".join(rng.choice(vocab) for _ in range(200)) + "." for _ in range(paragraphs))


def test_merging_the_copies_of_large_documents_takes_linear_work(store, monkeypatch):
    """Two 2 MB files with the same text took 80 s: every passage of a copy was compared with every passage of the original, tokenising each again."""
    import re
    import time

    from deep_research import copies
    from deep_research.fetch.fetcher import FetchResult

    paragraphs = 240
    text = long_document(7, paragraphs)
    appended = text + "\n\nThis document first appeared in the project archive and is republished here with permission."
    reworded = "\n\n".join(f"{paragraph} Reworded for this edition." for paragraph in text.split("\n\n"))  # no passage has the original's text
    run_id = "run-large-copies"
    store.create_run(run_id, "q", {})
    ids = {}
    for name, body in (("original.txt", text), ("copy.txt", text), ("copy-with-a-note.txt", appended), ("reworded.txt", reworded)):
        stored = store.save_page(FetchResult(f"upload://{name}", f"upload://{name}", "ok", "text/plain", name, body, None, None))
        store.link_page(run_id, stored.id)
        ids[name] = store.passages_of_page(stored.id)
    assert len(ids["original.txt"]) == paragraphs

    calls = 0
    real = copies._WORD

    class Counting:
        def findall(self, s):
            nonlocal calls
            calls += 1
            return real.findall(s)

    monkeypatch.setattr(copies, "_WORD", Counting())
    started = time.monotonic()
    remap, found = copies.merge_copies(store, run_id)
    elapsed = time.monotonic() - started
    monkeypatch.setattr(copies, "_WORD", re.compile(r"\w+"))

    [group] = found
    assert {c["url"] for c in group["copies"]} == {"upload://copy.txt", "upload://copy-with-a-note.txt", "upload://reworded.txt"} and group["url"] == "upload://original.txt"
    # Every passage of the identical copy maps to the passage of the original with the same text, in order.
    assert [remap[p] for p in ids["copy.txt"]] == ids["original.txt"]
    # The copy with a note maps its passages the same way; the note's own passage goes to some passage of the original.
    assert [remap[p] for p in ids["copy-with-a-note.txt"][:paragraphs]] == ids["original.txt"]
    assert remap[ids["copy-with-a-note.txt"][-1]] in ids["original.txt"]
    # Even when no passage has the original's text, each maps to the one it was reworded from.
    assert [remap[p] for p in ids["reworded.txt"]] == ids["original.txt"]
    # Work grows with the number of passages, not with their product: each of four documents of 240 passages is tokenised about once
    # (shingling the pages, the original's passages, and the passages of the copies that matched no passage exactly).
    assert calls <= 6 * paragraphs, f"{calls} tokenisations for {4 * paragraphs} passages"
    assert elapsed < 10, f"{elapsed:.1f} s"
