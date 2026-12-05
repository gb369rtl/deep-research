"""What the web app and the hosted version share for "Check my draft": reading the draft from a request, and the downloads."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import Response

from ..costs import call_bound, prices
from .export import to_csv, to_json, to_markdown
from .page import standalone_html
from .parse import FORMATS, Draft, DraftError, parse_bytes, parse_text


@dataclass(frozen=True)
class DraftLimits:
    upload_bytes: int = 10_000_000  # one uploaded file
    draft_chars: int = 400_000  # pasted text
    sources: int = 30  # cited addresses read
    citations: int = 300  # claim-and-source pairs checked


SELF_HOSTED = DraftLimits()
CHECK_PROMPT_CHARS = 6_000  # a claim and its three closest passages, about 200 words each
CHECK_OUTPUT = 2_000  # the checker's output allowance


def judge_bound(spec: str) -> float:
    """The most one citation's model check can cost with this model (its prompt and its whole output allowance)."""
    try:
        return call_bound(prices(spec), CHECK_PROMPT_CHARS, CHECK_OUTPUT) or 0.0
    except ValueError:
        return 0.0


async def draft_from(request: Request, limits: DraftLimits) -> tuple[Draft, str]:
    """The draft a request carries: an uploaded file, pasted text (a form field), or JSON {"text": ..., "name": ...}."""
    ctype = request.headers.get("content-type", "")
    text, data, name = "", b"", ""
    try:
        if ctype.startswith("multipart/form-data") or ctype.startswith("application/x-www-form-urlencoded"):
            form = await request.form(max_files=1, max_fields=4, max_part_size=limits.draft_chars * 4)
            upload = form.get("file")
            if upload is not None and not isinstance(upload, str) and getattr(upload, "filename", ""):
                data = await upload.read(limits.upload_bytes + 1)
                name = upload.filename or ""
            text = str(form.get("text") or "")
        elif ctype.startswith("application/json"):
            body = await request.json()
            if not isinstance(body, dict):
                raise DraftError("Send the draft as {\"text\": \"...\"}.")
            text, name = str(body.get("text") or ""), str(body.get("name") or "")
        else:
            raise DraftError(f"Send the draft as pasted text or an uploaded file ({FORMATS}).")
    except DraftError as exc:
        raise HTTPException(400, str(exc)) from None
    except (ValueError, json.JSONDecodeError):
        raise HTTPException(400, "The draft could not be read from that request. Reload the page and try again.") from None
    except Exception as exc:  # the multipart parser's limits
        if "exceed" in str(exc).lower() or "too" in str(exc).lower():
            raise HTTPException(413, f"That draft is larger than this server reads: at most {limits.draft_chars:,} characters of text, or a file of {limits.upload_bytes / 1e6:.1f} MB.") from None
        raise HTTPException(400, "The draft could not be read from that request. Reload the page and try again.") from None
    name = re.sub(r"[^\w .,()-]", "", name)[:120]
    from starlette.concurrency import run_in_threadpool

    try:
        if data:
            if len(data) > limits.upload_bytes:
                raise DraftError(f"That file is larger than {limits.upload_bytes / 1e6:.1f} MB, the most this server reads.")
            # Reading a PDF or DOCX takes time: off the event loop, so other visitors' pages are not held up.
            return await run_in_threadpool(parse_bytes, data, name), name
        if not text.strip():
            raise DraftError("Paste a draft, or choose a file.")
        if len(text) > limits.draft_chars:
            raise DraftError(f"Keep a pasted draft under {limits.draft_chars:,} characters, or upload it as a file.")
        return await run_in_threadpool(parse_text, text), name
    except DraftError as exc:
        raise HTTPException(400, str(exc)) from None


