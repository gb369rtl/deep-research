"""The API and the pages: ask, edit the plan, watch the search, read the report.

    deep-research serve --port 8000
"""

from __future__ import annotations

import asyncio
import os
import json
from collections.abc import Callable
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
from .export import filename, money, outcome
from .exportpack import FORMATS as EXPORT_PACK
from .options import OptionsError, RunOptions, parse_options
from .pages import FINISHED, STATUS_WORDS, configure, env_vars_as_code, passage_body, run_context, run_markdown
from .service import AlreadyFinished, NotReady, ResearchService

__all__ = ["create_app", "env_vars_as_code", "money"]

HERE = Path(__file__).resolve().parent
HISTORY = 200  # runs listed on the home page
MAX_FILES_PER_UPLOAD = 20


class SourcesBody(BaseModel):
    """`web` searches the web (optionally only on `allow`, never on `deny`); `mine` reads only `urls`; `files` only `files`."""

    mode: str | None = None
    urls: list[str] = []
    files: list[int] = []  # "files": the numbers /api/files gave back for the person's uploads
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
    constraints: list[str] | None = None  # what the answer must meet ("remote", "under $20"); None keeps the supervisor's, [] tests none
    published_after: str | None = None  # a date (2025, 2025-03 or 2025-03-18): sources older than this are not read, and code removes what rests on them


# ---- what the self-hosted app and the hosted version (hosted/app.py) share ----------------


def models_of(service: ResearchService, run: dict[str, Any]) -> dict[str, str]:
    return (run.get("settings") or {}).get("models") or service.config.public()["models"]


def estimate_for(service: ResearchService, run: dict[str, Any]):
    """The plan's cost estimate, from its tier, the models and what planning has already cost; None if a price is missing."""
    tier = TIERS.get(run.get("tier") or "") or TIERS["comparative"]
    models = models_of(service, run)
    store = service.deps.store
    return estimate(models, tier.budget, spent=service.deps.meter(run["id"]).spent, history=store.recorded_costs(models), follow_ups=MAX_FOLLOW_UPS)


def run_body(service: ResearchService, run: dict[str, Any]) -> dict[str, Any]:
    """A run as the API returns it, with how it ended or, while it waits for its plan, the estimate."""
    body = json.loads(json.dumps(run, default=str))
    if run["status"] in ("stopped", "failed"):  # the same sentences as the page and the export
        body["outcome"] = outcome(run, service.deps.store.events(run["id"]))
    if run["status"] == "awaiting_plan":  # what the proposed plan should cost, before anything is searched
        est = estimate_for(service, run)
        n = len(run.get("plan") or []) + (1 if RunOptions.from_dict(run.get("options")).is_contested else 0)
        body["estimate"] = est.to_dict(n) if est else None
    return body


def checked_plan(service: ResearchService, run: dict[str, Any], body: PlanBody) -> tuple[list[str], RunOptions, dict[str, Any] | None]:
    """The person's plan and choices, checked: (plan, options with the estimate shown, the estimate); HTTP 400 with a sentence if not usable."""
    if run["status"] != "awaiting_plan":
        raise HTTPException(409, f"the run is {run['status']}, not waiting for a plan")
    plan = [p.strip() for p in body.plan if p.strip()][:9]
    if not plan:
        raise HTTPException(400, "The plan needs at least one sub-question.")
    try:
        options = parse_options(body.model_dump(exclude_none=True), web_search=service.config.web_search, judged=RunOptions.from_dict(run.get("options")))
        spent = service.deps.meter(run["id"]).spent
        if options.spend_cap_usd is not None:
            missing = unpriced(models_of(service, run))
            if missing:
                raise OptionsError(f"A spend cap needs a price for every model, and prices.json has none for {', '.join(missing)}. Remove the cap or add the price.")
            if options.spend_cap_usd <= spent:
                raise OptionsError(f"Planning has already cost {money(spent)}; set a spend cap above that.")
    except OptionsError as exc:
        raise HTTPException(400, str(exc)) from None
    est = estimate_for(service, run)
    n = len(plan) + (1 if options.is_contested else 0)
    if est is not None:  # kept with the run, so the report can show what was expected
        options = replace(options, estimate=(round(est.typical(n), 4), round(est.full(n), 4)))
    return plan, options, est.to_dict(n) if est else None


