"""The recency window: a source older than the person's date is not read, and code removes what cites only such sources.

Enforced three times, each independent of the others: results older than the window are removed before a searcher sees them,
a page whose own date is older is not stored or shown, and at release a sentence citing only older sources leaves the report.
A page with no date cannot be judged: it is read, and flagged.
"""

from __future__ import annotations

from datetime import date

import httpx
import pytest
from scripted_roles import searcher_llm
from web import LONG, Site, article

from deep_research.agents.searcher import Searcher, SearchBudget, sources_rule
from deep_research.checking import enforce_recency, stale_sources, time_sensitive
from deep_research.fetch.fetcher import Fetcher, FetchResult
from deep_research.llm import ScriptedLLM
from deep_research.options import OptionsError, RunOptions, parse_day, parse_options, source_date
from deep_research.search.providers import LocalSearch, SearchResult

AFTER = "2025-01-01"


def test_a_window_is_a_day_a_month_or_a_year_and_checked():
    assert [parse_day(x) for x in ("2025", "2025-03", "2025-03-18", " 2025-03 ")] == ["2025-01-01", "2025-03-01", "2025-03-18", "2025-03-01"]
    assert parse_day("2025-13") is None and parse_day("last year") is None and parse_day("2025-02-30") is None
    assert parse_options({"published_after": "2025-03"}).published_after == "2025-03-01"
    assert parse_options({"published_after": ""}).published_after == "" and parse_options({}).published_after == ""
    for bad, words in (("soon", "a year, a month or a day"), ("1980", "between 1990-01-01 and today"), ("2999-01-01", "between 1990-01-01 and today")):
        with pytest.raises(OptionsError, match=words):
            parse_options({"published_after": bad})
    with pytest.raises(OptionsError, match="carry no dates"):
        parse_options({"sources": {"mode": "files", "files": [1]}, "published_after": "2025"})
    opts = parse_options({"sources": {"mode": "web", "allow": ["who.int"]}, "published_after": "2025"})
    assert "published or updated since 2025-01-01" in opts.describe() and RunOptions.from_dict(opts.to_dict()) == opts


def test_a_page_counts_as_dated_by_the_later_of_its_published_and_modified_dates():
    assert source_date("2019-05-01", "2026-02-01") == "2026-02-01" and source_date("2019-05-01", None) == "2019-05-01"
    assert source_date(None, None) is None and source_date("garbage", "") is None
    opts = RunOptions(published_after=AFTER)
    assert opts.too_old("2019-05-01") and not opts.too_old("2019-05-01", "2026-02-01")  # an article kept up to date counts
    assert not opts.too_old(None) and not opts.too_old("2025-01-01") and not RunOptions().too_old("1999-01-01")


@pytest.fixture(scope="module")
def web():
    site = Site({
        "/robots.txt": (404, "text/plain", b""),
        "/new": (200, "text/html", article("Survey 2026", [LONG * 4, "Counts rose in 2026."], published="2026-03-02")),
        "/old": (200, "text/html", article("Survey 2019", [LONG * 4, "Counts fell in 2019."], published="2019-05-01")),
        "/old-updated": (200, "text/html", article("Survey kept up to date", [LONG * 4, "Counts are updated yearly."], published="2019-05-01", modified="2026-01-10")),
        "/undated": (200, "text/html", article("Notes", [LONG * 4, "Counts as noted by the team."])),
    })
    yield site
    site.close()


def search_of(site: Site) -> LocalSearch:
    return LocalSearch([
        SearchResult(site.url("/old"), "Survey 2019", "survey counts", "2019-05-01"),  # the result itself is dated, and old
        SearchResult(site.url("/old-updated"), "Survey kept up to date", "survey counts"),  # undated in the search; the page says updated 2026
        SearchResult(site.url("/new"), "Survey 2026", "survey counts", "2026-03-02"),
        SearchResult(site.url("/undated"), "Notes", "survey counts"),
    ])


