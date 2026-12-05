"""What this server researches with: the search provider and the model for each role, or the demo.

Read from the environment and the command line. A Config never holds a key, only
whether the variable that should hold one is set, so it can be shown on the page
and returned by /healthz. When something is missing it says, in a sentence, which
variable to set.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .graph import Roles
from .llm.factory import KEY_VARS, parse_spec

ROLES = ("supervisor", "searcher", "writer", "checker")
ROLE_LABELS = {"supervisor": "Supervisor", "searcher": "Searchers", "writer": "Writer", "checker": "Checker"}
ROLE_ENV = {role: f"DEEP_RESEARCH_{role.upper()}" for role in ROLES}

SEARCH_KEYS = {"tavily": "TAVILY_API_KEY", "exa": "EXA_API_KEY", "brave": "BRAVE_API_KEY"}
SEARCH_LABELS = {"tavily": "Tavily", "exa": "Exa", "brave": "Brave", "local": "Demo corpus", "listed": "none: only the pages you list"}
PROVIDER_LABELS = {
    "anthropic": "Anthropic", "openai": "OpenAI", "gemini": "Gemini", "openrouter": "OpenRouter", "scripted": "Scripted",
    "local": "Local model", "compat": "OpenAI-compatible endpoint",
}
DEFAULT_SEARCH = "tavily"


@dataclass(frozen=True)
class RoleModel:
    role: str
    spec: str
    provider: str = ""
    model: str = ""

    @property
    def label(self) -> str:
        return ROLE_LABELS[self.role]

    @property
    def provider_label(self) -> str:
        return PROVIDER_LABELS.get(self.provider, self.provider)


@dataclass(frozen=True)
class Config:
    """mode is "live" (real search and models), "demo" (invented corpus, scripted models) or "custom" (set in code).

    A server with model keys but no search key is still ready: its runs read
    only the pages the person lists. Without the model keys it cannot run at all.
    """

    mode: str
    search: str
    roles: tuple[RoleModel, ...] = ()
    search_problems: tuple[str, ...] = ()
    model_problems: tuple[str, ...] = ()
    note: str = ""
    examples: tuple[str, ...] = ()  # page addresses the plan editor may offer to try "only pages I list" (the demo's)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def problems(self) -> tuple[str, ...]:
        return self.search_problems + self.model_problems

    @property
    def ready(self) -> bool:
        """Runs can start: every role has its model key. Web search may still be missing."""
        return not self.model_problems

    @property
    def web_search(self) -> bool:
        """Runs can search the web, not only read listed pages."""
        return not self.search_problems

    @property
    def search_label(self) -> str:
        return SEARCH_LABELS.get(self.search, self.search)

    def public(self) -> dict[str, Any]:
        """What the page, the health check and each run's settings record. No key is ever in here."""
        return {
            "mode": self.mode,
            "search": self.search,
            "models": {r.role: r.spec for r in self.roles},
            "ready": self.ready,
            "web_search": self.web_search,
            "problems": list(self.problems),
        }


MODEL_ENV = "DEEP_RESEARCH_MODEL"


def roles_from(flags: Mapping[str, str | None] | None = None, env: Mapping[str, str] | None = None) -> Roles:
    """Model per role: a command-line flag wins, then DEEP_RESEARCH_<ROLE>, then --model / DEEP_RESEARCH_MODEL (every role), then the default."""
    env = os.environ if env is None else env
    flags = flags or {}
    everything = (flags.get("model") or env.get(MODEL_ENV, "") or "").strip()
    r = Roles()
    for role in ROLES:
        value = flags.get(role) or env.get(ROLE_ENV[role], "").strip() or everything
        if value:
            setattr(r, role, value)
    return r


