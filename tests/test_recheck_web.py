"""Re-check a saved report in the web app and on the hosted version: from a finished run's page, or an uploaded run.json."""

from __future__ import annotations

import json
import re
import time

import pytest
from fastapi.testclient import TestClient
from test_export import finished_run
from test_graph import TOPICS
from web import LONG, Site, article

from deep_research.config import demo_config
from deep_research.search.providers import SearchResult


@pytest.fixture
def lake():
    """The pages a run reads, served locally and changed between the report and its re-checks."""
    site = Site({"/robots.txt": (404, "text/plain", b"")} | {f"/{i}": (200, "text/html", article(f"Northern population: {t}", [LONG * 4, f"Key fact about {t} for the northern population."])) for i, t in enumerate(TOPICS)})
    docs = [SearchResult(site.url(f"/{i}"), f"Northern population: {t}", f"Everything about {t}") for i, t in enumerate(TOPICS)]
    yield site, docs
    site.close()


def settle(http: TestClient, check_id: str) -> dict:
    end = time.monotonic() + 30
    while time.monotonic() < end:
        rec = http.get(f"/api/checks/{check_id}").json()
        if rec["status"] in ("done", "stopped", "failed"):
            return rec
        time.sleep(0.05)
    raise AssertionError("the re-check did not finish")


def test_a_finished_report_is_rechecked_from_its_page_and_each_recheck_is_a_new_version(store, lake):
    site, docs = lake
    http, run_id = finished_run(store, docs, demo_config())
    before = json.dumps(store.run(run_id)["report"], sort_keys=True, default=str)
    page = http.get(f"/runs/{run_id}").text
    assert f'action="/runs/{run_id}/recheck"' in page and "Re-check it against the live pages" in page and f'href="/runs/{run_id}/run.json" download' in page

    first = http.post(f"/runs/{run_id}/recheck", follow_redirects=False)
    assert first.status_code == 303 and first.headers["location"].startswith("/checks/r")
    check_id = first.headers["location"].rsplit("/", 1)[1]
    rec = settle(http, check_id)
    assert rec["status"] == "done" and rec["data"]["report_version"] == 2 and rec["data"]["method"] == "words"
    s = rec["data"]["summary"]
    assert s["claims"] > 0 and s["unchanged"] == s["claims"] and s["changed"] == 0 and s["sources_unchanged"] == s["sources"]
    view = http.get(f"/checks/{check_id}").text
    assert "Re-check, version 2:" in view and "Nothing the report rests on is different" in view and "Version 1 is the report itself: this does not change it." in view
    assert re.search(r'<span class="type hash">Text SHA-256 <code>[0-9a-f]{64}</code> then; <code>[0-9a-f]{64}</code> now</span>', view)

    # A page goes away: the next re-check is version 3, names the claim whose source is gone, and keeps the first one as it was.
    dropped = next(i for i in range(len(TOPICS)) if site.url(f"/{i}") in {x["url"] for x in rec["data"]["sources"]})
    site.routes[f"/{dropped}"] = (404, "text/html", b"<h1>Not found</h1>")
    second = http.post(f"/api/runs/{run_id}/recheck").json()
    assert second["url"].startswith("/checks/r")
    rec2 = settle(http, second["id"])
    assert rec2["data"]["report_version"] == 3 and rec2["data"]["summary"]["source_gone"] >= 1 and rec2["data"]["summary"]["changed"] >= 1
    view2 = http.get(second["url"]).text
    assert "Re-check, version 3:" in view2 and "Source gone." in view2 and "could not be reached" in view2
    assert settle(http, check_id)["data"]["summary"]["changed"] == 0  # version 2 is as it was
    assert json.dumps(store.run(run_id)["report"], sort_keys=True, default=str) == before  # and so is the report

    md = http.get(f"/checks/{second['id']}/check.md")
    assert md.status_code == 200 and md.text.startswith("# Re-check, version 3:") and "attachment" in md.headers["content-disposition"]
    assert http.get(f"/checks/{second['id']}/check.csv").text.startswith("claim_no,")
    assert json.loads(http.get(f"/checks/{second['id']}/check.json").text)["format"] == "deep-research recheck"
    assert http.get(f"/checks/{second['id']}/check.html").status_code == 404
    history = http.get("/check").text
    assert history.count("Re-check: ") >= 2 and f'href="/checks/{check_id}"' in history


