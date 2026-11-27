"""Run history: the home page lists past runs with their status, sources, cost and date, and opens any of them."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient
from test_config import scripted_deps
from test_graph import corpus  # noqa: F401  (fixture)

from deep_research.api import create_app, money
from deep_research.config import demo_config
from deep_research.service import ResearchService


def test_no_runs_yet_says_so(store, corpus):  # noqa: F811
    page = TestClient(create_app(ResearchService(scripted_deps(store, corpus[1])))).get("/").text
    assert 'id="no-runs"' in page and "No questions yet." in page


def test_history_lists_each_run_with_status_sources_cost_and_date(store, corpus):  # noqa: F811
    service = ResearchService(scripted_deps(store, corpus[1]), config=demo_config())
    http = TestClient(create_app(service))
    done = service.start("How is the northern population changing?")
    service.wait(done)
    service.approve(done, ["What is known about predators?", "What is known about winter range?"])
    service.wait(done)
    waiting = service.start("Where do the birds winter?")
    service.wait(waiting)

    page = http.get("/").text
    rows = re.findall(r"<tr>\s*<td class=\"q\">(.*?)</tr>", page, re.S)
    assert len(rows) == 2
    newest, oldest = rows
    assert f'href="/runs/{waiting}"' in newest and "waiting for your plan" in newest and "· demo" in newest
    assert f'href="/runs/{done}"' in oldest and '<td class="status">done</td>' in oldest
    sources = len([p for p in store.run_pages(done) if p["status"] == "ok"])
    assert sources == 2 and f'<td class="num">{sources}<span class="unit"> sources</span></td>' in oldest
    assert "$0.00" in oldest and re.search(r"<time datetime=\"[^\"]+\">\d{4}-\d\d-\d\d \d\d:\d\d</time>", oldest)
    assert http.get(f"/runs/{done}").status_code == 200


def test_cost_is_never_rounded_to_nothing():
    assert money(None) == "—"
    assert money(0) == "$0.00"
    assert money(0.004) == "<$0.01"
    assert money(1.234) == "$1.23"
