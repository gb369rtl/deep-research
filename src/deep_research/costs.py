"""What a run should cost, shown before the search starts, and a hard cap on what it may spend.

Both use the prices in llm/prices.json, the table every recorded cost comes
from, and the costs this server has already recorded.

The estimate is an estimate. It multiplies token counts assumed per searcher,
per sub-question of writing and checking, and for the gap check (the constants
below, scaled by the question's budget tier) by each role's prices. Once the
server has finished runs with the same models, the typical figure comes from
their recorded cost per searcher instead. The full-budget figure assumes every
searcher uses all its searches and pages and a follow-up wave runs.

The cap is hard. Before each model call the run reserves the most that call
could cost: its prompt at three characters a token, priced at the dearest input
rate that could apply, plus its whole output allowance. If that could take the
run past the cap, the call is not made and the run stops as if the person had
pressed Stop, keeping what it gathered. Calls running in parallel reserve
together, so they cannot pass the cap between them.
"""

from __future__ import annotations

import json
import math
import threading
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from statistics import median
from typing import Any

from .llm import DEFAULT_MAX_TOKENS, LLM, Message, Response, ToolSpec
from .llm.factory import parse_spec
from .llm.prices import price_for

CHARS_PER_TOKEN = 3  # for the cap's bound: fewer than English prose has, so the bound errs high

# Assumptions for the estimate, in tokens.
SEARCHER_BASE = 1_500  # system prompt, tools and the sub-question
SEARCH_RESULTS = 1_200  # one set of search results
PAGE = 4_000  # one page's passages (up to 15 of about 200 words)
TURN_OUTPUT = 300  # a tool call and a little reasoning
FINISH_OUTPUT = 800  # the findings
WRITER_IN, WRITER_IN_PER_Q = 2_000, 3_000  # the prompt, plus each sub-question's findings and passages (and repairs)
WRITER_OUT, WRITER_OUT_PER_Q = 3_000, 1_000
CHECKS_PER_Q, CHECK_IN, CHECK_OUT = 4, 900, 200
GAP_IN, GAP_IN_PER_Q, GAP_OUT = 1_500, 200, 500
FULL_SCALE = 1.5  # writing and checking at the full budget: more findings per sub-question


class RunStopped(Exception):
    """Raised inside the graph when the run is to stop; what was stored stays stored."""


class SpendCapReached(RunStopped):
    def __init__(self, run_id: str, *, spent: float, next_call: float, cap: float, role: str):
        super().__init__(run_id)
        self.spent, self.next_call, self.cap, self.role = spent, next_call, cap, role


