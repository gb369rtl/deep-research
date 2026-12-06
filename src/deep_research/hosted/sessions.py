"""Visitors' sessions on the hosted version: what each one holds, and when it is deleted.

A session is made when a visitor starts their first run, and named by a random
cookie. It holds:

- its own SQLite store in memory: the questions, plans, pages, passages and
  reports of its runs, which no other session can reach;
- the research services for its runs (the stand-in, or a chosen model on the
  visitor's key), and which run belongs to which;
- the visitor's key, only while one of its runs is working, and the Anthropic
  client made with it.

A session with no request for `session_idle_seconds` is ended: any run still
working is stopped, the key is dropped and the store is closed, which deletes
everything in it. A visitor may end it sooner. A server restart ends every
session the same way, since nothing is kept anywhere else.

The server-wide limits are here too: runs working at once, runs and key checks
per address per hour, and the time one run's work may take.
"""

from __future__ import annotations

import ctypes
import gc
import logging
import secrets
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import Config, RoleModel, demo_config
from ..demo import SAMPLE, CORPUS, standin_deps
from ..explain import explain, technical
from ..fetch.fetcher import Fetcher
from ..fetch.guard import Guard
from ..graph import Deps
from ..search.providers import SearchResult
from ..service import ResearchService
from ..sqlite_store import SqliteStore
from . import keys
from .limits import ANTHROPIC_API, CHECKER, EXAMPLE_PAGES, LIMITS, Limits

log = logging.getLogger(__name__)

STANDIN = "standin"
KEY = "key"
CHECK = "check"
SOURCES_NOTE = "The hosted version reads only the pages you list: it has no web search of its own."


class Refused(Exception):
    """A request the hosted version turns down, with the HTTP status and a sentence for the visitor.

    `data` rides along in the JSON answer for the page's script (the stand-in's sample question, say).
    """

    def __init__(self, status: int, sentence: str, **data: str):
        super().__init__(sentence)
        self.status, self.sentence, self.data = status, sentence, data


class ListedOnly:
    """The search provider of a run on a visitor's key: none. Their runs read only the pages they list."""

    name = "listed"

    def search(self, query: str, max_results: int = 8) -> list[SearchResult]:
        raise RuntimeError(SOURCES_NOTE)


def key_config(model: str) -> Config:
    """What a run on the visitor's key researches with: their chosen model, Claude Haiku 5.5 as the checker, and only listed pages."""
    roles = tuple(
        RoleModel(role, f"anthropic:{m}", "anthropic", m)
        for role, m in (("supervisor", model), ("searcher", model), ("writer", model), ("checker", CHECKER))
    )
    return Config(mode="live", search="listed", roles=roles, search_problems=(SOURCES_NOTE,), examples=EXAMPLE_PAGES)


def standin_config() -> Config:
    return demo_config(
        "The stand-in: scripted models on an invented sample of five pages, answered inside this app. It shows how the pipeline works; it is not research.",
        examples=tuple(SAMPLE + path for path in CORPUS),
    )


@dataclass
class Session:
    id: str
    ip: str
    store: SqliteStore
    seen: float
    services: dict[str, ResearchService] = field(default_factory=dict)  # "standin", or "key:<model>"
    runs: dict[str, str] = field(default_factory=dict)  # run id -> the name of its service ("check" for a draft check)
    checks: Any = None  # the session's draft checks (DraftChecks), made with its first check
    file_bytes: int = 0  # bytes of the visitor's own files uploaded in this session
    working: str | None = None  # the run whose work is under way
    key: str | None = None
    client: Any = None  # the Anthropic client made with the key, while it is held
    ended: bool = False
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def service_of(self, run_id: str) -> ResearchService | None:
        name = self.runs.get(run_id)
        if name == CHECK:
            return self.checks
        return self.services.get(name) if name else None

    def kind_of(self, run_id: str) -> str:
        return STANDIN if self.runs.get(run_id) == STANDIN else KEY

    def model_of(self, run_id: str) -> str | None:
        name = self.runs.get(run_id) or ""
        return name.split(":", 1)[1] if name.startswith(f"{KEY}:") else None

    def hold_key(self, key: str, base_url: str) -> None:
        """Keep the key in memory for the work about to start, with a client that sends it to Anthropic only."""
        import anthropic

        with self.lock:
            self.drop_key()
            keys.hold(key)
            self.key = key
            self.client = anthropic.Anthropic(api_key=key, base_url=base_url, max_retries=2, timeout=300.0)

    def drop_key(self) -> None:
        with self.lock:
            if self.client is not None:
                try:
                    self.client.close()
                except Exception:  # pragma: no cover - closing a client should not fail
                    pass
            if self.key is not None:
                keys.release(self.key)
            self.key, self.client = None, None


