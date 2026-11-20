"""Stage 6: the API and the report page. A citation can be clicked to show its passage."""

from __future__ import annotations

import re
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from scripted_roles import searcher_llm, supervisor_llm
from test_checking import oracle_checker, planting_writer
from test_graph import TOPICS, corpus  # noqa: F401  (fixture)

from deep_research.api import create_app
from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps
from deep_research.search.providers import LocalSearch
from deep_research.service import ResearchService


@pytest.fixture
def client(store, corpus):  # noqa: F811
    _, docs = corpus
    sup = supervisor_llm([f"What is known about {t}?" for t in TOPICS[:3]])
    roles = {"supervisor": lambda: sup, "searcher": searcher_llm, "writer": planting_writer, "checker": oracle_checker}
    deps = Deps(llm_for=lambda r: roles[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)
    service = ResearchService(deps)
    return TestClient(create_app(service)), service


def wait_for(client, run_id, statuses, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        status = client.get(f"/api/runs/{run_id}").json()["status"]
        if status in statuses:
            return status
        time.sleep(0.2)
    raise AssertionError(f"run stuck at {status}")


def test_ask_edit_the_plan_and_read_the_report(client):
    http, service = client
    resp = http.post("/runs", data={"question": "How is the northern population changing?"}, follow_redirects=False)
    assert resp.status_code == 303
    run_id = resp.headers["location"].rsplit("/", 1)[-1]
    assert wait_for(http, run_id, {"awaiting_plan"}) == "awaiting_plan"

    page = http.get(f"/runs/{run_id}").text
    assert 'contenteditable="true"' in page and "What is known about breeding sites?" in page
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": []}).status_code == 400

    edited = ["What is known about predators?", "What is known about winter range?"]
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": edited}).json() == {"status": "searching", "plan": edited}
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": edited}).status_code == 409
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed"}) == "done"

    report = http.get(f"/runs/{run_id}").text
    marks = re.findall(r'<button type="button" data-passage="(\d+)" data-sentence="(\d+)"', report)
    assert marks, "no clickable citations"
    pid = int(marks[0][0])
    passage = http.get(f"/api/passages/{pid}").json()
    assert "Key fact about" in passage["text"] and passage["fetched_at"] and passage["domain"].startswith("127.0.0.1")
    # The sentence carries the location of its checked quote, so the margin can highlight it.
    quote = re.search(r'id="s-%s" data-verdict="supported" data-quote="(\d+):(\d+):(\d+)"' % marks[0][1], report)
    assert quote and int(quote.group(1)) == pid
    start, end = int(quote.group(2)), int(quote.group(3))
    assert passage["text"][start:end].startswith("Key fact about")
    # The planted false sentence is not in the text but in the errata, struck through.
    assert "Predators were removed from all twelve sites." in report.split('id="errata"')[1]
    assert http.get("/api/passages/999999").status_code == 404


def test_progress_streams_as_server_sent_events(client):
    http, service = client
    run_id = service.start("How is the northern population changing?")
    wait_for(http, run_id, {"awaiting_plan"})
    service.approve(run_id, ["What is known about diet changes?"])
    service.wait(run_id)
    with http.stream("GET", f"/api/runs/{run_id}/stream") as stream:
        body = "".join(stream.iter_text())
    kinds = re.findall(r"^event: (\w+)$", body, re.M)
    assert {"search", "fetch", "draft", "check", "done"} <= set(kinds) and kinds[-1] == "status"
