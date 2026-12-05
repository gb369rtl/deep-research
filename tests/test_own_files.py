"""Your own files as the only sources: uploaded, stored, and the only thing a report may cite, enforced in code."""

from __future__ import annotations

import time

import httpx
import pytest
from fastapi.testclient import TestClient
from scripted_roles import searcher_llm, supervisor_llm
from test_api import wait_for
from test_checking import oracle_checker, planting_writer
from test_drafts_parse import docx
from test_sources import SCRIPTED, NoWebSearch
from web import LONG, tiny_pdf

from deep_research import cli
from deep_research.api import create_app
from deep_research.checking import enforce_sources
from deep_research.config import live_config
from deep_research.fetch.fetcher import Fetcher, FetchResult
from deep_research.files import FileError, is_upload, read_file, store_file
from deep_research.graph import Deps
from deep_research.options import OptionsError, parse_options
from deep_research.service import ResearchService

NOTE_A = ("# Field notes on predators\n\n" + LONG * 3 + "\n\nKey fact about predators for the northern population.\n").encode()
NOTE_B = ("Breeding sites memo\n\n" + LONG * 3 + "\n\nKey fact about breeding sites for the northern population.\n").encode()


class NoFetch:
    """A run on your files must not fetch anything: any fetch fails the test."""

    def __init__(self):
        self.calls = 0

    def fetch(self, url):
        self.calls += 1
        raise AssertionError(f"a run on your own files fetched {url}")


def test_files_of_each_kind_become_stored_text():
    md = read_file(NOTE_A, "notes.md")
    assert md.ok and is_upload(md.url) and md.url.endswith("/notes.md") and md.source_reason == "a file you uploaded"
    body = '<w:p><w:r><w:t xml:space="preserve">' + LONG * 2 + "</w:t></w:r></w:p>"
    assert read_file(docx(body), "memo.docx").ok
    assert read_file(tiny_pdf("Population survey report: counts rose eleven percent between the two most recent spring surveys at all twelve sites."), "r.pdf").ok
    html = read_file(b"<!doctype html><html><head><title>Page</title></head><body><article><p>" + (LONG * 2).encode() + b"</p></article></body></html>", "page.html")
    assert html.ok and html.title == "Page"
    assert read_file(b"short", "tiny.txt").status == "not_text"
    with pytest.raises(FileError, match="PDF, DOCX"):
        read_file(b"\x00\x01\x02\x03", "image.png")
    with pytest.raises(FileError, match="larger"):
        read_file(b"x" * 2000, "big.txt", max_bytes=1000)
    # The stored address can never be fetched: it is not a web address.
    assert Fetcher(httpx.Client()).fetch(md.url).status == "unavailable"


def test_the_files_choice_is_checked():
    opts = parse_options({"sources": {"mode": "files", "files": [3, 4, "4"]}}, web_search=False)
    assert opts.mode == "files" and opts.files == (3, 4) and opts.mine and opts.describe() == "only your 2 files"
    with pytest.raises(OptionsError, match="at least one file"):
        parse_options({"sources": {"mode": "files", "files": []}})
    with pytest.raises(OptionsError, match="at most"):
        parse_options({"sources": {"mode": "files", "files": list(range(1, 40))}})


def test_a_citation_outside_the_sources_is_rejected_by_code(store):
    """Whatever wrote the draft, a sentence citing a passage that is not in your files leaves the report."""
    mine = store.save_page(read_file(NOTE_A, "notes.md"))
    other = store.save_page(FetchResult("https://example.org/x", "https://example.org/x", "ok", "text/html", "Other", LONG * 3))
    draft = {"sentences": [
        {"text": "Framing.", "kind": "framing", "claim": "", "passage_ids": [], "section": "A", "order": 0},
        {"text": "From my file.", "kind": "fact", "claim": "From my file.", "passage_ids": mine.passage_ids[:1], "section": "A", "order": 1},
        {"text": "From elsewhere.", "kind": "fact", "claim": "From elsewhere.", "passage_ids": other.passage_ids[:1], "section": "A", "order": 2},
        {"text": "The count rose 40% in 2020, as everyone knows.", "kind": "framing", "claim": "", "passage_ids": [], "section": "A", "order": 3},
    ], "disagreements": [{"topic": "t", "positions": [{"claim": "x", "passage_ids": other.passage_ids[:1]}, {"claim": "y", "passage_ids": mine.passage_ids[:1]}]}],
        "could_not_confirm": []}
    kept, rule = enforce_sources(store, draft, [mine.id], files=True)
    texts = [s["text"] for s in kept["sentences"]]
    assert texts == ["Framing.", "From my file."]
    assert rule == {"mode": "files", "sources": 1, "rejected_citations": 2, "uncited_facts_removed": 1}  # a sentence and a disagreement
    why = {c["text"]: c["why"] for c in kept["could_not_confirm"]}
    assert "outside your files" in why["From elsewhere."] and "cites none of your files" in why["The count rose 40% in 2020, as everyone knows."]
    assert kept["disagreements"] == []  # a disagreement needs both sides from your files