def run_searcher(store, web, policy, opened: list[str]):
    """A scripted searcher that searches once and opens the given addresses."""
    state = {"i": 0}

    def turn(req):
        from deep_research.llm import Turn

        i = state["i"]
        state["i"] += 1
        if i == 0:
            return Turn(tool_calls=[("web_search", {"query": "survey counts"})])
        if i <= len(opened):
            return Turn(tool_calls=[("fetch_page", {"url": web.url(opened[i - 1])})])
        return Turn(tool_calls=[("finish", {"findings": [], "gaps": []})])

    store.create_run("run-r", "How have the counts changed?", {})
    s = Searcher(llm=ScriptedLLM(turn), search=search_of(web), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store,
                 run_id="run-r", budget=SearchBudget(searches=3, pages=6, turns=14), policy=policy)
    s.run("What do the counts show?", "How have the counts changed?")
    return s


def events_of(store, kind):
    return [e["data"] for e in store.events("run-r") if e["kind"] == kind]


def test_results_and_pages_before_the_window_are_not_read(store, web):
    run_searcher(store, web, RunOptions(published_after="2026-02-01"), ["/old", "/old-updated", "/new", "/undated"])
    assert events_of(store, "search")[0]["removed"] == 1  # the result dated 2019 never reached the searcher
    # /old could not be opened (it was never offered); /old-updated's own page says 2019, updated 2026-01-10: before this window.
    assert [e["status"] for e in events_of(store, "fetch")] == ["outside_window", "ok", "ok"]
    assert {p["url"] for p in store.run_pages("run-r")} == {web.url("/new"), web.url("/undated")}  # undated is read, and flagged at release


def test_a_page_updated_inside_the_window_is_read_whatever_year_it_was_published(store, web):
    run_searcher(store, web, RunOptions(published_after=AFTER), ["/old-updated"])
    assert [e["status"] for e in events_of(store, "fetch")] == ["ok"] and events_of(store, "search")[0]["removed"] == 1
    assert {p["url"] for p in store.run_pages("run-r")} == {web.url("/old-updated")}


def test_a_searcher_is_told_the_window_and_that_it_is_checked():
    rule = sources_rule(RunOptions(published_after=AFTER))
    assert "published or updated on or after 2025-01-01" in rule and "removed before you see them" in rule and "no date" in rule
    assert "since" not in sources_rule(RunOptions(allow=("who.int",))).replace("sites", "")


def stored_passage(store, url, published, modified=None):
    page = store.save_page(FetchResult(url, url, "ok", "text/html", url.rsplit("/", 1)[1], f"A claim about {url}. " * 12, published, modified))
    return store.passages_of_page(page.id)[0]


def test_the_release_gate_removes_what_cites_only_older_sources_and_flags_undated_ones(store):
    old = stored_passage(store, "https://a.example/old", "2019-05-01")
    kept_old = stored_passage(store, "https://b.example/updated", "2019-05-01", "2026-02-01")
    new = stored_passage(store, "https://c.example/new", "2026-03-02")
    undated = stored_passage(store, "https://d.example/undated", None)
    fact = lambda text, ids: {"kind": "fact", "part": "body", "text": text, "claim": text, "passage_ids": ids, "section": "S"}  # noqa: E731
    draft = {"sentences": [fact("Only old.", [old]), fact("Old and new.", [old, new]), fact("Updated page.", [kept_old]), fact("Undated.", [undated]), {"kind": "framing", "text": "Intro.", "passage_ids": []}],
             "could_not_confirm": [], "disagreements": [
                 {"topic": "t", "positions": [{"claim": "a", "passage_ids": [old]}, {"claim": "b", "passage_ids": [new]}]},
                 {"topic": "u", "positions": [{"claim": "a", "passage_ids": [new]}, {"claim": "b", "passage_ids": [undated]}]}]}
    out, rule = enforce_recency(store, draft, AFTER)
    assert [s["text"] for s in out["sentences"]] == ["Old and new.", "Updated page.", "Undated.", "Intro."]
    [removed] = out["could_not_confirm"]
    assert removed["text"] == "Only old." and "older than your window" in removed["why"] and "2019-05-01" in removed["why"] and "2025-01-01" in removed["why"]
    assert [d["topic"] for d in out["disagreements"]] == ["u"]  # the side resting only on an old source is not a side any more
    assert rule == {"after": AFTER, "removed": 2, "dated": 3, "undated": [{"url": "https://d.example/undated", "title": "undated"}], "old_cited": 1}


