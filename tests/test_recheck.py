"""Re-checking a saved report: which cited sources changed or went, and which claims still stand.

The sources are a local test site over real HTTP whose pages are changed between the report and the re-check;
the store is SQLite in memory; the judged path uses a scripted checker, so nothing here needs a key.
"""

from __future__ import annotations

import json

import httpx
import pytest
from web import Site, article

from deep_research import recheck as rc
from deep_research.fetch.fetcher import Fetcher
from deep_research.llm import ScriptedLLM, Turn
from deep_research.sqlite_store import SqliteStore

SURVEY = "In spring 2025 the survey recorded 1,240 nesting pairs, up from 1,117 pairs in spring 2023, a rise of eleven percent."
OTHER = "The northern lake survey counts nesting pairs at the same twelve shoreline sites every spring."
WINTER = "The January 2026 winter count found 3,050 birds on the lake, close to the ten-year average of 3,000."
MARINA = "Boat traffic near the new marina during May reduced nesting attempts within 300 metres of the jetty."
SITES = "Eight of the twelve sites gained pairs; the two sites nearest the new marina lost pairs in both years."
PRICE = "The permit for a boat mooring costs 45 pounds a year, the council said."


def pages_v1() -> dict:
    return {
        "/robots.txt": (404, "text/plain", b""),
        "/survey": (200, "text/html", article("Northern lake survey", [OTHER, SURVEY, SITES])),  # unchanged
        "/winter": (200, "text/html", article("Winter count", [WINTER])),  # changed: the figure
        "/marina": (200, "text/html", article("Marina study", [MARINA])),  # the page changes elsewhere only
        "/permits": (200, "text/html", article("Mooring permits", [PRICE])),  # goes away
        "/notes": (200, "text/html", article("Field notes", [SITES, "A closing paragraph of field notes, not cited by the report."])),  # changes round a quote
    }


@pytest.fixture
def site():
    s = Site(pages_v1())
    yield s
    s.close()


def fetcher() -> Fetcher:
    return Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0)


def saved_run(site) -> dict:
    """A report whose sentences cite those pages as the run read them, saved as `deep-research export` writes it."""
    store = SqliteStore(":memory:")
    passages, by_path = [], {}
    for path in ("/survey", "/winter", "/marina", "/permits", "/notes"):
        page = store.save_page(fetcher().fetch(site.url(path)))
        by_path[path] = store.passages(page.passage_ids)
        passages += [{"id": pid, "page_id": row["page_id"], "text": row["text"], "url": row["url"], "title": row["title"], "text_hash": row["text_hash"],
                      "fetched_at": "2026-11-28T10:00:00+00:00", "start_char": row["start_char"], "end_char": row["end_char"]} for pid, row in by_path[path].items()]
    pid = {path: next(iter(rows)) for path, rows in by_path.items()}

    def sentence(text, paths, quote, **extra):
        return {"kind": "fact", "part": "body", "section": "What the counts show", "text": text, "claim": text, "passage_ids": [pid[p] for p in paths],
                "check": {"verdict": "supported", "quote": quote, "quote_found": True, "quote_passage": pid[paths[0]], "round": 0}} | extra

    sentences = [
        {"kind": "framing", "part": "body", "section": "What the counts show", "text": "Three kinds of source bear on the question.", "claim": "x", "passage_ids": []},
        sentence("The survey recorded 1,240 nesting pairs in spring 2025.", ["/survey"], "recorded 1,240 nesting pairs"),
        sentence("The January 2026 winter count found 3,050 birds on the lake.", ["/winter"], "found 3,050 birds on the lake"),
        sentence("Boat traffic near the marina in May reduced nesting attempts.", ["/marina"], "Boat traffic near the new marina during May reduced nesting attempts"),
        sentence("A boat mooring permit costs 45 pounds a year.", ["/permits"], "costs 45 pounds a year"),
        sentence("Eight of the twelve sites gained pairs.", ["/notes"], "Eight of the twelve sites gained pairs"),
        sentence("The survey recorded 1,240 pairs and the permit costs 45 pounds.", ["/survey", "/permits"], "recorded 1,240 nesting pairs"),
    ]
    report = {"title": "The lake's nesting birds", "sentences": sentences, "could_not_confirm": [], "not_found": []}
    return {"format": "deep-research run", "version": 1, "run": {"id": "abc123def456", "question": "How are the lake's birds doing?", "status": "done",
            "report": report, "started_at": "2026-11-28T10:00:00+00:00", "settings": {}}, "passages": passages, "pages": [], "findings": [], "claims": [], "events": []}


