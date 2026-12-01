"""Stage 1: the fetcher and the store. A list of addresses becomes stored pages and passages."""

from __future__ import annotations

import httpx

from web import LONG, article

from deep_research.fetch.fetcher import Fetcher
from deep_research.fetch.passages import split_passages
from deep_research.fetch.robots import RobotsCache


def fetcher(**kw) -> Fetcher:
    return Fetcher(httpx.Client(timeout=10.0, follow_redirects=True), per_host_delay=0.0, **kw)


def test_passages_keep_offsets_and_size():
    text = "\n\n".join(["Sentence one is here. " * 30, "Short paragraph.", "Another one. " * 120, "Tail."])
    passages = split_passages(text)
    assert passages, "no passages"
    for p in passages:
        assert text[p.start : p.end] == p.text
        assert p.words <= 320
    assert [p.order for p in passages] == list(range(len(passages)))
    # Long paragraphs are cut at sentence ends, so no passage ends mid-sentence.
    assert all(p.text.rstrip().endswith((".", "!", "?")) for p in passages)


def test_robots_rules_errors_and_absence(sites):
    client = httpx.Client(timeout=5.0)
    robots = RobotsCache(client, "deep-research-bot")
    a, b, c = sites["a"], sites["b"], sites["c"]
    assert robots.allowed(a.url("/survey"))
    assert not robots.allowed(a.url("/private/secret"))
    assert robots.allowed(a.url("/private/ok"))  # longest match wins
    assert not robots.allowed(b.url("/page"))  # robots.txt answered 503: treat as disallow all
    assert robots.allowed(c.url("/page"))  # no robots.txt (404): no rules
    before = a.hits.count("/robots.txt")
    robots.allowed(a.url("/survey"))
    assert a.hits.count("/robots.txt") == before  # cached


def test_fetch_outcomes(sites):
    a = sites["a"]
    f = fetcher()
    page = f.fetch(a.url("/survey"))
    assert page.ok and page.title == "Annual survey of the northern population"
    assert "twelve sites" in page.text and "Copyright notice" not in page.text  # boilerplate removed
    assert page.published == "2025-03-10" and page.modified == "2026-01-05"
    assert f.fetch(a.url("/private/secret")).status == "blocked_by_robots"
    assert f.fetch(a.url("/login")).status == "needs_login"
    assert f.fetch(a.url("/members")).status == "needs_login"
    assert f.fetch(a.url("/paid")).status == "paywalled"
    assert f.fetch(a.url("/missing")).status == "unavailable"
    assert f.fetch(a.url("/image.png")).status == "not_text"
    assert f.fetch("file:///etc/passwd").status == "unavailable"
    assert fetcher(max_bytes=100_000).fetch(a.url("/big")).status == "too_large"


def test_pdf_text_is_extracted(sites):
    page = fetcher().fetch(sites["a"].url("/report.pdf"))
    assert page.ok and "counts rose eleven percent" in page.text


def test_addresses_become_stored_pages_and_passages(store, sites):
    a = sites["a"]
    store.create_run("r1", "How did the northern population change?", {})
    f = fetcher()
    urls = [a.url("/survey"), a.url("/report.pdf"), a.url("/paid")]
    saved = [store.save_page(f.fetch(u), run_id="r1", searcher="s1", query="northern population") for u in urls]

    survey, pdf, paid = saved
    assert survey.status == "ok" and len(survey.passage_ids) >= 2
    assert pdf.status == "ok" and len(pdf.passage_ids) == 1
    assert paid.status == "paywalled" and paid.passage_ids == []

    rows = store.passages(survey.passage_ids)
    first = rows[survey.passage_ids[0]]
    assert first["url"] == a.url("/survey") and first["published_date"] == "2025-03-10"
    assert first["fetched_at"] is not None and first["start_char"] == 0
    assert store.run_passage_ids("r1") == set(survey.passage_ids) | set(pdf.passage_ids)
    assert {p["status"] for p in store.run_pages("r1")} == {"ok", "paywalled"}


def test_saving_the_same_page_twice_keeps_one_copy(store, sites):
    page = fetcher().fetch(sites["a"].url("/survey"))
    one = store.save_page(page)
    two = store.save_page(page)
    assert one.id == two.id and one.passage_ids == two.passage_ids


def test_pages_are_parsed_one_at_a_time(monkeypatch):
    """trafilatura corrupts memory when two threads extract at once (it crashed the hosted server); the fetcher serialises it."""
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    import trafilatura

    from deep_research.fetch.fetcher import extract

    inside, most = 0, 0
    lock = threading.Lock()
    real = trafilatura.extract

    def counting(*args, **kwargs):
        nonlocal inside, most
        with lock:
            inside += 1
            most = max(most, inside)
        time.sleep(0.02)
        try:
            return real(*args, **kwargs)
        finally:
            with lock:
                inside -= 1

    monkeypatch.setattr(trafilatura, "extract", counting)
    body = article("Parallel", [LONG * 3])
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda i: extract(f"http://x/{i}", f"http://x/{i}", "text/html", body), range(12)))
    assert all(r.ok for r in results) and most == 1


def test_text_ending_in_spaces_still_has_passages():
    """A paragraph followed by trailing spaces, or by spaces before a blank line, is still a passage."""
    assert [p.text for p in split_passages("One paragraph of text here.   ")] == ["One paragraph of text here."]
    assert [p.text for p in split_passages("First part.  \n\nSecond part.\n")] == ["First part.  \n\nSecond part."]
