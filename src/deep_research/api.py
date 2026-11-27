"""The API and the pages: ask, edit the plan, watch the search, read the report.

    deep-research serve --port 8000
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from pydantic import BaseModel

from . import __version__, labels
from .agents.supervisor import MAX_FOLLOW_UPS, TIERS
from .config import ROLE_LABELS
from .copies import same_address
from .costs import estimate, unpriced
from .export import filename, gathered_markdown, money, number_citations, number_findings, outcome, released_words, report_markdown, unconfirmed_why
from .options import MAX_URLS, OptionsError, RunOptions, parse_options
from .service import AlreadyFinished, NotReady, ResearchService

HERE = Path(__file__).resolve().parent
FINISHED = {"done", "failed", "stopped"}
HISTORY = 200  # runs listed on the home page
STATUS_WORDS = {
    "planning": "planning",
    "awaiting_plan": "waiting for your plan",
    "searching": "searching",
    "writing": "writing",
    "checking": "checking",
    "done": "done",
    "failed": "failed",
    "stopped": "stopped",
}


class SourcesBody(BaseModel):
    """`web` searches the web (optionally only on `allow`, never on `deny`); `mine` reads only `urls`."""

    mode: str | None = None
    urls: list[str] = []
    allow: list[str] = []
    deny: list[str] = []


class PlanBody(BaseModel):
    plan: list[str]
    sources: SourcesBody | None = None
    prefer: list[str] = []  # source types (official, research, news, reference, company, blog, forum, unknown)
    avoid: list[str] = []
    contested: bool | None = None  # look for evidence against the likely answer; None follows the supervisor
    against: str | None = None  # that searcher's sub-question; empty keeps the supervisor's
    spend_cap_usd: float | None = None  # stop before any model call that could take the run past this


def _sections(report: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    """The report's own sections; what argues against the main finding has its own place (`_against`)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for i, s in enumerate(report.get("sentences", [])):
        if s.get("part") != "against":
            out.setdefault(s["section"], []).append({**s, "index": i})
    return list(out.items())


