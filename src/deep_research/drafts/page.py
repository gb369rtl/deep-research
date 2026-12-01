"""What a draft check's page shows, for the web app, the hosted version and the single-file export.

The result carries every passage it highlights, so the page needs no store:
`check_context` builds the template's context from the record alone, and
`standalone_html` renders the same page as one HTML file with its stylesheet
and script inside, which opens offline and shows each verdict with the
source's words and the SHA-256 of the text they were read from.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from markupsafe import Markup

from ..config import Config
from ..pages import environment
from .check import NAMES, SHORT, verdict_name
from .export import words_of

STATIC = Path(__file__).resolve().parent.parent / "web" / "static"
FINISHED = ("done", "stopped", "failed")
TALLY = (
    ("supported", "Supported or found"),
    ("partial", "Partly"),
    ("not_found", "Not found or not supported"),
    ("unreadable", "Could not read the source"),
    ("no_address", "No web address"),
    ("not_checked", "Not checked"),
)
STAGES = {
    "reading": "Reading the sources",
    "judging": "Reading each claim against its source",
}


def blocks(result: dict[str, Any]) -> list[dict[str, Any]]:
    """The draft's sentences grouped back into its paragraphs, each with the heading it falls under (when it changes)."""
    out: list[dict[str, Any]] = []
    heading = None
    for s in result["sentences"]:
        if not out or out[-1]["block"] != s["block"]:
            out.append({"block": s["block"], "heading": s["heading"] if s["heading"] != heading else "", "sentences": []})
            heading = s["heading"]
        out[-1]["sentences"].append(s)
    return out


def cite_data(result: dict[str, Any]) -> dict[str, Any]:
    """What the margin shows for each citation, keyed "sentence.citation", plus the sources and passages it needs."""
    cites = {}
    for s in result["sentences"]:
        for i, c in enumerate(s["citations"]):
            cites[f"{s['index']}.{i}"] = {
                "claim": s["claim"], "ref": c["ref"], "url": c.get("url"), "source": c.get("source"), "verdict": c["verdict"],
                "name": c.get("name") or verdict_name(c["verdict"], c.get("method", "")), "method": c.get("method") or "",
                "why": c.get("why") or "", "passage_id": c.get("passage_id"), "start": c.get("start"), "end": c.get("end"),
                "model_verdict": c.get("model_verdict"), "model_reason": c.get("model_reason"),
            }
    sources = {str(s["n"]): {k: s.get(k) for k in ("url", "final_url", "title", "status", "fetched_at", "published", "hash", "type_name", "type_rule", "error")}
               for s in result["sources"]}
    return {"cites": cites, "sources": sources, "passages": result.get("passages", {})}


def check_context(record: dict[str, Any], *, standalone: bool = False) -> dict[str, Any]:
    """The template's context for a check's record (progress while it works, the result once it ends)."""
    data = record.get("data") or {}
    status = record["status"]
    context: dict[str, Any] = {
        "check": data, "id": record["id"], "status": status, "finished": status in FINISHED, "standalone": standalone,
        "title": (data.get("draft") or {}).get("title") or record.get("name") or "Your draft",
        "stage_words": STAGES, "tally": TALLY, "short": SHORT, "names": NAMES,
    }
    if status in ("done", "stopped") and data.get("sentences") is not None:
        context |= {
            "blocks": blocks(data), "summary": data["summary"], "sources": data["sources"],
            "data_json": Markup(json.dumps(cite_data(data), ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")),
            "words_of": lambda c: words_of(data, c),
            # Quoted Wikipedia text is CC BY-SA 4.0: say so wherever the words are shown, the single file included.
            "wikipedia": any((urlsplit(s["url"]).hostname or "").endswith("wikipedia.org") for s in data["sources"] if s["status"] == "ok"),
        }
    return context


def standalone_html(result: dict[str, Any], band: str | None = None) -> str:
    """The check's page as one file: stylesheet and script inside, every highlighted passage carried, no server needed."""
    config = Config(mode="export", search="")
    env = environment(config, root="")
    record = {"id": result["id"], "status": result["status"], "data": result, "name": result["draft"].get("name", "")}
    css = (STATIC / "apparatus.css").read_text(encoding="utf-8")
    css = css[css.index(":root"):]  # the web fonts stay with the app; the file falls back to Georgia and the system's sans-serif
    js = (STATIC / "check.js").read_text(encoding="utf-8").replace("</script", "<\\/script")
    return env.get_template("check.html").render(
        check_context(record, standalone=True)
        | {"inline_css": Markup(css), "inline_js": Markup(js), "inline_css_hash": csp_hash(css), "inline_js_hash": csp_hash(js)}
        | ({"standalone_band": band} if band else {})
    )


def csp_hash(text: str) -> str:
    """The Content-Security-Policy source for exactly this inline script or style, so nothing else can run in the file."""
    return "sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode()
