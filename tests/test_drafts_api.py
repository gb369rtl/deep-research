"""Check my draft in the self-hosted web app: paste or upload, follow it, read the verdicts, take them away."""

from __future__ import annotations

import json
import re
import time
from html.parser import HTMLParser

import httpx
import pytest
from fastapi.testclient import TestClient
from test_drafts_parse import docx
from web import Site, article

from deep_research.api import create_app
from deep_research.config import Config, RoleModel
from deep_research.drafts.page import standalone_html
from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps
from deep_research.llm import ScriptedLLM, Turn
from deep_research.search.providers import LocalSearch
from deep_research.service import ResearchService

SURVEY = "In spring 2025 the survey recorded 1,240 nesting pairs, up from 1,117 pairs in spring 2023, a rise of eleven percent."


@pytest.fixture(scope="module")
def site():
    s = Site({
        "/robots.txt": (200, "text/plain", b"User-agent: *\nAllow: /\n"),
        "/survey": (200, "text/html", article("Northern lake survey <2025>", [SURVEY, "Eight of the twelve sites gained pairs."])),
    })
    yield s
    s.close()


def app_for(store, checker=None) -> TestClient:
    roles = {"checker": checker} if checker else {}
    deps = Deps(llm_for=lambda r: roles[r](), search=LocalSearch([]), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)
    config = Config(mode="custom", search="local", roles=(RoleModel("checker", "scripted:checker", "scripted", "checker"),) if checker else ())
    return TestClient(create_app(ResearchService(deps, config=config)))


def draft(site) -> str:
    return f"# Lake memo\n\nThe survey recorded 1,240 nesting pairs in spring 2025 [1]. Pairs rose 40% in 2020.\n\nReferences\n1. {site.url('/survey')}\n"


def finish(http: TestClient, check_id: str) -> dict:
    end = time.monotonic() + 20
    while time.monotonic() < end:
        rec = http.get(f"/api/checks/{check_id}").json()
        if rec["status"] in ("done", "stopped", "failed"):
            return rec
        time.sleep(0.05)
    raise AssertionError("the check did not finish")


def test_paste_follow_and_read(store, site):
    http = app_for(store)
    home = http.get("/").text
    assert 'href="/check"' in home
    form = http.get("/check").text
    assert "Check my draft" in form and "word match" in form  # no checker key: says it is a word match
    res = http.post("/api/checks", json={"text": draft(site)})
    assert res.status_code == 200
    check_id = res.json()["id"]
    assert res.json()["url"] == f"/checks/{check_id}"
    rec = finish(http, check_id)
    assert rec["status"] == "done" and rec["data"]["summary"]["supported"] == 1 and rec["data"]["summary"]["no_citation"] == 1
    page = http.get(f"/checks/{check_id}").text
    assert "Citation check: Lake memo" in page and "Words found" in page and "No citation" in page
    data = json.loads(re.search(r'<script type="application/json" id="check-data">(.*?)</script>', page, re.S).group(1))
    hit = data["cites"]["0.0"]
    assert "1,240 nesting pairs" in data["passages"][str(hit["passage_id"])]["text"][hit["start"]:hit["end"]]
    # The page's title escapes what the source said about itself.
    assert "<2025>" not in page
    assert check_id in http.get("/check").text  # listed under earlier checks


def test_upload_a_docx_through_the_form(store, site):
    http = app_for(store)
    body = '<w:p><w:r><w:t xml:space="preserve">The survey recorded 1,240 nesting pairs in spring 2025.</w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r></w:p>'
    notes = f'<w:footnote w:id="2"><w:p><w:r><w:t>{site.url("/survey")}</w:t></w:r></w:p></w:footnote>'
    res = http.post("/checks", files={"file": ("memo.docx", docx(body, footnotes=notes), "application/octet-stream")}, follow_redirects=False)
    assert res.status_code == 303
    check_id = res.headers["location"].rsplit("/", 1)[-1]
    rec = finish(http, check_id)
    assert rec["name"] == "memo.docx" and rec["data"]["draft"]["format"] == "docx" and rec["data"]["summary"]["supported"] == 1


def test_errors_are_sentences(store, site):
    http = app_for(store)
    assert http.post("/api/checks", json={"text": "  "}).json()["detail"] == "Paste a draft, or choose a file."
    res = http.post("/api/checks", json={"text": "Nothing here cites anything at all, though 40% is a figure."})
    assert res.status_code == 400 and "cites no web addresses" in res.json()["detail"] and "figure" in res.json()["detail"]
    res = http.post("/checks", files={"file": ("x.png", b"\x00\x01\x02", "image/png")})
    assert res.status_code == 400 and "DOCX or PDF" in res.text and "<form" in res.text
    assert http.get("/checks/cnope").status_code == 404


def test_exports(store, site):
    http = app_for(store)
    check_id = http.post("/api/checks", json={"text": draft(site)}).json()["id"]
    finish(http, check_id)
    csv_text = http.get(f"/checks/{check_id}/check.csv")
    assert csv_text.status_code == 200 and "attachment" in csv_text.headers["content-disposition"] and "supported" in csv_text.text
    assert http.get(f"/checks/{check_id}/check.md").text.startswith("# Citation check")
    assert http.get(f"/checks/{check_id}/check.json").json()["format"] == "deep-research draft check"
    html = http.get(f"/checks/{check_id}/check.html").text
    assert "<style>" in html and 'src="' not in html and "Content-Security-Policy" in html
    assert http.get(f"/checks/{check_id}/check.exe").status_code == 404


class _Refs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("link", "script", "img") and (a.get("href") or a.get("src")):
            self.refs.append(a.get("href") or a.get("src"))


def test_the_single_file_export_stands_alone(store, site):
    http = app_for(store)
    check_id = http.post("/api/checks", json={"text": draft(site)}).json()["id"]
    result = finish(http, check_id)["data"]
    html = standalone_html(result)
    parser = _Refs()
    parser.feed(html)
    assert parser.refs == []  # no stylesheet, script or image to fetch: it opens offline
    assert result["sources"][0]["hash"] in html
    # Only the file's own script and style may run (their hashes are in its policy).
    policy = re.search(r'Content-Security-Policy" content="([^"]+)"', html).group(1)
    assert "'sha256-" in policy and "unsafe-inline" not in policy and "connect-src 'none'" in policy
    assert "A file exported from deep-research" in html


def test_a_judged_check_in_the_app(store, site):
    checker = lambda: ScriptedLLM(lambda req: Turn(text=json.dumps({"verdict": "supported", "quote": "recorded 1,240 nesting pairs", "reason": "It says so."})))  # noqa: E731
    http = app_for(store, checker)
    assert "scripted:checker" in http.get("/check").text
    check_id = http.post("/api/checks", json={"text": draft(site)}).json()["id"]
    rec = finish(http, check_id)
    cite = rec["data"]["sentences"][0]["citations"][0]
    assert rec["data"]["method"] == "model" and cite["verdict"] == "supported" and cite["name"] == "Supported"
