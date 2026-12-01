"""Check my draft on the hosted version (PUBLIC_MODE=1), as a visitor uses it.

The word match needs no key; with a key, Claude Haiku 5.5 judges each citation, here a local
fake of the Anthropic API. The cited pages are served by a local test site that the SSRF guard
lets through by an explicit exception for that one address.
"""

from __future__ import annotations

import logging
import time

from test_hosted import fake, make, new_key, site, visitor  # noqa: F401  (fixtures)
from test_drafts_parse import docx
from web import LONG

from deep_research.hosted import keys

SENTENCE = LONG.split(". ")[0] + "."  # a sentence the survey page states word for word


def draft(site) -> str:
    return (
        f"# Survey memo\n\n{SENTENCE} [1] The counts were taken by satellite [2]. "
        f"The metadata service said so [3]. Pairs rose 40% in 2020.\n\n"
        f"References\n1. {site.url('/survey')}\n2. {site.url('/method')}\n3. http://169.254.169.254/latest/meta-data/\n"
    )


def finish(http, check_id: str, timeout: float = 30) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        rec = http.get(f"/api/checks/{check_id}").json()
        if rec.get("status") in ("done", "stopped", "failed"):
            return rec
        time.sleep(0.1)
    raise AssertionError("the check did not finish")


def cite(rec: dict, start: str) -> dict:
    return next(s for s in rec["data"]["sentences"] if s["claim"].startswith(start))["citations"][0]


