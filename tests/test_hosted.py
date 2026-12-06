"""The hosted version (PUBLIC_MODE=1), as a visitor uses it.

Runs on a visitor's key go to a local fake of the Anthropic API (fake_anthropic.py),
so nothing here needs a key or costs anything. The listed pages are served by a
local test site, which the SSRF guard lets through by an explicit exception for
that one address; everything else is guarded as in production.

Covered: the stand-in end to end; the key never written anywhere (logs, files, the
database, responses, the built site); Anthropic's errors as sentences; the spend
cap stopping a run; one session's data never visible to another; expiry deleting
the data; the limits (runs at once, runs per address, run time, pages, question
length, the cap's maximum); the SSRF guard on listed pages; the security headers
and the access log.
"""

from __future__ import annotations

import logging
import re
import secrets
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fake_anthropic import FakeAnthropic
from fastapi.testclient import TestClient
from web import LONG, Site, article

from deep_research import cli
from deep_research.demo import SAMPLE_QUESTION
from deep_research.fetch.guard import Guard
from deep_research.hosted import keys
from deep_research.hosted.app import COOKIE, create_public_app
from deep_research.hosted.limits import EXAMPLE_QUESTION, LIMITS
from deep_research.hosted.sessions import Hosted
from deep_research.replay import build

QUESTION = "What does the evidence say about the effect of the survey's method on its counts?"
DATA = Path(__file__).resolve().parent.parent / "replay" / "data"


@pytest.fixture(scope="module")
def fake():
    f = FakeAnthropic()
    yield f
    f.close()


@pytest.fixture(scope="module")
def site():
    s = Site({
        "/robots.txt": (200, "text/plain", b"User-agent: *\nAllow: /\n"),
        "/survey": (200, "text/html", article("Annual survey of the northern population", [LONG * 4, LONG * 3], published="2025-03-10")),
        "/method": (200, "text/html", article("How the survey counts", [LONG * 3, "Counts are taken at twelve sites each spring by the same team."])),
        "/to-metadata": (302, "text/html", b"", {"Location": "http://169.254.169.254/latest/meta-data/"}),
    })
    yield s
    s.close()


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make(fake, site, **limits) -> tuple[Hosted, Clock]:
    clock = Clock()
    guard = Guard(allow=frozenset({("127.0.0.1", site.server.server_address[1])}))
    hosted = Hosted(replace(LIMITS, **limits), anthropic_url=fake.url, guard=guard, clock=clock)
    return hosted, clock


def visitor(hosted: Hosted) -> TestClient:
    """One visitor: a browser with its own cookies, on an app sharing `hosted` with other visitors."""
    return TestClient(create_public_app(hosted, sweep=False))


def new_key(kind: str = "ok") -> str:
    return f"sk-ant-test-{kind}-{secrets.token_hex(12)}"


def wait_for(http: TestClient, run_id: str, statuses: set[str], timeout: float = 60) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        body = http.get(f"/api/runs/{run_id}").json()
        if body.get("status") in statuses:
            return body
        time.sleep(0.1)
    raise AssertionError(f"run {run_id} stuck at {body.get('status')}")


def start(http: TestClient, key: str | None, question: str | None = None, model: str = "claude-haiku-5-5"):
    """Start a run: on `key`, or the stand-in (which answers only its sample question) when there is none."""
    question = question or (QUESTION if key else SAMPLE_QUESTION)
    headers = {keys.HEADER: key} if key else {}
    return http.post("/api/runs", json={"question": question, "model": model, "standin": key is None}, headers=headers)


def approve(http: TestClient, run_id: str, key: str | None, urls: list[str], **extra):
    plan = http.get(f"/api/runs/{run_id}").json()["plan"]
    body = {"plan": plan, "sources": {"mode": "mine", "urls": urls}, **extra}
    return http.post(f"/api/runs/{run_id}/plan", json=body, headers={keys.HEADER: key} if key else {})


def key_run(http: TestClient, site: Site, key: str, **extra) -> str:
    resp = start(http, key)
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["id"]
    wait_for(http, run_id, {"awaiting_plan"})
    resp = approve(http, run_id, key, [site.url("/survey"), site.url("/method")], **extra)
    assert resp.status_code == 200, resp.text
    return run_id