@pytest.fixture
def files_server(store):
    sup = supervisor_llm(["What is known about predators?", "What is known about breeding sites?"])
    roles = {"supervisor": lambda: sup, "searcher": searcher_llm, "writer": planting_writer, "checker": oracle_checker}
    web, fetch = NoWebSearch(), NoFetch()
    deps = Deps(llm_for=lambda r: roles[r](), search=web, fetcher=fetch, store=store)
    service = ResearchService(deps, config=live_config(SCRIPTED, env={}))
    return TestClient(create_app(service)), service, web, fetch


def test_a_run_on_your_files_reads_and_cites_nothing_else(files_server):
    http, service, web, fetch = files_server
    up = http.post("/api/files", files=[("files", ("notes.md", NOTE_A, "text/markdown")), ("files", ("memo.txt", NOTE_B, "text/plain")),
                                        ("files", ("x.png", b"\x00\x01\x02", "image/png"))])
    assert up.status_code == 200
    stored = up.json()["files"]
    assert [f["status"] for f in stored] == ["ok", "ok", "refused"] and "PDF, DOCX" in stored[2]["why"]
    ids = [f["id"] for f in stored if f["status"] == "ok"]
    resp = http.post("/runs", data={"question": "How is the northern population changing?"}, follow_redirects=False)
    run_id = resp.headers["location"].rsplit("/", 1)[-1]
    wait_for(http, run_id, {"awaiting_plan"})
    assert 'value="files"' in http.get(f"/runs/{run_id}").text  # the plan editor offers "Only my files"
    plan = ["What is known about predators?", "What is known about breeding sites?"]
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": plan, "sources": {"mode": "files", "files": ids}}).status_code == 200
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed"}) == "done"
    run = http.get(f"/api/runs/{run_id}").json()
    cited = {pid for s in run["report"]["sentences"] for pid in s["passage_ids"]}
    assert cited and all(is_upload(p["url"]) for p in service.deps.store.passages(cited).values())
    assert run["report"]["sources_rule"]["mode"] == "files" and run["report"]["sources_rule"]["sources"] == 2
    assert web.calls == 0 and fetch.calls == 0
    page = http.get(f"/runs/{run_id}").text
    assert "only your 2 files" in page and "Cited only" in page
    assert 'href="upload://' not in page  # a file is not a link


def test_a_missing_file_stops_the_run_with_a_sentence(files_server):
    http, service, _, _ = files_server
    resp = http.post("/runs", data={"question": "Anything?"}, follow_redirects=False)
    run_id = resp.headers["location"].rsplit("/", 1)[-1]
    wait_for(http, run_id, {"awaiting_plan"})
    http.post(f"/api/runs/{run_id}/plan", json={"plan": ["One?"], "sources": {"mode": "files", "files": [9999]}})
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed"}) == "failed"
    assert "could not be found" in http.get(f"/api/runs/{run_id}").json()["error"]