def changed_site(site):
    site.routes["/winter"] = (200, "text/html", article("Winter count", [WINTER.replace("3,050", "2,100").replace("close to", "well below")]))
    site.routes["/marina"] = (200, "text/html", article("Marina study", [MARINA, "A new paragraph about gulls, added after the report was made."]))
    site.routes["/permits"] = (404, "text/html", b"<h1>Not found</h1>")
    site.routes["/notes"] = (200, "text/html", article("Field notes", ["A new opening paragraph.", SITES + " (Revised: counts reported to the nearest site.)", "A different closing paragraph."]))


def run(data, **options):
    return rc.recheck(data, fetcher=fetcher(), store=SqliteStore(":memory:"), options=rc.RecheckOptions(**options))


def by_text(result):
    return {r["text"]: r for r in result["sentences"]}


def test_nothing_changed_means_nothing_to_judge_and_no_model_call(site):
    data = saved_run(site)
    calls = []
    judge = lambda: ScriptedLLM(lambda req: calls.append(1))  # noqa: E731
    result = run(data, judge=judge, judge_name="scripted")
    assert result["summary"]["claims"] == 6 and result["summary"]["unchanged"] == 6 and result["summary"]["changed"] == 0
    assert not calls and result["method"] == "words"  # a model was available and was never asked
    assert all(e["status"] == "unchanged" for e in result["sources"]) and not rc.has_changes(result)
    assert "Nothing the report rests on is different" in rc.to_markdown(result)


def test_each_source_is_unchanged_changed_or_gone_and_only_affected_claims_are_checked_again(site):
    data = saved_run(site)
    changed_site(site)
    result = run(data)
    status = {e["url"].rsplit("/", 1)[1]: e["status"] for e in result["sources"]}
    assert status == {"survey": "unchanged", "winter": "changed", "marina": "unchanged", "permits": "gone", "notes": "changed"}
    marina = next(e for e in result["sources"] if e["url"].endswith("/marina"))
    assert marina["old_hash"] != marina["new_hash"] and "changed elsewhere" in marina["reason"]  # the page differs, the cited words do not
    assert "no longer on the page" in next(e for e in result["sources"] if e["url"].endswith("/winter"))["reason"]
    assert "could not be reached" in next(e for e in result["sources"] if e["url"].endswith("/permits"))["reason"]
    rows = by_text(result)
    assert rows["The survey recorded 1,240 nesting pairs in spring 2025."]["change"] == "unchanged"
    assert rows["Boat traffic near the marina in May reduced nesting attempts."]["change"] == "unchanged"  # its page changed, its passage did not
    figure = rows["The January 2026 winter count found 3,050 birds on the lake."]
    # Most of its words are there but its figure is not: partly supported now, and the reason names the figure.
    assert figure["change"] == "weaker" and "3,050" in figure["now"]["why"] and figure["before"]["quote"] == "found 3,050 birds on the lake"
    assert rows["A boat mooring permit costs 45 pounds a year."]["change"] == "source_gone"
    # The words the check quoted are still there, though the page round them was rewritten: still supported, nothing judged.
    notes = rows["Eight of the twelve sites gained pairs."]
    assert notes["change"] == "still_supported" and notes["now"]["method"] == "quote" and notes["now"]["start"] is not None
    # One source unchanged and one gone: its old quote covers only the first, so the claim is checked against what can be read, and is weaker.
    mixed = rows["The survey recorded 1,240 pairs and the permit costs 45 pounds."]
    assert mixed["change"] == "weaker" and "1 of its 2 cannot be" in mixed["now"]["why"] and "45" in mixed["now"]["why"]
    s = result["summary"]
    assert (s["unchanged"], s["still_supported"], s["weaker"], s["no_longer_supported"], s["source_gone"], s["changed"]) == (2, 1, 2, 0, 1, 3)
    assert (s["sources_unchanged"], s["sources_changed"], s["sources_gone"]) == (2, 2, 1) and rc.has_changes(result)


