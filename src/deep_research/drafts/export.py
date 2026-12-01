"""A draft check taken away: JSON (the result itself), a CSV table of every citation, and Markdown.

Every row carries the words found in the source and the source's SHA-256, so a
reader can check the check. Text from the draft or a web page that a spreadsheet
would run as a formula is prefixed with an apostrophe.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any

from ..export import esc
from .check import verdict_name

COLUMNS = (
    "sentence", "claim", "citation", "source", "address", "verdict", "verdict_name", "method", "why",
    "words_in_source", "model_verdict", "source_title", "source_status", "fetched_at", "published", "source_sha256", "passage_id",
)


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def words_of(result: dict[str, Any], cite: dict[str, Any]) -> str:
    """The words the highlight covers in the source's passage, or "" when there are none."""
    p = result.get("passages", {}).get(str(cite.get("passage_id")))
    if not p or cite.get("start") is None or cite.get("end") is None:
        return ""
    return " ".join(p["text"][cite["start"]:cite["end"]].split())


def rows(result: dict[str, Any]) -> list[dict[str, Any]]:
    sources = {s["n"]: s for s in result["sources"]}
    out = []
    for s in result["sentences"]:
        if s["uncited_fact"]:
            out.append({"sentence": s["index"] + 1, "claim": s["claim"], "verdict": "no_citation",
                        "verdict_name": "No citation", "why": "It states a figure or reports a finding, and cites nothing."})
        for c in s["citations"]:
            src = sources.get(c.get("source")) or {}
            out.append({
                "sentence": s["index"] + 1, "claim": s["claim"], "citation": c["ref"], "source": c.get("source"), "address": c.get("url"),
                "verdict": c["verdict"], "verdict_name": c.get("name") or verdict_name(c["verdict"], c.get("method", "")),
                "method": c.get("method"), "why": c.get("why"), "words_in_source": words_of(result, c), "model_verdict": c.get("model_verdict"),
                "source_title": src.get("title"), "source_status": src.get("status"), "fetched_at": src.get("fetched_at"),
                "published": src.get("published"), "source_sha256": src.get("hash"), "passage_id": c.get("passage_id"),
            })
    return out


def to_csv(result: dict[str, Any]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for row in rows(result):
        writer.writerow({k: _cell(row.get(k)) for k in COLUMNS})
    return buf.getvalue()


def to_json(result: dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False, indent=1) + "\n"


def summary_line(summary: dict[str, Any]) -> str:
    parts = [
        f"{summary['citations']} citations: {summary['supported']} supported",
        f"{summary['partial']} partly",
        f"{summary['not_found']} not found",
        f"{summary['unreadable']} unreadable",
    ]
    if summary.get("no_address"):
        parts.append(f"{summary['no_address']} with no address")
    if summary.get("not_checked"):
        parts.append(f"{summary['not_checked']} not checked")
    return ", ".join(parts) + f"; {summary['no_citation']} uncited facts."


def to_markdown(result: dict[str, Any]) -> str:
    s = result["summary"]
    sources = {x["n"]: x for x in result["sources"]}
    title = result["draft"]["title"]
    lines = [f"# Citation check: {esc(title)}", ""]
    who = f"checked by {result['judge']}" if result["method"] == "model" and result.get("judge") else "word match only (no model)"
    lines += [f"Checked {result['finished_at'][:16].replace('T', ' ')} UTC with deep-research, {who}.", "", result["method_note"], ""]
    if result["status"] == "stopped":
        lines += ["**The check was stopped before it finished; citations it did not reach are marked “Not checked”.**", ""]
    lines += ["| Verdict | Citations |", "|---|---:|"]
    for key, name in (("supported", "Supported / found"), ("partial", "Partly"), ("not_found", "Not found or not supported"),
                      ("unreadable", "Could not read the source"), ("no_address", "No web address"), ("not_checked", "Not checked")):
        lines.append(f"| {name} | {s[key]} |")
    lines += [f"| Sentences stating a figure or finding with no citation | {s['no_citation']} |", ""]

    lines += ["## Citation by citation", ""]
    for sent in result["sentences"]:
        if not sent["citations"] and not sent["uncited_fact"]:
            continue
        lines.append(f"**{sent['index'] + 1}.** {esc(sent['claim'])}")
        lines.append("")
        if sent["uncited_fact"]:
            lines += ["- **No citation**: it states a figure or reports a finding, and cites nothing.", ""]
        for c in sent["citations"]:
            name = c.get("name") or verdict_name(c["verdict"], c.get("method", ""))
            where = f" [{c['source']}]" if c.get("source") else ""
            lines.append(f"- {esc(c['ref'])}{where} **{name}**: {esc(c.get('why') or '')}")
            words = words_of(result, c)
            if words:
                found = c["verdict"] == "supported" or (c["verdict"] == "partial" and c.get("method") == "model")
                label = "Words in the source" if found else "Closest words in the source"
                lines.append(f"  > {label}: {esc(words)}")
        lines.append("")

    lines += ["## Sources", ""]
    for n, src in sorted(sources.items()):
        status = "read" if src["status"] == "ok" else (src.get("error") or src["status"].replace("_", " "))
        bits = [status]
        if src.get("fetched_at"):
            bits.append(f"fetched {src['fetched_at'][:16].replace('T', ' ')} UTC")
        if src.get("published"):
            bits.append(f"published {src['published']}")
        if src.get("hash"):
            bits.append(f"text sha256 {src['hash']}")
        title = esc(src.get("title") or src["url"])
        lines.append(f"{n}. [{title}]({src['url']}) — {'; '.join(bits)}.")
    lines.append("")
    if result["draft"].get("notes"):
        lines += ["## Notes on reading the draft", ""] + [f"- {esc(n)}" for n in result["draft"]["notes"]] + [""]
    if result.get("usage") and result["usage"].get("cost_usd") is not None:
        lines += [f"Model cost: ${result['usage']['cost_usd']:.4f} ({result['usage'].get('calls', 0)} calls).", ""]
    return "\n".join(lines)
