"""A run exported as JSON renders the same run page, margin and plan with no database.

The run here is the demo's: the invented corpus over HTTP and scripted models
in every role, through the real graph, store, check and pages.
"""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient
from test_api import wait_for

from deep_research import cli
from deep_research.api import create_app
from deep_research.config import demo_config
from deep_research.costs import Estimate
from deep_research.demo import demo_deps
from deep_research.pages import environment, passage_body, run_context
from deep_research.service import ResearchService
from deep_research.snapshot import FORMAT, SnapshotStore, export_run, load, write

QUESTION = "Has the new marina harmed the lake's nesting birds?"


@pytest.fixture
def demo(store, pg_dsn):
    """The demo's service on the test database (emptied by `store`), and a client for its app."""
    service = ResearchService(demo_deps(pg_dsn), config=demo_config())
    return TestClient(create_app(service)), service


def finish(http, service, question=QUESTION):
    run_id = service.start(question)
    assert wait_for(http, run_id, {"awaiting_plan"}) == "awaiting_plan"
    plan = service.deps.store.run(run_id)["plan"]
    body = {"plan": plan, "prefer": ["official"], "avoid": ["forum"], "contested": True, "spend_cap_usd": 1.0}
    assert http.post(f"/api/runs/{run_id}/plan", json=body).status_code == 200
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed"}) == "done"
    return run_id


def round_trip(data, tmp_path):
    """Through a file and back, as the replay reads it."""
    path = tmp_path / "run.json"
    write(data, path)
    return load(path)


def test_an_exported_run_renders_the_same_page_and_margin(demo, tmp_path):
    http, service = demo
    run_id = finish(http, service)
    data = round_trip(export_run(service.deps.store, run_id), tmp_path)
    assert data["format"] == FORMAT and data["run"]["status"] == "done"

    # What the file holds: the report with its verdicts, evidence against, what was not confirmed, sources with types, cost, timings.
    report = data["run"]["report"]
    facts = [s for s in report["sentences"] if s["kind"] == "fact"]
    assert facts and all(s["check"]["verdict"] == "supported" and s["passage_ids"] for s in facts)
    assert any(s.get("part") == "against" for s in report["sentences"]) and report["against_question"]
    assert [c["text"] for c in report["could_not_confirm"]] == ["The marina has been closed since 2025."]
    assert {s["type"] for s in data["sources"]} >= {"official", "news"} and all(s["type_rule"] for s in data["sources"])
    assert data["run"]["cost_usd"] == 0 and data["run"]["usage"]
    assert data["timings"]["total_s"] >= 0 and [s["event"] for s in data["timings"]["steps"]][-1] == "done"
    assert {c["round"] for c in data["claims"]} == {0} and len(data["claims"]) == len(facts) + 1
    cited = {pid for s in report["sentences"] for pid in s["passage_ids"]}
    assert cited <= {p["id"] for p in data["passages"]} and all(p["text"] for p in data["passages"])
    approved = next(e["data"] for e in data["events"] if e["kind"] == "approved")
    assert approved["plan"] == data["run"]["plan"] and Estimate.from_dict(approved["estimate"]).stand_in

    # The page rendered from the file alone is the page the app serves, mark for mark.
    snap = SnapshotStore([data])
    env = environment(demo_config())
    replayed = env.get_template("run.html").render(run_context(snap, snap.run(run_id)))
    assert replayed == http.get(f"/runs/{run_id}").text
    # And every passage the margin opens is the one the API serves.
    for pid in {int(p) for p in re.findall(r'data-passage="(\d+)"', replayed)}:
        assert passage_body(pid, snap.passages([pid])[pid]) == http.get(f"/api/passages/{pid}").json()
    # The history row too: question, status, mode, the sources read and the cost.
    keys = ("id", "question", "status", "mode", "sources", "cost_usd", "started_at")
    assert [{k: r[k] for k in keys} for r in snap.runs()] == [{k: r[k] for k in keys} for r in service.deps.store.runs()]


def test_the_plan_renders_as_it_was_approved(demo, tmp_path):
    http, service = demo
    run_id = finish(http, service)
    data = round_trip(export_run(service.deps.store, run_id), tmp_path)
    snap = SnapshotStore([data])
    approved = next(e["data"] for e in snap.events(run_id) if e["kind"] == "approved")
    run = snap.run(run_id) | {"status": "awaiting_plan", "report": None, "plan": approved["plan"]}
    page = environment(demo_config()).get_template("run.html").render(run_context(snap, run, estimate=Estimate.from_dict(approved["estimate"])))
    assert all(q in page for q in approved["plan"])
    assert '<strong>$0.00</strong>: the scripted stand-in models cost nothing.' in page
    assert re.search(r'name="type-official" value="prefer"[^>]*checked', page) and re.search(r'name="type-forum" value="avoid"[^>]*checked', page)
    assert 'id="contested" checked' in page and 'id="cap" type="number"' in page and 'value="1.0"' in page


def test_a_stopped_run_exports_what_it_gathered(demo, tmp_path):
    http, service = demo
    run_id = service.start("Where do the birds winter?")
    wait_for(http, run_id, {"awaiting_plan"})
    service.stop(run_id)
    data = round_trip(export_run(service.deps.store, run_id), tmp_path)
    assert data["run"]["status"] == "stopped" and data["run"]["report"] is None
    snap = SnapshotStore([data])
    replayed = environment(demo_config()).get_template("run.html").render(run_context(snap, snap.run(run_id)))
    assert replayed == http.get(f"/runs/{run_id}").text
    assert "Stopped</strong> at your request while waiting for your plan" in replayed


def test_the_command_writes_the_file(demo, tmp_path, pg_dsn, monkeypatch, capsys):
    http, service = demo
    run_id = finish(http, service)
    monkeypatch.setenv("DEEP_RESEARCH_DSN", pg_dsn)
    out = tmp_path / "replay" / f"{run_id}.json"
    assert cli.main(["export", run_id, "--out", str(out)]) == 0
    assert f"Run {run_id} (done):" in capsys.readouterr().err
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["run"]["id"] == run_id and data["run"]["settings"]["mode"] == "demo"
    assert "API_KEY=" not in out.read_text(encoding="utf-8")

    assert cli.main(["export", "nosuchrun"]) == 2
    assert "There is no run nosuchrun" in capsys.readouterr().err
    unfinished = service.start("Where do the birds winter?")
    wait_for(http, unfinished, {"awaiting_plan"})
    assert cli.main(["export", unfinished]) == 2
    assert f"Run {unfinished} is still waiting for your plan" in capsys.readouterr().err
    service.stop(unfinished)
