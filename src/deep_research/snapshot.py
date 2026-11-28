"""A run as one JSON file, and a read-only store over such files.

    deep-research export RUN_ID --out run.json

The file holds everything the run page and its margin need, so the page can be
rendered again with no database (the replay does this): the question, the
plan as proposed and as approved with the estimate shown, the run's options and
settings, every page it read with its source type, the text of every passage
that a finding or a sentence cites, the searchers' findings, the report with
each sentence's citations and check verdict, the evidence against, what was not
confirmed, every verdict of every check round, the cost per role, and the
timings. Times are ISO 8601 in UTC. No key is ever stored with a run, so none
can be exported.

`SnapshotStore` answers the store's read methods that the pages use from one
or more such files.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import labels
from .export import number_citations

FORMAT = "deep-research run"
VERSION = 1
MILESTONES = ("scope", "plan", "awaiting_plan", "approved", "gap_check", "copies", "draft", "check", "done", "stopped", "failed")
_TIMES = ("started_at", "finished_at", "fetched_at", "at")


def _plain(value: Any) -> Any:
    """Rows from the store as JSON values: times as ISO 8601 strings."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def cited_passages(report: dict[str, Any], findings: list[dict[str, Any]], claims: list[dict[str, Any]]) -> set[int]:
    """Every passage a sentence, a disagreement, a removed sentence, a check or a finding cites."""
    ids = set(number_citations(report))
    ids |= {int(pid) for c in report.get("could_not_confirm", []) for pid in c.get("passage_ids", [])}
    ids |= {int(pid) for row in [*findings, *claims] for pid in row.get("passage_ids", [])}
    return ids


def timings(run: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    """How long the run took, and when each step was reached, in seconds from its start."""
    start, end = run.get("started_at"), run.get("finished_at")
    steps = [
        {"event": e["kind"], **({"round": e["data"]["round"]} if e["kind"] == "check" else {}), "after_s": round((e["at"] - start).total_seconds(), 1)}
        for e in events if e["kind"] in MILESTONES and start
    ]
    return {"total_s": round((end - start).total_seconds(), 1) if start and end else None, "steps": steps}


def export_run(store: Any, run_id: str) -> dict[str, Any]:
    """One run, with what its page and margin need, as plain JSON data. KeyError if there is no such run."""
    run = store.run(run_id)
    if run is None:
        raise KeyError(run_id)
    report = run.get("report") or {}
    events = store.events(run_id)
    findings = store.findings(run_id)
    claims = store.claims(run_id)
    passages = store.passages(cited_passages(report, findings, claims))
    numbers = number_citations(report)
    sources = []
    for pid, n in sorted(numbers.items(), key=lambda kv: kv[1]):
        p = passages.get(pid)
        if p:
            kind = labels.of(p)
            sources.append({"n": n, "passage_id": pid, "url": p["url"], "title": p["title"], "type": kind.kind, "type_name": kind.name, "type_rule": kind.reason})
    return _plain({
        "format": FORMAT,
        "version": VERSION,
        "exported_at": datetime.now(timezone.utc),
        "run": run,
        # The citations as the page numbers them: a summary for readers of the file; the pages work from `passages`.
        "sources": sources,
        "pages": store.run_pages(run_id),
        "passages": [passages[pid] for pid in sorted(passages)],
        "findings": findings,
        "claims": claims,
        "events": events,
        "timings": timings(run, events),
    })


def write(data: dict[str, Any], path: Path) -> int:
    """Write an export as UTF-8 JSON; returns its size in bytes."""
    text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return len(text.encode())


def load(path: Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("format") != FORMAT or data.get("version") != VERSION:
        raise ValueError(f"{path} is not a deep-research run export (version {VERSION}).")
    return data


def _times(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for key in _TIMES:
        if isinstance(out.get(key), str):
            out[key] = datetime.fromisoformat(out[key])
    return out


class SnapshotStore:
    """The store's read methods that the pages use, answered from exported runs in memory. It cannot write."""

    def __init__(self, exports: list[dict[str, Any]]):
        self._runs: dict[str, dict[str, Any]] = {}
        self._rows: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._passages: dict[int, dict[str, Any]] = {}
        for data in exports:
            run = _times(data["run"])
            self._runs[run["id"]] = run
            for kind in ("pages", "findings", "claims", "events"):
                self._rows[(run["id"], kind)] = [_times(r) for r in data.get(kind, [])]
            for p in data.get("passages", []):
                self._passages[int(p["id"])] = _times(p)

    def ping(self) -> bool:
        return True

    def run(self, run_id: str) -> dict[str, Any] | None:
        run = self._runs.get(run_id)
        return dict(run) if run else None

    def runs(self, limit: int = 100) -> list[dict[str, Any]]:
        out = [
            {**{k: r.get(k) for k in ("id", "question", "status", "cost_usd", "started_at", "finished_at")},
             "mode": (r.get("settings") or {}).get("mode", ""), "sources": sum(1 for p in self.run_pages(r["id"]) if p["status"] == "ok")}
            for r in self._runs.values()
        ]
        return sorted(out, key=lambda r: r["started_at"], reverse=True)[:limit]

    def count_runs(self) -> int:
        return len(self._runs)

    def recorded_costs(self, models: dict[str, str], limit: int = 20) -> list[tuple[float, int]]:
        return []

    def passages(self, ids) -> dict[int, dict[str, Any]]:
        return {int(i): self._passages[int(i)] for i in ids if int(i) in self._passages}

    def run_pages(self, run_id: str) -> list[dict[str, Any]]:
        return list(self._rows.get((run_id, "pages"), []))

    def findings(self, run_id: str) -> list[dict[str, Any]]:
        return list(self._rows.get((run_id, "findings"), []))

    def claims(self, run_id: str) -> list[dict[str, Any]]:
        return list(self._rows.get((run_id, "claims"), []))

    def events(self, run_id: str, after: int = 0) -> list[dict[str, Any]]:
        return [e for e in self._rows.get((run_id, "events"), []) if e["seq"] > after]