def test_a_word_match_check_without_a_key(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    home = http.get("/").text
    assert 'href="/check"' in home and "Check my draft" in home
    form = http.get("/check").text
    assert "Your Anthropic API key (optional)" in form and "word match" in form and "Not legal advice" in form
    res = http.post("/api/checks", json={"text": draft(site)})
    assert res.status_code == 200, res.text
    rec = finish(http, res.json()["id"])
    assert rec["status"] == "done" and rec["data"]["method"] == "words" and rec["data"]["judge"] is None
    assert cite(rec, SENTENCE[:20])["verdict"] == "supported"
    # The cloud metadata service is never read.
    metadata = cite(rec, "The metadata service")
    assert metadata["verdict"] == "unreadable" and "not a public" in metadata["why"]
    page = http.get(f"/checks/{rec['id']}").text
    assert "Live: word match, no model" in page and "Word match only" in page and "Kept only in your session" in page
    assert http.get(f"/checks/{rec['id']}/check.html").status_code == 200
    assert rec["id"] in http.get("/check").text  # listed in the session's checks


def test_without_javascript_the_form_runs_the_word_match(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    res = http.post("/checks", data={"text": draft(site)}, follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"].startswith("/checks/")
    res = http.post("/checks", data={"text": "No citations, though 40% is a figure here."})
    assert res.status_code == 400 and "cites no web addresses" in res.text


def test_a_judged_check_on_a_key_and_the_key_written_nowhere(fake, site, tmp_path, monkeypatch, caplog, capfd):
    monkeypatch.chdir(tmp_path)
    caplog.set_level(logging.DEBUG)
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    key = new_key("ok")
    seen = []
    res = http.post("/api/checks", json={"text": draft(site)}, headers={keys.HEADER: key})
    assert res.status_code == 200, res.text
    seen.append(res.text)
    rec = finish(http, res.json()["id"])
    assert rec["data"]["method"] == "model" and rec["data"]["judge"] == "Claude Haiku 5.5"
    assert cite(rec, SENTENCE[:20])["verdict"] == "supported" and cite(rec, SENTENCE[:20])["method"] == "model"
    assert rec["data"]["usage"]["calls"] >= 1 and rec["data"]["usage"]["spend_cap_usd"] == 0.5
    for path in (f"/checks/{rec['id']}", f"/api/checks/{rec['id']}", "/check", "/"):
        seen.append(http.get(path).text)
    for fmt in ("html", "csv", "md", "json"):
        seen.append(http.get(f"/checks/{rec['id']}/check.{fmt}").text)
    assert "Live: Claude Haiku 5.5 on your key" in http.get(f"/checks/{rec['id']}").text
    # The key went to the (fake) Anthropic API, and nowhere else.
    assert any(r["key"] == key for r in fake.requests)
    session = next(iter(hosted.sessions.values()))
    written = "\n".join(seen) + session.store.dump() + caplog.text + "".join(capfd.readouterr())
    written += "".join(p.read_text(errors="ignore") for p in tmp_path.rglob("*") if p.is_file())
    assert key not in written
    assert session.key is None  # dropped when the check ended


def test_a_bad_key_is_refused_before_anything_is_read(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    res = http.post("/api/checks", json={"text": draft(site)}, headers={keys.HEADER: new_key("invalid")})
    assert res.status_code == 400 and "did not accept this key" in res.json()["detail"]
    assert all(not s.runs for s in hosted.sessions.values())


def test_another_session_cannot_see_a_check(fake, site):
    hosted, _ = make(fake, site)
    a, b = visitor(hosted), visitor(hosted)
    check_id = a.post("/api/checks", json={"text": draft(site)}).json()["id"]
    finish(a, check_id)
    assert b.get(f"/api/checks/{check_id}").status_code == 404
    assert b.get(f"/checks/{check_id}/check.json").status_code == 404
    assert check_id not in b.get("/check").text


def test_ending_the_session_deletes_the_check(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    check_id = http.post("/api/checks", json={"text": draft(site)}).json()["id"]
    finish(http, check_id)
    http.post("/api/session/end")
    res = http.get(f"/api/checks/{check_id}")
    assert res.status_code == 410 and "deleted" in res.json()["detail"]


def test_limits_on_drafts(fake, site):
    hosted, _ = make(fake, site, draft_chars=500, upload_bytes=2_000, check_sources=1, runs_per_ip_per_hour=2)
    http = visitor(hosted)
    res = http.post("/api/checks", json={"text": draft(site) + "x" * 600})
    assert res.status_code == 400 and "500 characters" in res.json()["detail"]
    big = docx("<w:p><w:r><w:t>" + "word " * 2000 + "</w:t></w:r></w:p>")
    res = http.post("/api/checks", files={"file": ("big.docx", big + b"0" * 70_000, "application/octet-stream")})
    assert res.status_code == 413 and "MB" in res.json()["detail"]
    rec = finish(http, http.post("/api/checks", json={"text": draft(site)}).json()["id"])
    over = cite(rec, "The counts were taken")
    assert over["verdict"] == "not_checked" and "1 source" in over["why"]
    second = http.post("/api/checks", json={"text": draft(site)})
    res = http.post("/api/checks", json={"text": draft(site)})
    assert res.status_code == 409 and "still working" in res.json()["detail"]  # one at a time per session
    finish(http, second.json()["id"])
    res = http.post("/api/checks", json={"text": draft(site)})
    assert res.status_code == 429 and "2 runs and checks in the last hour" in res.json()["detail"]


def test_a_check_counts_against_the_places_on_the_server(fake, site):
    hosted, _ = make(fake, site, concurrent_runs=1, page_seconds=5.0)
    a, b = visitor(hosted), visitor(hosted)
    slow = "\n".join(f"{i}. {site.url('/survey')}?{i}" for i in range(1, 8))
    claims = " ".join(f"Claim {i} holds [{i}]." for i in range(1, 8))
    first = a.post("/api/checks", json={"text": f"{claims}\n\nReferences\n{slow}\n"})
    assert first.status_code == 200
    # Seven reads of one host, a second apart: the first check holds the server's one place for several seconds.
    res = b.post("/api/checks", json={"text": draft(site)})
    assert res.status_code == 503 and "busy" in res.json()["detail"]
    finish(a, first.json()["id"], timeout=60)
    assert b.post("/api/checks", json={"text": draft(site)}).status_code == 200
