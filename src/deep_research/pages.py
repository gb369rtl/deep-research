"""What the pages show, built from a store: shared by the web app and the replay.

The app builds each page from PostgreSQL. The replay (`replay.py`) builds the
same pages from runs exported as JSON (`snapshot.py`), with no database. Both
go through `run_context` and `passage_body`, and both set up their templates
with `configure`, so a replayed page shows what the app showed.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import jinja2
from markupsafe import Markup, escape

from . import labels
from .agents.supervisor import TIERS
from .config import ROLE_LABELS, Config
from .copies import same_address
from .costs import Estimate
from .export import gathered_markdown, local_note, money, number_citations, number_findings, outcome, released_words, report_markdown, unconfirmed_why
from .options import MAX_URLS, RunOptions

TEMPLATES = Path(__file__).resolve().parent / "web" / "templates"
FINISHED = {"done", "failed", "stopped"}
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

_ENV_VAR = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b")


def env_vars_as_code(text: str) -> Markup:
    """Set the names of environment variables in a sentence as code, so they can be copied exactly."""
    return Markup(_ENV_VAR.sub(lambda m: f"<code>{m.group(0)}</code>", str(escape(text))))


def spend_words(value: float | None) -> str:
    """Spend while a run works: to the hundredth of a cent below a cent, so a cheap run's spend still moves."""
    if value is None:
        return "—"
    return f"${value:.4f}" if 0 < value < 0.01 else f"${value:.2f}"


def configure(env: Any, config: Config, *, root: str = "/") -> None:
    """The globals and filters every page template uses. `root` is the path to the site's top, ending in a slash."""
    env.globals.update(
        config=config, role_labels=ROLE_LABELS, status_words=STATUS_WORDS,
        kinds=labels.KINDS, kind_names=labels.NAMES, kind_examples=labels.EXAMPLES,
        released_words=released_words, unconfirmed_why=unconfirmed_why, local_note=local_note,
        root=root, replay=None, hosted=None,
    )
    env.filters["money"] = money
    env.filters["spend"] = spend_words
    env.filters["env_vars"] = env_vars_as_code


def environment(config: Config, *, root: str = "/") -> jinja2.Environment:
    """The page templates outside the web app (for the replay), set up as the app sets them up."""
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES), autoescape=True)
    configure(env, config, root=root)
    return env


def sections(report: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    """The report's own sections; what argues against the main finding has its own place (`against`)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for i, s in enumerate(report.get("sentences", [])):
        if s.get("part") != "against":
            out.setdefault(s["section"], []).append({**s, "index": i})
    return list(out.items())


def against(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [{**s, "index": i} for i, s in enumerate(report.get("sentences", [])) if s.get("part") == "against"]


def passage_body(passage_id: int, p: dict[str, Any]) -> dict[str, Any]:
    """One stored passage as the margin shows it: its text, its page, the page's type and dates."""
    kind = labels.of(p)
    return {
        "id": passage_id, "text": p["text"], "url": p["url"], "title": p["title"], "domain": urlsplit(p["url"]).netloc,
        "source_type": kind.kind, "source_type_name": kind.name, "source_reason": kind.reason,
        "fetched_at": p["fetched_at"].isoformat() if p["fetched_at"] else None,
        "published": p["published_date"], "modified": p["modified_date"], "sha256": p.get("text_hash"),
    }


def run_context(store: Any, run: dict[str, Any], *, estimate: Estimate | None = None, unpriced: list[str] | None = None) -> dict[str, Any]:
    """Everything run.html needs for `run`, read from `store`.

    `estimate` and `unpriced` are for a run waiting for its plan: the cost
    estimate to show, or the models with no price when there is none.
    """
    run_id = run["id"]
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
                "fetched": p["fetched_at"], "published": p["published_date"], "label": labels.of(p), "page_id": p["page_id"], "sha256": p.get("text_hash"),
                "copies": copies.get(p["page_id"]),
                # A page that names another address as its original, when that original was not read.
                "names_original": canonical if canonical and not (same_address(canonical, p["url"]) or same_address(canonical, p["final_url"])) and not copies.get(p["page_id"]) else None,
            })
    # One label per source page, counted once however many of its passages are cited.
    source_mix = labels.mix(list({s["page_id"]: s["label"] for s in sources}.values()))
    stale = {s["url"]: s["date"] for s in report.get("stale") or []}
    undated = {u["url"] for u in (report.get("recency") or {}).get("undated", [])}
    tier = TIERS.get(run.get("tier") or "", None)
    events = store.events(run_id)
    options = RunOptions.from_dict(run.get("options"))
    context = {
        "stale": stale, "undated": undated, "today": date.today().isoformat(),
        "run": run, "report": report, "sections": sections(report), "against": against(report), "numbers": numbers, "sources": sources,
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
        context.update(gathered(store, run_id))
    elif report:
        context["pages_unread"] = [p for p in store.run_pages(run_id) if p["status"] != "ok"]
    elif run["status"] == "awaiting_plan":
        missing = unpriced or []
        context |= {
            "estimate": estimate, "n_planned": len(run.get("plan") or []) + (1 if options.is_contested else 0),
            "no_estimate": f"prices.json has no price for {', '.join(missing)}." if missing else "the models for this server are not named.",
        }
    return context


def gathered(store: Any, run_id: str) -> dict[str, Any]:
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


def run_markdown(store: Any, run: dict[str, Any]) -> str | None:
    """The run as Markdown: its report (finished, or released by a stop during checking), or what a stopped or failed run gathered; None while it runs."""
    ended = outcome(run, store.events(run["id"]))
    if run.get("report") and run["status"] in ("done", "stopped"):
        return report_markdown(run, store.passages(number_citations(run["report"])), ended)
    if ended:
        findings = store.findings(run["id"])
        return gathered_markdown(run, findings, store.run_pages(run["id"]), store.passages(number_findings(findings)), ended["ending"], ended["note"])
    return None
