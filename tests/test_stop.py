"""Stopping a run: it ends at the next step, says it was stopped, and keeps what it gathered."""

from __future__ import annotations

import re
import threading
import time

from fastapi.testclient import TestClient
from test_api import wait_for
from test_config import scripted_deps
from test_graph import corpus  # noqa: F401  (fixture)

from deep_research.api import create_app
from deep_research.search.providers import LocalSearch
from deep_research.service import ResearchService


class GatedSearch(LocalSearch):
    """Searches for `gated` words wait until the test opens the gate; others answer at once."""

    def __init__(self, docs, gated: str):
        super().__init__(docs)
        self.gated = gated
        self.entered = threading.Event()
        self.gate = threading.Event()

    def search(self, query, max_results=8):
        if self.gated in query:
            self.entered.set()
            self.gate.wait(30)
        return super().search(query, max_results)


def until(check, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError("timed out")


def test_stop_while_searching_keeps_what_was_gathered(store, corpus):  # noqa: F811
    deps = scripted_deps(store, corpus[1])
    deps.search = GatedSearch(corpus[1], gated="winter")
    service = ResearchService(deps)
    http = TestClient(create_app(service))
    run_id = service.start("How is the northern population changing?")
    wait_for(http, run_id, {"awaiting_plan"})
    service.approve(run_id, ["What is known about predators?", "What is known about winter range?"])
    deps.search.entered.wait(30)
    until(lambda: store.findings(run_id))  # the predators searcher has finished; the winter one is waiting

    resp = http.post(f"/api/runs/{run_id}/stop")
    assert resp.status_code == 202 and resp.json() == {"status": "stopping"}
    page = http.get(f"/runs/{run_id}").text
    assert "Stopping: waiting for the calls already under way to return." in page and "Stopping…</button>" in page
    deps.search.gate.set()
    service.wait(run_id)

    run = http.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "stopped" and run["finished_at"] and run["report"] is None
    assert run["cost_usd"] == 0.0 and set(run["usage"]) >= {"supervisor", "searcher"}
    # Only the findings, and every view says so in the same words.
    findings_only = "No report was written. Below are only the searchers' findings, which have not been through the citation check."
    assert run["outcome"]["shows"] == "findings" and run["outcome"]["note"] == findings_only
    assert run["outcome"]["ending"].startswith("Stopped at your request while searching")
    page = http.get(f"/runs/{run_id}").text
    assert "<strong>Stopped</strong> at your request while searching" in page and "No report was written" in page
    escaped = findings_only.replace("'", "&#39;")
    assert f'<p class="shows" data-shows="findings">{escaped}</p>' in page
    md = http.get(f"/runs/{run_id}/report.md").text
    assert f"> {findings_only}" in md and "## Findings so far" in md and "## Not confirmed" not in md
    gathered = page.split('id="gathered"', 1)[1].split('id="pages"', 1)[0]
    assert "Finding for: What is known about predators?" in gathered and "have not been through the citation check" in gathered
    assert re.search(r'<button type="button" data-passage="\d+" aria-label="Show passage 1">1</button>', gathered)
    read = page.split('id="pages"', 1)[1].split('id="h-reg"', 1)[0]
    assert "Northern population: predators" in read
    assert "Cost so far</th><td>$0.00" in page and "Ask this question again" in page

    with http.stream("GET", f"/api/runs/{run_id}/stream") as stream:
        body = "".join(stream.iter_text())
    assert {"stop_requested", "stopped"} <= set(re.findall(r"^event: (\w+)$", body, re.M))
    assert body.rstrip().endswith('data: {"status": "stopped"}')

    assert http.post(f"/api/runs/{run_id}/stop").status_code == 409
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": ["again?"]}).status_code == 409


def test_stop_while_waiting_for_the_plan_is_immediate(store, corpus):  # noqa: F811
    service = ResearchService(scripted_deps(store, corpus[1]))
    http = TestClient(create_app(service))
    run_id = service.start("Where do the birds winter?")
    wait_for(http, run_id, {"awaiting_plan"})
    assert 'action="/runs/%s/stop"' % run_id in http.get(f"/runs/{run_id}").text

    resp = http.post(f"/runs/{run_id}/stop", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == f"/runs/{run_id}"
    assert http.get(f"/api/runs/{run_id}").json()["status"] == "stopped"
    page = http.get(f"/runs/{run_id}").text
    assert "at your request while waiting for your plan" in page and "None yet." in page and "No page had been read" in page
    assert 'id="stop"' not in page


def test_runs_cut_off_by_a_restart_are_marked_stopped(store, corpus):  # noqa: F811
    store.create_run("orphan000001", "What happened while the server was down?", {})
    store.update_run("orphan000001", status="searching")
    store.create_run("finished0001", "An old finished run", {})
    store.update_run("finished0001", status="done")

    http = TestClient(create_app(ResearchService(scripted_deps(store, corpus[1]))))
    assert store.run("orphan000001")["status"] == "stopped"
    assert store.run("finished0001")["status"] == "done"
    page = http.get("/runs/orphan000001").text
    assert "The server restarted while this run was searching." in page
    assert http.post("/api/runs/finished0001/stop").status_code == 409
    assert http.post("/api/runs/nosuchrun/stop").status_code == 404
