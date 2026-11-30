"""The visitor's Anthropic key: how it arrives, how it is checked, and how it is kept out of everything written.

- It arrives in the `X-Anthropic-Key` header of the request that needs it (never
  a URL, a form field the server keeps, or a cookie). The browser keeps it in
  sessionStorage.
- It is checked with `GET /v1/models`, which costs nothing, before a run.
- It is held in memory only while that visitor's run is working, sent to
  api.anthropic.com and nowhere else, and dropped when the work ends.
- It is never written: every log record is redacted as it is made (the key
  itself while it is held, and anything shaped like an Anthropic key at any
  time), and the sentence and detail recorded for a failed run are redacted too.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Any

HEADER = "X-Anthropic-Key"
REDACTED = "[key removed]"
KEY_SHAPE = re.compile(r"sk-ant-[A-Za-z0-9_\-]{6,}")
MAX_KEY_CHARS = 300

_held: set[str] = set()  # keys held right now, so they are redacted even when not shaped like one
_lock = threading.Lock()


def hold(key: str) -> None:
    with _lock:
        _held.add(key)


def release(key: str) -> None:
    with _lock:
        _held.discard(key)


def redact(text: str, *keys: str | None) -> str:
    """`text` with every held key, every key in `keys` and anything shaped like an Anthropic key removed."""
    if not text:
        return text
    with _lock:
        known = [k for k in (*_held, *keys) if k and len(k) >= 8]
    for k in sorted(known, key=len, reverse=True):
        text = text.replace(k, REDACTED)
    return KEY_SHAPE.sub(REDACTED, text)


def clean_key(value: str | None) -> str | None:
    """The key from the header, trimmed; None when there is none or it cannot be a key."""
    key = (value or "").strip()
    if not key or len(key) > MAX_KEY_CHARS or any(c.isspace() for c in key):
        return None
    return key


# ---- logs: redacted as each record is made, so no handler (file, console, test capture) ever sees a key


def install_log_redaction() -> None:
    """Make every log record redact keys in its message and its exception text. Idempotent."""
    current = logging.getLogRecordFactory()
    if getattr(current, "redacts_keys", False):
        return

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = current(*args, **kwargs)
        try:
            message = record.getMessage()
        except Exception:  # a record whose arguments do not fit its message: leave it to the handler
            return record
        cleaned = redact(message)
        if cleaned != message:
            record.msg, record.args = cleaned, ()
        if record.exc_info and record.exc_info[1] is not None:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None  # the formatted, redacted text stands in for it
        return record

    factory.redacts_keys = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(factory)


# ---- checking a key, and Anthropic's errors as sentences for the visitor


@dataclass(frozen=True)
class KeyCheck:
    ok: bool
    sentence: str
    status: int | None = None
    models: tuple[str, ...] = field(default=())


def _error_parts(exc: BaseException) -> tuple[int | None, str, str]:
    """(HTTP status, Anthropic's error message, its error code) from an SDK error."""
    status = getattr(exc, "status_code", None)
    body = getattr(exc, "body", None)
    message, code = "", ""
    if isinstance(body, dict):
        err = body.get("error") if isinstance(body.get("error"), dict) else body
        message = str(err.get("message") or "")
        details = err.get("details") if isinstance(err.get("details"), dict) else {}
        code = str(details.get("error_code") or "")
    return (status if isinstance(status, int) else None), message, code


def sentence_for(exc: BaseException) -> str | None:
    """A sentence for the visitor when `exc` comes from Anthropic, else None."""
    if type(exc).__module__.split(".")[0] != "anthropic":
        return None
    status, message, code = _error_parts(exc)
    low = message.lower()
    if status == 401:
        return "Anthropic did not accept this key (HTTP 401, invalid key). Check that you pasted all of it, or create a new one in the Anthropic Console."
    if status == 403:
        return "Anthropic refused this key for this request (HTTP 403, permission). Check the key's workspace and permissions in the Anthropic Console."
    if "credit balance" in low or status == 402:
        return f"Your Anthropic account has no credit left (HTTP {status or 400}: “Your credit balance is too low”). Add credit in the Anthropic Console under Billing, then try again."
    if status == 429 and ("spend" in code or "spend limit" in low):
        return "This key's organisation has reached its spend limit (HTTP 429). Raise the limit in the Anthropic Console, or use another key."
    if status == 429:
        return "Anthropic is limiting requests from this key (HTTP 429, rate limited). Wait a minute, then try again."
    if status == 529 or "overloaded" in low:
        return "Anthropic is overloaded right now (HTTP 529). Try again in a few minutes."
    if status == 404 and "model" in low:
        return "This key's organisation cannot use the chosen model (HTTP 404). Choose another model."
    if status is not None and status >= 500:
        return f"Anthropic returned a server error (HTTP {status}). Try again in a few minutes."
    if status is not None:
        return f"Anthropic rejected a request (HTTP {status}): {redact(message)[:200] or 'no reason given'}."
    if "Timeout" in type(exc).__name__:
        return "Anthropic took too long to answer. Try again in a few minutes."
    if "Connection" in type(exc).__name__:
        return "This server could not reach Anthropic. Try again in a few minutes."
    return None


def check_key(key: str, base_url: str, *, timeout: float = 10.0) -> KeyCheck:
    """Ask Anthropic which models the key may use (GET /v1/models: no tokens, no cost)."""
    import anthropic

    client = anthropic.Anthropic(api_key=key, base_url=base_url, max_retries=1, timeout=timeout)
    try:
        ids = tuple(m.id for m in client.models.list(limit=1000))
    except Exception as exc:
        status, _, _ = _error_parts(exc)
        return KeyCheck(False, sentence_for(exc) or "The key could not be checked. Try again in a minute.", status)
    finally:
        client.close()
    return KeyCheck(True, "Anthropic accepted the key.", 200, ids)