def test_a_question_that_asks_for_what_is_current_flags_old_sources_whatever_the_window():
    assert all(time_sensitive(q) for q in ("What is the current minimum wage?", "What are the latest rules on X?", "How has Y changed as of 2026?", "What does it cost today?"))
    assert not any(time_sensitive(q) for q in ("How did the Roman economy work?", "Who wrote Hamlet?", "What caused the 1929 crash?"))
    assert time_sensitive(f"What happened in {date.today().year}?") and not time_sensitive("What happened in 1999?")


def test_old_sources_are_flagged_on_a_time_sensitive_question(store):
    old = stored_passage(store, "https://a.example/old", "2019-05-01")
    fresh = stored_passage(store, "https://c.example/new", date.today().isoformat())
    sentences = [{"kind": "fact", "text": "A.", "passage_ids": [old]}, {"kind": "fact", "text": "B.", "passage_ids": [fresh]}]
    flagged = stale_sources(store, "What is the current rule?", sentences)
    assert [(f["url"], f["date"]) for f in flagged] == [("https://a.example/old", "2019-05-01")]
    assert stale_sources(store, "How did the Roman economy work?", sentences) == []


# ---- a whole run, through the plan's API --------------------------------------------------------------------------


def page_for(topic: str, published: str = "") -> bytes:
    return article(f"Northern population: {topic}", [LONG * 3, f"Key fact about {topic} for the northern population."], published=published)


@pytest.fixture
def lake():
    site = Site({
        "/robots.txt": (404, "text/plain", b""),
        "/alpha": (200, "text/html", page_for("alpha", "2026-03-02")),
        "/beta": (200, "text/html", page_for("beta", "2019-05-01")),
        "/gamma": (200, "text/html", page_for("gamma")),
    })
    docs = [SearchResult(site.url("/alpha"), "Northern population: alpha", "Everything about alpha", "2026-03-02"),
            SearchResult(site.url("/beta"), "Northern population: beta", "Everything about beta", "2019-05-01"),
            SearchResult(site.url("/gamma"), "Northern population: gamma", "Everything about gamma")]
    yield site, docs
    site.close()


