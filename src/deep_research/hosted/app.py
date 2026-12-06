"""The hosted version (PUBLIC_MODE=1): strangers use deep-research with their own Anthropic key, or the stand-in.

    PUBLIC_MODE=1 deep-research serve --host 0.0.0.0 --port 8000

A visitor types a question and their key (or chooses "Try without a key"),
edits the plan and lists the pages to read, sees the estimate and sets a spend
cap, watches the run with its spend on their key, and reads the report with
every fact checked against its stored passage. Everything they give lives in
their session only (sessions.py) and is deleted after 30 minutes idle.

The run pages are the self-hosted app's own (api.py's helpers and the same
templates), resolved through the visitor's session: a run id from another
session is not found. Limits are in limits.py; the key's handling in keys.py.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from .. import __version__
from ..api import PlanBody, checked_plan, event_stream, markdown_export, pack_export, passage_json, plan_context, run_body, spend_of
from ..exportpack import FORMATS as EXPORT_PACK
from ..config import Config
from ..costs import call_bound, prices
from ..demo import SAMPLE_QUESTION
from ..graph import new_run_id
from ..options import RunOptions
from ..pages import configure, run_context
from ..service import AlreadyFinished, ResearchService
from . import keys
from .limits import CHECKER, DEFAULT_MODEL, EXAMPLE_QUESTION, MODELS, Limits
from .sessions import CHECK, KEY, SOURCES_NOTE, STANDIN, Hosted, Refused, Session, release_memory

HERE = Path(__file__).resolve().parent.parent
COOKIE = "dr_session"
LOST = (
    "Your session has ended: it was idle for {minutes} minutes, you ended it, or the server restarted. "
    "Everything in it was deleted, so this run is gone. Start a new one from the home page."
)
STANDIN_ONLY = (
    "Without a key the stand-in answers only its own sample question, “{question}”. "
    "Choose “Try without a key” with that question, or paste your Anthropic API key to research your own."
)
STANDIN_NOTE = (
    "Without a key the stand-in answers only its own sample question, so that question is in the box now instead of yours. "
    "Choose “Try without a key” again to run it."
)
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
)
MAX_BODY = 64_000  # bytes: the largest request the pages send is a plan with its choices
MAX_LINE = 400  # characters in one sub-question
WRITER_PROMPT_CHARS = 150_000  # about what a writer's prompt holds for a full run over 8 pages
access = logging.getLogger("deep_research.access")
log = logging.getLogger(__name__)


class AskBody(BaseModel):
    question: str = ""
    model: str = DEFAULT_MODEL
    standin: bool = False


def writer_floor(model: str) -> float:
    """The most the writer's one call can reserve against the cap with this model, for a full run's prompt."""
    return call_bound(prices(f"anthropic:{model}"), WRITER_PROMPT_CHARS, 32_000) or 0.0


# Libraries that log each request's address. The pages a visitor lists are theirs and are not kept beyond their
# session, so in public mode these log only warnings and errors.
QUIET = ("httpx", "httpcore", "httpx2", "anthropic", "langgraph", "trafilatura", "htmldate")


def create_public_app(hosted: Hosted | None = None, *, sweep: bool = True) -> FastAPI:
    hosted = hosted or Hosted()
    limits: Limits = hosted.limits
    # Uploads (a draft, the visitor's files) stay in memory up to their caps instead of spooling to /tmp, which is a
    # small tmpfs on the read-only container: six files of 3 MB would not fit there. Each is capped, so memory is bounded.
    from starlette.formparsers import MultiPartParser

    MultiPartParser.spool_max_size = max(limits.file_bytes, limits.upload_bytes) + 1
    for name in QUIET:
        logging.getLogger(name).setLevel(logging.WARNING)
    keys.install_log_redaction()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if sweep:
            hosted.start_sweeper()
        yield
        hosted.shutdown()

    app = FastAPI(title="deep-research (hosted)", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.hosted = hosted
    app.mount("/static", StaticFiles(directory=HERE / "web" / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "web" / "templates")
    home_config = Config(mode="public", search="listed")
    configure(templates.env, home_config)

    # ---- every response: no key or query string in the access log, the security headers, no caching
    upload_paths = ("/api/checks", "/checks", "/api/rechecks", "/rechecks")  # a draft, pasted or uploaded, may be larger than anything else a page sends
    files_cap = limits.files * limits.file_bytes + MAX_BODY  # one upload of the visitor's own files

    @app.middleware("http")
    async def harden(request: Request, call_next: Callable):
        started = time.perf_counter()
        if request.method == "POST":
            length = request.headers.get("content-length")
            cap = limits.upload_bytes + MAX_BODY if request.url.path in upload_paths else files_cap if request.url.path == "/api/files" else MAX_BODY
            if length is None and request.headers.get("transfer-encoding"):
                response = JSONResponse({"detail": "Send the request with its length."}, status_code=411)
            elif length is not None and (not length.isdigit() or int(length) > cap):
                sentence = (f"That draft is larger than this server reads: a file of at most {limits.upload_bytes / 1e6:.1f} MB."
                            if request.url.path in upload_paths
                            else f"Those files are larger than this server takes at once: {limits.files} files of {limits.file_bytes / 1e6:.1f} MB at most."
                            if request.url.path == "/api/files" else "That request is larger than this page ever sends.")
                response = JSONResponse({"detail": sentence}, status_code=413)
            else:
                response = await call_next(request)
        else:
            response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        access.info("%s %s %s %.0fms", request.method, request.url.path, response.status_code, (time.perf_counter() - started) * 1000)
        return response

    @app.exception_handler(RequestValidationError)
    async def not_in_form(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "The request was not in the form this page sends. Reload the page and try again."}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        log.error("unexpected error on %s %s: %s", request.method, request.url.path, keys.redact(f"{type(exc).__name__}: {exc}"))
        sentence = "Something went wrong on this server. Try again; if it keeps happening, start a new run."
        if wants_json(request):
            return JSONResponse({"detail": sentence}, status_code=500)
        return message_page(request, "Something went wrong", sentence, 500)

    # ---- helpers ---------------------------------------------------------------------------
    def wants_json(request: Request) -> bool:
        return request.url.path.startswith("/api/")

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def session_of(request: Request) -> tuple[Session | None, bool]:
        """The visitor's live session, and whether they had one that is gone (idle, ended or the server restarted)."""
        sid = request.cookies.get(COOKIE)
        session = hosted.get(sid)
        return session, bool(sid) and session is None

    def set_cookie(request: Request, response: Response, session: Session) -> None:
        response.set_cookie(COOKIE, session.id, httponly=True, samesite="lax", secure=request.url.scheme == "https", path="/")

    def message_page(request: Request, title: str, sentence: str, status: int) -> HTMLResponse:
        context = {"title": title, "sentence": sentence, "hosted": {"kind": "home", "limits": limits}, "config": home_config}
        # An ended session keeps its cookie until the home page has said so, so every page of it says the same.
        return templates.TemplateResponse(request, "hosted_message.html", context, status_code=status)

    def lost_sentence() -> str:
        return LOST.format(minutes=limits.idle_minutes)

    def resolve(request: Request, run_id: str) -> tuple[Session, ResearchService, dict[str, Any]]:
        """The run in the visitor's own session; 410 when their session is gone, 404 when it holds no such run."""
        session, lost = session_of(request)
        if session is None:
            raise HTTPException(410 if lost else 404, lost_sentence() if lost else f"There is no run {run_id} in this session.")
        service = session.service_of(run_id)
        run = service.deps.store.run(run_id) if service is not None else None
        if service is None or run is None:
            raise HTTPException(404, f"There is no run {run_id} in this session.")
        return session, service, run

    def hosted_context(session: Session | None, run_id: str | None = None) -> dict[str, Any]:
        kind = session.kind_of(run_id) if session is not None and run_id else "home"
        model = session.model_of(run_id) if session is not None and run_id else None
        name = MODELS[model][0] if model in MODELS else None
        floor = writer_floor(model) if model else 0.0
        expires = hosted.expires_at(session).strftime("%H:%M UTC") if session is not None else ""
        return {
            "kind": kind, "limits": limits, "model": model, "model_name": name, "expires": expires,
            "writer_floor": floor if floor > limits.cap_default_usd * 0.8 else None, "sources_note": SOURCES_NOTE,
            "checker_name": MODELS[CHECKER][0],
        }

    def key_from(request: Request, *, required: bool) -> str | None:
        key = keys.clean_key(request.headers.get(keys.HEADER))
        if key is None and required:
            raise Refused(400, "Paste your Anthropic API key first: the server does not keep it between steps.")
        return key

    def checked_key(request: Request, key: str, model: str) -> None:
        """Anthropic accepts the key and lets it use the model (GET /v1/models, no cost); else 400 with Anthropic's reason."""
        result = hosted.check_key(key, hosted.anthropic_url)
        if not result.ok:
            raise Refused(400, result.sentence)
        if result.models and model not in result.models:
            raise Refused(400, f"Anthropic accepted the key, but its organisation cannot use {MODELS[model][0]}. Choose another model.")
        if result.models and CHECKER not in result.models:
            raise Refused(400, f"Anthropic accepted the key, but its organisation cannot use {MODELS[CHECKER][0]}, which checks every fact.")

    @app.exception_handler(Refused)
    async def refused(request: Request, exc: Refused):
        if wants_json(request):
            return JSONResponse({"detail": exc.sentence, **exc.data}, status_code=exc.status)
        return message_page(request, "Not now", exc.sentence, exc.status)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        sentence = exc.detail if isinstance(exc.detail, str) else "That request could not be served."
        if wants_json(request) or request.url.path.endswith((".md", "/stream")):
            return JSONResponse({"detail": sentence}, status_code=exc.status_code, headers={"Cache-Control": "no-store"})
        title = {410: "Session ended", 404: "Not found", 409: "Not yet"}.get(exc.status_code, "Not served")
        return message_page(request, title, sentence, exc.status_code)

    # ---- the home page and starting a run ----------------------------------------------------
    def home(request: Request, *, error: str = "", note: str = "", question: str = "", status: int = 200) -> HTMLResponse:
        session, lost = session_of(request)
        context = {
            "config": home_config, "hosted": hosted_context(session), "lost": lost and not error, "error": error, "note": note,
            "question": question, "sample_question": SAMPLE_QUESTION, "runs": session.store.runs(50) if session else [], "models": MODELS, "default_model": DEFAULT_MODEL,
            "example_question": EXAMPLE_QUESTION, "idle_minutes": limits.idle_minutes,
        }
        response = templates.TemplateResponse(request, "hosted_home.html", context, status_code=status)
        if lost:
            response.delete_cookie(COOKIE, path="/")
        return response

    @app.get("/", response_class=HTMLResponse)
    def home_page(request: Request):
        return home(request)

    def start(request: Request, body: AskBody, key: str | None) -> tuple[Session, str]:
        question = " ".join(body.question.split())
        if not question:
            raise Refused(400, "Write a question first.")
        if len(question) > limits.question_chars:
            raise Refused(400, f"Keep the question under {limits.question_chars} characters.")
        if body.standin:
            # The scripted models can answer one question. Another would get a report about lake birds under its own
            # title, so nothing starts (and nothing counts against the visitor's runs an hour) until the sample is asked.
            if question.casefold() != SAMPLE_QUESTION.casefold():
                raise Refused(400, STANDIN_ONLY.format(question=SAMPLE_QUESTION), sample_question=SAMPLE_QUESTION)
            question = SAMPLE_QUESTION
        elif body.model not in MODELS:
            raise Refused(400, "Choose one of the models offered.")
        session, _ = session_of(request)
        if session is not None and session.working:
            raise Refused(409, "Your other run is still working. Wait for it to finish, or stop it, then start a new one.")
        if hosted.working_count() >= limits.concurrent_runs:
            raise Refused(503, f"This server is busy: {limits.concurrent_runs} runs are working, the most it takes at once. Try again in a minute.")
        ip = client_ip(request)
        if not body.standin:
            checked_key(request, key or "", body.model)
        hosted.allow("runs", ip, limits.runs_per_ip_per_hour, "This address has started {n} runs in the last hour, the most the hosted version allows. Try again in about {minutes} minutes.")
        session = session or hosted.create(ip)
        kind = STANDIN if body.standin else KEY
        service = hosted.service(session, kind, None if body.standin else body.model)
        options = RunOptions(spend_cap_usd=None if body.standin else limits.cap_default_usd)
        run_id = new_run_id()
        # The run belongs to the session, and holds one of the server's places, before its work can start (or end).
        session.runs[run_id] = STANDIN if body.standin else f"{KEY}:{body.model}"
        try:
            hosted.begin(session, run_id, None if body.standin else key)
        except Refused:
            session.runs.pop(run_id, None)
            raise
        try:
            service.start(question, options, run_id=run_id)
        except Exception:
            hosted.cancel(session, run_id)
            session.runs.pop(run_id, None)
            raise
        return session, run_id

    @app.post("/api/runs")
    def ask_json(request: Request, body: AskBody):
        key = None if body.standin else key_from(request, required=True)
        session, run_id = start(request, body, key)
        response = JSONResponse({"id": run_id, "url": f"/runs/{run_id}"})
        set_cookie(request, response, session)
        return response

    @app.post("/runs")
    def ask_form(request: Request, question: str = Form(""), standin: str = Form("")):
        """Without JavaScript only the stand-in can start: a key travels only in a request header, which a plain form cannot send."""
        if not standin:
            return home(request, error="Starting a run with your key needs JavaScript, which sends the key in a header. Without it, use “Try without a key”.", question=question, status=400)
        try:
            session, run_id = start(request, AskBody(question=question, standin=True), None)
        except Refused as exc:
            if "sample_question" in exc.data:  # not an error: the sample takes the box and waits to be chosen
                return home(request, note=STANDIN_NOTE, question=SAMPLE_QUESTION)
            return home(request, error=exc.sentence, question=question, status=exc.status)
        response = RedirectResponse(f"/runs/{run_id}", status_code=303)
        set_cookie(request, response, session)
        return response

    @app.post("/api/key/check")
    def check(request: Request):
        key = key_from(request, required=True)
        hosted.allow("key-checks", client_ip(request), limits.key_checks_per_ip_per_hour, "This address has checked {n} keys in the last hour. Try again in about {minutes} minutes.")
        result = hosted.check_key(key, hosted.anthropic_url)
        usable = {m: (not result.models or m in result.models) for m in MODELS}
        return {"ok": result.ok, "sentence": result.sentence, "models": usable if result.ok else {}}

    @app.post("/api/session/end")
    def end_session_json(request: Request):
        session, _ = session_of(request)
        if session is not None:
            hosted.end(session)
        # The cookie stays until the home page has said the session ended, so the run's pages say so too.
        return JSONResponse({"ended": True, "detail": "Your session has ended and everything in it was deleted."})

    @app.post("/session/end")
    def end_session_form(request: Request):
        session, _ = session_of(request)
        if session is not None:
            hosted.end(session)
        return RedirectResponse("/", status_code=303)

    @app.get("/healthz")
    def healthz():
        return {
            "status": "ok", "version": __version__, "mode": "public",
            "database": "sqlite in memory, one per session",
            "anthropic": urlsplit(hosted.anthropic_url).netloc,
            "sessions": len(hosted.sessions), "runs_working": hosted.working_count(),
            "limits": {
                "runs_at_once": limits.concurrent_runs, "runs_per_ip_per_hour": limits.runs_per_ip_per_hour,
                "run_minutes": limits.run_minutes, "session_idle_minutes": limits.idle_minutes, "pages_per_run": limits.pages,
                "spend_cap_default_usd": limits.cap_default_usd, "spend_cap_max_usd": limits.cap_max_usd,
            },
        }

    # ---- a run --------------------------------------------------------------------------------
    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: str):
        session, service, run = resolve(request, run_id)
        context = run_context(service.deps.store, run, **plan_context(service, run)) | {
            "spend": spend_of(service, run), "config": service.config, "hosted": hosted_context(session, run_id), "max_urls": limits.pages,
        }
        return templates.TemplateResponse(request, "run.html", context)

    @app.get("/api/runs/{run_id}")
    def run_json(request: Request, run_id: str):
        _, service, run = resolve(request, run_id)
        return JSONResponse(run_body(service, run))

    @app.post("/api/runs/{run_id}/plan")
    def approve(request: Request, run_id: str, body: PlanBody):
        session, service, run = resolve(request, run_id)
        kind = session.kind_of(run_id)
        key = key_from(request, required=True) if kind == KEY else None
        if body.spend_cap_usd is None and kind == KEY:
            body.spend_cap_usd = limits.cap_default_usd
        if any(len(line) > MAX_LINE for line in [*body.plan, body.against or ""]):
            raise Refused(400, f"Keep each sub-question under {MAX_LINE} characters.")
        if body.spend_cap_usd is not None and body.spend_cap_usd > limits.cap_max_usd:
            raise Refused(400, f"The hosted version caps one run at ${limits.cap_max_usd:.2f}. Set a lower spend cap.")
        plan, options, est = checked_plan(service, run, body)
        if options.mine and len(options.urls) > limits.pages:
            raise Refused(400, f"List at most {limits.pages} pages for one run on the hosted version.")
        if options.own_files and len(options.files) > limits.files:
            raise Refused(400, f"Choose at most {limits.files} files for one run on the hosted version.")
        if kind == KEY:
            refused = [f"{u} ({why})" for u in options.urls if (why := hosted.guard.check_url(u))]
            if refused:
                raise Refused(400, "These addresses will not be fetched, because they are not public pages on ports 80 or 443: " + "; ".join(refused) + ".")
            checked_key(request, key or "", session.model_of(run_id) or DEFAULT_MODEL)
        service.wait(run_id, timeout=10)  # the planning work has fully ended (it gives back its place as it ends)
        hosted.begin(session, run_id, key)
        try:
            service.approve(run_id, plan, options, est)
        except Exception:
            hosted.cancel(session, run_id)
            raise
        return {"status": "searching", "plan": plan}

    def stop(request: Request, run_id: str) -> str:
        _, service, _ = resolve(request, run_id)
        try:
            return service.stop(run_id)
        except AlreadyFinished as exc:
            raise HTTPException(409, f"The run is already {exc.status}.") from None

    @app.post("/api/runs/{run_id}/stop", status_code=202)
    def stop_json(request: Request, run_id: str):
        return {"status": stop(request, run_id)}

    @app.post("/runs/{run_id}/stop")
    def stop_form(request: Request, run_id: str):
        try:
            stop(request, run_id)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.get("/api/runs/{run_id}/stream")
    async def stream(request: Request, run_id: str, after: int = 0):
        session, service, _ = resolve(request, run_id)
        return event_stream(service, run_id, after, touch=lambda: hosted.get(session.id))

    @app.get("/api/passages/{passage_id}")
    def passage(request: Request, passage_id: int):
        session, lost = session_of(request)
        if session is None:
            raise HTTPException(410 if lost else 404, lost_sentence() if lost else "no such passage")
        return passage_json(session.store, passage_id)

    @app.get("/runs/{run_id}/report.md")
    def export_markdown(request: Request, run_id: str):
        _, service, run = resolve(request, run_id)
        return markdown_export(service.deps.store, run)

    for _kind, (_file, _media) in EXPORT_PACK.items():
        def export_file(request: Request, run_id: str, _kind: str = _kind):
            _, service, run = resolve(request, run_id)
            return pack_export(service.deps.store, run, _kind)

        app.add_api_route(f"/runs/{{run_id}}/{_file}", export_file, methods=["GET"], name=f"export_{_kind}")

    @app.post("/api/files")
    async def upload_files(request: Request):
        """The visitor's own files, stored in their session only: a run in "files" mode reads and cites only these."""
        from ..files import upload

        session, lost = session_of(request)
        if session is None:
            raise HTTPException(410 if lost else 404, lost_sentence() if lost else "Start a run first: your files are kept in its session.")
        length = int(request.headers.get("content-length") or 0)
        if session.file_bytes + length > limits.session_file_bytes:
            raise Refused(413, f"This session has had {limits.session_file_bytes / 1e6:.0f} MB of files, the most it takes. End the session to start again.")
        if hosted.file_bytes_held() + length > limits.total_file_bytes:
            raise Refused(503, "This server is holding as many uploaded files as it can. Try again in a few minutes, or run deep-research on your own machine.")
        session.file_bytes += length  # counted before the upload is read, so two uploads at once cannot both pass
        try:
            stored = await upload(request, session.store, max_files=limits.files, max_bytes=limits.file_bytes)
        except BaseException:
            session.file_bytes -= length
            raise
        release_memory()
        return {"files": stored}

    # ---- Check my draft: in the visitor's session, read with the guarded fetcher; judged by Haiku on their key, if they give one
    from ..drafts.check import new_check_id
    from ..drafts.example import EXAMPLE_DRAFT
    from ..drafts.page import check_context
    from ..drafts.web import DraftLimits, draft_from, export_response, judge_bound, no_citations, record_json, saved_run_from
    from ..recheck import RecheckError, is_recheck, recheck_context
    from ..snapshot import export_run

    draft_limits = DraftLimits(upload_bytes=limits.upload_bytes, draft_chars=limits.draft_chars, sources=limits.check_sources, citations=limits.check_citations)

    def check_form_page(request: Request, *, error: str = "", status: int = 200, recheck_error: str = "") -> HTMLResponse:
        session, lost = session_of(request)
        context = {
            "config": home_config, "hosted": hosted_context(session), "lost": lost and not (error or recheck_error), "error": error, "text": "",
            "recheck_error": recheck_error,
            "limits": draft_limits, "checks": session.store.checks(50) if session else [], "judge_bound": judge_bound(f"anthropic:{CHECKER}"),
            "example_draft": EXAMPLE_DRAFT,
        }
        response = templates.TemplateResponse(request, "check_new.html", context, status_code=status)
        if lost:
            response.delete_cookie(COOKIE, path="/")
        return response

    async def launch(request: Request, key: str | None, start: Callable[[Any, str], None]) -> tuple[Session, str]:
        """Take a place for a check or re-check, under every limit of a run, and start it with `start(service, check_id)`."""
        session, _ = session_of(request)
        if session is not None and session.working:
            raise Refused(409, "Your other run or check is still working. Wait for it to finish, or stop it, then start this one.")
        if hosted.working_count() >= limits.concurrent_runs:
            raise Refused(503, f"This server is busy: {limits.concurrent_runs} runs and checks are working, the most it takes at once. Try again in a minute.")
        if key is not None:
            checked_key(request, key, CHECKER)
        ip = client_ip(request)
        hosted.allow("runs", ip, limits.runs_per_ip_per_hour, "This address has started {n} runs and checks in the last hour, the most the hosted version allows. Try again in about {minutes} minutes.")
        session = session or hosted.create(ip)
        service = hosted.check_service(session)
        check_id = new_check_id()
        session.runs[check_id] = CHECK
        try:
            hosted.begin(session, check_id, key)
        except Refused:
            session.runs.pop(check_id, None)
            raise
        try:
            start(service, check_id)
        except Exception:
            hosted.cancel(session, check_id)
            session.runs.pop(check_id, None)
            raise
        return session, check_id

    async def start_check(request: Request, key: str | None) -> tuple[Session, str]:
        draft, name = await draft_from(request, draft_limits)
        no_citations(draft)
        return await launch(request, key, lambda service, check_id: service.start(
            draft, name=name, check_id=check_id, judged=key is not None, spend_cap_usd=limits.cap_default_usd if key is not None else None))

    async def start_recheck(request: Request, key: str | None, saved: dict[str, Any]) -> tuple[Session, str]:
        """Re-check a saved run: read its cited pages again under the same guard, limits and key rules as a draft check."""
        try:
            return await launch(request, key, lambda service, check_id: service.start_recheck(
                saved, check_id=check_id, judged=key is not None, spend_cap_usd=limits.cap_default_usd if key is not None else None))
        except RecheckError as exc:
            raise Refused(400, str(exc)) from None

    def resolve_check(request: Request, check_id: str) -> tuple[Session, dict[str, Any]]:
        session, lost = session_of(request)
        if session is None:
            raise HTTPException(410 if lost else 404, lost_sentence() if lost else f"There is no check {check_id} in this session.")
        record = session.checks.get(check_id) if session.runs.get(check_id) == CHECK and session.checks is not None else None
        if record is None:
            raise HTTPException(404, f"There is no check {check_id} in this session.")
        return session, record

    @app.get("/check", response_class=HTMLResponse)
    def check_home(request: Request):
        return check_form_page(request)

    @app.post("/api/checks")
    async def check_json(request: Request):
        key = key_from(request, required=False)
        session, check_id = await start_check(request, key)
        response = JSONResponse({"id": check_id, "url": f"/checks/{check_id}"})
        set_cookie(request, response, session)
        return response

    @app.post("/checks")
    async def check_form(request: Request):
        """Without JavaScript a check is the word match: a key travels only in a request header, which a plain form cannot send."""
        try:
            session, check_id = await start_check(request, None)
        except (Refused, HTTPException) as exc:
            sentence = exc.sentence if isinstance(exc, Refused) else str(exc.detail)
            return check_form_page(request, error=sentence, status=exc.status if isinstance(exc, Refused) else exc.status_code)
        response = RedirectResponse(f"/checks/{check_id}", status_code=303)
        set_cookie(request, response, session)
        return response

    @app.get("/checks/{check_id}", response_class=HTMLResponse)
    def check_view(request: Request, check_id: str):
        session, record = resolve_check(request, check_id)
        rechecked = is_recheck(record.get("data"))
        context = recheck_context(record) if rechecked else check_context(record)
        judged = (record.get("data") or {}).get("method") == "model"
        context["hosted"] = hosted_context(session) | {"kind": "check", "model_name": MODELS[CHECKER][0] if judged else None}
        context["config"] = home_config
        return templates.TemplateResponse(request, "recheck.html" if rechecked else "check.html", context)

    # ---- Re-check a saved report: from the visitor's own session, or an uploaded run.json; the same guard, limits and key rules
    def saved_run_in(session_run: tuple[Session, Any, dict[str, Any]]) -> dict[str, Any]:
        session, _, run = session_run
        if run["status"] not in ("done", "stopped") or not run.get("report"):
            raise Refused(409, "Only a finished report can be re-checked; this run has not ended with one.")
        return export_run(session.store, run["id"])

    @app.post("/api/runs/{run_id}/recheck")
    async def recheck_run_json(request: Request, run_id: str):
        saved = saved_run_in(resolve(request, run_id))
        session, check_id = await start_recheck(request, key_from(request, required=False), saved)
        response = JSONResponse({"id": check_id, "url": f"/checks/{check_id}"})
        set_cookie(request, response, session)
        return response

    @app.post("/runs/{run_id}/recheck")
    async def recheck_run_form(request: Request, run_id: str):
        saved = saved_run_in(resolve(request, run_id))
        session, check_id = await start_recheck(request, None, saved)
        response = RedirectResponse(f"/checks/{check_id}", status_code=303)
        set_cookie(request, response, session)
        return response

    @app.post("/api/rechecks")
    async def recheck_upload_json(request: Request):
        saved = await saved_run_from(request, draft_limits)
        session, check_id = await start_recheck(request, key_from(request, required=False), saved)
        response = JSONResponse({"id": check_id, "url": f"/checks/{check_id}"})
        set_cookie(request, response, session)
        return response

    @app.post("/rechecks")
    async def recheck_upload_form(request: Request):
        """Without JavaScript a re-check is the word match: a key travels only in a request header, which a plain form cannot send."""
        try:
            session, check_id = await start_recheck(request, None, await saved_run_from(request, draft_limits))
        except (Refused, HTTPException) as exc:
            sentence = exc.sentence if isinstance(exc, Refused) else str(exc.detail)
            return check_form_page(request, recheck_error=sentence, status=exc.status if isinstance(exc, Refused) else exc.status_code)
        response = RedirectResponse(f"/checks/{check_id}", status_code=303)
        set_cookie(request, response, session)
        return response

    @app.get("/api/checks/{check_id}")
    def check_record(request: Request, check_id: str):
        _, record = resolve_check(request, check_id)
        return record_json(record)

    def stop_check(request: Request, check_id: str) -> str:
        session, _ = resolve_check(request, check_id)
        return session.checks.stop(check_id)

    @app.post("/api/checks/{check_id}/stop", status_code=202)
    def check_stop_json(request: Request, check_id: str):
        return {"status": stop_check(request, check_id)}

    @app.post("/checks/{check_id}/stop")
    def check_stop_form(request: Request, check_id: str):
        stop_check(request, check_id)
        return RedirectResponse(f"/checks/{check_id}", status_code=303)

    @app.get("/checks/{check_id}/check.{fmt}")
    def check_export(request: Request, check_id: str, fmt: str):
        _, record = resolve_check(request, check_id)
        return export_response(record, fmt)

    return app