def test_ask_with_files_on_the_command_line(monkeypatch, tmp_path, capsys):
    a, b = tmp_path / "notes.md", tmp_path / "memo.txt"
    a.write_bytes(NOTE_A)
    b.write_bytes(NOTE_B)
    monkeypatch.setenv("DEEP_RESEARCH_DSN", f"sqlite:///{tmp_path / 'r.db'}")
    for k in ("ANTHROPIC_API_KEY", "TAVILY_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    code = cli.main(["ask", "What changed?", "--files", str(a), str(b), "--yes"])
    err = capsys.readouterr().err
    assert code == 2 and "ANTHROPIC_API_KEY" in err  # files need a model key, and no search key
    assert "TAVILY" not in err
    assert cli.main(["ask", "What changed?", "--files", str(tmp_path / "missing.pdf"), "--yes"]) == 2
    assert "Cannot read" in capsys.readouterr().err


def test_store_file_reports_what_it_stored(store):
    f = store_file(store, NOTE_A, "../../etc/notes.md")
    assert f.name == "notes.md" and f.status == "ok" and f.passages >= 1 and len(f.sha256) == 64


# ---- the hosted version -----------------------------------------------------------------------------

from test_hosted import fake, make, new_key, site, start, visitor, wait_for as hosted_wait  # noqa: E402,F401  (fixtures)

from deep_research.hosted import keys  # noqa: E402


def test_hosted_a_key_run_on_your_files_fetches_nothing(fake, site):  # noqa: F811
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    key = new_key("ok")
    assert http.post("/api/files", files=[("files", ("notes.md", NOTE_A, "text/markdown"))]).status_code == 404  # no session yet
    run_id = start(http, key).json()["id"]
    hosted_wait(http, run_id, {"awaiting_plan"})
    up = http.post("/api/files", files=[("files", ("notes.md", NOTE_A, "text/markdown")), ("files", ("memo.txt", NOTE_B, "text/plain"))])
    assert up.status_code == 200, up.text
    ids = [f["id"] for f in up.json()["files"]]
    hits = len(site.hits)
    plan = http.get(f"/api/runs/{run_id}").json()["plan"]
    resp = http.post(f"/api/runs/{run_id}/plan", json={"plan": plan, "sources": {"mode": "files", "files": ids}}, headers={keys.HEADER: key})
    assert resp.status_code == 200, resp.text
    done = hosted_wait(http, run_id, {"done", "failed", "stopped"})
    assert done["status"] == "done", done.get("error")
    assert len(site.hits) == hits  # nothing was fetched: the run read only the files
    cited = {pid for s in done["report"]["sentences"] for pid in s["passage_ids"]}
    session = next(iter(hosted.sessions.values()))
    assert cited and all(is_upload(p["url"]) for p in session.store.passages(cited).values())


def test_hosted_file_limits_and_other_sessions(fake, site):  # noqa: F811
    hosted, _ = make(fake, site, files=2, file_bytes=5_000, session_file_bytes=40_000)
    a, b = visitor(hosted), visitor(hosted)
    run_a = start(a, None).json()["id"]
    run_b = start(b, None).json()["id"]
    many = a.post("/api/files", files=[("files", (f"f{i}.md", NOTE_A, "text/markdown")) for i in range(3)])
    assert many.status_code == 413 and "at most 2 files" in many.json()["detail"]
    over = a.post("/api/files", files=[("files", ("huge.md", NOTE_A * 30, "text/markdown"))])
    assert over.status_code == 200 and over.json()["files"][0]["status"] == "refused" and "larger" in over.json()["files"][0]["why"]
    ok = a.post("/api/files", files=[("files", ("notes.md", NOTE_A, "text/markdown"))]).json()["files"][0]
    assert ok["status"] == "ok"
    spent = a.post("/api/files", files=[("files", ("again.md", NOTE_A * 30, "text/markdown"))])
    assert spent.status_code == 413 and "the most it takes" in spent.json()["detail"]  # the session's total
    # Another session cannot use this one's file: its number means nothing in a different store.
    hosted_wait(b, run_b, {"awaiting_plan"})
    plan = b.get(f"/api/runs/{run_b}").json()["plan"]
    b.post(f"/api/runs/{run_b}/plan", json={"plan": plan, "sources": {"mode": "files", "files": [ok["id"]]}})
    failed = hosted_wait(b, run_b, {"done", "failed", "stopped"})
    assert failed["status"] == "failed" and "could not be found" in failed["error"]
    assert run_a in next(s for s in hosted.sessions.values() if run_a in s.runs).runs


def test_hosted_files_held_by_all_sessions_together_are_capped(fake, site):  # noqa: F811
    """Every file is kept in memory until its session ends, so the server holds a fixed total: a few visitors cannot fill the 600 MB."""
    one = len(NOTE_A) + 400  # about the size of one upload request
    hosted, _ = make(fake, site, total_file_bytes=2 * one + 100)
    a, b = visitor(hosted), visitor(hosted)
    start(a, None), start(b, None)
    send = lambda http: http.post("/api/files", files=[("files", ("notes.md", NOTE_A, "text/markdown"))])  # noqa: E731
    assert send(a).status_code == 200 and send(a).status_code == 200
    full = send(b)
    assert full.status_code == 503 and "holding as many uploaded files as it can" in full.json()["detail"]
    assert next(s for s in hosted.sessions.values()).file_bytes > 0 and sum(s.file_bytes for s in hosted.sessions.values()) <= hosted.limits.total_file_bytes
    hosted.end(next(s for s in hosted.sessions.values() if s.file_bytes))  # the first session ends: its files are gone with it
    assert send(b).status_code == 200


def test_hosted_memory_is_handed_back_when_a_run_ends(fake, site, monkeypatch):  # noqa: F811
    from deep_research.hosted import sessions

    released = []
    monkeypatch.setattr(sessions, "release_memory", lambda: released.append(1))
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    run_id = start(http, None).json()["id"]
    hosted_wait(http, run_id, {"awaiting_plan"})
    plan = http.get(f"/api/runs/{run_id}").json()["plan"]
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": plan}).status_code == 200
    assert hosted_wait(http, run_id, {"done", "failed", "stopped"})["status"] == "done"
    for _ in range(50):  # the run's end is reported from its thread, just after the status changes
        if released:
            break
        time.sleep(0.1)
    assert released
