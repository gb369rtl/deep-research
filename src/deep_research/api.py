"""The API and the pages: ask, edit the plan, watch the search, read the report.

    deep-research serve --port 8000
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from . import __version__
from .agents.supervisor import MAX_FOLLOW_UPS, TIERS
from .costs import estimate, unpriced
from .export import filename, gathered_markdown, money, number_citations, number_findings, outcome, report_markdown
from .options import OptionsError, RunOptions, parse_options
from .pages import FINISHED, STATUS_WORDS, configure, env_vars_as_code, passage_body, run_context
from .service import AlreadyFinished, NotReady, ResearchService

__all__ = ["create_app", "env_vars_as_code", "money"]

HERE = Path(__file__).resolve().parent
HISTORY = 200  # runs listed on the home page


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


def create_app(service: ResearchService) -> FastAPI:
    app = FastAPI(title="deep-research", docs_url="/api/docs", redoc_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "web" / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "web" / "templates")
    configure(templates.env, service.config)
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
        plan = {"estimate": estimate_for(run), "unpriced": unpriced(models_of(run))} if run["status"] == "awaiting_plan" and not run.get("report") else {}
        return templates.TemplateResponse(request, "run.html", run_context(store, run, **plan))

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
        n = len(plan) + (1 if options.is_contested else 0)
        if est is not None:  # kept with the run, so the report can show what was expected
            options = replace(options, estimate=(round(est.typical(n), 4), round(est.full(n), 4)))
        service.approve(run_id, plan, options, est.to_dict(n) if est else None)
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
        return passage_body(passage_id, rows[passage_id])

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
