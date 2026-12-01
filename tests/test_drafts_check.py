"""Checking a draft's citations against the sources' own words.

The sources are served by a local test site over real HTTP; the store is a SQLite
store in memory. The word-match step needs no model; the judged step uses a
scripted checker, as the demo does, so nothing here needs a key.
"""

from __future__ import annotations

import json

import httpx
import pytest
from web import Site, article

from deep_research.drafts.check import CheckOptions, check_draft
from deep_research.drafts.locate import locate, terms, word_verdict
from deep_research.drafts.parse import parse_text
from deep_research.fetch.fetcher import Fetcher
from deep_research.llm import ScriptedLLM, Turn
from deep_research.sqlite_store import SqliteStore

SURVEY = [
    "The northern lake survey counts nesting pairs at the same twelve shoreline sites every spring.",
    "In spring 2025 the survey recorded 1,240 nesting pairs, up from 1,117 pairs in spring 2023, a rise of eleven percent.",
    "Eight of the twelve sites gained pairs; the two sites nearest the new marina lost pairs in both years.",
]


@pytest.fixture(scope="module")
def site():
    s = Site({
        "/robots.txt": (200, "text/plain", b"User-agent: *\nDisallow: /private\n"),
        "/survey": (200, "text/html", article("Northern lake survey, 2025 results", SURVEY, published="2025-04-02")),
        "/winter": (200, "text/html", article("Winter count", ["The January 2026 winter count found 3,050 birds on the lake, close to the ten-year average of 3,000."])),
        "/login": (403, "text/html", b"Forbidden"),
        "/paid": (402, "text/html", b"Payment required"),
        "/private/page": (200, "text/html", article("Private", ["Not to be read by robots at all, whatever it says here."])),
    })
    yield s
    s.close()


def fetcher() -> Fetcher:
    return Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0)


def run(site, text: str, **options):
    store = SqliteStore(":memory:")
    result = check_draft(parse_text(text), fetcher=fetcher(), store=store, options=CheckOptions(**options))
    return result, store


def cites(result, start: str) -> list[dict]:
    return next(s for s in result["sentences"] if s["claim"].startswith(start))["citations"]


# ---- the locating step alone -------------------------------------------------------------


def test_numbers_and_plurals_are_matched_as_written():
    assert {"1240", "pair", "nest"} <= set(terms("1,240 nesting pairs")) or {"1240", "pair"} <= set(terms("1,240 nesting pairs"))
    assert "7.25" in terms("set at $7.25 an hour")


def test_word_match_finds_the_sentence_that_states_the_claim():
    passages = {1: SURVEY[0] + " " + SURVEY[1], 2: SURVEY[2]}
    found = locate("The survey recorded 1,240 nesting pairs in spring 2025.", [], passages)
    assert found.passage_id == 1
    assert "1,240 nesting pairs" in passages[1][found.start:found.end]
    verdict, why = word_verdict(found)
    assert verdict == "supported" and "words" in why


def test_a_changed_number_is_at_most_partly_found_and_says_which():
    passages = {1: SURVEY[1]}
    verdict, why = word_verdict(locate("The survey recorded 1,420 nesting pairs in spring 2025.", [], passages))
    assert verdict == "partial" and "1,420" in why


def test_unrelated_claim_is_not_found():
    verdict, _ = word_verdict(locate("Wind farms produce most of the region's electricity.", [], {1: SURVEY[1]}))
    assert verdict == "not_found"


def test_quoted_words_must_be_in_the_source_exactly():
    passages = {1: SURVEY[1]}
    good = locate("It said counts showed “a rise of eleven percent” over two years.", ["a rise of eleven percent"], passages)
    assert word_verdict(good)[0] == "supported" and passages[1][good.start:good.end] == "a rise of eleven percent"
    bad = locate("It said counts showed “a rise of twelve percent” over two years.", ["a rise of twelve percent"], passages)
    verdict, why = word_verdict(bad)
    assert verdict == "not_found" and "a rise of twelve percent" in why


# ---- the whole check ---------------------------------------------------------------------


def test_word_match_check_of_a_draft(site):
    text = (
        f"The survey recorded 1,240 nesting pairs in spring 2025 [1]. "
        f"Nesting pairs fell at all twelve sites [1]. "
        f"The winter count found 3,050 birds [2]. "
        f"A study behind a login said the marina doubled traffic [3]. "
        f"A paywalled report agrees [4]. "
        f"Counts were 9,999 in 2020.\n\n"
        f"References\n1. {site.url('/survey')}\n2. {site.url('/winter')}\n3. {site.url('/login')}\n4. {site.url('/paid')}\n"
    )
    result, store = run(site, text)
    assert result["method"] == "words" and result["judge"] is None
    assert cites(result, "The survey recorded")[0]["verdict"] == "supported"
    assert cites(result, "Nesting pairs fell")[0]["verdict"] in ("partial", "not_found")
    assert cites(result, "The winter count")[0]["verdict"] == "supported"
    login = cites(result, "A study behind")[0]
    assert login["verdict"] == "unreadable" and "login" in login["why"].lower()
    assert "paywall" in cites(result, "A paywalled")[0]["why"].lower()
    uncited = next(s for s in result["sentences"] if s["claim"].startswith("Counts were"))
    assert uncited["uncited_fact"] and not uncited["citations"]
    s = result["summary"]
    assert s["citations"] == 5 and s["supported"] == 2 and s["unreadable"] == 2 and s["no_citation"] == 1
    # Every highlighted passage travels with the result, so the page and the exports work without the store.
    hit = cites(result, "The survey recorded")[0]
    passage = result["passages"][str(hit["passage_id"])]
    assert "1,240 nesting pairs" in passage["text"][hit["start"]:hit["end"]]
    source = result["sources"][hit["source"] - 1]
    assert source["status"] == "ok" and len(source["hash"]) == 64 and source["published"] == "2025-04-02"
    # The passages are in the store too, for a later re-check or get_passage.
    assert store.passages([hit["passage_id"]])
    json.dumps(result)  # plain JSON all the way down