def test_a_model_judges_only_the_sentences_whose_sources_changed(site):
    data = saved_run(site)
    changed_site(site)
    judged = []

    def checker():
        def turn(req):  # the passages now say 2,100 birds: the claim's figure is not stated
            judged.append(req.messages[0].text.split("Claim: ", 1)[1].split("\n\nPassages:", 1)[0])
            return Turn(text=json.dumps({"verdict": "unsupported", "quote": "", "reason": "The count is now 2,100, not 3,050."}))

        return ScriptedLLM(turn)

    result = run(data, judge=checker, judge_name="Claude Haiku 5.5")
    assert result["method"] == "model" and result["judge"] == "Claude Haiku 5.5"
    # Only the sentences that needed it were judged: the quote was still there for the notes, the others are unchanged or gone.
    assert sorted(judged) == ["The January 2026 winter count found 3,050 birds on the lake.", "The survey recorded 1,240 pairs and the permit costs 45 pounds."]
    figure = by_text(result)["The January 2026 winter count found 3,050 birds on the lake."]
    assert figure["change"] == "no_longer_supported" and figure["now"]["method"] == "model" and "2,100" in figure["now"]["why"]


def test_a_stop_and_the_source_limit_leave_the_rest_not_re_checked(site):
    data = saved_run(site)
    changed_site(site)
    limited = run(data, max_sources=2)
    assert limited["summary"]["sources_not_read"] == 3 and "reads 2 sources" in next(e for e in limited["sources"] if e["status"] == "not_read")["reason"]
    assert limited["summary"]["not_rechecked"] >= 1
    stopped = rc.recheck(data, fetcher=fetcher(), store=SqliteStore(":memory:"), stopping=lambda: True)
    assert stopped["status"] == "stopped" and stopped["summary"]["not_rechecked"] == stopped["summary"]["claims"] == 6
    assert "stopped before it finished" in rc.to_markdown(stopped) and not site.hits[-1:] == []  # reads were made only in the first runs


def test_a_file_that_was_uploaded_cannot_be_read_again():
    data = saved_run_upload()
    result = rc.recheck(data, fetcher=NoFetch(), store=SqliteStore(":memory:"))
    assert result["summary"]["not_rechecked"] == 1 and result["sources"][0]["status"] == "not_read" and "cannot be read again" in result["sources"][0]["reason"]


class NoFetch:
    def fetch(self, url):
        raise AssertionError(f"fetched {url}")


def saved_run_upload() -> dict:
    p = {"id": 1, "page_id": 1, "text": "Notes about the lake birds and their counts in the spring.", "url": "upload://abcdef123456/notes.md", "title": "notes.md", "text_hash": "ab" * 32}
    report = {"title": "T", "sentences": [{"kind": "fact", "part": "body", "section": "S", "text": "Birds are counted.", "claim": "Birds are counted.", "passage_ids": [1], "check": {}}]}
    return {"format": "deep-research run", "version": 1, "run": {"id": "r1", "question": "Q", "report": report}, "passages": [p]}


def test_a_run_that_cannot_be_re_checked_says_why(site):
    run = {"id": "r", "question": "Q", "report": None}
    with pytest.raises(rc.RecheckError, match="not a run saved by deep-research"):
        rc.check_export({"format": "something else"})
    with pytest.raises(rc.RecheckError, match="ended without a report"):
        rc.check_export({"format": "deep-research run", "run": run, "passages": []})
    with pytest.raises(rc.RecheckError, match="cites no passages"):
        rc.check_export({"format": "deep-research run", "run": run | {"report": {"sentences": [{"text": "x", "passage_ids": []}]}}, "passages": []})
    # A file from a stranger is shape-checked, not trusted: anything out of form is "damaged", never a crash later.
    good = saved_run_upload()
    for bad in (
        {**good, "run": "x"}, {**good, "passages": {"1": "x"}}, {**good, "passages": [{"id": "1", "url": "u", "text": "t"}]},
        {**good, "passages": [{"id": 1, "url": ["u"], "text": "t"}]}, {**good, "run": {**good["run"], "report": {"sentences": ["x"]}}},
        {**good, "run": {**good["run"], "report": {"sentences": [{"text": "x", "passage_ids": ["1"]}]}}},
        {**good, "run": {**good["run"], "report": {"sentences": [{"text": "x", "passage_ids": [True]}]}}},
        {**good, "run": {**good["run"], "report": {"sentences": [{"text": 5, "passage_ids": [1]}]}}},
    ):
        with pytest.raises(rc.RecheckError, match="damaged"):
            rc.check_export(bad)
    assert rc.check_export(good) is good


def test_one_recheck_covers_a_bounded_number_of_claims(site):
    data = saved_run(site)
    result = run(data, max_claims=3)
    assert result["summary"]["claims"] == 6 and result["summary"]["not_rechecked"] == 3 and result["summary"]["unchanged"] == 3
    assert "covers 3 claims" in next(r for r in result["sentences"] if r["change"] == "not_rechecked")["now"]["why"]


