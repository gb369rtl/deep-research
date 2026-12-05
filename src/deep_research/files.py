"""Your own files as sources: PDF, DOCX, Markdown, plain text or HTML, stored as pages a run can cite.

A file is stored like a fetched page, with its text split into passages and
the SHA-256 of its text, under an address that can never be fetched:

    upload://<first 12 characters of the text's SHA-256>/<file name>

A run in "files" mode reads only these (options.py): its searchers search and
open nothing but the stored files, and at release any citation of anything
else is removed (checking.py), so the report can cite nothing but your files.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from typing import Any

from .fetch.fetcher import MIN_TEXT_CHARS, FetchResult, extract

SCHEME = "upload://"
MAX_FILE_BYTES = 20_000_000
TYPES = "PDF, DOCX, Markdown, plain text or HTML"
SOURCE_REASON = "a file you uploaded"


class FileError(ValueError):
    """A file that cannot be read; the message is a sentence for the person."""


def safe_name(name: str) -> str:
    base = re.split(r"[\\/]", name or "")[-1]
    base = re.sub(r"[^\w .,()+-]", "_", base).strip(" .") or "file"
    return base[:120]


def is_upload(url: str) -> bool:
    return str(url or "").startswith(SCHEME)


def read_file(data: bytes, name: str, *, max_bytes: int = MAX_FILE_BYTES) -> FetchResult:
    """One uploaded file as a stored page's text: status "ok", or "not_text" with why."""
    from .drafts.parse import DraftError, _docx, _pdf

    name = safe_name(name)
    low = name.lower()
    if len(data) > max_bytes:
        raise FileError(f"{name} is larger than {max_bytes / 1e6:.0f} MB, the most read for one file.")
    try:
        if data[:5] == b"%PDF-" or low.endswith(".pdf"):
            text, _ = _pdf(data)
            ctype, title = "application/pdf", name
        elif data[:4] == b"PK\x03\x04" or low.endswith(".docx"):
            text, title = _docx(data)
            ctype, title = "application/vnd.openxmlformats-officedocument.wordprocessingml.document", title or name
        elif low.endswith((".html", ".htm")) or data.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")):
            page = extract(SCHEME + name, SCHEME + name, "text/html", data)
            text, ctype, title = page.text, "text/html", page.title or name
        else:
            if b"\x00" in data[:4096]:
                raise FileError(f"{name} is not a file that can be read: send {TYPES}.")
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                raise FileError(f"{name} is not UTF-8 text: send {TYPES}.") from None
            ctype, title = "text/plain", name
    except DraftError as exc:
        raise FileError(f"{name}: {exc}") from None
    text = text.strip()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    url = f"{SCHEME}{digest[:12]}/{name}"
    if len(text) < MIN_TEXT_CHARS:
        return FetchResult(url, url, "not_text", ctype, title, text, error="too little readable text (a scan without its text layer reads as empty)")
    return FetchResult(url, url, "ok", ctype, title, text, None, None, source_type="unknown", source_reason=SOURCE_REASON)


@dataclass(frozen=True)
class StoredFile:
    page_id: int
    name: str
    status: str
    passages: int
    sha256: str | None
    why: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.page_id, "name": self.name, "status": self.status, "passages": self.passages, "sha256": self.sha256, "why": self.why}


def store_file(store: Any, data: bytes, name: str, *, max_bytes: int = MAX_FILE_BYTES) -> StoredFile:
    page = read_file(data, name, max_bytes=max_bytes)
    stored = store.save_page(page)
    return StoredFile(stored.id, safe_name(name), page.status, len(stored.passage_ids), page.text_hash if page.ok else None, page.error)


async def upload(request: Any, store: Any, *, max_files: int, max_bytes: int) -> list[dict[str, Any]]:
    """Store every file in a multipart request (field "files"); each comes back stored, unreadable or refused, with why."""
    from fastapi import HTTPException

    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise HTTPException(400, f"Send the files as an upload: {TYPES}.")
    try:
        form = await request.form(max_files=max_files, max_fields=max_files + 2)
    except Exception as exc:
        if "exceed" in str(exc).lower() or "too many" in str(exc).lower():
            raise HTTPException(413, f"Send at most {max_files} files at a time.") from None
        logging.getLogger(__name__).warning("an upload could not be read: %s", type(exc).__name__)
        raise HTTPException(400, "The files could not be read from that request. Choose them again.") from None
    uploads = [f for f in form.getlist("files") if not isinstance(f, str) and getattr(f, "filename", "")]
    if not uploads:
        raise HTTPException(400, f"Choose at least one file: {TYPES}.")
    from starlette.concurrency import run_in_threadpool

    out = []
    for f in uploads[:max_files]:
        data = await f.read(max_bytes + 1)
        try:
            # Parsing a PDF takes seconds: off the event loop, so other visitors' pages are not held up.
            stored = await run_in_threadpool(store_file, store, data, f.filename or "file", max_bytes=max_bytes)
            out.append(stored.to_dict())
        except FileError as exc:
            out.append({"id": None, "name": safe_name(f.filename or "file"), "status": "refused", "passages": 0, "sha256": None, "why": str(exc)})
    return out
