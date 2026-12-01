"""Check my draft from the command line and in the background: exports, the stores, the CLI."""

from __future__ import annotations

import csv
import io
import json
import time

import httpx
import pytest
from web import Site, article

from deep_research import cli
from deep_research.drafts.check import CheckOptions, check_draft
from deep_research.drafts.export import to_csv, to_markdown
from deep_research.drafts.parse import parse_text
from deep_research.drafts.service import DraftChecks
from deep_research.fetch.fetcher import Fetcher
from deep_research.sqlite_store import SqliteStore

SURVEY = "In spring 2025 the survey recorded 1,240 nesting pairs, up from 1,117 pairs in spring 2023, a rise of eleven percent."


@pytest.fixture(scope="module")
def site():
    s = Site({
        "/robots.txt": (200, "text/plain", b"User-agent: *\nAllow: /\n"),
        "/survey": (200, "text/html", article("Survey =1+1 results", [SURVEY, "Eight of the twelve sites gained pairs over the two years of counting."])),
        "/slow": (200, "text/html", [b"<html><body><p>" + b"slow words " * 20, b"</p></body></html>"]),
    })
    yield s
    s.close()


def draft_text(site) -> str:
    return (
        "# Lake memo\n\n"
        f"The survey recorded 1,240 nesting pairs in spring 2025 [1].\n\n=HYPERLINK(\"x\") was the count [2]. Pairs rose by 40% in 2020.\n\n"
        f"References\n1. {site.url('/survey')}\n2. A printed note.\n"
    )


def result_for(site):
    return check_draft(parse_text(draft_text(site)), fetcher=Fetcher(httpx.Client(timeout=10), per_host_delay=0), store=SqliteStore(":memory:"), options=CheckOptions())


def test_csv_has_one_row_per_citation_and_uncited_fact_and_no_formulas(site):
    rows = list(csv.DictReader(io.StringIO(to_csv(result_for(site)))))
    verdicts = [r["verdict"] for r in rows]
    assert verdicts.count("supported") == 1 and "no_address" in verdicts and "no_citation" in verdicts
    supported = next(r for r in rows if r["verdict"] == "supported")
    assert "1,240 nesting pairs" in supported["words_in_source"] and len(supported["source_sha256"]) == 64
    # Text from the draft or a page that a spreadsheet would run as a formula is defused.
    assert all(not v.startswith(("=", "+", "@")) for r in rows for v in r.values() if v)
    assert any(v.startswith("'=") for r in rows for v in r.values() if v)


def test_markdown_lists_each_verdict_with_its_evidence(site):
    md = to_markdown(result_for(site))
    assert md.startswith("# Citation check: Lake memo")
    assert "Word match only" in md
    assert "Words found" in md and "No web address" in md and "No citation" in md
    assert "> " in md and "1,240 nesting pairs" in md  # the words found, quoted
    assert "sha256" in md


def test_the_stores_keep_checks(site, tmp_path):
    for store in (SqliteStore(":memory:"), SqliteStore(str(tmp_path / "x.db"))):
        store.save_check("c1", "reading", {"progress": {"stage": "reading"}}, name="memo.md")
        store.save_check("c1", "done", {"summary": {"citations": 2}}, name="memo.md")
        row = store.check("c1")
        assert row["status"] == "done" and row["data"]["summary"]["citations"] == 2 and row["name"] == "memo.md"
        assert [c["id"] for c in store.checks()] == ["c1"]
        assert store.check("nope") is None


def wait(service: DraftChecks, check_id: str, timeout: float = 20.0) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        rec = service.get(check_id)
        if rec["status"] in ("done", "stopped", "failed"):
            return rec
        time.sleep(0.05)
    raise AssertionError("the check did not finish")


def test_the_background_service_reports_progress_and_finishes(site):
    store = SqliteStore(":memory:")
    finished = []
    service = DraftChecks(store=store, fetcher=Fetcher(httpx.Client(timeout=10), per_host_delay=0), on_finish=finished.append)
    check_id = service.start(parse_text(draft_text(site)), name="memo.md")
    rec = wait(service, check_id)
    assert rec["status"] == "done" and rec["data"]["summary"]["supported"] == 1
    assert finished == [check_id]
    assert store.check(check_id)["data"]["id"] == check_id


def test_stopping_a_check(site):
    service = DraftChecks(store=SqliteStore(":memory:"), fetcher=Fetcher(httpx.Client(timeout=10), per_host_delay=2.0))
    urls = "\n".join(f"{i}. {site.url('/slow')}?{i}" for i in range(1, 6))
    claims = " ".join(f"Claim number {i} holds [{i}]." for i in range(1, 6))
    check_id = service.start(parse_text(f"{claims}\n\nReferences\n{urls}\n"))
    service.stop(check_id)
    rec = wait(service, check_id)
    assert rec["status"] == "stopped"


def test_cli_check_writes_each_format(site, tmp_path, capsys):
    path = tmp_path / "memo.md"
    path.write_text(draft_text(site), encoding="utf-8")
    # Local test addresses need --allow-private: by default the CLI fetches public addresses only.
    assert cli.main(["check", str(path), "--no-model", "--allow-private", "--out", str(tmp_path / "out.json")]) == 0
    data = json.loads((tmp_path / "out.json").read_text())
    assert data["format"] == "deep-research draft check" and data["summary"]["supported"] == 1
    assert cli.main(["check", str(path), "--no-model", "--allow-private", "--out", str(tmp_path / "out.csv")]) == 0
    assert "verdict" in (tmp_path / "out.csv").read_text()
    assert cli.main(["check", str(path), "--no-model", "--allow-private"]) == 0
    out = capsys.readouterr()
    assert "# Citation check: Lake memo" in out.out
    assert "1 supported" in out.err or "Words found" in out.out
    # --strict fails when any citation is not supported.
    assert cli.main(["check", str(path), "--no-model", "--allow-private", "--strict", "--out", str(tmp_path / "s.md")]) == 1


def test_cli_check_refuses_private_addresses_by_default(site, tmp_path):
    path = tmp_path / "memo.md"
    path.write_text(f"It holds [1].\n\n[1]: {site.url('/survey')}\n", encoding="utf-8")
    assert cli.main(["check", str(path), "--no-model", "--out", str(tmp_path / "o.json")]) == 0
    cite = json.loads((tmp_path / "o.json").read_text())["sentences"][0]["citations"][0]
    assert cite["verdict"] == "unreadable" and "not a public" in cite["why"]


def test_cli_check_says_when_there_is_no_key(site, tmp_path, monkeypatch, capsys):
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    path = tmp_path / "memo.md"
    path.write_text(draft_text(site), encoding="utf-8")
    assert cli.main(["check", str(path), "--allow-private", "--out", str(tmp_path / "o.md")]) == 0
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_cli_check_bad_file(tmp_path, capsys):
    bad = tmp_path / "x.png"
    bad.write_bytes(b"\x00\x01\x02")
    assert cli.main(["check", str(bad), "--no-model"]) == 2
    assert "DOCX or PDF" in capsys.readouterr().err
