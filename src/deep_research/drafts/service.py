"""Draft checks in the background, for the web app and the hosted version: start, follow, stop.

A check is kept in the store (`checks` table) from the moment it starts: while
it works its record holds its progress, and when it ends the whole result. The
model, when there is one, is metered like a run's: every call is costed as it
is made, and a spend cap stops the judging before a call that could pass it
(the word match stands for what is left, and says so).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from ..costs import Meter, MeteredLLM
from ..fetch.fetcher import Fetcher
from ..llm import LLM
from .check import CheckOptions, check_draft, new_check_id
from .parse import Draft

log = logging.getLogger(__name__)
FINISHED = ("done", "stopped", "failed")


class DraftChecks:
    """Runs draft checks in threads, one per check, on one store and one fetcher."""

    def __init__(
        self,
        *,
        store: Any,
        fetcher: Fetcher,
        judge: Callable[[], LLM] | None = None,
        judge_name: str = "",
        options: CheckOptions | None = None,
        on_finish: Callable[[str], None] | None = None,
        describe: Callable[[Exception], str] | None = None,
    ):
        """`judge` makes a model client for the judgement (None: the word match only)."""
        self.store, self.fetcher = store, fetcher
        self.judge, self.judge_name = judge, judge_name
        self.options = options or CheckOptions()
        self.on_finish = on_finish or (lambda check_id: None)
        self.describe = describe or (lambda exc: "The check failed on this server. Try again; if it keeps happening, check a shorter draft.")
        self._progress: dict[str, dict[str, Any]] = {}
        self._stops: dict[str, str] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._meters: dict[str, Meter] = {}
        self._lock = threading.Lock()

    def _save(self, check_id: str, status: str, data: dict[str, Any], name: str) -> None:
        """Keep the record; a store that was closed (a hosted session that ended) takes nothing more."""
        if getattr(self.store, "closed", False):
            return
        try:
            self.store.save_check(check_id, status, data, name=name)
        except Exception:
            if not getattr(self.store, "closed", False):
                raise

    @property
    def judged(self) -> bool:
        return self.judge is not None

    def start(self, draft: Draft, *, name: str = "", check_id: str | None = None, spend_cap_usd: float | None = None, judged: bool = True) -> str:
        check_id = check_id or new_check_id()
        meta = {"id": check_id, "draft": {"title": draft.title or name or "Your draft", "name": name, "format": draft.format},
                "progress": {"stage": "reading", "done": 0, "total": len(draft.sources[: self.options.max_sources])},
                "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "method": "model" if judged and self.judge else "words", "judge": self.judge_name if judged and self.judge else None,
                "spend_cap_usd": spend_cap_usd}
        self.store.save_check(check_id, "reading", meta, name=name)
        meter = Meter(check_id, cap=spend_cap_usd)
        with self._lock:
            self._progress[check_id] = meta
            self._meters[check_id] = meter
        stopping = lambda: check_id in self._stops or meter.hit is not None  # noqa: E731
        judge = None
        if judged and self.judge is not None:
            make = self.judge
            judge = lambda: MeteredLLM(make(), "checker", meter, stopping)  # noqa: E731
        options = CheckOptions(**{**asdict(self.options), "judge": judge, "judge_name": self.judge_name if judge else ""})

        def progress(data: dict[str, Any]) -> None:
            with self._lock:
                meta["progress"] = {k: v for k, v in data.items() if k != "url"}
                if data.get("url"):
                    meta.setdefault("read", []).append({"url": data["url"], "status": data.get("status")})
            self._save(check_id, data["stage"], meta, name)

        def work() -> None:
            try:
                result = check_draft(draft, fetcher=self.fetcher, store=self.store, options=options, progress=progress,
                                     stopping=stopping, check_id=check_id, name=name)
                rows = list(meter.rows)
                result["usage"] = {
                    "calls": len(rows),
                    "cost_usd": round(sum(r.get("cost_usd") or 0.0 for r in rows), 6) if rows else (0.0 if judge else None),
                    "input_tokens": sum(r.get("input_tokens") or 0 for r in rows),
                    "output_tokens": sum(r.get("output_tokens") or 0 for r in rows),
                    "spend_cap_usd": spend_cap_usd,
                }
                if meter.hit is not None:
                    result["stopped_by"] = "cap"
                elif result["status"] == "stopped":
                    result["stopped_by"] = self._stops.get(check_id, "you")
                self._save(check_id, result["status"], result, name)
            except Exception as exc:  # the visitor gets a sentence; the log gets the kind of error
                log.warning("a draft check failed: %s", type(exc).__name__)
                self._save(check_id, "failed", meta | {"error": self.describe(exc)}, name)
            finally:
                with self._lock:
                    self._progress.pop(check_id, None)
                    self._meters.pop(check_id, None)
                    self._stops.pop(check_id, None)
                try:
                    self.on_finish(check_id)
                except Exception:  # pragma: no cover - a callback must not break the thread
                    log.exception("on_finish failed")

        thread = threading.Thread(target=work, name=f"check-{check_id}", daemon=True)
        with self._lock:
            self._threads[check_id] = thread
        thread.start()
        return check_id

    def get(self, check_id: str) -> dict[str, Any] | None:
        """The check's record: id, name, status and its data (progress while it works, the result once it ends)."""
        try:
            return self.store.check(check_id)
        except Exception:  # the store was closed (a hosted session that ended)
            return None

    def spent(self, check_id: str) -> float | None:
        meter = self._meters.get(check_id)
        return meter.spent if meter else None

    def working(self, check_id: str) -> bool:
        thread = self._threads.get(check_id)
        return thread is not None and thread.is_alive()

    def stop(self, check_id: str, by: str = "you") -> str:
        """Ask a check to stop: reads and model calls under way finish, nothing new starts."""
        if not self.working(check_id):
            rec = self.get(check_id)
            return rec["status"] if rec else "unknown"
        self._stops[check_id] = by
        return "stopping"

    def wait(self, check_id: str, timeout: float | None = None) -> None:
        thread = self._threads.get(check_id)
        if thread is not None:
            thread.join(timeout)