def release_memory() -> None:
    """Hand the memory an ended session used back to the system, so a small shared server stays small.

    With MALLOC_ARENA_MAX=2 (set in the image) freed memory is mostly reused; malloc_trim returns
    what is left to the system where glibc provides it, and is skipped elsewhere.
    """
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass


class Hosted:
    """The hosted version's state: every session, the work under way, and the limits."""

    def __init__(
        self,
        limits: Limits = LIMITS,
        *,
        anthropic_url: str = ANTHROPIC_API,
        guard: Guard | None = None,
        clock: Callable[[], float] = time.monotonic,
        check_key: Callable[..., keys.KeyCheck] = keys.check_key,
    ):
        self.limits = limits
        self.anthropic_url = anthropic_url
        self.clock = clock
        self.check_key = check_key
        self.guard = guard or Guard()
        # One fetcher for every visitor's listed pages: guarded, capped in size and time, and pacing each host across sessions.
        self.fetcher = Fetcher(
            self.guard.client(), per_host_delay=1.0, max_bytes=limits.page_bytes, max_seconds=limits.page_seconds, check=self.guard.check_url,
        )
        self.sessions: dict[str, Session] = {}
        self.work: dict[str, tuple[Session, float]] = {}  # run id -> (its session, when its work started)
        self._timed_out: set[str] = set()
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._sweeper: threading.Thread | None = None

    # ---- sessions -----------------------------------------------------------------
    def get(self, session_id: str | None) -> Session | None:
        """The live session with this id, marked as just used; None if there is none (never made, ended or lost)."""
        if not session_id:
            return None
        with self._lock:
            session = self.sessions.get(session_id)
            if session is not None:
                session.seen = self.clock()
            return session

    def create(self, ip: str) -> Session:
        with self._lock:
            if len(self.sessions) >= self.limits.sessions:
                self.sweep()
            if len(self.sessions) >= self.limits.sessions:
                raise Refused(503, "This server is holding as many sessions as it can. Try again in a few minutes.")
            session = Session(secrets.token_urlsafe(24), ip, SqliteStore(":memory:"), self.clock())
            self.sessions[session.id] = session
            return session

    def end(self, session: Session, *, wait: float = 30.0) -> None:
        """Stop the session's run, drop its key and close its store: everything it held is deleted."""
        with self._lock:
            self.sessions.pop(session.id, None)
            session.ended = True
            working = session.working
        if working:
            service = session.service_of(working)
            if service is not None:
                try:
                    service.stop(working)
                except Exception:  # already finished, or never started
                    pass
                service.wait(working, timeout=wait)
        with self._lock:
            self.work.pop(working or "", None)
        session.drop_key()
        session.store.close()
        session.services.clear()
        session.checks = None
        session.runs.clear()
        release_memory()


    def expires_at(self, session: Session) -> datetime:
        """When the session will be deleted if the visitor does nothing until then."""
        left = self.limits.session_idle_seconds - (self.clock() - session.seen)
        return datetime.now(timezone.utc) + timedelta(seconds=max(left, 0))

    # ---- the research services --------------------------------------------------------
    def service(self, session: Session, kind: str, model: str | None = None) -> ResearchService:
        name = STANDIN if kind == STANDIN else f"{KEY}:{model}"
        with session.lock:
            if name in session.services:
                return session.services[name]
            if kind == STANDIN:
                deps, config = standin_deps(session.store), standin_config()
            else:
                deps = Deps(llm_for=lambda role: self._model(session, role, model), search=ListedOnly(), fetcher=self.fetcher, store=session.store)
                config = key_config(model or "")
            service = ResearchService(
                deps, config=config, recover=False,
                on_finish=lambda run_id: (self._finished(session, run_id), release_memory()),
                describe=lambda exc, stage: self._describe(session, exc, stage),
            )
            service.time_limit_s = self.limits.run_seconds
            session.services[name] = service
            return service

    def check_service(self, session: Session):
        """The session's draft checks: its own store, the guarded fetcher, and Claude Haiku 5.5 on the visitor's key when they give one."""
        from ..drafts.check import CheckOptions
        from ..drafts.service import DraftChecks
        from .limits import MODELS

        with session.lock:
            if session.checks is None:

                def finished(check_id: str) -> None:
                    self._finished(session, check_id)
                    release_memory()

                session.checks = DraftChecks(
                    store=session.store, fetcher=self.fetcher,
                    judge=lambda: self._model(session, "checker", None), judge_name=MODELS[CHECKER][0],
                    options=CheckOptions(max_sources=self.limits.check_sources, max_citations=self.limits.check_citations),
                    on_finish=finished,
                    describe=lambda exc: keys.redact(keys.sentence_for(exc) or "The check failed on this server. Try again; if it keeps happening, check a shorter draft.", session.key),
                )
            return session.checks

    def _model(self, session: Session, role: str, model: str | None):
        from ..llm.anthropic_llm import AnthropicLLM

        client = session.client
        if client is None:
            raise RuntimeError("The run needs your key, and this server no longer holds it. Start the run again with your key.")
        return AnthropicLLM(CHECKER if role == "checker" else (model or CHECKER), client=client)

    def _describe(self, session: Session, exc: Exception, stage: str) -> tuple[str, str]:
        """A failure in the visitor's words, with no key in the sentence or the detail."""
        sentence = keys.sentence_for(exc) or explain(exc, stage)
        return keys.redact(sentence, session.key), keys.redact(technical(exc), session.key)

    # ---- work under way ---------------------------------------------------------------
    def begin(self, session: Session, run_id: str, key: str | None = None) -> None:
        """Take one of the server's places for a run's work; with a key run, hold the key until the work ends."""
        with self._lock:
            if session.working and session.working != run_id:
                raise Refused(409, "Your other run is still working. Wait for it to finish, or stop it, then start this one.")
            if len(self.work) >= self.limits.concurrent_runs:
                raise Refused(503, f"This server is busy: {self.limits.concurrent_runs} runs are working, the most it takes at once. Try again in a minute.")
            self.work[run_id] = (session, self.clock())
            session.working = run_id
        if key is not None:
            session.hold_key(key, self.anthropic_url)

    def _finished(self, session: Session, run_id: str) -> None:
        with self._lock:
            self.work.pop(run_id, None)
            self._timed_out.discard(run_id)
            if session.working == run_id:
                session.working = None
        session.drop_key()

    def cancel(self, session: Session, run_id: str) -> None:
        """Give back a place taken by `begin` for work that then did not start."""
        self._finished(session, run_id)

    def allow(self, bucket: str, ip: str, per_hour: int, sentence: str) -> None:
        """Count one use of `bucket` (runs, key checks) from this address, refusing past `per_hour` in the last hour."""
        now = self.clock()
        with self._lock:
            hits = self._hits[(bucket, ip)]
            while hits and now - hits[0] > 3600:
                hits.popleft()
            if len(hits) >= per_hour:
                wait = max(1, round((3600 - (now - hits[0])) / 60))
                raise Refused(429, sentence.format(n=per_hour, minutes=wait))
            hits.append(now)

    def file_bytes_held(self) -> int:
        """Bytes of uploaded files held now, in every session."""
        with self._lock:
            return sum(s.file_bytes for s in self.sessions.values())

    def working_count(self) -> int:
        with self._lock:
            return len(self.work)

    # ---- the sweep: runs past their time, sessions past their idle time ---------------------
    def sweep(self) -> None:
        now = self.clock()
        with self._lock:
            over = [(run_id, s) for run_id, (s, started) in self.work.items() if now - started > self.limits.run_seconds and run_id not in self._timed_out]
            idle = [s for s in self.sessions.values() if now - s.seen > self.limits.session_idle_seconds]
            self._timed_out.update(run_id for run_id, _ in over)
        for run_id, session in over:
            service = session.service_of(run_id)
            if service is not None:
                try:
                    service.stop(run_id, by="time")
                    log.info("run stopped at the time limit")
                except Exception:
                    pass
        for session in idle:
            self.end(session)
            log.info("session ended after %s minutes without activity", self.limits.idle_minutes)

    def start_sweeper(self) -> None:
        if self._sweeper is not None:
            return

        def loop() -> None:
            while not self._stop.wait(self.limits.sweep_seconds):
                try:
                    self.sweep()
                except Exception:
                    log.exception("the sweep failed")

        self._sweeper = threading.Thread(target=loop, name="hosted-sweeper", daemon=True)
        self._sweeper.start()

    def shutdown(self) -> None:
        """End every session (the server is stopping); nothing is kept."""
        self._stop.set()
        for session in list(self.sessions.values()):
            self.end(session, wait=5.0)