def _join(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _key_set(provider: str, env: Mapping[str, str]) -> bool:
    """The provider can be called: its key is set, or it needs none (a local model), or it has the address it needs (an endpoint)."""
    if provider == "local":
        return True
    if provider == "compat":
        return bool(env.get("COMPAT_LLM_BASE_URL"))
    return any(env.get(v) for v in KEY_VARS.get(provider, ()))


def key_hint(provider: str) -> str:
    """What to set for a provider that cannot be called yet, as the variables' names."""
    if provider == "compat":
        return "COMPAT_LLM_BASE_URL"
    return " or ".join(KEY_VARS.get(provider, ()))


def search_name(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    return (env.get("DEEP_RESEARCH_SEARCH") or DEFAULT_SEARCH).strip().lower()


def live_config(roles: Roles, env: Mapping[str, str] | None = None, *, check_local: bool = False) -> Config:
    """Describe a real-research server, and say what to set for anything that is missing.

    `check_local` asks a local model's server (one quick request) whether it is running and has the model, so the server can say
    "No local model server at ..." before a run starts; it is for the command line, not for tests or a page that is only shown.
    """
    env = os.environ if env is None else env
    search_problems: list[str] = []
    problems: list[str] = []

    search = search_name(env)
    if search not in SEARCH_KEYS:
        search_problems.append(f"DEEP_RESEARCH_SEARCH is set to “{search}”, which is not a search provider here. Set it to tavily, exa or brave.")
    elif not env.get(SEARCH_KEYS[search]):
        others = " or ".join(p for p in SEARCH_KEYS if p != search)
        search_problems.append(
            f"Set {SEARCH_KEYS[search]} to search with {SEARCH_LABELS[search]}, "
            f"or set DEEP_RESEARCH_SEARCH to {others} and that provider's key."
        )

    models: list[RoleModel] = []
    missing: dict[str, list[str]] = {}
    for role in ROLES:
        spec = getattr(roles, role)
        try:
            provider, model = parse_spec(spec)
        except ValueError:
            models.append(RoleModel(role, spec))
            problems.append(
                f"The {role} model “{spec}” is not in the form provider:model (for example anthropic:claude-opus-5-5). "
                f"Fix --{role} or {ROLE_ENV[role]}."
            )
            continue
        models.append(RoleModel(role, f"{provider}:{model}", provider, model))
        if provider == "scripted":
            continue
        if not _key_set(provider, env):
            missing.setdefault(provider, []).append(ROLE_LABELS[role].lower())
    for provider, who in missing.items():
        var, *alternatives = KEY_VARS[provider]
        alt = f" (or {alternatives[0]})" if alternatives and provider == "gemini" else ""
        if provider == "compat":
            var, alt = "COMPAT_LLM_BASE_URL", ""
        verb = "uses" if who == ["supervisor"] or who == ["writer"] or who == ["checker"] else "use"
        problems.append(f"Set {var}{alt}: the {_join(who)} {verb} {PROVIDER_LABELS[provider]} models.")
    if check_local:
        problems += local_problems([(m.role, m.model) for m in models if m.provider == "local"])

    return Config(mode="live", search=search, roles=tuple(models), search_problems=tuple(search_problems), model_problems=tuple(problems))


def local_problems(roles: list[tuple[str, str]]) -> list[str]:
    """For each distinct local model a role uses: the sentence that says its server is not there, or lacks the model. Nothing when all is well."""
    from .llm import check_endpoint

    out: list[str] = []
    for model in dict.fromkeys(m for _, m in roles):
        check = check_endpoint("local", model=model)
        if not check.ok and check.message not in out:
            out.append(check.message)
    return out


def demo_config(note: str = "", examples: tuple[str, ...] = ()) -> Config:
    roles = tuple(RoleModel(role, f"scripted:demo-{role}", "scripted", f"demo-{role}") for role in ROLES)
    return Config(mode="demo", search="local", roles=roles, note=note, examples=tuple(examples))


def any_key_set(env: Mapping[str, str] | None = None, roles: Roles | None = None) -> bool:
    """True when any search or model key is set, or a role is put on a local model or an endpoint: the user means to research for real."""
    env = os.environ if env is None else env
    names = list(SEARCH_KEYS.values()) + [v for vars_ in KEY_VARS.values() for v in vars_] + ["LOCAL_LLM_BASE_URL", "COMPAT_LLM_BASE_URL"]
    if any(env.get(v) for v in names):
        return True
    chosen = [env.get(MODEL_ENV, ""), *(env.get(v, "") for v in ROLE_ENV.values())]
    if roles is not None:
        chosen += [getattr(roles, role) for role in ROLES]
    return any(spec.strip().lower().startswith(("local:", "compat:")) for spec in chosen)
