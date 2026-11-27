"""The API and the pages: ask, edit the plan, watch the search, read the report.

    deep-research serve --port 8000
"""

from __future__ import annotations

import asyncio
import json
import re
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
from .agents.supervisor import TIERS
from .config import ROLE_LABELS
from .export import filename, gathered_markdown, number_citations, number_findings, report_markdown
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


def _sections(report: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    """The report's own sections; what argues against the main finding has its own place (`_against`)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for i, s in enumerate(report.get("sentences", [])):
        if s.get("part") != "against":
            out.setdefault(s["section"], []).append({**s, "index": i})
    return list(out.items())


def _against(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [{**s, "index": i} for i, s in enumerate(report.get("sentences", [])) if s.get("part") == "against"]


def money(value: float | None) -> str:
    """Cost as a reader wants it: unknown is a dash, and a fraction of a cent is not rounded to nothing."""
    if value is None:
        return "—"
    if 0 < value < 0.01:
        return "<$0.01"
    return f"${value:.2f}"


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
    templates.env.filters["env_vars"] = env_vars_as_code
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
        report = run.get("report") or {}
        numbers = number_citations(report)
        passages = store.passages(numbers) if numbers else {}
        sources = []
        for pid, n in sorted(numbers.items(), key=lambda kv: kv[1]):
            p = passages.get(pid)
            if p:
                sources.append({
                    "n": n, "id": pid, "title": p["title"] or p["url"], "url": p["url"], "domain": urlsplit(p["url"]).netloc,
                    "fetched": p["fetched_at"], "published": p["published_date"], "label": labels.of(p), "page_id": p["page_id"],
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
        }
        if run["status"] in ("failed", "stopped"):
            context.update(_gathered(run_id))
        elif run["status"] == "done":
            context["pages_unread"] = [p for p in store.run_pages(run_id) if p["status"] != "ok"]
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
        return JSONResponse(json.loads(json.dumps(run, default=str)))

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
        except OptionsError as exc:
            raise HTTPException(400, str(exc)) from None
        service.approve(run_id, plan, options)
        return {"status": "searching", "plan": plan}

    def ending(run: dict[str, Any]) -> str:
        """One sentence on how a run that did not finish ended, for the export."""
        events = store.events(run_id=run["id"])
        if run["status"] == "failed":
            stage = next((e["data"].get("stage") for e in reversed(events) if e["kind"] == "failed"), "")
            return f"Failed{' while ' + stage if stage else ''}: {run.get('error') or 'an error'}"
        stop = next((e["data"] for e in reversed(events) if e["kind"] == "stopped"), {})
        stage = STATUS_WORDS.get(stop.get("stage", ""), stop.get("stage", ""))
        when = f", {run['finished_at']:%Y-%m-%d %H:%M} UTC" if run.get("finished_at") else ""
        if stop.get("by") == "restart":
            return f"Stopped: the server restarted while this run was {stage}{when}."
        return f"Stopped at your request{' while ' + stage if stage else ''}{when}."

    @app.get("/runs/{run_id}/report.md")
    def export_markdown(run_id: str):
        run = run_or_404(run_id)
        if run["status"] == "done" and run.get("report"):
            text = report_markdown(run, store.passages(number_citations(run["report"])))
        elif run["status"] in ("stopped", "failed"):
            findings = store.findings(run_id)
            text = gathered_markdown(run, findings, store.run_pages(run_id), store.passages(number_findings(findings)), ending(run))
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