def whole_run(store, docs, body: dict, question: str = "How is the northern population changing?"):
    from fastapi.testclient import TestClient
    from scripted_roles import supervisor_llm
    from test_api import wait_for
    from test_checking import oracle_checker, planting_writer

    from deep_research.api import create_app
    from deep_research.graph import Deps
    from deep_research.service import ResearchService

    plan = [f"What is known about {t}?" for t in ("alpha", "beta", "gamma")]
    sup = supervisor_llm(plan)
    roles = {"supervisor": lambda: sup, "searcher": searcher_llm, "writer": planting_writer, "checker": oracle_checker}
    deps = Deps(llm_for=lambda r: roles[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)
    service = ResearchService(deps)
    http = TestClient(create_app(service))
    run_id = service.start(question)
    wait_for(http, run_id, {"awaiting_plan"})
    resp = http.post(f"/api/runs/{run_id}/plan", json={"plan": plan} | body)
    assert resp.status_code == 200, resp.text
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed"}) == "done"
    return http, run_id


def test_a_run_with_a_window_reads_and_cites_only_what_is_inside_it(store, lake):
    site, docs = lake
    http, run_id = whole_run(store, docs, {"published_after": "2025"})
    assert {p["url"] for p in store.run_pages(run_id)} == {site.url("/alpha"), site.url("/gamma")}  # 2019's page was never opened
    report = store.run(run_id)["report"]
    # (The scripted writer's planted sentence, once repaired, repeats the first fact: compare what is said, not how often.)
    assert {s["text"] for s in report["sentences"]} == {"Key fact about alpha for the northern population.", "Key fact about gamma for the northern population."}
    assert report["recency"] == {"after": "2025-01-01", "removed": 0, "dated": 1, "undated": [{"url": site.url("/gamma"), "title": "Northern population: gamma"}], "old_cited": 0}
    assert report["stale"] == []
    page = http.get(f"/runs/{run_id}").text
    assert "Only sources published or updated since 2025-01-01, checked by code" in page and "1 cited page has a date, and 1 has none" in page
    assert "No date found on this page, so the recency window (2025-01-01) could not be applied to it." in page
    assert "only pages published or updated since 2025-01-01" in page  # the receipt's "Read" line
    md = http.get(f"/runs/{run_id}/report.md").text
    assert "- Recency: only sources published or updated since 2025-01-01, checked by code; 0 sentences" in md and "No date found on this page" in md


def test_without_a_window_nothing_is_dated_out_and_a_bad_date_is_refused(store, lake):
    site, docs = lake
    http, run_id = whole_run(store, docs, {})
    assert {p["url"] for p in store.run_pages(run_id)} == {site.url("/alpha"), site.url("/beta"), site.url("/gamma")}
    report = store.run(run_id)["report"]
    assert report["recency"] is None and "Recency" not in http.get(f"/runs/{run_id}").text.split('id="receipt"', 1)[1]
    from test_api import wait_for  # noqa: F401  (the run above is finished: a plan cannot be sent again)

    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": ["x"], "published_after": "2025"}).status_code == 409


def test_a_bad_date_in_the_plan_is_a_sentence_not_a_crash(store, lake):
    from fastapi.testclient import TestClient
    from scripted_roles import supervisor_llm
    from test_api import wait_for

    from deep_research.api import create_app
    from deep_research.graph import Deps
    from deep_research.service import ResearchService

    site, docs = lake
    roles = {"supervisor": lambda: supervisor_llm(["What is known about alpha?"]), "searcher": searcher_llm}
    deps = Deps(llm_for=lambda r: roles[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)
    service = ResearchService(deps)
    http = TestClient(create_app(service))
    run_id = service.start("Q?")
    wait_for(http, run_id, {"awaiting_plan"})
    bad = http.post(f"/api/runs/{run_id}/plan", json={"plan": ["x"], "published_after": "soon"})
    assert bad.status_code == 400 and "a year, a month or a day" in bad.json()["detail"]
    page = http.get(f"/runs/{run_id}").text
    assert 'id="published-after" type="date"' in page and "Only sources published or updated since" in page
    service.stop(run_id)


# ---- the hosted version ---------------------------------------------------------------------------------------------

from test_hosted import fake, make, site, start, visitor, wait_for as hosted_wait  # noqa: E402,F401  (fixtures)


def test_hosted_the_plan_offers_the_window_and_refuses_a_bad_date(fake, site):  # noqa: F811
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    run_id = start(http, None).json()["id"]
    hosted_wait(http, run_id, {"awaiting_plan"})
    assert 'id="published-after" type="date"' in http.get(f"/runs/{run_id}").text
    plan = http.get(f"/api/runs/{run_id}").json()["plan"]
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": plan, "published_after": "2999"}).status_code == 400
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": plan, "published_after": "2025"}).status_code == 200
    done = hosted_wait(http, run_id, {"done", "failed", "stopped"})
    assert done["status"] == "done" and done["options"]["published_after"] == "2025-01-01"