async def saved_run_from(request: Request, limits: DraftLimits) -> dict[str, Any]:
    """The saved run (run.json) a request carries: an uploaded file (field "file") or the JSON itself as the body. Checked before it is used."""
    from ..recheck import RecheckError, check_export

    ctype = request.headers.get("content-type", "")
    try:
        if ctype.startswith("multipart/form-data"):
            form = await request.form(max_files=1, max_fields=4, max_part_size=limits.upload_bytes + 1)
            upload = form.get("file")
            if upload is None or isinstance(upload, str) or not getattr(upload, "filename", ""):
                raise RecheckError("Choose the run.json of the report to re-check: it is on the report's page, under Export.")
            raw = await upload.read(limits.upload_bytes + 1)
        elif ctype.startswith("application/json"):
            raw = await request.body()
        else:
            raise RecheckError("Send the saved run (run.json) as an uploaded file or as the JSON body.")
        if len(raw) > limits.upload_bytes:
            raise HTTPException(413, f"That file is larger than {limits.upload_bytes / 1e6:.1f} MB, the most this server reads.")
        return check_export(json.loads(raw))
    except RecheckError as exc:
        raise HTTPException(400, str(exc)) from None
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "That file is not JSON. Choose the run.json from a report's page.") from None
    except HTTPException:
        raise
    except Exception:  # the multipart parser's limits
        raise HTTPException(400, "The file could not be read from that request. Reload the page and try again.") from None


def no_citations(draft: Draft) -> None:
    if not draft.sources and not any(c.url is None for s in draft.sentences for c in s.citations):
        uncited = sum(1 for s in draft.sentences if s.uncited_fact)
        extra = f" It has {uncited} sentences that state a figure or report a finding." if uncited else ""
        raise HTTPException(400, "This draft cites no web addresses: no links, footnotes or reference list with addresses were found, so there is nothing to check." + extra)


EXPORTS = {
    "json": ("application/json; charset=utf-8", to_json),
    "csv": ("text/csv; charset=utf-8", to_csv),
    "md": ("text/markdown; charset=utf-8", to_markdown),
    "html": ("text/html; charset=utf-8", standalone_html),
}


def recheck_export(record: dict[str, Any], fmt: str) -> Response:
    """A re-check's digest (md), its claims table (csv) or the version itself (json), to keep."""
    from ..recheck import to_csv as claims_csv
    from ..recheck import to_json as as_json
    from ..recheck import to_markdown as digest

    writers = {"md": ("text/markdown; charset=utf-8", digest), "csv": ("text/csv; charset=utf-8", claims_csv), "json": ("application/json; charset=utf-8", as_json)}
    if fmt not in writers:
        raise HTTPException(404, "A re-check's exports are .md, .csv and .json.")
    if record["status"] not in ("done", "stopped") or not (record.get("data") or {}).get("sentences"):
        raise HTTPException(409, "The re-check is still working; its results can be downloaded once it ends.")
    media, write = writers[fmt]
    result = record["data"]
    return Response(write(result), media_type=media, headers={"Content-Disposition": f'attachment; filename="recheck-v{result["report_version"]}-{result["of"]["run_id"]}.{fmt}"'})


def export_response(record: dict[str, Any] | None, fmt: str) -> Response:
    if record is None:
        raise HTTPException(404, "There is no such check.")
    from ..recheck import is_recheck

    if is_recheck(record.get("data")):
        return recheck_export(record, fmt)
    if fmt not in EXPORTS:
        raise HTTPException(404, "Exports are .json, .csv, .md and .html.")
    if record["status"] not in ("done", "stopped") or not (record.get("data") or {}).get("sentences"):
        raise HTTPException(409, "The check is still working; its results can be downloaded once it ends.")
    media, write = EXPORTS[fmt]
    result = record["data"]
    slug = re.sub(r"[^a-z0-9]+", "-", (result["draft"].get("title") or "draft").lower()).strip("-")[:50] or "draft"
    return Response(write(result), media_type=media, headers={"Content-Disposition": f'attachment; filename="citation-check-{slug}.{fmt}"'})


def record_json(record: dict[str, Any] | None) -> dict[str, Any]:
    if record is None:
        raise HTTPException(404, "There is no such check.")
    return json.loads(json.dumps({"id": record["id"], "status": record["status"], "name": record.get("name"), "data": record.get("data")}, default=str))
