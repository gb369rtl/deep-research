"""A stop during checking keeps the checked report.

Once the first check round has finished, a stop (the person's, or the spend
cap's) makes no further model call: what passed its latest check is released,
and what failed and was not repaired, or was rewritten but not checked again,
goes under Not confirmed. A stop before that still gives the findings only.
The page, the Markdown, the print view and the API say the same.
"""

from __future__ import annotations

import html
import threading
from dataclasses import replace

import httpx
from fastapi.testclient import TestClient
from scripted_roles import searcher_llm, supervisor_llm
from test_api import wait_for
from test_checking import FACT, PLANTED_FIXABLE, PLANTED_STUBBORN, oracle_checker, planting_writer
from test_config import ALL_KEYS, scripted_deps
from test_costs import KEYS, Costed
from test_graph import TOPICS, corpus  # noqa: F401  (fixture)

from deep_research import cli
from deep_research import service as service_module
from deep_research.api import create_app
from deep_research.config import live_config
from deep_research.fetch.fetcher import Fetcher
from deep_research.graph import Deps, Roles
from deep_research.llm import ScriptedLLM
from deep_research.search.providers import LocalSearch
from deep_research.service import ResearchService

QUESTION = "How is the northern population changing?"
PLAN = ["What is known about predators?", "What is known about winter range?"]
REPAIR = "Some sentences of a research report failed"


class Gate:
    """Holds the first call it is asked to hold until the test opens it."""

    def __init__(self):
        self.entered, self.opened, self._first = threading.Event(), threading.Event(), threading.Lock()

    def hold(self):
        if self._first.acquire(blocking=False):
            self.entered.set()
            assert self.opened.wait(30)


def staged(store, docs, *, hold: str | None = None, squeeze: str | None = None):
    """The scripted roles of a demo run, with a hook on the writer's and the checker's calls.

    `hold` ("check" or "repair"): the first such call waits at the gate until the test opens it.
    `squeeze` ("draft" or "repair"): after that writer call the run's cap is lowered to what it has
    spent, as a call that used up the budget would leave it; the checker is then priced as Haiku 5.5,
    so no further check fits under the cap.
    Returns the deps, the gate, and the kinds of call made, in order.
    """
    deps = scripted_deps(store, docs)
    gate, calls = Gate(), []
    sup = deps.llm_for("supervisor")
    write, check = planting_writer()._fn, oracle_checker()._fn

    def writer(req):
        kind = "repair" if req.system.startswith(REPAIR) else "draft"
        calls.append(kind)
        if hold == kind:
            gate.hold()
        turn = write(req)
        if squeeze == kind:
            for meter in deps.meters.values():
                meter.cap = meter.spent
        return turn

    def checker(req):
        calls.append("check")
        if hold == "check":
            gate.hold()
        return check(req)

    roles = {
        "supervisor": lambda: sup, "searcher": searcher_llm, "writer": lambda: ScriptedLLM(writer),
        "checker": (lambda: Costed(checker, model="claude-haiku-5-5")) if squeeze else (lambda: ScriptedLLM(checker)),
    }
    deps.llm_for = lambda role: roles[role]()
    return deps, gate, calls


def start_run(http, service, body):
    run_id = service.start(QUESTION)
    wait_for(http, run_id, {"awaiting_plan"})
    assert http.post(f"/api/runs/{run_id}/plan", json=body).status_code == 200
    return run_id


def released_facts(report):
    return [s for s in report["sentences"] if s["kind"] == "fact"]


def assert_released_facts_were_checked_as_written(store, run_id, report):
    """Every released fact has a stored 'supported' verdict for exactly its words and its passages."""
    verdicts = {(c["sentence"], c["claim"], tuple(c["passage_ids"]), c["round"]): c["verdict"] for c in store.claims(run_id)}
    for s in released_facts(report):
        assert verdicts.get((s["text"], s["claim"], tuple(s["passage_ids"]), s["check"]["round"])) == "supported", s["text"]