def spend_of(service: ResearchService, run: dict[str, Any]) -> dict[str, Any]:
    """What the run has spent so far, as tokens and dollars: from its meter while it works, else from its record."""
    rows = service.deps.usage_so_far(run["id"])
    if rows:
        tokens = {k: sum(r.get(k) or 0 for r in rows) for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")}
        known = all(r.get("cost_usd") is not None for r in rows)
        usd = sum(r.get("cost_usd") or 0.0 for r in rows) if known else None
    else:
        usage = run.get("usage") or {}
        tokens = {k: sum((u or {}).get(k) or 0 for u in usage.values()) for k in ("input_tokens", "output_tokens", "cache_read_tokens")}
        tokens["cache_write_tokens"] = 0
        usd = run.get("cost_usd")
    cap = RunOptions.from_dict(run.get("options")).spend_cap_usd
    return {"usd": usd, **tokens, "cap": cap, "calls": len(rows)}


def event_stream(service: ResearchService, run_id: str, after: int, touch: Callable[[], None] | None = None):
    """The run's progress as server-sent events, with its spend as `cost` events, until it finishes or waits for its plan."""
    store = service.deps.store

    async def events():
        last, spent = after, None
        while True:
            if touch is not None:
                touch()
            try:
                rows = await asyncio.to_thread(store.events, run_id, last)
                run = await asyncio.to_thread(store.run, run_id)
            except Exception:  # the store went away (a hosted session that ended): the page's next request says so
                return
            for e in rows:
                last = e["seq"]
                yield f"id: {e['seq']}\nevent: {e['kind']}\ndata: {json.dumps({**e['data'], 'at': e['at'].isoformat()}, default=str)}\n\n"
            if run is None:
                return
            now = spend_of(service, run)
            if now != spent and now["calls"]:
                spent = now
                yield f"event: cost\ndata: {json.dumps(now)}\n\n"
            if run["status"] in FINISHED or run["status"] == "awaiting_plan":
                yield f"event: status\ndata: {json.dumps({'status': run['status']})}\n\n"
                return
            await asyncio.sleep(1.0)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


def markdown_export(store: Any, run: dict[str, Any]) -> Response:
    text = run_markdown(store, run)
    if text is None:
        word = STATUS_WORDS.get(run["status"], run["status"])
        raise HTTPException(409, f"The run is still {word}. Its report can be exported once it is done, or what it gathered once it is stopped.")
    return Response(
        text, media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename(run)}"'},
    )


def pack_export(store: Any, run: dict[str, Any], kind: str) -> Response:
    """One of the export pack's files (single HTML, Word, BibTeX, RIS, claims CSV) for a finished run."""
    from .exportpack import ExportError, build

    try:
        data, media, name = build(store, run, kind)
    except ExportError as exc:
        raise HTTPException(409, str(exc)) from None
    return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


def passage_json(store: Any, passage_id: int) -> dict[str, Any]:
    rows = store.passages([passage_id])
    if passage_id not in rows:
        raise HTTPException(404, "no such passage")
    return passage_body(passage_id, rows[passage_id])


def plan_context(service: ResearchService, run: dict[str, Any]) -> dict[str, Any]:
    """The estimate a run waiting for its plan shows (none once it has a report)."""
    if run["status"] == "awaiting_plan" and not run.get("report"):
        return {"estimate": estimate_for(service, run), "unpriced": unpriced(models_of(service, run))}
    return {}


def check_judge(service: ResearchService):
    """The model that judges a draft's citations on this server: its checker, when its key is set; else None (the word match)."""
    from .config import _key_set

    config = service.config
    role = next((r for r in config.roles if r.role == "checker"), None)
    if config.mode == "demo" or role is None or not role.provider:
        return None, ""
    if role.provider != "scripted" and not _key_set(role.provider, os.environ):
        return None, ""
    return (lambda: service.deps.llm_for("checker")), role.spec


