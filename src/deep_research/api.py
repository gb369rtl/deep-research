"""The API and the pages: ask, edit the plan, watch the search, read the report.

    deep-research serve --port 8000
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from . import __version__
from .agents.supervisor import TIERS
from .config import ROLE_LABELS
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


class PlanBody(BaseModel):
    plan: list[str]


def _sigla(report: dict[str, Any]) -> dict[int, int]:
    """Number each cited passage by its first appearance in the report."""
    numbers: dict[int, int] = {}
    for s in report.get("sentences", []):
        for pid in s.get("passage_ids", []):
            numbers.setdefault(pid, len(numbers) + 1)
    for d in report.get("disagreements", []):
        for p in d.get("positions", []):
            for pid in p["passage_ids"]:
                numbers.setdefault(pid, len(numbers) + 1)
    return numbers


def _sections(report: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for i, s in enumerate(report.get("sentences", [])):
        out.setdefault(s["section"], []).append({**s, "index": i})
    return list(out.items())


def money(value: float | None) -> str:
    """Cost as a reader wants it: unknown is a dash, and a fraction of a cent is not rounded to nothing."""
    if value is None:
        return "—"
    if 0 < value < 0.01:
        return "<$0.01"
    return f"${value:.2f}"


def create_app(service: ResearchService) -> FastAPI:
    app = FastAPI(title="deep-research", docs_url="/api/docs", redoc_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "web" / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "web" / "templates")
    templates.env.globals.update(config=service.config, role_labels=ROLE_LABELS, status_words=STATUS_WORDS)
    templates.env.filters["money"] = money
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
        numbers = _sigla(report)
        passages = store.passages(numbers) if numbers else {}
        sources = []
        for pid, n in sorted(numbers.items(), key=lambda kv: kv[1]):
            p = passages.get(pid)
            if p:
                sources.append({"n": n, "id": pid, "title": p["title"] or p["url"], "url": p["url"], "domain": urlsplit(p["url"]).netloc, "fetched": p["fetched_at"], "published": p["published_date"]})
        tier = TIERS.get(run.get("tier") or "", None)
        events = store.events(run_id)
        context = {
            "run": run, "report": report, "sections": _sections(report), "numbers": numbers, "sources": sources,
            "register": [e for e in events if e["kind"] in ("fetch", "search")],
            "failure": next((e["data"] for e in reversed(events) if e["kind"] == "failed"), {}),
            "stopped": next((e["data"] for e in reversed(events) if e["kind"] == "stopped"), {}),
            "stop_requested": any(e["kind"] == "stop_requested" for e in events),
            "settings": run.get("settings") or {},
            "pages_budget": tier.budget.pages if tier else None, "finished": run["status"] in FINISHED,
        }
        if run["status"] in ("failed", "stopped"):
            context.update(_gathered(run_id))
        return templates.TemplateResponse(request, "run.html", context)

    def _gathered(run_id: str) -> dict[str, Any]:
        """What a run that did not finish had stored: its findings (unchecked) and the pages it read."""
        findings = store.findings(run_id)
        by_question: dict[str, list[dict[str, Any]]] = {}
        numbers: dict[int, int] = {}
        for f in findings:
            by_question.setdefault(f["sub_question"], []).append(f)
            for pid in f["passage_ids"]:
                numbers.setdefault(pid, len(numbers) + 1)
        pages = store.run_pages(run_id)
        return {
            "findings": list(by_question.items()), "numbers": numbers,
            "pages_read": [{**p, "domain": urlsplit(p["url"]).netloc} for p in pages if p["status"] == "ok"],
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
            raise HTTPException(400, "the plan needs at least one sub-question")
        service.approve(run_id, plan)
        return {"status": "searching", "plan": plan}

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
        return {
            "id": passage_id, "text": p["text"], "url": p["url"], "title": p["title"], "domain": urlsplit(p["url"]).netloc,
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
