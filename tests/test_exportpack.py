"""The export pack: one HTML file, Word with footnotes, BibTeX, RIS and a CSV of claims, each carrying the evidence."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sys
import zipfile
from xml.etree import ElementTree

import pytest
from test_export import finished_run
from test_graph import corpus  # noqa: F401  (fixture)
from test_checking import PLANTED_STUBBORN

from deep_research import cli
from deep_research.config import demo_config
from deep_research.drafts.parse import _docx
from deep_research.exportpack import (
    ExportError, _cell, bibtex_text, build, claim_rows, docx_bytes, sources_of, to_bibtex, to_csv, to_ris,
)
from deep_research.export import number_citations

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@pytest.fixture
def done(store, corpus):  # noqa: F811
    http, run_id = finished_run(store, corpus[1], demo_config())
    return http, run_id, store.run(run_id)


def cited(store, run):
    return store.passages(number_citations(run["report"]))


def test_the_store_hands_over_the_sha256_of_each_page_text(done, store):
    _, run_id, run = done
    passages = cited(store, run)
    assert passages and all(re.fullmatch(r"[0-9a-f]{64}", p["text_hash"]) for p in passages.values())
    texts = {g["id"]: g for g in store.run_page_texts(run_id)}
    for p in passages.values():  # it is the SHA-256 of the stored page text the passage was cut from
        assert hashlib.sha256(texts[p["page_id"]]["text"].encode("utf-8")).hexdigest() == p["text_hash"]
    assert all(re.fullmatch(r"[0-9a-f]{64}", p["text_hash"]) for p in store.run_pages(run_id) if p["status"] == "ok")


def test_claims_csv_has_a_row_for_each_citation_and_for_what_was_not_confirmed(done, store):
    http, run_id, run = done
    resp = http.get(f"/runs/{run_id}/claims.csv")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/csv")
    assert re.fullmatch(rf'attachment; filename="claims-{run_id}\.csv"', resp.headers["content-disposition"])
    rows = list(csv.DictReader(io.StringIO(resp.text.lstrip("﻿"))))
    passages = cited(store, run)
    cited_rows = [r for r in rows if r["passage_id"]]
    assert {int(r["passage_id"]) for r in cited_rows} == set(passages)
    for r in cited_rows:
        p = passages[int(r["passage_id"])]
        assert r["status"] in ("supported", "partly supported") and r["address"] == p["url"] and r["source_sha256"] == p["text_hash"]
        assert r["source_type"] and r["fetched_at"].startswith("20") and r["mark"].isdigit()
        if r["words_in_source"]:  # the words the check found are in the passage the row cites
            assert r["words_in_source"] in " ".join(p["text"].split())
    assert any(r["words_in_source"] for r in cited_rows)
    unconfirmed = [r for r in rows if r["section"] == "Not confirmed"]
    assert any(r["text"] == PLANTED_STUBBORN and r["status"] == "not confirmed" for r in unconfirmed)


def test_a_cell_a_spreadsheet_would_run_is_defused():
    assert _cell("=HYPERLINK(\"http://x\")") == "'=HYPERLINK(\"http://x\")" and _cell("+1") == "'+1" and _cell("@SUM") == "'@SUM" and _cell("fine") == "fine"
    assert _cell(None) == "" and _cell(3) == "3"


def test_bibtex_and_ris_list_each_page_once_with_the_day_it_was_fetched(done, store):
    http, run_id, run = done
    passages = cited(store, run)
    sources = sources_of(run["report"], passages)
    assert len(sources) == len({p["page_id"] for p in passages.values()})
    bib = http.get(f"/runs/{run_id}/sources.bib")
    assert bib.status_code == 200 and "bibtex" in bib.headers["content-type"] and f'filename="sources-{run_id}.bib"' in bib.headers["content-disposition"]
    assert bib.text.count("@online{dr") == len(sources)
    for src in sources:
        entry = bib.text.split(f"@online{{{src['key']},", 1)[1].split("\n}", 1)[0]
        assert f"url = {{{src['url']}}}" in entry and f"urldate = {{{src['fetched_at']:%Y-%m-%d}}}" in entry
        assert f"text SHA-256 {src['sha256']}" in entry and f"[{src['marks'][0]}]" in entry
    ris = http.get(f"/runs/{run_id}/sources.ris")
    assert ris.status_code == 200 and ris.text.count("TY  - ELEC") == len(sources) == ris.text.count("ER  - ")
    for src in sources:
        assert f"UR  - {src['url']}" in ris.text and f"Y2  - {src['fetched_at']:%Y/%m/%d}/" in ris.text
    assert "\r\n" in ris.text and all(re.match(r"[A-Z0-9]{2}  - ", ln) for ln in ris.text.split("\r\n") if ln)  # every line is a field


def test_text_from_a_page_cannot_break_out_of_a_bibtex_field_or_a_ris_line():
    src = {"key": "dr1", "url": "https://example.org/a?x={1}", "title": "Rock & Roll {50%} #1_x }\n@evil{x, title={y}}", "fetched_at": None, "published": "2025-03", "sha256": "ab" * 32,
           "type_name": "news", "type_rule": "r", "marks": [1, 4], "passages": [1]}
    bib = to_bibtex([src])
    assert bibtex_text(src["title"]) == r"Rock \& Roll \{50\%\} \#1\_x \} @evil\{x, title=\{y\}\}"
    assert bib.count("@") == 1 + bib.count("@evil") and "\n@evil" not in bib and "title = {Rock" in bib
    assert "url = {https://example.org/a?x=%7B1%7D}" in bib and "date = {2025-03}" in bib and "urldate = {" not in bib
    ris = to_ris([src])
    assert all(re.match(r"[A-Z0-9]{2}  - ", ln) for ln in ris.split("\r\n") if ln)  # the title's line break did not start a line of its own
    assert "TI  - Rock & Roll {50%} #1_x } @evil{x, title={y}}" in ris and "DA  - 2025/03" in ris and "PY  - 2025" in ris
    upload = to_bibtex([src | {"url": "upload://abcdef123456/notes.md", "key": "dr2"}])
    assert upload.startswith("% Sources") and "@misc{dr2," in upload and "url =" not in upload and "A file you uploaded." in upload


def docx_parts(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None
        return {n: z.read(n) for n in z.namelist()}


def test_the_word_file_is_well_formed_with_a_footnote_for_each_citation(done, store):
    http, run_id, run = done
    resp = http.get(f"/runs/{run_id}/report.docx")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    assert re.fullmatch(r'attachment; filename="report-[0-9a-f]+\.docx"|attachment; filename="report-' + run_id + r'\.docx"', resp.headers["content-disposition"])
    parts = docx_parts(resp.content)
    assert list(parts)[0] == "[Content_Types].xml"
    for name in ("_rels/.rels", "word/document.xml", "word/_rels/document.xml.rels", "word/styles.xml", "word/settings.xml", "word/footnotes.xml", "docProps/core.xml"):
        ElementTree.fromstring(parts[name])  # well-formed XML
    doc = ElementTree.fromstring(parts["word/document.xml"])
    notes = ElementTree.fromstring(parts["word/footnotes.xml"])
    refs = [int(e.get(W + "id")) for e in doc.iter(W + "footnoteReference")]
    real = [n for n in notes.findall(W + "footnote") if n.get(W + "type") is None]
    assert refs and refs == list(range(1, len(refs) + 1)) and len(real) == len(refs)  # each reference has its note, in order
    assert {n.get(W + "id") for n in notes.findall(W + "footnote") if n.get(W + "type")} == {"-1", "0"}
    # Every style the document uses exists.
    styles = {s.get(W + "styleId") for s in ElementTree.fromstring(parts["word/styles.xml"]).iter(W + "style")}
    used = {e.get(W + "val") for e in doc.iter(W + "pStyle")} | {e.get(W + "val") for e in notes.iter(W + "pStyle")} | {e.get(W + "val") for e in notes.iter(W + "rStyle")}
    assert used <= styles
    # The words are the report's, and each footnote names its source, when it was fetched and the hash.
    text, title = _docx(resp.content)
    first = next(s for s in run["report"]["sentences"] if s["passage_ids"])
    assert first["text"] in text and title == run["report"]["title"] and "Not confirmed" in text
    note_text = " ".join("".join(t.text or "" for t in n.iter(W + "t")) for n in real)
    passages = cited(store, run)
    for p in passages.values():
        assert p["url"] in note_text and p["text_hash"] in note_text
    assert "fetched 20" in note_text and "Words in the source that support the sentence" in note_text
    assert PLANTED_STUBBORN in text and "<w:strike/>" in parts["word/document.xml"].decode()  # struck under Not confirmed


def test_the_word_file_survives_markup_and_control_characters_in_the_text():
    run = {"id": "r1", "question": "Q <&> \x07?", "started_at": None, "cost_usd": None, "report": {
        "title": "T </w:t> & \x0b", "sentences": [{"kind": "fact", "part": "body", "section": "S & <S>", "text": "A <b>claim</b> & \x01more.", "passage_ids": [1], "check": {}}],
        "could_not_confirm": [{"text": "x </w:t>", "reason": "r", "why": "w"}]}}
    passages = {1: {"page_id": 1, "url": "https://e.org/?a=1&b=<2>", "title": "T&T", "fetched_at": None, "published_date": None, "text": "t", "text_hash": "ab" * 32, "source_type": None, "source_reason": None, "canonical_url": None}}
    parts = docx_parts(docx_bytes(run, passages))
    for name in ("word/document.xml", "word/footnotes.xml", "docProps/core.xml"):
        ElementTree.fromstring(parts[name])
    assert "A <b>claim</b> & more." in " ".join(t.text for t in ElementTree.fromstring(parts["word/document.xml"]).iter(W + "t"))


def test_the_single_html_file_runs_offline_and_carries_every_cited_passage(done, store):
    http, run_id, run = done
    resp = http.get(f"/runs/{run_id}/report.html")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/html")
    page = resp.text
    # One file: the stylesheet and script are inside, nothing is loaded, and a policy lets only that script and style run.
    assert "<link" not in page and not re.search(r"<script[^>]+src=", page) and "<style>" in page and "static/" not in page
    policy = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)"', page).group(1)
    assert "default-src 'none'" in policy and "connect-src 'none'" in policy and "'sha256-" in policy and "unsafe" not in policy
    script = re.search(r"<script>(.*?)</script>", page, re.S).group(1)
    style = re.search(r"<style>(.*?)</style>", page, re.S).group(1)
    import base64
    for body in (script, style):
        assert "sha256-" + base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode() in policy
    # Every cited passage is in the page, the words are the store's, and the hash and the fetch time are shown.
    embedded = json.loads(re.search(r'<script type="application/json" id="passages">(.*?)</script>', page, re.S).group(1).replace("\\u0027", "'").replace("\\u003c", "<").replace("\\u003e", ">").replace("\\u0026", "&"))
    passages = cited(store, run)
    assert {int(k) for k in embedded} == set(passages)
    for pid, p in passages.items():
        assert embedded[str(pid)]["text"] == p["text"] and embedded[str(pid)]["sha256"] == p["text_hash"]
        assert p["text_hash"] in page and p["url"] in page
    # Outside its script and style it is the report only: no control that needs a server, and no link to one.
    body = re.sub(r"<(script|style)\b.*?</\1>", "", page, flags=re.S)
    assert "data-replay" in body and "data-hosted" not in body and "Ask this question again" not in body and "Stop the run" not in body
    assert all(h.startswith(("#", "http://", "https://")) for h in re.findall(r'href="([^"]*)"', body)), re.findall(r'href="([^"]*)"', body)
    assert "A file exported from deep-research: it works offline" in body and "In the replay" not in body and "static replay" not in body
    assert body.count("<li value=") == len(number_citations(run["report"]))


def test_the_run_page_offers_the_whole_pack_and_the_margin_shows_the_hash(done, store):
    http, run_id, run = done
    page = http.get(f"/runs/{run_id}").text
    for name in ("report.md", "report.html", "report.docx", "sources.bib", "sources.ris", "claims.csv", "run.json"):
        assert f'href="/runs/{run_id}/{name}" download' in page
    assert re.search(r'<span class="type hash">Text SHA-256 <code>[0-9a-f]{64}</code></span>', page)
    pid = next(iter(cited(store, run)))
    assert re.fullmatch(r"[0-9a-f]{64}", http.get(f"/api/passages/{pid}").json()["sha256"])
    assert "p.sha256" in http.get("/static/run.js").text


def test_a_run_without_a_report_offers_only_markdown(store, corpus):  # noqa: F811
    from fastapi.testclient import TestClient
    from test_api import wait_for
    from test_config import scripted_deps

    from deep_research.api import create_app
    from deep_research.service import ResearchService

    service = ResearchService(scripted_deps(store, corpus[1]))
    http = TestClient(create_app(service))
    run_id = service.start("Where do the birds winter?")
    wait_for(http, run_id, {"awaiting_plan"})
    waiting = http.get(f"/runs/{run_id}/report.docx")
    assert waiting.status_code == 409 and "still waiting for your plan" in waiting.json()["detail"]
    service.stop(run_id)
    stopped = http.get(f"/runs/{run_id}/claims.csv")
    assert stopped.status_code == 409 and "ended without a report" in stopped.json()["detail"]
    assert 'report.docx' not in http.get(f"/runs/{run_id}").text
    assert http.get("/runs/nosuchrun/report.docx").status_code == 404
    with pytest.raises(ExportError, match="no export called"):
        build(store, store.run(run_id), "pdf")


def test_the_command_line_writes_each_file_from_the_database_or_from_a_run_exported_earlier(done, store, tmp_path, monkeypatch, capsys):
    _, run_id, run = done
    monkeypatch.setattr("deep_research.store.open_store", lambda dsn: store)
    monkeypatch.setattr("deep_research.service.dsn_from_env", lambda: "ignored")
    out = tmp_path / "out"
    for fmt, name in (("html", "r.html"), ("docx", "r.docx"), ("bib", "s.bib"), ("ris", "s.ris"), ("csv", "c.csv"), ("md", "r.md")):
        assert cli.main(["export", run_id, "--format", fmt, "--out", str(out / name)]) == 0
        assert (out / name).stat().st_size > 100
    assert zipfile.is_zipfile(out / "r.docx") and (out / "r.html").read_text().startswith("<!doctype html>")
    # From a JSON export, with no database at all.
    assert cli.main(["export", run_id, "--out", str(tmp_path / "run.json")]) == 0
    monkeypatch.setattr("deep_research.store.open_store", lambda dsn: pytest.fail("the database was opened"))
    assert cli.main(["export", "--from", str(tmp_path / "run.json"), "--format", "bib", "--out", "-"]) == 0
    assert "@online{dr1," in capsys.readouterr().out
    assert cli.main(["export", "--from", str(tmp_path / "run.json"), "--format", "docx"]) == 2 and "binary" in capsys.readouterr().err
    assert cli.main(["export", "--from", str(tmp_path / "run.json")]) == 2 and "choose another --format" in capsys.readouterr().err
    assert cli.main(["export"]) == 2 and "Name the run" in capsys.readouterr().err


# ---- the hosted version: the same files, from the visitor's own session only -----------------------------------------

from test_hosted import fake, make, site, start, visitor, wait_for as hosted_wait  # noqa: E402,F401  (fixtures)


def test_hosted_a_visitor_takes_the_pack_away_and_other_visitors_cannot(fake, site):  # noqa: F811
    hosted, _ = make(fake, site)
    mine, other = visitor(hosted), visitor(hosted)
    run_id = start(mine, None).json()["id"]
    start(other, None)
    hosted_wait(mine, run_id, {"awaiting_plan"})
    assert mine.get(f"/runs/{run_id}/claims.csv").status_code == 409  # the plan is not approved yet
    plan = mine.get(f"/api/runs/{run_id}").json()["plan"]
    assert mine.post(f"/api/runs/{run_id}/plan", json={"plan": plan}).status_code == 200
    assert hosted_wait(mine, run_id, {"done", "failed", "stopped"})["status"] == "done"
    page = mine.get(f"/runs/{run_id}").text
    for name in ("report.html", "report.docx", "sources.bib", "sources.ris", "claims.csv", "run.json"):
        assert f'href="/runs/{run_id}/{name}" download' in page
        got = mine.get(f"/runs/{run_id}/{name}")
        assert got.status_code == 200 and got.headers["content-disposition"].startswith("attachment")
        assert other.get(f"/runs/{run_id}/{name}").status_code == 404
    assert zipfile.is_zipfile(io.BytesIO(mine.get(f"/runs/{run_id}/report.docx").content))
    html = mine.get(f"/runs/{run_id}/report.html").text
    assert "<link" not in html and not re.search(r"<script[^>]+src=", html) and "data-hosted" not in re.sub(r"<script.*?</script>", "", html, flags=re.S)


def test_hostile_page_text_stays_text_in_the_single_file_and_the_word_file():
    from pathlib import Path

    from deep_research.exportpack import standalone_run_html
    from deep_research.snapshot import SnapshotStore, load

    data = load(Path(__file__).resolve().parent.parent / "replay" / "data" / "ff96bd1f58ee.json")
    evil = '</script><script>alert(1)</script><img src=x onerror=alert(2)>'
    first = data["passages"][0]
    first["text"] = evil + " " + first["text"]
    first["title"] = evil
    first["url"] = 'https://example.org/"><script>alert(3)</script>'
    store = SnapshotStore([data])
    run = store.run(data["run"]["id"])
    page = standalone_run_html(store, run)
    assert page.count("<script") == 2 and page.count("</script>") == 2 and "<img" not in page  # the data block and the one script: the hostile text opened no tag
    assert "&lt;script&gt;alert(1)" in page and "</script><script>alert" not in page
    blob = re.search(r'<script type="application/json" id="passages">(.*?)</script>', page, re.S).group(1)
    assert json.loads(blob.replace("\\u003c", "<").replace("\\u003e", ">").replace("\\u0026", "&").replace("\\u0027", "'"))[str(first["id"])]["text"].startswith(evil)
    docx = docx_bytes(run, store.passages(number_citations(run["report"])))
    ElementTree.fromstring(docx_parts(docx)["word/footnotes.xml"])  # still well-formed