def assert_partial_report(store, run_id, report, why):
    """The facts that passed round 0 are released; the two planted ones are listed as not repaired."""
    facts = released_facts(report)
    assert facts and all(FACT.fullmatch(s["text"]) and s["check"]["verdict"] == "supported" and s["check"]["round"] == 0 for s in facts)
    assert_released_facts_were_checked_as_written(store, run_id, report)
    assert [(c["text"], c["why"], c["verdict"], c["stopped"]) for c in report["could_not_confirm"]] == [
        (PLANTED_FIXABLE, why, "unsupported", True), (PLANTED_STUBBORN, why, "unsupported", True),
    ]
    check = report["check"]
    assert check["first_round"]["facts"] == len(facts) + 2 and check["released"]["facts"] == len(facts) and check["removed"] == 2


def assert_page_export_and_api_agree(http, run_id, banner):
    """The run page, its print view, the Markdown and the API show the report, with the same banner first."""
    run = http.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "stopped" and run["report"] is not None and run["outcome"]["shows"] == "report"
    note = run["outcome"]["note"]
    assert note.startswith("This is the report as far as checking had got") and "made no further model call" in note
    assert "listed under Not confirmed" in note

    page = html.unescape(http.get(f"/runs/{run_id}").text)
    article = page.split('<article class="text">', 1)[1]
    top = article.split("<section", 1)[0]  # the banner comes before the report's first section
    assert banner in top and note in top and 'data-shows="report"' in top
    assert 'id="sec-1"' in article and 'id="errata"' in article and 'id="sources"' in article and 'id="receipt"' in article
    errata = article.split('id="errata"', 1)[1].split("</section>", 1)[0]
    assert PLANTED_STUBBORN in errata and run["report"]["could_not_confirm"][0]["why"] in errata
    assert "Findings so far" not in page and "Markdown, with numbered sources" in page
    assert "Released</th><td>" in page and "not repaired because the run stopped" in page
    print_rules = http.get("/static/apparatus.css").text.split("@media print", 1)[1]
    assert ".ending" not in print_rules.split("display: none", 1)[0]  # the banner prints

    md = http.get(f"/runs/{run_id}/report.md").text
    head = md.split("## ", 1)[0]
    assert md.startswith("# Report\n") and run["outcome"]["ending"] in head and note in head
    assert "## Not confirmed" in md and f"~~{PLANTED_STUBBORN}~~" in md and "## Sources" in md and "## How this was made" in md
    assert "No report was" not in md and "## Findings so far" not in md
    return run, page, md


def long_draft_deps(store, docs):
    """The stand-ins billed as Claude Opus 5.5 and Haiku 5.5, with a long first draft (25,000 output tokens, about $0.50).

    Under a $0.75 cap the draft and its four checks fit, but the repair's worst case ($0.32) does not.
    Returns the deps and the kinds of writer call made, in order.
    """
    sup = supervisor_llm([f"What is known about {t}?" for t in TOPICS[:2]], tier="comparative")
    write = planting_writer()._fn
    calls = []

    def writer(req):
        calls.append("repair" if req.system.startswith(REPAIR) else "draft")
        turn = write(req)
        return turn if req.system.startswith(REPAIR) else replace(turn, output_tokens=25_000)

    make = {
        "supervisor": lambda: Costed(sup._fn, model="claude-opus-5-5"),
        "searcher": lambda: Costed(searcher_llm()._fn, model="claude-opus-5-5"),
        "writer": lambda: Costed(writer, model="claude-opus-5-5"),
        "checker": lambda: Costed(oracle_checker()._fn, model="claude-haiku-5-5"),
    }
    deps = Deps(llm_for=lambda r: make[r](), search=LocalSearch(docs), fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.0), store=store)
    return deps, calls


