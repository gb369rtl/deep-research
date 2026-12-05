"""A model you run yourself (Ollama, LM Studio, vLLM) or any OpenAI-compatible endpoint, for every role: no key, no API cost.

The `local:` provider is the vendored agentllm one; these tests cover what this project does with it: readiness, the estimate and the
spend cap, the receipt's words, the error sentences, and that the hosted version never offers it. The server is a fake on 127.0.0.1.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from scripted_roles import searcher_llm, supervisor_llm, writer_llm
from web import LONG, Site, article

from deep_research import config as cfg
from deep_research.agents.supervisor import TIERS
from deep_research.checking import build_research_graph
from deep_research.costs import estimate, prices, unpriced
from deep_research.explain import explain
from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps, Roles, resume, start
from deep_research.llm import LLMError, ScriptedLLM, Turn, check_endpoint, make_llm
from deep_research.options import RunOptions
from deep_research.search.providers import LocalSearch, SearchResult

LOCAL = "local:qwen3:8b"


class Fake(ThreadingHTTPServer):
    """An OpenAI-compatible server that lists one model and answers every chat call with a fixed sentence."""

    def __init__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, status, body):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                outer.seen.append(("GET", self.path, None))
                self.send(200, json.dumps({"object": "list", "data": [{"id": "qwen3:8b", "object": "model"}]}).encode())

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append(("POST", self.path, {"auth": self.headers.get("Authorization"), "body": body}))
                reply = {"id": "c1", "object": "chat.completion", "created": 0, "model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": "pong"}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}}
                self.send(200, json.dumps(reply).encode())

        super().__init__(("127.0.0.1", 0), Handler)
        self.seen: list = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/v1"


@pytest.fixture
def server(monkeypatch):
    srv = Fake()
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", srv.url)
    monkeypatch.delenv("LOCAL_LLM_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-the-users-openai-key")  # must never reach a local server
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield srv
    srv.shutdown()
    srv.server_close()


# ---- readiness and settings ---------------------------------------------------------------------------------------------


def test_a_local_model_needs_no_key_and_an_endpoint_needs_its_address():
    everything = Roles(LOCAL, LOCAL, LOCAL, LOCAL)
    live = cfg.live_config(everything, env={})
    assert live.ready and live.model_problems == () and [r.provider for r in live.roles] == ["local"] * 4
    assert not live.web_search  # no search key: it reads the pages you list, with the local model
    gateway = Roles("compat:gpt-x", LOCAL, LOCAL, LOCAL)
    missing = cfg.live_config(gateway, env={})
    assert not missing.ready and missing.model_problems == ("Set COMPAT_LLM_BASE_URL: the supervisor uses OpenAI-compatible endpoint models.",)
    assert cfg.live_config(gateway, env={"COMPAT_LLM_BASE_URL": "http://localhost:4000"}).ready
    assert cfg.PROVIDER_LABELS["local"] == "Local model"


def test_one_variable_or_flag_puts_every_role_on_one_model_and_a_role_variable_still_wins():
    env = {"DEEP_RESEARCH_MODEL": LOCAL, "DEEP_RESEARCH_CHECKER": "anthropic:claude-haiku-5-5"}
    roles = cfg.roles_from(env=env)
    assert (roles.supervisor, roles.searcher, roles.writer, roles.checker) == (LOCAL, LOCAL, LOCAL, "anthropic:claude-haiku-5-5")
    assert cfg.roles_from({"model": "local:llama3.2", "writer": LOCAL}, env={}).writer == LOCAL and cfg.roles_from({"model": "local:llama3.2"}, env={}).supervisor == "local:llama3.2"
    assert cfg.roles_from(env={}).supervisor == "anthropic:claude-opus-5-5"  # nothing set: the defaults


def test_a_server_set_up_for_a_local_model_does_not_start_the_demo():
    assert not cfg.any_key_set({})
    assert cfg.any_key_set({"DEEP_RESEARCH_MODEL": LOCAL}) and cfg.any_key_set({"DEEP_RESEARCH_WRITER": "compat:x"}) and cfg.any_key_set({"LOCAL_LLM_BASE_URL": "http://localhost:1234/v1"})
    assert cfg.any_key_set({}, roles=Roles(LOCAL, LOCAL, LOCAL, LOCAL)) and not cfg.any_key_set({}, roles=Roles())


def test_the_server_is_asked_before_the_run_whether_the_model_is_there(server):
    ready = cfg.live_config(Roles(LOCAL, LOCAL, LOCAL, LOCAL), env={}, check_local=True)
    assert ready.ready and server.seen[0][:2] == ("GET", "/v1/models")
    absent = cfg.live_config(Roles("local:llama3.2", LOCAL, LOCAL, LOCAL), env={}, check_local=True)
    assert not absent.ready and "has no model 'llama3.2'" in absent.model_problems[0] and "ollama pull llama3.2" in absent.model_problems[0]
    server.shutdown()
    server.server_close()
    down = cfg.live_config(Roles(LOCAL, LOCAL, LOCAL, LOCAL), env={}, check_local=True)
    assert not down.ready and down.model_problems[0].startswith("No local model server at http://127.0.0.1:") and "LOCAL_LLM_BASE_URL" in down.model_problems[0]
    assert len(down.model_problems) == 1  # said once, not once for each role


def test_a_failed_call_to_a_local_server_is_a_sentence_not_a_provider_error():
    assert explain(LLMError("No local model server at http://localhost:11434/v1. Start one (with Ollama: `ollama serve`).")) == "No local model server at http://localhost:11434/v1. Start one (with Ollama: `ollama serve`)."


# ---- cost: nothing, said as such ----------------------------------------------------------------------------------------


def test_a_local_model_has_a_price_of_nothing_so_a_spend_cap_and_an_estimate_work():
    assert prices(LOCAL) == {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_write": 0.0}
    assert unpriced({"supervisor": LOCAL, "writer": "anthropic:claude-opus-5-5"}) == [] and unpriced({"writer": "compat:unlisted"}) == ["compat:unlisted"]
    budget = TIERS["comparative"].budget
    free = estimate({r: LOCAL for r in ("supervisor", "searcher", "writer", "checker")}, budget)
    assert free.local and not free.stand_in and free.typical(4) == 0.0 and free.full(4) == 0.0 and "local" in free.basis and "no API cost" in free.basis
    mixed = estimate({"supervisor": "anthropic:claude-opus-5-5", "searcher": LOCAL, "writer": "anthropic:claude-opus-5-5", "checker": "anthropic:claude-haiku-5-5"}, budget)
    paid = estimate({"supervisor": "anthropic:claude-opus-5-5", "searcher": "anthropic:claude-opus-5-5", "writer": "anthropic:claude-opus-5-5", "checker": "anthropic:claude-haiku-5-5"}, budget)
    assert 0 < mixed.typical(4) < paid.typical(4) and not mixed.local


def test_a_call_through_the_meter_costs_nothing_and_does_not_send_the_openai_key(server):
    from deep_research.costs import Meter, MeteredLLM
    from deep_research.llm import UserMessage

    meter = Meter("r", cap=0.01)
    llm = MeteredLLM(make_llm(LOCAL, max_retries=0), "writer", meter, lambda: False)
    reply = llm.complete(system="s", messages=[UserMessage("ping")])
    assert reply.text == "pong" and reply.usage.billing == "local" and reply.usage.cost_usd == 0.0 and (reply.usage.input_tokens, reply.usage.output_tokens) == (120, 30)
    assert meter.rows[0]["billing"] == "local" and meter.spent == 0.0 and meter.hit is None
    [post] = [s for s in server.seen if s[0] == "POST"]
    assert post[2]["auth"] != "Bearer sk-the-users-openai-key" and post[2]["body"]["model"] == "qwen3:8b"
    assert check_endpoint(model="qwen3:8b").ok


# ---- a whole run, and what its receipt says -----------------------------------------------------------------------------


class Scripted(ScriptedLLM):
    """A scripted model that reports itself as a local one: its usage is priced as a local model's is."""

    provider = "local"