def test_robots_and_dead_links_are_unreadable_not_unsupported(site):
    result, _ = run(site, f"It says so [1]. It also says so [2].\n\n[1]: {site.url('/private/page')}\n[2]: {site.url('/gone')}\n")
    robots, gone = cites(result, "It says so")[0], cites(result, "It also")[0]
    assert robots["verdict"] == "unreadable" and "robots.txt" in robots["why"]
    assert gone["verdict"] == "unreadable" and "404" in gone["why"]


def test_sources_over_the_cap_are_listed_not_read(site):
    text = f"The survey recorded 1,240 pairs [1]. The winter count found 3,050 birds [2].\n\n[1]: {site.url('/survey')}\n[2]: {site.url('/winter')}\n"
    result, _ = run(site, text, max_sources=1)
    assert cites(result, "The survey")[0]["verdict"] == "supported"
    over = cites(result, "The winter")[0]
    assert over["verdict"] == "not_checked" and "1 source" in over["why"]


def checker_says(verdict: str, quote: str = ""):
    return lambda: ScriptedLLM(lambda req: Turn(text=json.dumps({"verdict": verdict, "quote": quote, "reason": f"scripted {verdict}"})), model="claude-haiku-5-5")


def test_a_judged_check_uses_the_model_and_confirms_its_quote(site):
    text = f"The survey recorded 1,240 nesting pairs in spring 2025 [1].\n\n[1]: {site.url('/survey')}\n"
    result, _ = run(site, text, judge=checker_says("supported", "the survey recorded 1,240 nesting pairs"), judge_name="Claude Haiku 5.5")
    c = cites(result, "The survey")[0]
    assert result["method"] == "model" and result["judge"] == "Claude Haiku 5.5"
    assert c["verdict"] == "supported" and c["method"] == "model" and c["model_reason"] == "scripted supported"


def test_a_model_quote_not_in_the_passage_is_not_taken_on_trust(site):
    text = f"The survey recorded 1,240 nesting pairs in spring 2025 [1].\n\n[1]: {site.url('/survey')}\n"
    result, _ = run(site, text, judge=checker_says("supported", "words the page never says"))
    c = cites(result, "The survey")[0]
    assert c["verdict"] == "partial" and "not in the passage" in c["why"]


def test_the_quote_check_overrides_the_model(site):
    text = f"The agency wrote that counts saw “a rise of twelve percent” [1].\n\n[1]: {site.url('/survey')}\n"
    result, _ = run(site, text, judge=checker_says("supported", "a rise of eleven percent"))
    c = cites(result, "The agency wrote")[0]
    assert c["verdict"] == "not_found" and c["method"] == "quote"


def test_a_failing_model_falls_back_to_the_word_match_and_says_so(site):
    def broken():
        def boom(req):
            raise RuntimeError("model unavailable")
        return ScriptedLLM(boom)

    text = f"The survey recorded 1,240 nesting pairs in spring 2025 [1].\n\n[1]: {site.url('/survey')}\n"
    result, _ = run(site, text, judge=broken)
    c = cites(result, "The survey")[0]
    assert c["verdict"] == "supported" and c["method"] == "words" and "model" in c["why"].lower()


def test_a_stop_leaves_the_rest_unchecked(site):
    text = f"The survey recorded 1,240 pairs [1]. The winter count found 3,050 birds [2].\n\n[1]: {site.url('/survey')}\n[2]: {site.url('/winter')}\n"
    store = SqliteStore(":memory:")
    result = check_draft(parse_text(text), fetcher=fetcher(), store=store, options=CheckOptions(), stopping=lambda: True)
    assert result["status"] == "stopped"
    assert all(c["verdict"] == "not_checked" for s in result["sentences"] for c in s["citations"])


def test_a_figure_elsewhere_in_the_source_does_not_count():
    """The source has 0.8 in a table, but not where the claim's words are: the figure is not confirmed."""
    passages = {1: "The share of hourly paid workers earning the federal minimum or less edged down to 1.1 percent in 2023.", 2: "Table 4. Rates: 0.8 | 2.3 | 4.1"}
    verdict, why = word_verdict(locate("The share of hourly paid workers at or below the federal minimum fell to 0.8 percent in 2023.", [], passages))
    assert verdict == "partial" and "0.8" in why and "other words" in why


def test_number_words_are_figures():
    passages = {1: "Congress has the power to regulate employment conditions; the 1938 minimum wage law was federal."}
    verdict, why = word_verdict(locate("Congress has raised the federal minimum wage thirty times since 1938.", [], passages))
    assert verdict != "supported" and "thirty" in why
    assert "11" in terms("a rise of eleven percent")


def test_a_table_row_is_a_window_of_its_own():
    table = "\n".join([
        "Table 1. Workers paid hourly rates",
        "| Total | 80,538 | 869 |",
        "| 16 to 24 years | 16,591 | 386 |",
        "| 25 years and older | 63,947 | 483 |",
    ])
    found = locate("16,591 workers aged 16 to 24 were paid hourly rates.", [], {1: table})
    assert "16,591" in table[found.start:found.end] and table[found.start:found.end].count("\n") <= 1