def test_the_cap_hit_at_the_repair_round_releases_the_checked_report(store, corpus):  # noqa: F811
    deps, calls = long_draft_deps(store, corpus[1])
    service = ResearchService(deps, config=live_config(Roles(), env=KEYS))
    http = TestClient(create_app(service))
    run_id = start_run(http, service, {"plan": PLAN, "spend_cap_usd": 0.75})
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed", "stopped"}) == "stopped"

    [stop] = [e["data"] for e in store.events(run_id) if e["kind"] == "stopped"]
    assert stop["by"] == "cap" and stop["role"] == "writer" and stop["stage"] == "checking" and stop["cap"] == 0.75
    assert stop["spent"] + stop["next"] > 0.75 >= stop["spent"]
    assert calls == ["draft"]  # the repair was never made
    run = store.run(run_id)
    assert 0 < run["cost_usd"] <= 0.75 and run["finished_at"]
    assert_partial_report(store, run_id, run["report"], "not repaired: the run stopped at its spend cap")
    assert run["report"]["check"]["stopped"] == {"by": "cap", "at": "repair", "repairs": 0, "not_repaired": 2}

    _, page, md = assert_page_export_and_api_agree(http, run_id, "<strong>Stopped at your spend cap</strong> while checking. The next writer call could have cost up to $0.3")
    assert "your $0.75 cap" in page and "Spend cap</th><td>$0.75</td>" in page
    assert "the run stopped after the first check round, before the writer could repair what failed it" in page
    assert "> Stopped at the spend cap while checking" in md
    assert f"~~{PLANTED_STUBBORN}~~ (not stated; not repaired: the run stopped at its spend cap)" in md
    assert "; 2 removed, 2 of them not repaired because the run stopped after the first check round" in md
    assert "- Spend cap: $0.75." in md


def test_ask_prints_the_checked_report_when_the_cap_stops_the_repair(store, corpus, monkeypatch, capsys):  # noqa: F811
    # What happened with real models: `ask ... --sources ... --spend-cap`, and the cap refused the repair round.
    for var in ALL_KEYS + ["DEEP_RESEARCH_SEARCH"]:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "placeholder")  # never used: the stand-ins answer
    deps, calls = long_draft_deps(store, corpus[1])
    monkeypatch.setattr(service_module, "deps_from_env", lambda roles: deps)
    site = corpus[0]
    code = cli.main(["ask", QUESTION, "--sources", site.url("/3"), site.url("/1"), "--spend-cap", "0.75", "--yes"])
    out, err = capsys.readouterr()
    assert code == 3 and calls == ["draft"]
    [run] = store.runs()
    assert store.run(run["id"])["status"] == "stopped"
    assert out.startswith("# Report\n") and "> Stopped at the spend cap while checking" in out
    assert "> This is the report as far as checking had got" in out and f"~~{PLANTED_STUBBORN}~~" in out and "## Sources" in out
    assert "not repaired: the run stopped at its spend cap" in out and "## Findings so far" not in out
    assert f"Run {run['id']}: Stopped at the spend cap while checking" in err and "This is the report as far as checking had got" in err


def test_stop_pressed_during_checking_releases_the_checked_report(store, corpus):  # noqa: F811
    deps, gate, calls = staged(store, corpus[1], hold="check")
    service = ResearchService(deps)
    http = TestClient(create_app(service))
    run_id = start_run(http, service, {"plan": PLAN, "contested": True, "against": "What is known about predators?"})
    assert gate.entered.wait(30)  # the first check round is under way
    assert http.post(f"/api/runs/{run_id}/stop").json() == {"status": "stopping"}
    gate.opened.set()
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed", "stopped"}) == "stopped"

    [stop] = [e["data"] for e in store.events(run_id) if e["kind"] == "stopped"]
    assert stop["by"] == "you" and stop["stage"] == "checking"
    assert "repair" not in calls  # no model call after the stop, beyond the check round already under way
    report = store.run(run_id)["report"]
    assert_partial_report(store, run_id, report, "not repaired: the run stopped because you stopped it")
    assert report["check"]["stopped"]["by"] == "you"

    _, page, md = assert_page_export_and_api_agree(http, run_id, "<strong>Stopped</strong> at your request while checking")
    assert 'id="against"' in page and "## Evidence against" in md  # the report's usual sections
    assert "> Stopped at your request while checking" in md
    assert f"~~{PLANTED_FIXABLE}~~ (not stated; not repaired: the run stopped because you stopped it)" in md