def prices(spec: str) -> dict[str, Any] | None:
    """The price entry for `provider:model`; scripted stand-ins cost nothing; None when the table has no price."""
    provider, model = parse_spec(spec)
    if provider in ("scripted", "local"):  # a model you run yourself has no provider bill
        return {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_write": 0.0}
    return price_for(provider, model)


def unpriced(models: dict[str, str]) -> list[str]:
    """The role models with no price in the table."""
    out = []
    for spec in dict.fromkeys(models.values()):
        try:
            if prices(spec) is None:
                out.append(spec)
        except ValueError:
            out.append(spec)
    return out


def call_bound(entry: dict[str, Any] | None, prompt_chars: int, max_tokens: int) -> float | None:
    """The most one call can cost, or None when its price is not known."""
    if entry is None:
        return None
    tokens = math.ceil(prompt_chars / CHARS_PER_TOKEN)
    rate_in = max(entry["input"], entry.get("cache_write") or 0.0)
    rate_out = entry["output"]
    if entry.get("long_context_threshold") and tokens > entry["long_context_threshold"]:
        rate_in, rate_out = max(rate_in, entry["long_input"]), entry["long_output"]
    return (tokens * rate_in + max_tokens * rate_out) / 1_000_000


def _chars(message: Message) -> int:
    text = getattr(message, "text", None)
    if text is not None:
        n = len(text) + sum(len(json.dumps(c.arguments)) for c in getattr(message, "tool_calls", ()))
        for block in getattr(message, "raw", None) or ():  # thinking sent back to the same provider
            n += len(getattr(block, "thinking", "") or "")
        return n
    return sum(len(r.content) for r in getattr(message, "results", ()))


def prompt_chars(system: str, messages: Sequence[Message], tools: Sequence[ToolSpec], json_schema: dict[str, Any] | None) -> int:
    tool_text = sum(len(t.name) + len(t.description) + len(json.dumps(t.input_schema)) for t in tools)
    return len(system) + sum(_chars(m) for m in messages) + tool_text + len(json.dumps(json_schema or {}))


@dataclass
class Meter:
    """One run's spending: every call's actual cost as it is made, and reservations for the calls under way."""

    run_id: str
    cap: float | None = None
    rows: list[dict[str, Any]] = field(default_factory=list)
    reserved: float = 0.0
    hit: SpendCapReached | None = None
    on_cap: Callable[[], None] = field(default=lambda: None)
    _cond: threading.Condition = field(default_factory=threading.Condition, repr=False)

    @property
    def spent(self) -> float:
        with self._cond:
            return sum(r.get("cost_usd") or 0.0 for r in self.rows)

    def reserve(self, bound: float | None, role: str, stopping: Callable[[], bool]) -> float:
        """Hold `bound` for a call about to be made, waiting for calls under way if only they stand in the way."""
        with self._cond:
            while True:
                spent = sum(r.get("cost_usd") or 0.0 for r in self.rows)
                if self.cap is None or bound is None:
                    self.reserved += bound or 0.0
                    return bound or 0.0
                if spent + bound > self.cap:
                    self.hit = SpendCapReached(self.run_id, spent=spent, next_call=bound, cap=self.cap, role=role)
                    self.on_cap()
                    raise self.hit
                if spent + self.reserved + bound <= self.cap:
                    self.reserved += bound
                    return bound
                if stopping():
                    raise RunStopped(self.run_id)
                self._cond.wait(0.5)

    def settle(self, held: float, row: dict[str, Any] | None) -> None:
        with self._cond:
            self.reserved -= held
            if row is not None:
                self.rows.append(row)
            self._cond.notify_all()


class MeteredLLM:
    """A model client that records every call's cost on the run's meter and keeps the run under its cap."""

    def __init__(self, inner: LLM, role: str, meter: Meter, stopping: Callable[[], bool]):
        self.inner, self.role, self.meter, self.stopping = inner, role, meter, stopping
        self.provider, self.model = inner.provider, inner.model
        try:
            self._entry = prices(f"{inner.provider}:{inner.model}")
        except ValueError:
            self._entry = None

    def complete(
        self,
        *,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = DEFAULT_MAX_TOKENS,
        json_schema: dict[str, Any] | None = None,
        effort: str | None = None,
    ) -> Response:
        bound = call_bound(self._entry, prompt_chars(system, messages, tools, json_schema), max_tokens)
        held = self.meter.reserve(bound, self.role, self.stopping)
        try:
            resp = self.inner.complete(system=system, messages=messages, tools=tools, max_tokens=max_tokens, json_schema=json_schema, effort=effort)
        except BaseException:
            self.meter.settle(held, None)
            raise
        self.meter.settle(held, {"role": self.role, **asdict(resp.usage)})
        return resp


# ---- the estimate ---------------------------------------------------------------


def _cost(entry: dict[str, Any], new_in: float, repeat_in: float, out: float) -> float:
    """Price tokens: `repeat_in` is prompt already sent earlier in the same conversation, which providers that cache bill as a cache read."""
    if entry.get("cache_read") is not None and entry.get("cache_write") is not None:
        return (new_in * entry["cache_write"] + repeat_in * entry["cache_read"] + out * entry["output"]) / 1_000_000
    return ((new_in + repeat_in) * entry["input"] + out * entry["output"]) / 1_000_000


def searcher_cost(entry: dict[str, Any], searches: int, pages: int) -> float:
    turns = searches + pages + 1
    added = searches * SEARCH_RESULTS + pages * PAGE + (turns - 1) * TURN_OUTPUT
    prompt_total = turns * SEARCHER_BASE + added * (turns - 1) / 2  # the conversation grows turn by turn
    new = SEARCHER_BASE + added
    return _cost(entry, new, max(prompt_total - new, 0), (turns - 1) * TURN_OUTPUT + FINISH_OUTPUT)


@dataclass(frozen=True)
class Estimate:
    spent: float  # already spent, on planning
    per_question: float  # one more sub-question, typical: its searcher and its share of writing and checking
    per_question_full: float
    fixed: float  # the writing and gap check that every run has, typical
    fixed_full: float
    follow_ups: int  # follow-up searchers the gap check may add at the full budget
    basis: str  # where the figures come from, in a sentence
    stand_in: bool = False  # the models are scripted: nothing costs anything
    local: bool = False  # every model runs on this person's own machine: no API cost

    def typical(self, n: int) -> float:
        return self.spent + self.fixed + n * self.per_question

    def full(self, n: int) -> float:
        return max(self.spent + self.fixed_full + (n + self.follow_ups) * self.per_question_full, self.typical(n))

    def to_dict(self, n: int) -> dict[str, Any]:
        return {
            "typical_usd": round(self.typical(n), 4), "full_budget_usd": round(self.full(n), 4), "spent_usd": round(self.spent, 4),
            "per_question_usd": round(self.per_question, 4), "per_question_full_usd": round(self.per_question_full, 4),
            "fixed_usd": round(self.fixed, 4), "fixed_full_usd": round(self.fixed_full, 4), "follow_ups": self.follow_ups,
            "basis": self.basis, "stand_in": self.stand_in, "local": self.local, "is_estimate": True,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Estimate:
        """An estimate as recorded with `to_dict`, to show again as it was shown."""
        return cls(
            data["spent_usd"], data["per_question_usd"], data["per_question_full_usd"], data["fixed_usd"], data["fixed_full_usd"],
            data["follow_ups"], data["basis"], bool(data.get("stand_in")), bool(data.get("local")),
        )


def estimate(models: dict[str, str], budget: Any, *, spent: float = 0.0, history: Sequence[tuple[float, int]] = (), follow_ups: int = 3) -> Estimate | None:
    """The cost of a plan, before searching. `budget` is the tier's SearchBudget; `history` holds (cost, searchers) of finished runs with these models.

    None when a role's model has no price in the table.
    """
    entries = {}
    for role in ("supervisor", "searcher", "writer", "checker"):
        try:
            entries[role] = prices(models[role])
        except (KeyError, ValueError):
            entries[role] = None
        if entries[role] is None:
            return None
    if all(models[r].startswith("scripted:") for r in entries):
        return Estimate(spent, 0.0, 0.0, 0.0, 0.0, follow_ups, "The scripted stand-in models cost nothing.", stand_in=True)

    if all(models[r].startswith(("scripted:", "local:")) for r in entries):
        return Estimate(spent, 0.0, 0.0, 0.0, 0.0, follow_ups, "Every role runs on a local model, which has no API cost; it uses your own machine's time and power.", local=True)

    w, c, g = entries["writer"], entries["checker"], entries["supervisor"]
    half = (max(1, math.ceil(budget.searches / 2)), max(1, math.ceil(budget.pages / 2)))
    write_q = _cost(w, WRITER_IN_PER_Q, 0, WRITER_OUT_PER_Q) + CHECKS_PER_Q * _cost(c, CHECK_IN, 0, CHECK_OUT)
    per_q = searcher_cost(entries["searcher"], *half) + write_q
    per_q_full = searcher_cost(entries["searcher"], budget.searches, budget.pages) + FULL_SCALE * write_q
    fixed = _cost(w, WRITER_IN, 0, WRITER_OUT) + _cost(g, GAP_IN, 0, GAP_OUT)
    basis = (
        "From assumed token counts per searcher, per sub-question of writing and checking, and for the gap check, "
        "at each role's prices in prices.json; this server has no finished runs with these models yet."
    )
    per_searcher = [cost / n for cost, n in history if cost is not None and n]
    if per_searcher:
        per_q, fixed = median(per_searcher), 0.0
        basis = (
            f"From {len(per_searcher)} finished {'run' if len(per_searcher) == 1 else 'runs'} on this server with these models: "
            f"a median of ${per_q:.2f} per searcher, everything included. The full-budget figure still uses assumed token counts."
        )
    return Estimate(spent, per_q, per_q_full, fixed, _cost(w, WRITER_IN, 0, WRITER_OUT) * FULL_SCALE + _cost(g, GAP_IN, 0, GAP_OUT), follow_ups, basis)