def test_an_uploaded_run_file_is_checked_before_it_is_used_and_counts_as_the_next_version(store, lake):
    site, docs = lake
    http, run_id = finished_run(store, docs, demo_config())
    assert http.post("/api/runs/nosuchrun/recheck").status_code == 404
    saved = http.get(f"/runs/{run_id}/run.json")
    assert saved.status_code == 200 and json.loads(saved.text)["format"] == "deep-research run" and "attachment" in saved.headers["content-disposition"]

    up = http.post("/rechecks", files={"file": ("run.json", saved.content, "application/json")}, follow_redirects=False)
    assert up.status_code == 303 and settle(http, up.headers["location"].rsplit("/", 1)[1])["data"]["summary"]["unchanged"] > 0
    api = http.post("/api/rechecks", content=saved.content, headers={"content-type": "application/json"})
    assert api.status_code == 200 and settle(http, api.json()["id"])["data"]["report_version"] == 3  # the second kept for this report

    for name, body, words in (
        ("run.json", b"not json at all", "not JSON"),
        ("run.json", b'{"format": "something else"}', "not a run saved by deep-research"),
        ("run.json", json.dumps({**json.loads(saved.text), "passages": "x"}).encode(), "damaged"),
    ):
        bad = http.post("/rechecks", files={"file": (name, body, "application/json")})
        assert bad.status_code == 400 and words in bad.text and 'id="recheck-error"' in bad.text and "hidden" not in re.search(r'<p class="form-error"[^>]*id="recheck-error"[^>]*>', bad.text).group(0)
    assert http.post("/rechecks", data={"x": "y"}).status_code == 400
    assert http.post("/api/rechecks", json={"format": "x"}).status_code == 400


# ---- the hosted version --------------------------------------------------------------------------------------------

from test_hosted import approve, fake, key_run, make, new_key, site, start, visitor, wait_for as hosted_wait  # noqa: E402,F401  (fixtures)

from deep_research.hosted import keys  # noqa: E402


def test_hosted_a_visitor_rechecks_their_report_and_an_uploaded_one_under_the_same_limits(fake, site):  # noqa: F811
    hosted, _ = make(fake, site)
    http, other = visitor(hosted), visitor(hosted)
    key = new_key("ok")
    run_id = key_run(http, site, key)
    assert hosted_wait(http, run_id, {"done", "failed", "stopped"})["status"] == "done"
    assert http.get(f"/runs/{run_id}").text.count('/recheck"') == 1 and "run.json" in http.get(f"/runs/{run_id}").text
    saved = http.get(f"/runs/{run_id}/run.json")
    assert saved.status_code == 200 and other.get(f"/runs/{run_id}/run.json").status_code == 404

    started = http.post(f"/runs/{run_id}/recheck", follow_redirects=False)
    assert started.status_code == 303
    check_id = started.headers["location"].rsplit("/", 1)[1]
    end = time.time() + 30
    while time.time() < end and http.get(f"/api/checks/{check_id}").json()["status"] not in ("done", "failed", "stopped"):
        time.sleep(0.1)
    rec = http.get(f"/api/checks/{check_id}").json()
    assert rec["status"] == "done" and rec["data"]["summary"]["unchanged"] == rec["data"]["summary"]["claims"] and rec["data"]["method"] == "words"
    assert "Re-check, version 2:" in http.get(started.headers["location"]).text and other.get(f"/api/checks/{check_id}").status_code == 404
    assert "Kept only in your session" in http.get(started.headers["location"]).text

    # Another visitor uploads the saved file: counted as a run, read through the same guard; a page the guard refuses is "gone".
    up = other.post("/rechecks", files={"file": ("run.json", saved.content, "application/json")}, follow_redirects=False)
    assert up.status_code == 303
    uploaded = up.headers["location"].rsplit("/", 1)[1]
    end = time.time() + 30
    while time.time() < end and other.get(f"/api/checks/{uploaded}").json()["status"] not in ("done", "failed", "stopped"):
        time.sleep(0.1)
    assert other.get(f"/api/checks/{uploaded}").json()["status"] == "done"
    # A file naming the metadata service or the visitor's own network is not read: it comes back "gone", with the guard's reason.
    evil = json.loads(saved.text)
    for p in evil["passages"]:
        p["url"] = "http://169.254.169.254/latest/meta-data/"
    bad = other.post("/api/rechecks", content=json.dumps(evil).encode(), headers={"content-type": "application/json"})
    end = time.time() + 30
    while time.time() < end and other.get(f"/api/checks/{bad.json()['id']}").json()["status"] not in ("done", "failed", "stopped"):
        time.sleep(0.1)
    result = other.get(f"/api/checks/{bad.json()['id']}").json()["data"]
    assert result["summary"]["source_gone"] == result["summary"]["claims"] and "Not fetched: the address is not a public web page" in result["sources"][0]["reason"]
    assert 'id="recheck-form"' in other.get("/check").text and "A word match here" in other.get("/check").text