def test_a_rewrite_the_run_stopped_before_checking_is_never_released(store, corpus):  # noqa: F811
    deps, gate, calls = staged(store, corpus[1], hold="repair")
    service = ResearchService(deps)
    http = TestClient(create_app(service))
    run_id = start_run(http, service, {"plan": PLAN})
    assert gate.entered.wait(30)  # the writer is repairing the two failed facts
    assert http.post(f"/api/runs/{run_id}/stop").json() == {"status": "stopping"}
    gate.opened.set()  # the repair returns its rewrites, which are never checked
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed", "stopped"}) == "stopped"

    assert calls[-1] == "repair" and calls.count("repair") == 1
    assert {c["round"] for c in store.claims(run_id)} == {0}
    report = store.run(run_id)["report"]
    # Listed as checked: the sentences before the rewrite, with their own passages and verdicts.
    assert_partial_report(store, run_id, report, "not repaired: the run stopped because you stopped it, so its rewrite was not checked")
    drafted = {c["sentence"]: list(c["passage_ids"]) for c in store.claims(run_id)}
    assert all(c["passage_ids"] == drafted[c["text"]] for c in report["could_not_confirm"])
    texts = [s["text"] for s in report["sentences"]]
    assert len(texts) == len(set(texts))  # the rewrite of the fixable one restates a released fact; it is not in twice
    assert report["check"]["stopped"] == {"by": "you", "at": "recheck", "repairs": 1, "not_repaired": 2}
    md = http.get(f"/runs/{run_id}/report.md").text
    assert "the run stopped after repair round 1, before its rewrites had been checked" in md


def test_a_cap_that_refuses_the_recheck_leaves_the_rewrites_unreleased(store, corpus):  # noqa: F811
    deps, _, calls = staged(store, corpus[1], squeeze="repair")
    service = ResearchService(deps)
    http = TestClient(create_app(service))
    run_id = start_run(http, service, {"plan": PLAN})
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed", "stopped"}) == "stopped"

    [stop] = [e["data"] for e in store.events(run_id) if e["kind"] == "stopped"]
    assert stop["by"] == "cap" and stop["role"] == "checker" and stop["stage"] == "checking"
    assert calls.count("repair") == 1 and {c["round"] for c in store.claims(run_id)} == {0}
    report = store.run(run_id)["report"]
    assert_partial_report(store, run_id, report, "not repaired: the run stopped at its spend cap, so its rewrite was not checked")
    assert report["check"]["stopped"] == {"by": "cap", "at": "recheck", "repairs": 1, "not_repaired": 2}


def test_a_stop_before_the_first_check_round_finishes_gives_the_findings_only(store, corpus):  # noqa: F811
    deps, _, calls = staged(store, corpus[1], squeeze="draft")
    service = ResearchService(deps)
    http = TestClient(create_app(service))
    run_id = start_run(http, service, {"plan": PLAN})
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed", "stopped"}) == "stopped"

    [stop] = [e["data"] for e in store.events(run_id) if e["kind"] == "stopped"]
    assert stop["by"] == "cap" and stop["role"] == "checker" and stop["stage"] == "checking"
    assert "repair" not in calls and store.claims(run_id) == []
    run = http.get(f"/api/runs/{run_id}").json()
    assert run["report"] is None and run["outcome"]["shows"] == "findings"
    note = run["outcome"]["note"]
    assert note.startswith("No report was released: the run ended before the citation check had finished its first round")
    assert note.endswith("Below are only the searchers' findings, which have not been through the citation check.")
    page = html.unescape(http.get(f"/runs/{run_id}").text)
    assert note in page and 'data-shows="findings"' in page and "Findings so far" in page and "What was gathered, as Markdown" in page
    md = http.get(f"/runs/{run_id}/report.md").text
    assert md.startswith(f"# {QUESTION}\n") and f"> {note}" in md.replace("\\", "") and "## Findings so far" in md


def test_a_run_over_listed_pages_says_it_used_no_web_search():
    """Seen in a real run: the receipt said "Search: tavily" for a run that read only the six pages it was given."""
    from deep_research.export import _made_with

    settings = {"mode": "custom", "search": "tavily", "models": {"writer": "anthropic:claude-opus-5-5"}}
    assert "Search: tavily." in _made_with(settings)
    assert "Search: none (only the pages you listed were read)." in _made_with(settings, listed_pages=True)