def test_the_digest_leads_with_what_changed_and_marks_what_was_already_so(site):
    data = saved_run(site)
    changed_site(site)
    first = run(data)
    md = rc.to_markdown(first)
    assert md.startswith("# Re-check, version 2: The lake's nesting birds\n") and "word match only (no model)" in md
    top = md.split("## What changed", 1)[1].split("## Sources", 1)[0]
    assert "**Now only partly supported**: The January 2026 winter count found 3,050 birds on the lake." in top and "**Source gone**: A boat mooring permit" in top
    assert "Before: supported, on “found 3,050 birds on the lake”" in top and "- Nothing" not in top
    assert "does not search again" in md
    second = run(data) | {"report_version": 3}
    again = rc.to_markdown(second, previous=first)
    assert again.count("(as at the last re-check)") == 3 and again.startswith("# Re-check, version 3:")
    csv_text = rc.to_csv(first)
    assert csv_text.splitlines()[0].startswith("claim_no,section,sentence,before,change") and "Source gone" in csv_text and "Now only partly supported" in csv_text
    assert json.loads(rc.to_json(first))["format"] == "deep-research recheck"


# ---- the command line: recheck, and watch for cron ---------------------------------------------------------------


def test_the_command_line_rechecks_a_saved_run(site, tmp_path, monkeypatch, capsys):
    from deep_research import cli

    monkeypatch.setattr(cli, "check_fetcher", lambda allow_private=False: fetcher())
    saved = tmp_path / "run.json"
    saved.write_text(json.dumps(saved_run(site)), encoding="utf-8")
    changed_site(site)
    assert cli.main(["recheck", "--from", str(saved), "--no-model"]) == 0
    out, err = capsys.readouterr()
    assert out.startswith("# Re-check, version 2:") and "**Source gone**" in out
    assert "6 claims, 2 unchanged, 1 still supported after a change, 2 now only partly supported, 1 with their source gone" in err
    assert cli.main(["recheck", "--from", str(saved), "--no-model", "--fail-on-change", "--format", "csv", "--out", str(tmp_path / "r.csv")]) == 1
    assert (tmp_path / "r.csv").read_text().startswith("claim_no,section")
    assert cli.main(["recheck", "--from", str(tmp_path / "missing.json")]) == 2 and "Cannot read" in capsys.readouterr().err
    (tmp_path / "other.json").write_text('{"format": "x"}')
    assert cli.main(["recheck", "--from", str(tmp_path / "other.json")]) == 2 and "not a run saved by deep-research" in capsys.readouterr().err
    assert cli.main(["recheck"]) == 2 and "Name the run" in capsys.readouterr().err


def test_watch_keeps_each_recheck_as_the_next_version_and_speaks_only_when_a_claim_moves(site, tmp_path, monkeypatch, capsys):
    from deep_research import cli

    monkeypatch.setattr(cli, "check_fetcher", lambda allow_private=False: fetcher())
    saved = tmp_path / "run.json"
    saved.write_text(json.dumps(saved_run(site)), encoding="utf-8")
    folder = tmp_path / "watch"
    watch = ["watch", "--from", str(saved), "--dir", str(folder), "--no-model", "--allow-private"]

    assert cli.main(watch) == 0  # nothing changed: version 2 is kept, and cron has nothing to mail
    out, err = capsys.readouterr()
    assert out == "" and "version 2" in err and sorted(p.name for p in folder.iterdir()) == ["recheck-v2.json", "recheck-v2.md", "report-v1.json"]
    first = (folder / "report-v1.json").read_text()

    changed_site(site)
    assert cli.main(watch) == 0  # claims moved: the digest is printed, as version 3
    out, _ = capsys.readouterr()
    assert out.startswith("# Re-check, version 3:") and "**Source gone**" in out
    assert cli.main(watch) == 0  # the same claims, still moved: version 4 is kept, and nothing new is said
    out, _ = capsys.readouterr()
    assert out == "" and (folder / "recheck-v4.json").is_file()
    assert cli.main(watch + ["--always"]) == 0 and capsys.readouterr().out.startswith("# Re-check, version 5:")
    assert "(as at the last re-check)" in (folder / "recheck-v5.md").read_text()
    # Nothing is overwritten: the report as saved, and every earlier version, are as they were.
    assert (folder / "report-v1.json").read_text() == first
    assert json.loads((folder / "recheck-v2.json").read_text())["summary"]["changed"] == 0
    assert json.loads((folder / "recheck-v3.json").read_text())["report_version"] == 3
    assert cli.main(watch + ["--fail-on-change"]) == 1
