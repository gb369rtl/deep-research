"""Cost you can see before the search and cap during it.

The stand-in models here report token counts like a real model and are priced
from prices.json as Claude Opus 5.5 and Haiku 5.5, so the estimate and the cap
work on real prices without a key or a cent spent.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from scripted_roles import searcher_llm, supervisor_llm
from test_api import wait_for
from test_checking import oracle_checker, planting_writer
from test_graph import TOPICS, corpus  # noqa: F401  (fixture)

from deep_research.agents.supervisor import TIERS
from deep_research.api import create_app
from deep_research.config import live_config
from deep_research.costs import Meter, SpendCapReached, call_bound, estimate, prices
from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps, Roles
from deep_research.llm import ScriptedLLM
from deep_research.search.providers import LocalSearch
from deep_research.service import ResearchService

OPUS, HAIKU = "anthropic:claude-opus-5-5", "anthropic:claude-haiku-5-5"
MODELS = {"supervisor": OPUS, "searcher": OPUS, "writer": OPUS, "checker": HAIKU}
KEYS = {"ANTHROPIC_API_KEY": "placeholder", "TAVILY_API_KEY": "placeholder"}


class Costed(ScriptedLLM):
    """A scripted model billed as a real one: its token counts are priced from the table."""

    provider = "anthropic"

    def _complete(self, **kw):
        r = super()._complete(**kw)
        return replace(r, usage=replace(r.usage, cost_usd=None, cost_source="unknown"))


def costed_deps(store, docs) -> Deps:
    sup = supervisor_llm([f"What is known about {t}?" for t in TOPICS[:2]], tier="comparative")
    make = {
        "supervisor": lambda: Costed(sup._fn, model="claude-opus-5-5"),
        "searcher": lambda: Costed(searcher_llm()._fn, model="claude-opus-5-5"),
        "writer": lambda: Costed(planting_writer()._fn, model="claude-opus-5-5"),
        "checker": lambda: Costed(oracle_checker()._fn, model="claude-haiku-5-5"),
    }
    return Deps(llm_for=lambda r: make[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)


def test_the_estimate_follows_the_plan_and_the_models():
    budget = TIERS["comparative"].budget
    est = estimate(MODELS, budget, spent=0.02)
    assert 0.02 < est.typical(3) < est.typical(5) <= est.full(5)
    assert est.full(3) > est.typical(3) * 1.5  # the full budget is well above the typical run
    assert "assumed token counts" in est.basis and est.to_dict(3)["is_estimate"] is True
    cheaper = estimate({**MODELS, "searcher": HAIKU}, budget)
    assert cheaper.typical(3) < est.typical(3)  # the models chosen change the estimate
    assert estimate({**MODELS, "checker": "openai:gpt-test"}, budget) is None  # no price, no guess
    stand_in = estimate({r: "scripted:x" for r in MODELS}, budget)
    assert stand_in.stand_in and stand_in.full(5) == 0.0

    history = estimate(MODELS, budget, history=[(2.0, 4), (3.0, 5), (1.2, 4)])
    assert history.per_question == pytest.approx(0.5) and history.typical(4) == pytest.approx(2.0)
    assert history.basis.startswith("From 3 finished runs on this server with these models")


def test_a_call_is_bounded_by_its_prompt_and_its_whole_output_allowance():
    opus = prices(OPUS)
    assert call_bound(opus, 3_000, 16_000) == pytest.approx((1_000 * 5.0 + 16_000 * 20.0) / 1e6)  # cache writes cost more than input
    haiku = prices(HAIKU)
    assert call_bound(haiku, 600_000, 2_000) == pytest.approx((200_000 * 0.5 + 2_000 * 2.5) / 1e6)  # the long-context prices
    assert call_bound(None, 10, 10) is None


def test_the_meter_stops_a_call_that_could_pass_the_cap_and_holds_parallel_ones_back():
    stopped = []
    meter = Meter("r", cap=1.0, on_cap=lambda: stopped.append(True))
    held = meter.reserve(0.5, "searcher", lambda: False)
    entered = threading.Event()

    def second():
        h = meter.reserve(0.6, "searcher", lambda: False)  # 0.5 held + 0.6 > 1.0: waits for the first call
        entered.set()
        meter.settle(h, {"role": "searcher", "cost_usd": 0.2})

    t = threading.Thread(target=second)
    t.start()
    time.sleep(0.3)
    assert not entered.is_set()
    meter.settle(held, {"role": "searcher", "cost_usd": 0.3})
    t.join(5)
    assert entered.is_set() and meter.spent == pytest.approx(0.5) and meter.reserved == pytest.approx(0)

    with pytest.raises(SpendCapReached) as hit:
        meter.reserve(0.6, "writer", lambda: False)  # 0.5 spent + 0.6 could pass 1.0
    assert (hit.value.spent, hit.value.next_call, hit.value.cap, hit.value.role) == (pytest.approx(0.5), 0.6, 1.0, "writer")
    assert stopped == [True] and meter.hit is hit.value


@pytest.fixture
def costed_server(store, corpus):  # noqa: F811
    service = ResearchService(costed_deps(store, corpus[1]), config=live_config(Roles(), env=KEYS))
    return TestClient(create_app(service)), service


def plan_ready(http, service):
    run_id = service.start("How is the northern population changing?")
    wait_for(http, run_id, {"awaiting_plan"})
    return run_id


def test_the_plan_shows_an_estimate_and_a_cap_stops_the_run_cleanly(costed_server):
    http, service = costed_server
    run_id = plan_ready(http, service)
    page = http.get(f"/runs/{run_id}").text
    cost = page.split('id="cost"', 1)[1].split("</section>", 1)[0]
    assert "Estimate: about <strong data-typical>$" in cost and "if every searcher uses its whole budget" in cost
    assert "Model calls only" in cost and "assumed token counts" in cost and "Planning has cost &lt;$0.01 so far." in cost
    est = http.get(f"/api/runs/{run_id}").json()["estimate"]
    assert est["is_estimate"] and 0 < est["spent_usd"] < est["typical_usd"] < est["full_budget_usd"]

    plan = ["What is known about predators?", "What is known about winter range?"]
    too_low = http.post(f"/api/runs/{run_id}/plan", json={"plan": plan, "spend_cap_usd": 0.001})
    assert too_low.status_code == 400 and "Planning has already cost <$0.01; set a spend cap above that." in too_low.json()["detail"]
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": plan, "spend_cap_usd": -1}).status_code == 400

    # $0.50 leaves room for the searchers' calls ($0.33 each at most, one at a time near the cap) but not the writer's ($0.64 at most).
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": plan, "spend_cap_usd": 0.5}).status_code == 200
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed", "stopped"}) == "stopped"

    run = http.get(f"/api/runs/{run_id}").json()
    assert 0 < run["cost_usd"] <= 0.5 and run["options"]["spend_cap_usd"] == 0.5
    [stop] = [e for e in service.deps.store.events(run_id) if e["kind"] == "stopped"]
    assert stop["data"]["by"] == "cap" and stop["data"]["role"] == "writer" and stop["data"]["stage"] == "writing"
    assert stop["data"]["spent"] + stop["data"]["next"] > 0.5 >= stop["data"]["spent"]
    assert len(service.deps.store.findings(run_id)) == 2  # what the searchers gathered is kept
    page = http.get(f"/runs/{run_id}").text
    assert "<strong>Stopped at your spend cap</strong> while writing. The next writer call could have cost up to $0.6" in page
    assert "your $0.50 cap" in page and "Spend cap</th><td>$0.50</td>" in page and "Estimated</th><td>about $" in page
    assert "> Stopped at the spend cap while writing" in http.get(f"/runs/{run_id}/report.md").text


def test_a_run_under_its_cap_finishes_and_shows_estimate_and_cap(costed_server):
    http, service = costed_server
    run_id = plan_ready(http, service)
    assert http.post(f"/api/runs/{run_id}/plan", json={"plan": ["What is known about predators?"], "spend_cap_usd": 5}).status_code == 200
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed", "stopped"}) == "done"
    run = http.get(f"/api/runs/{run_id}").json()
    typical, full = run["options"]["estimate"]
    assert 0 < run["cost_usd"] < 5 and 0 < typical < full
    page = http.get(f"/runs/{run_id}").text
    assert "Spend cap</th><td>$5.00</td>" in page and "at the full budget (before the search)" in page
    md = http.get(f"/runs/{run_id}/report.md").text
    assert "- Spend cap: $5.00." in md and "- Estimated before the search: about $" in md


def test_a_cap_needs_a_price_for_every_model(store, corpus):  # noqa: F811
    cfg = live_config(Roles(checker="openai:gpt-test"), env={**KEYS, "OPENAI_API_KEY": "placeholder"})
    service = ResearchService(costed_deps(store, corpus[1]), config=cfg)
    http = TestClient(create_app(service))
    run_id = plan_ready(http, service)
    assert "No estimate: prices.json has no price for openai:gpt-test." in http.get(f"/runs/{run_id}").text
    resp = http.post(f"/api/runs/{run_id}/plan", json={"plan": ["What is known about predators?"], "spend_cap_usd": 2})
    assert resp.status_code == 400 and "A spend cap needs a price for every model" in resp.json()["detail"]