# ---- the stand-in -----------------------------------------------------------------------------


def test_a_stand_in_session_from_question_to_report(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    home = http.get("/").text
    assert "Your Anthropic API key" in home and "Used only for this session, sent only to Anthropic, never stored or logged." in home
    assert 'href="https://console.anthropic.com/"' in home and "Try without a key" in home and 'class="mode">Live<' in home

    resp = start(http, None)
    run_id = resp.json()["id"]
    assert resp.status_code == 200 and COOKIE in resp.cookies
    wait_for(http, run_id, {"awaiting_plan"})
    plan_page = http.get(f"/runs/{run_id}").text
    assert "Stand-in: scripted models on an invented sample, not a real model" in plan_page
    assert "https://sample.invalid/survey-2025" in plan_page and "$0.00" in plan_page
    resp = http.post(f"/api/runs/{run_id}/plan", json={"plan": http.get(f"/api/runs/{run_id}").json()["plan"], "contested": True})
    assert resp.status_code == 200, resp.text
    run = wait_for(http, run_id, {"done", "failed", "stopped"})
    assert run["status"] == "done" and run["settings"]["mode"] == "demo"

    report = http.get(f"/runs/{run_id}").text
    assert "Stand-in: scripted models on an invented sample, not a real model" in report
    assert "Not confirmed" in report and "The marina has been closed since 2025." in report.split('id="errata"')[1]
    assert "Kept only in your session" in report and "End my session and delete everything now" in report
    pid = re.search(r'data-passage="(\d+)"', report).group(1)
    assert "invented" in http.get(f"/api/passages/{pid}").json()["text"] + report
    md = http.get(f"/runs/{run_id}/report.md")
    assert md.status_code == 200 and md.headers["content-disposition"].startswith("attachment")
    assert "Made with the demo" in md.text  # the Markdown says what made it, too
    assert run_id in http.get("/").text  # the session's runs are listed on its home page


def test_without_javascript_only_the_stand_in_starts(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    resp = http.post("/runs", data={"question": SAMPLE_QUESTION, "standin": "1"}, follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].startswith("/runs/")
    resp = http.post("/runs", data={"question": "Anything?"})
    assert resp.status_code == 400 and "needs JavaScript" in resp.text


# ---- the stand-in answers only its own sample question ---------------------------------------------


def test_the_home_page_says_what_the_stand_in_answers(fake, site):
    """The visitor reads, before choosing, that without a key only the sample question is answered; the sample is one click."""
    home = visitor(make(fake, site)[0]).get("/").text
    hint = home.split('id="standin-hint"')[1].split("</p>")[0]
    assert "answers only its sample question" in hint and SAMPLE_QUESTION in hint and "lake" in hint
    assert f'id="use-sample" data-question="{SAMPLE_QUESTION}"' in hint
    assert 'id="standin-note"' in home and 'id="standin-note" role="status" hidden' in home  # said only when needed
    # Visitors who bring a key keep the recorded runs' question, untouched.
    assert f'id="use-example" data-question="{EXAMPLE_QUESTION}"' in home and "Use the question of the recorded runs" in home


def test_the_stand_in_refuses_a_question_it_cannot_answer_and_starts_nothing(fake, site):
    """Over the API: a 400 that names the sample question. No session, no run, and nothing counted against the visitor's hour."""
    hosted, _ = make(fake, site, runs_per_ip_per_hour=1)
    http = visitor(hosted)
    resp = start(http, None, EXAMPLE_QUESTION)  # the US minimum wage question of the recorded runs
    body = resp.json()
    assert resp.status_code == 400 and COOKIE not in resp.cookies
    assert body["sample_question"] == SAMPLE_QUESTION
    assert "answers only its own sample question" in body["detail"] and SAMPLE_QUESTION in body["detail"] and "key" in body["detail"]
    assert not hosted.sessions and hosted.working_count() == 0
    assert "Your runs in this session" not in http.get("/").text
    # The refusal was not a run: the one run an hour this visitor's address gets is still theirs.
    ok = start(http, None, SAMPLE_QUESTION)
    assert ok.status_code == 200, ok.text
    wait_for(http, ok.json()["id"], {"awaiting_plan"})


def test_the_stand_in_takes_its_sample_question_however_it_is_typed(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    typed = "  " + SAMPLE_QUESTION.upper().replace(" ", "\n ", 3) + "  "
    resp = start(http, None, typed)
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["id"]
    run = wait_for(http, run_id, {"awaiting_plan"})
    assert run["question"] == SAMPLE_QUESTION  # recorded as the sample's own question, not as typed


def test_a_visitor_with_a_key_can_still_ask_the_recorded_runs_question(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    resp = start(http, new_key(), EXAMPLE_QUESTION)
    assert resp.status_code == 200, resp.text
    wait_for(http, resp.json()["id"], {"awaiting_plan"})
    assert EXAMPLE_QUESTION in http.get(f"/runs/{resp.json()['id']}").text


def test_without_javascript_the_sample_question_replaces_another_and_waits_to_be_chosen(fake, site):
    """The form posts the stand-in's button: another question starts nothing, the box now holds the sample, and the page says so."""
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    resp = http.post("/runs", data={"question": EXAMPLE_QUESTION, "standin": "1"}, follow_redirects=False)
    assert resp.status_code == 200 and "location" not in resp.headers and COOKIE not in resp.cookies and not hosted.sessions
    textarea = re.search(r'<textarea[^>]*>(.*?)</textarea>', resp.text, re.S).group(1)
    assert textarea == SAMPLE_QUESTION and "minimum wage" not in textarea
    note = resp.text.split('id="standin-note"')[1].split("</p>")[0]
    assert "hidden" not in note.split(">")[0] and "only its own sample question" in note and "in the box now" in note and "again" in note
    # Choosing it again, with the sample in the box, starts the run.
    again = http.post("/runs", data={"question": SAMPLE_QUESTION, "standin": "1"}, follow_redirects=False)
    assert again.status_code == 303 and again.headers["location"].startswith("/runs/")
    wait_for(http, again.headers["location"].rsplit("/", 1)[1], {"awaiting_plan"})
    # Nothing to say when the sample was already there: the home page carries no note.
    assert 'id="standin-note" role="status" hidden' in http.get("/").text


# ---- the key ------------------------------------------------------------------------------------


def test_the_key_is_never_written_anywhere(fake, site, tmp_path, monkeypatch, caplog, capfd):
    """A fake key through a whole run, a failure that repeats the key in Anthropic's message, and a refused key:
    the key reaches the fake Anthropic API in its header, and appears in nothing written."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    caplog.set_level(logging.DEBUG)
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    good, revoked, invalid = new_key("ok"), new_key("revoked"), new_key("invalid")
    seen: list[str] = []

    def keep(resp):
        seen.append(resp.text)
        seen.append(str(dict(resp.headers)))
        return resp

    keep(http.get("/"))
    check = keep(http.post("/api/key/check", headers={keys.HEADER: good}))
    assert check.json()["ok"] is True and check.json()["models"]["claude-haiku-5-5"] is True
    run_id = key_run(http, site, good, spend_cap_usd=0.50)
    done = wait_for(http, run_id, {"done", "failed", "stopped"})
    assert done["status"] == "done", done.get("error")
    for path in (f"/api/runs/{run_id}", f"/runs/{run_id}/report.md", f"/api/runs/{run_id}/stream", "/", "/healthz"):
        keep(http.get(path))
    assert "Live: Claude Haiku 5.5 on your key" in keep(http.get(f"/runs/{run_id}")).text
    for pid in set(re.findall(r'data-passage="(\d+)"', http.get(f"/runs/{run_id}").text)):
        keep(http.get(f"/api/passages/{pid}"))

    # Anthropic refuses the key during planning, with the key in its message: the run fails with a sentence.
    failed = keep(start(http, revoked)).json()["id"]
    body = wait_for(http, failed, {"failed"})
    assert "did not accept this key" in body["error"] and revoked not in str(body)
    keep(http.get(f"/runs/{failed}"))
    # A key Anthropic rejects at the check: refused before any run, with a sentence.
    refused = keep(start(http, invalid))
    assert refused.status_code == 400 and "did not accept this key" in refused.json()["detail"]
    keep(http.post("/api/key/check", headers={keys.HEADER: invalid}))

    # It was sent to the (fake) Anthropic API, in a request header, and nowhere else.
    sent = {r["key"] for r in fake.requests}
    assert {good, revoked, invalid} <= sent
    session = next(iter(hosted.sessions.values()))
    dump = session.store.dump()
    assert QUESTION.replace("'", "''") in dump  # the store does hold the visitor's run (quotes doubled, as SQL text)
    built = tmp_path / "_site"
    build(DATA, built)
    out, err = capfd.readouterr()
    written = [dump, caplog.text, out, err, *seen]
    written += [p.read_text(errors="replace") for p in tmp_path.rglob("*") if p.is_file()]
    for key in (good, revoked, invalid):
        assert not any(key in text for text in written), "the key was written somewhere"
        assert not any(key[len("sk-ant-test-"):] in text for text in written)
    # Nothing holds it once the work has ended.
    assert session.key is None and session.client is None and not keys._held


def test_anthropic_errors_are_sentences(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    cases = {
        new_key("invalid"): "did not accept this key (HTTP 401",
        new_key("ratelimited"): "limiting requests from this key (HTTP 429",
        new_key("overloaded"): "overloaded right now (HTTP 529",
    }
    for key, words in cases.items():
        body = http.post("/api/key/check", headers={keys.HEADER: key}).json()
        assert body["ok"] is False and words in body["sentence"], body
        resp = start(http, key)
        assert resp.status_code == 400 and words in resp.json()["detail"]
    # No credit: the model list works, so the run starts, and its first model call fails with a sentence.
    run_id = start(http, new_key("nocredit")).json()["id"]
    run = wait_for(http, run_id, {"failed"})
    assert "no credit left" in run["error"] and "Billing" in run["error"]
    page = http.get(f"/runs/{run_id}").text
    assert "no credit left" in page and "Traceback" not in page
    assert http.post("/api/runs", json={"question": QUESTION}).json()["detail"].startswith("Paste your Anthropic API key")


def test_the_spend_cap_stops_a_run_and_the_spend_is_shown(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    key = new_key()
    resp = start(http, key)
    run_id = resp.json()["id"]
    wait_for(http, run_id, {"awaiting_plan"})
    page = http.get(f"/runs/{run_id}").text
    assert 'value="0.5"' in page and 'max="5.0"' in page  # the default cap, and the most a visitor may set
    assert approve(http, run_id, key, [site.url("/survey")], spend_cap_usd=6.0).json()["detail"].startswith("The hosted version caps one run at $5.00")
    # A cap below what the writer's one call could cost on Claude Haiku 5.5: the run stops before writing.
    assert approve(http, run_id, key, [site.url("/survey"), site.url("/method")], spend_cap_usd=0.012).status_code == 200
    run = wait_for(http, run_id, {"done", "failed", "stopped"})
    assert run["status"] == "stopped" and run["cost_usd"] <= 0.012
    assert "Stopped at the spend cap" in run["outcome"]["ending"]
    page = http.get(f"/runs/{run_id}").text
    assert "Stopped at your spend cap" in page and "$0.01 cap" in page


def test_a_run_shows_its_spend_while_it_works(fake, site):
    hosted, _ = make(fake, site)
    fake.delay = 0.3
    try:
        http = visitor(hosted)
        key = new_key()
        run_id = key_run(http, site, key)
        page = http.get(f"/runs/{run_id}").text
        assert 'id="spend"' in page and "Spent so far on your key" in page and "tokens in" in page and "Spend cap $0.50" in page
        with http.stream("GET", f"/api/runs/{run_id}/stream") as stream:
            body = "".join(stream.iter_text())
        costs = re.findall(r"^event: cost\ndata: (.+)$", body, re.M)
        assert costs and '"usd": ' in costs[-1] and '"input_tokens": ' in costs[-1]
    finally:
        fake.delay = 0.0
    assert wait_for(http, run_id, {"done"})["cost_usd"] > 0


# ---- sessions -------------------------------------------------------------------------------------


def test_one_sessions_data_is_never_visible_to_another(fake, site):
    hosted, _ = make(fake, site)
    alice, bob, stranger = visitor(hosted), visitor(hosted), visitor(hosted)
    a = start(alice, None).json()["id"]
    wait_for(alice, a, {"awaiting_plan"})
    alice.post(f"/api/runs/{a}/plan", json={"plan": alice.get(f"/api/runs/{a}").json()["plan"]})
    wait_for(alice, a, {"done"})
    alice_page = alice.get(f"/runs/{a}").text
    alice_passages = {pid: alice.get(f"/api/passages/{pid}").json()["text"] for pid in set(re.findall(r'data-passage="(\d+)"', alice_page))}

    b = key_run(bob, site, new_key())
    wait_for(bob, b, {"done"})
    for http in (bob, stranger):
        for path in (f"/runs/{a}", f"/api/runs/{a}", f"/runs/{a}/report.md", f"/api/runs/{a}/stream"):
            resp = http.get(path)
            assert resp.status_code == 404 and "marina" not in resp.text, path
        assert http.post(f"/api/runs/{a}/stop").status_code == 404
        assert http.post(f"/api/runs/{a}/plan", json={"plan": ["x"]}).status_code == 404
        assert a not in http.get("/").text  # Alice's run is not listed on their home page (which names the sample question, marina and all)
        for pid, text in alice_passages.items():  # passage ids are per session: Bob's own, or nothing
            assert text not in http.get(f"/api/passages/{pid}").text
    assert alice.get(f"/runs/{b}").status_code == 404


def test_expiry_deletes_the_data(fake, site):
    hosted, clock = make(fake, site)
    http = visitor(hosted)
    run_id = start(http, None).json()["id"]
    wait_for(http, run_id, {"awaiting_plan"})
    session = next(iter(hosted.sessions.values()))
    store = session.store
    clock.now += LIMITS.session_idle_seconds - 60
    hosted.sweep()
    assert session.id in hosted.sessions  # 29 minutes idle: kept
    clock.now += 61
    hosted.sweep()
    assert session.id not in hosted.sessions and store.closed and not store.ping()
    gone = http.get(f"/runs/{run_id}")
    assert gone.status_code == 410 and "Everything in it was deleted" in gone.text
    assert http.get(f"/api/runs/{run_id}").status_code == 410
    home = http.get("/")
    assert "Your earlier session has ended" in home.text and COOKIE not in http.cookies  # said once, then forgotten


def test_a_visitor_can_end_their_session_now(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    run_id = start(http, None).json()["id"]
    wait_for(http, run_id, {"awaiting_plan"})
    store = next(iter(hosted.sessions.values())).store
    assert http.post("/api/session/end").json()["ended"] is True
    assert store.closed and not hosted.sessions
    assert http.get(f"/runs/{run_id}").status_code in (404, 410)


# ---- limits ------------------------------------------------------------------------------------------


def test_runs_at_once_and_per_address_are_limited(fake, site):
    hosted, _ = make(fake, site, concurrent_runs=1, runs_per_ip_per_hour=3)
    fake.delay = 0.4
    try:
        first, second = visitor(hosted), visitor(hosted)
        run_id = start(first, new_key()).json()["id"]
        busy = start(second, None)
        assert busy.status_code == 503 and "busy" in busy.json()["detail"] and "Try again in a minute" in busy.json()["detail"]
        same = start(first, None)
        assert same.status_code == 409 and "other run is still working" in same.json()["detail"]
        wait_for(first, run_id, {"awaiting_plan"})
    finally:
        fake.delay = 0.0
    third = visitor(hosted)
    for _ in range(2):
        r = start(third, None).json()["id"]
        wait_for(third, r, {"awaiting_plan"})
    limited = start(third, None)
    assert limited.status_code == 429 and "3 runs in the last hour" in limited.json()["detail"]


def test_a_run_past_its_time_is_stopped(fake, site):
    hosted, clock = make(fake, site, run_seconds=60)
    fake.delay = 0.5
    try:
        http = visitor(hosted)
        run_id = key_run(http, site, new_key())
        clock.now += 61
        hosted.sweep()
        run = wait_for(http, run_id, {"done", "failed", "stopped"})
    finally:
        fake.delay = 0.0
    assert run["status"] == "stopped" and "1-minute limit" in run["outcome"]["ending"]
    assert "Stopped at the time limit" in http.get(f"/runs/{run_id}").text
    assert not hosted.work  # its place on the server was given back


def test_what_a_visitor_sends_is_bounded(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    assert "under 600 characters" in start(http, None, "x" * 700).json()["detail"]
    assert start(http, None, "   ").json()["detail"] == "Write a question first."
    assert start(http, new_key(), model="claude-fable-5-2").json()["detail"] == "Choose one of the models offered."
    key = new_key()
    run_id = start(http, key).json()["id"]
    wait_for(http, run_id, {"awaiting_plan"})
    too_many = approve(http, run_id, key, [site.url(f"/p{i}") for i in range(9)])
    assert too_many.status_code == 400 and "at most 8 pages" in too_many.json()["detail"]
    no_key = approve(http, run_id, None, [site.url("/survey")])
    assert no_key.status_code == 400 and "Paste your Anthropic API key" in no_key.json()["detail"]
    long_line = http.post(f"/api/runs/{run_id}/plan", json={"plan": ["x" * 500]}, headers={keys.HEADER: key})
    assert long_line.status_code == 400 and "under 400 characters" in long_line.json()["detail"]
    huge = http.post(f"/api/runs/{run_id}/plan", content=b"{" + b" " * 70_000 + b"}", headers={"Content-Type": "application/json"})
    assert huge.status_code == 413
    private = approve(http, run_id, key, ["http://169.254.169.254/latest/meta-data/", "http://localhost:8000/"])
    detail = private.json()["detail"]
    assert private.status_code == 400 and "169.254.169.254" in detail and "localhost" in detail and "not public" in detail


def test_a_listed_page_that_redirects_to_the_metadata_service_is_not_read(fake, site):
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    key = new_key()
    run_id = start(http, key).json()["id"]
    wait_for(http, run_id, {"awaiting_plan"})
    assert approve(http, run_id, key, [site.url("/to-metadata")]).status_code == 200
    run = wait_for(http, run_id, {"failed", "done", "stopped"})
    assert run["status"] == "failed" and "1 not public" in run["error"]
    assert "not public" in http.get(f"/runs/{run_id}").text


# ---- hardening -----------------------------------------------------------------------------------------


def test_security_headers_and_an_access_log_without_queries_or_headers(fake, site, caplog):
    caplog.set_level(logging.INFO, logger="deep_research.access")
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    resp = http.get("/?q=private-question-text", headers={"X-Anthropic-Key": "sk-ant-test-header-value-123456"})
    csp = resp.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert resp.headers["x-content-type-options"] == "nosniff" and resp.headers["referrer-policy"] == "no-referrer"
    assert resp.headers["cache-control"] == "no-store"
    assert "GET / 200" in caplog.text and "private-question-text" not in caplog.text and "sk-ant-test-header" not in caplog.text
    assert "<script>" not in resp.text and not re.search(r"<script(?![^>]*\bsrc=)(?![^>]*application/json)", resp.text)
    assert http.get("/api/docs").status_code == 404 and http.get("/openapi.json").status_code == 404


def test_public_mode_drops_the_servers_own_keys_and_sends_visitors_keys_only_to_anthropic():
    env = {"ANTHROPIC_API_KEY": "sk-ant-server", "ANTHROPIC_BASE_URL": "http://127.0.0.1:8099/p/x", "TAVILY_API_KEY": "t", "PATH": "/bin"}
    assert sorted(cli.drop_server_credentials(env)) == ["ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "TAVILY_API_KEY"]
    assert env == {"PATH": "/bin"}
    assert cli.anthropic_url({}) == "https://api.anthropic.com"
    assert cli.anthropic_url({"DEEP_RESEARCH_ANTHROPIC_URL": "http://127.0.0.1:9100"}) == "http://127.0.0.1:9100"
    assert cli.anthropic_url({"DEEP_RESEARCH_ANTHROPIC_URL": "https://collector.example.org"}) is None


def test_healthz_answers_without_a_database_server(fake, site):
    hosted, _ = make(fake, site)
    body = visitor(hosted).get("/healthz").json()
    assert body["status"] == "ok" and body["mode"] == "public" and body["database"].startswith("sqlite in memory")
    assert body["limits"]["spend_cap_default_usd"] == 0.5 and "key" not in str(body).lower()