def create_app(service: ResearchService) -> FastAPI:
    app = FastAPI(title="deep-research", docs_url="/api/docs", redoc_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "web" / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "web" / "templates")
    configure(templates.env, service.config)
    store = service.deps.store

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
        context = run_context(store, run, **plan_context(service, run)) | {"spend": spend_of(service, run)}
        return templates.TemplateResponse(request, "run.html", context)

    @app.get("/api/runs/{run_id}")
    def run_json(run_id: str):
        return JSONResponse(run_body(service, run_or_404(run_id)))

    @app.post("/api/runs/{run_id}/plan")
    def approve(run_id: str, body: PlanBody):
        plan, options, est = checked_plan(service, run_or_404(run_id), body)
        service.approve(run_id, plan, options, est)
        return {"status": "searching", "plan": plan}

    @app.get("/runs/{run_id}/report.md")
    def export_markdown(run_id: str):
        return markdown_export(store, run_or_404(run_id))

    for _kind, (_file, _media) in EXPORT_PACK.items():
        def export_file(run_id: str, _kind: str = _kind):
            return pack_export(store, run_or_404(run_id), _kind)

        app.add_api_route(f"/runs/{{run_id}}/{_file}", export_file, methods=["GET"], name=f"export_{_kind}")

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
        return passage_json(store, passage_id)

    @app.get("/api/runs/{run_id}/stream")
    async def stream(run_id: str, after: int = 0):
        run_or_404(run_id)
        return event_stream(service, run_id, after)

    # ---- your own files ------------------------------------------------------------------------
    @app.post("/api/files")
    async def upload_files(request: Request):
        """Store uploaded files (PDF, DOCX, Markdown, text, HTML) as sources; a run in "files" mode reads only these."""
        from .files import MAX_FILE_BYTES, upload

        return {"files": await upload(request, store, max_files=MAX_FILES_PER_UPLOAD, max_bytes=MAX_FILE_BYTES)}

    # ---- Check my draft ----------------------------------------------------------------------
    from .drafts.check import CheckOptions
    from .drafts.example import EXAMPLE_DRAFT
    from .drafts.page import check_context
    from .drafts.service import DraftChecks
    from .drafts.web import SELF_HOSTED, draft_from, export_response, no_citations, record_json, saved_run_from
    from .recheck import RecheckError, is_recheck, recheck_context
    from .snapshot import export_run

    judge, judge_name = check_judge(service)
    checks = DraftChecks(
        store=store, fetcher=service.deps.fetcher, judge=judge, judge_name=judge_name,
        options=CheckOptions(max_sources=SELF_HOSTED.sources, max_citations=SELF_HOSTED.citations),
    )
    app.state.checks = checks

    def check_page(request: Request, *, error: str = "", text: str = "", status_code: int = 200, recheck_error: str = ""):
        context = {"checks": store.checks(50), "limits": SELF_HOSTED, "judge_name": judge_name, "error": error, "text": text, "example_draft": EXAMPLE_DRAFT,
                   "recheck_error": recheck_error}
        return templates.TemplateResponse(request, "check_new.html", context, status_code=status_code)

    def check_or_404(check_id: str) -> dict[str, Any]:
        record = checks.get(check_id)
        if record is None:
            raise HTTPException(404, f"no check {check_id}")
        return record

    async def start_check(request: Request) -> str:
        draft, name = await draft_from(request, SELF_HOSTED)
        no_citations(draft)
        return checks.start(draft, name=name)

    @app.get("/check", response_class=HTMLResponse)
    def check_home(request: Request):
        return check_page(request)

    @app.post("/api/checks")
    async def check_json(request: Request):
        check_id = await start_check(request)
        return {"id": check_id, "url": f"/checks/{check_id}"}

    @app.post("/checks")
    async def check_form(request: Request):
        try:
            check_id = await start_check(request)
        except HTTPException as exc:
            return check_page(request, error=str(exc.detail), status_code=exc.status_code)
        return RedirectResponse(f"/checks/{check_id}", status_code=303)

    @app.get("/checks/{check_id}", response_class=HTMLResponse)
    def check_view(request: Request, check_id: str):
        record = check_or_404(check_id)
        if is_recheck(record.get("data")):
            return templates.TemplateResponse(request, "recheck.html", recheck_context(record))
        return templates.TemplateResponse(request, "check.html", check_context(record))

    # ---- Re-check a saved report: every page it cites read again, and which claims still stand
    def start_recheck(saved: dict[str, Any]) -> str:
        try:
            return checks.start_recheck(saved)
        except RecheckError as exc:
            raise HTTPException(400, str(exc)) from None

    def saved_run_of(run_id: str) -> dict[str, Any]:
        run = run_or_404(run_id)
        if run["status"] not in FINISHED or not run.get("report"):
            raise HTTPException(409, "Only a finished report can be re-checked; this run has not ended with one.")
        return export_run(store, run_id)

    @app.post("/api/runs/{run_id}/recheck")
    def recheck_run_json(run_id: str):
        check_id = start_recheck(saved_run_of(run_id))
        return {"id": check_id, "url": f"/checks/{check_id}"}

    @app.post("/runs/{run_id}/recheck")
    def recheck_run_form(run_id: str):
        return RedirectResponse(f"/checks/{start_recheck(saved_run_of(run_id))}", status_code=303)

    @app.post("/api/rechecks")
    async def recheck_upload_json(request: Request):
        check_id = start_recheck(await saved_run_from(request, SELF_HOSTED))
        return {"id": check_id, "url": f"/checks/{check_id}"}

    @app.post("/rechecks")
    async def recheck_upload_form(request: Request):
        try:
            check_id = start_recheck(await saved_run_from(request, SELF_HOSTED))
        except HTTPException as exc:
            return check_page(request, recheck_error=str(exc.detail), status_code=exc.status_code)
        return RedirectResponse(f"/checks/{check_id}", status_code=303)

    @app.get("/api/checks/{check_id}")
    def check_record(check_id: str):
        return record_json(check_or_404(check_id))

    @app.post("/api/checks/{check_id}/stop", status_code=202)
    def check_stop_json(check_id: str):
        check_or_404(check_id)
        return {"status": checks.stop(check_id)}

    @app.post("/checks/{check_id}/stop")
    def check_stop_form(check_id: str):
        check_or_404(check_id)
        checks.stop(check_id)
        return RedirectResponse(f"/checks/{check_id}", status_code=303)

    @app.get("/checks/{check_id}/check.{fmt}")
    def check_export(check_id: str, fmt: str):
        return export_response(checks.get(check_id), fmt)

    return app