def _against(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [{**s, "index": i} for i, s in enumerate(report.get("sentences", [])) if s.get("part") == "against"]




_ENV_VAR = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b")


def env_vars_as_code(text: str) -> Markup:
    """Set the names of environment variables in a sentence as code, so they can be copied exactly."""
    return Markup(_ENV_VAR.sub(lambda m: f"<code>{m.group(0)}</code>", str(escape(text))))


def create_app(service: ResearchService) -> FastAPI:
    app = FastAPI(title="deep-research", docs_url="/api/docs", redoc_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "web" / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "web" / "templates")
    templates.env.globals.update(
        config=service.config, role_labels=ROLE_LABELS, status_words=STATUS_WORDS,
        kinds=labels.KINDS, kind_names=labels.NAMES, kind_examples=labels.EXAMPLES,
    )
    templates.env.filters["money"] = money
    templates.env.globals.update(released_words=released_words, unconfirmed_why=unconfirmed_why)
    templates.env.filters["env_vars"] = env_vars_as_code
    store = service.deps.store

    def models_of(run: dict[str, Any]) -> dict[str, str]:
        return (run.get("settings") or {}).get("models") or service.config.public()["models"]

    def estimate_for(run: dict[str, Any]):
        """The plan's cost estimate, from its tier, the models and what planning has already cost; None if a price is missing."""
        tier = TIERS.get(run.get("tier") or "") or TIERS["comparative"]
        models = models_of(run)
        return estimate(models, tier.budget, spent=service.deps.meter(run["id"]).spent, history=store.recorded_costs(models), follow_ups=MAX_FOLLOW_UPS)

    def run_or_404(run_id: str) -> dict[str, Any]:
        run = store.run(run_id)
        if run is None:
            raise HTTPException(404, f"no run {run_id}")
        return run

    def home_page(request: Request, *, question: str = "", error: str = "", status_code: int = 200):
        context = {"runs": store.runs(HISTORY), "total": store.count_runs(), "question": question, "error": error}
        return templates.TemplateResponse(request, "home.html", context, status_code=status_code)

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        return home_page(request)

    @app.post("/runs")
    def ask(request: Request, question: str = Form("")):
        question = question.strip()
        if not question:
            return home_page(request, error="Write a question first.", status_code=400)
        try:
            run_id = service.start(question)
        except NotReady:
            # The page already lists what to set; keep the question so nothing typed is lost.
            return home_page(request, question=question, status_code=503)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.get("/healthz")
    def healthz():
        database = store.ping()
        body = {
            "status": "ok" if database else "error",
            "version": __version__,
            "database": "ok" if database else "unreachable",
            **service.config.public(),
        }
        return JSONResponse(body, status_code=200 if database else 503)

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: str):
        run = run_or_404(run_id)
        report = run.get("report") or {}
        numbers = number_citations(report)
        passages = store.passages(numbers) if numbers else {}
        sources = []
        copies = {c["page_id"]: c for c in report.get("copies", [])}
        for pid, n in sorted(numbers.items(), key=lambda kv: kv[1]):
            p = passages.get(pid)
            if p:
                canonical = p.get("canonical_url")
                sources.append({
                    "n": n, "id": pid, "title": p["title"] or p["url"], "url": p["url"], "domain": urlsplit(p["url"]).netloc,
                    "fetched": p["fetched_at"], "published": p["published_date"], "label": labels.of(p), "page_id": p["page_id"],
                    "copies": copies.get(p["page_id"]),
                    # A page that names another address as its original, when that original was not read.
                    "names_original": canonical if canonical and not (same_address(canonical, p["url"]) or same_address(canonical, p["final_url"])) and not copies.get(p["page_id"]) else None,
                })
        # One label per source page, counted once however many of its passages are cited.
        source_mix = labels.mix(list({s["page_id"]: s["label"] for s in sources}.values()))
        tier = TIERS.get(run.get("tier") or "", None)
        events = store.events(run_id)
        options = RunOptions.from_dict(run.get("options"))
        context = {
            "run": run, "report": report, "sections": _sections(report), "against": _against(report), "numbers": numbers, "sources": sources,
            "kind_of": {pid: labels.of(p) for pid, p in passages.items()}, "source_mix": source_mix,
            "register": [e for e in events if e["kind"] in ("fetch", "search")],
            "failure": next((e["data"] for e in reversed(events) if e["kind"] == "failed"), {}),
            "stopped": next((e["data"] for e in reversed(events) if e["kind"] == "stopped"), {}),
            "stop_requested": any(e["kind"] == "stop_requested" for e in events),
            "settings": run.get("settings") or {}, "options": options, "max_urls": MAX_URLS,
            "pages_budget": tier.budget.pages if tier else None, "finished": run["status"] in FINISHED,
            # How a run that did not finish ended, and whether it shows its report (checked as far as it got) or only the findings.
            "outcome": outcome(run, events),
        }
        if run["status"] in ("failed", "stopped") and not report:
            context.update(_gathered(run_id))
        elif report:
            context["pages_unread"] = [p for p in store.run_pages(run_id) if p["status"] != "ok"]
        elif run["status"] == "awaiting_plan":
            est = estimate_for(run)
            missing = unpriced(models_of(run))
            context |= {
                "estimate": est, "n_planned": len(run.get("plan") or []) + (1 if options.is_contested else 0),
                "no_estimate": f"prices.json has no price for {', '.join(missing)}." if missing else "the models for this server are not named.",
            }
        return templates.TemplateResponse(request, "run.html", context)

    def _gathered(run_id: str) -> dict[str, Any]:
        """What a run that did not finish had stored: its findings (unchecked) and the pages it read."""
        findings = store.findings(run_id)
        by_question: dict[str, list[dict[str, Any]]] = {}
        for f in findings:
            by_question.setdefault(f["sub_question"], []).append(f)
        numbers = number_findings(findings)
        pages = store.run_pages(run_id)
        return {
            "findings": list(by_question.items()), "numbers": numbers,
            "kind_of": {pid: labels.of(p) for pid, p in store.passages(numbers).items()},
            "pages_read": [{**p, "domain": urlsplit(p["url"]).netloc, "label": labels.of(p)} for p in pages if p["status"] == "ok"],
            "pages_unread": [p for p in pages if p["status"] != "ok"],
        }

    @app.get("/api/runs/{run_id}")
    def run_json(run_id: str):
        run = run_or_404(run_id)
        body = json.loads(json.dumps(run, default=str))
        if run["status"] in ("stopped", "failed"):  # the same sentences as the page and the export
            body["outcome"] = outcome(run, store.events(run_id))
        if run["status"] == "awaiting_plan":  # what the proposed plan should cost, before anything is searched
            est = estimate_for(run)
            n = len(run.get("plan") or []) + (1 if RunOptions.from_dict(run.get("options")).is_contested else 0)
            body["estimate"] = est.to_dict(n) if est else None
        return JSONResponse(body)

    @app.post("/api/runs/{run_id}/plan")
    def approve(run_id: str, body: PlanBody):
        run = run_or_404(run_id)
        if run["status"] != "awaiting_plan":
            raise HTTPException(409, f"the run is {run['status']}, not waiting for a plan")
        plan = [p.strip() for p in body.plan if p.strip()][:9]
        if not plan:
            raise HTTPException(400, "The plan needs at least one sub-question.")
        try:
            options = parse_options(body.model_dump(exclude_none=True), web_search=service.config.web_search, judged=RunOptions.from_dict(run.get("options")))
            spent = service.deps.meter(run_id).spent
            if options.spend_cap_usd is not None:
                missing = unpriced(models_of(run))
                if missing:
                    raise OptionsError(f"A spend cap needs a price for every model, and prices.json has none for {', '.join(missing)}. Remove the cap or add the price.")
                if options.spend_cap_usd <= spent:
                    raise OptionsError(f"Planning has already cost {money(spent)}; set a spend cap above that.")
        except OptionsError as exc:
            raise HTTPException(400, str(exc)) from None
        est = estimate_for(run)
        if est is not None:  # kept with the run, so the report can show what was expected
            n = len(plan) + (1 if options.is_contested else 0)
            options = replace(options, estimate=(round(est.typical(n), 4), round(est.full(n), 4)))
        service.approve(run_id, plan, options)
        return {"status": "searching", "plan": plan}

    @app.get("/runs/{run_id}/report.md")
    def export_markdown(run_id: str):
        run = run_or_404(run_id)
        ended = outcome(run, store.events(run_id))
        if run.get("report") and run["status"] in ("done", "stopped"):  # a stop during checking still releases the report
            text = report_markdown(run, store.passages(number_citations(run["report"])), ended)
        elif ended:
            findings = store.findings(run_id)
            text = gathered_markdown(run, findings, store.run_pages(run_id), store.passages(number_findings(findings)), ended["ending"], ended["note"])
        else:
            word = STATUS_WORDS.get(run["status"], run["status"])
            raise HTTPException(409, f"The run is still {word}. Its report can be exported once it is done, or what it gathered once it is stopped.")
        return Response(
            text, media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename(run)}"'},
        )

    @app.post("/api/runs/{run_id}/stop", status_code=202)
    def stop_json(run_id: str):
        run_or_404(run_id)
        try:
            return {"status": service.stop(run_id)}
        except AlreadyFinished as exc:
            raise HTTPException(409, f"the run is already {exc.status}") from None

    @app.post("/runs/{run_id}/stop")
    def stop_form(run_id: str):
        run_or_404(run_id)
        try:
            service.stop(run_id)
        except AlreadyFinished:
            pass  # the page shows how it ended
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.get("/api/passages/{passage_id}")
    def passage(passage_id: int):
        rows = store.passages([passage_id])
        if passage_id not in rows:
            raise HTTPException(404, "no such passage")
        p = rows[passage_id]
        kind = labels.of(p)
        return {
            "id": passage_id, "text": p["text"], "url": p["url"], "title": p["title"], "domain": urlsplit(p["url"]).netloc,
            "source_type": kind.kind, "source_type_name": kind.name, "source_reason": kind.reason,
            "fetched_at": p["fetched_at"].isoformat() if p["fetched_at"] else None,
            "published": p["published_date"], "modified": p["modified_date"],
        }

    @app.get("/api/runs/{run_id}/stream")
    async def stream(run_id: str, after: int = 0):
        run_or_404(run_id)

        async def events():
            last = after
            while True:
                for e in await asyncio.to_thread(store.events, run_id, last):
                    last = e["seq"]
                    yield f"id: {e['seq']}\nevent: {e['kind']}\ndata: {json.dumps({**e['data'], 'at': e['at'].isoformat()}, default=str)}\n\n"
                status = (await asyncio.to_thread(store.run, run_id))["status"]
                if status in FINISHED or status == "awaiting_plan":
                    yield f"event: status\ndata: {json.dumps({'status': status})}\n\n"
                    return
                await asyncio.sleep(1.0)

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    return app
