"""Turn an exception from a run into a sentence a person can act on.

The run page shows the sentence; the exception's type and message are kept
beside it as a technical detail, never a stack trace.
"""

from __future__ import annotations

from urllib.parse import urlsplit

import httpx

SEARCH_HOSTS = {
    "api.tavily.com": ("Tavily", "TAVILY_API_KEY"),
    "api.exa.ai": ("Exa", "EXA_API_KEY"),
    "api.search.brave.com": ("Brave Search", "BRAVE_API_KEY"),
}


def technical(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:1000]


def _status_sentence(who: str, var: str, status: int) -> str:
    if status in (401, 403):
        return f"{who} refused the key in {var} (HTTP {status}). Check the key, then start a new run."
    if status == 402:
        return f"{who} says the account behind {var} needs payment or more credit (HTTP 402)."
    if status == 429:
        return f"{who} is limiting requests (HTTP 429). Wait a minute, then start a new run."
    if status >= 500:
        return f"{who} returned a server error (HTTP {status}). Try again in a few minutes."
    return f"{who} rejected a request (HTTP {status})."


def _provider_error(exc: BaseException) -> str | None:
    module = type(exc).__module__.split(".")[0]
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if module == "anthropic":
        who, var = "Anthropic", "ANTHROPIC_API_KEY"
    elif module == "openai":
        base = str(getattr(getattr(exc, "request", None), "url", "") or "")
        who, var = ("OpenRouter", "OPENROUTER_API_KEY") if "openrouter" in base else ("OpenAI", "OPENAI_API_KEY")
        if "Missing credentials" in str(exc) or "api_key client option" in str(exc):
            return f"Set {var} to use {who} models, then restart the server."
    elif module == "google":
        who, var = "Gemini", "GEMINI_API_KEY"
    else:
        return None
    if isinstance(status, int):
        return _status_sentence(who, var, status)
    if "Connection" in type(exc).__name__ or "Timeout" in type(exc).__name__:
        return f"Could not reach {who}. Check the network connection, then start a new run."
    return None


def explain(exc: BaseException, stage: str = "") -> str:
    """A sentence for the run page. `stage` is the run's status when it failed (searching, writing...)."""
    from .graph import RunProblem
    from .llm import LLMError

    text = str(exc)
    if isinstance(exc, (RunProblem, LLMError)):
        return text  # already a sentence for the person (a local model's server says where it was looked for, and what to run)
    if isinstance(exc, RuntimeError) and text.startswith("Set ") and "_KEY" in text:
        return text  # the search providers and OpenRouter already say which variable to set
    if isinstance(exc, TypeError) and "Could not resolve authentication method" in text:
        return "Set ANTHROPIC_API_KEY to use Anthropic models, then restart the server."
    if isinstance(exc, ValueError) and "API key" in text and ("genai" in text or "aistudio" in text):
        return "Set GEMINI_API_KEY (or GOOGLE_API_KEY) to use Gemini models, then restart the server."
    if isinstance(exc, httpx.HTTPStatusError):
        host = urlsplit(str(exc.request.url)).hostname or ""
        who, var = SEARCH_HOSTS.get(host, (host, "its key"))
        return _status_sentence(who, var, exc.response.status_code)
    if isinstance(exc, httpx.TransportError):
        host = urlsplit(str(exc.request.url)).hostname if getattr(exc, "_request", None) else ""
        who = SEARCH_HOSTS.get(host or "", (host or "a search provider", ""))[0]
        return f"Could not reach {who}. Check the network connection, then start a new run."
    sentence = _provider_error(exc)
    if sentence:
        return sentence
    if type(exc).__module__.startswith("psycopg"):
        return "Lost the connection to PostgreSQL (DEEP_RESEARCH_DSN). Check that the database is running, then start a new run."
    where = f" while {stage}" if stage else ""
    return f"The run stopped on an unexpected error{where}. The technical detail below says what it was."