def local_roles():
    sup = supervisor_llm(["What do the counts show?"])
    scripts = {"supervisor": lambda: sup, "searcher": searcher_llm, "writer": writer_llm, "checker": lambda: ScriptedLLM(lambda req: Turn(text=json.dumps({"verdict": "supported", "quote": "", "reason": "stated"})))}
    return {role: (lambda f=f: Scripted(f()._fn, model="qwen3:8b")) for role, f in scripts.items()}


def test_a_run_on_a_local_model_costs_nothing_and_the_receipt_says_so(store):
    site = Site({"/robots.txt": (404, "text/plain", b""), "/a": (200, "text/html", article("Survey", [LONG * 3, "Counts rose in 2026."]))})
    try:
        roles = local_roles()
        deps = Deps(llm_for=lambda r: roles[r](), search=LocalSearch([SearchResult(site.url("/a"), "Survey", "survey counts")]), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)
        graph = build_research_graph(deps, review_plan=True)
        run_id, _ = start(graph, deps, "How do the counts change?", settings={"mode": "live", "models": {r: LOCAL for r in roles}, "search": "local"})
        resume(graph, deps, run_id, None, RunOptions(spend_cap_usd=0.01))
        run = store.run(run_id)
        assert run["status"] == "done" and run["cost_usd"] == 0.0
        assert {u["billing"] for u in run["usage"].values()} == {"local"} and all(u["cost_usd"] == 0.0 for u in run["usage"].values())
        from fastapi.testclient import TestClient

        from deep_research.api import create_app
        from deep_research.config import Config, RoleModel
        from deep_research.service import ResearchService

        config = Config(mode="live", search="local", roles=tuple(RoleModel(r, LOCAL, "local", "qwen3:8b") for r in roles))
        http = TestClient(create_app(ResearchService(deps, config=config)))
        page = http.get(f"/runs/{run_id}").text.split('id="receipt"', 1)[1]
        assert "local model, no API cost" in page and "$0.00" not in page.split("<th>Cost</th>", 1)[1].split("</tr>", 1)[0]
        md = http.get(f"/runs/{run_id}/report.md").text
        assert "- Cost: local model, no API cost." in md
        home = http.get("/").text
        assert "qwen3:8b" in home and "(local: local model, no API cost)" in home
    finally:
        site.close()


# ---- never on the hosted version ----------------------------------------------------------------------------------------

from test_hosted import fake, make, new_key, site, visitor  # noqa: E402,F401  (fixtures)

from deep_research.hosted import keys  # noqa: E402


def test_hosted_never_offers_a_local_model(fake, site):  # noqa: F811
    from deep_research.hosted.limits import MODELS

    assert not any(m.startswith(("local", "compat")) for m in MODELS)
    hosted, _ = make(fake, site)
    http = visitor(hosted)
    refused = http.post("/api/runs", json={"question": "Q?", "model": LOCAL}, headers={keys.HEADER: new_key("ok")})
    assert refused.status_code == 400 and refused.json()["detail"] == "Choose one of the models offered."
    page = http.get("/").text
    assert "local:" not in page and "LOCAL_LLM" not in page
