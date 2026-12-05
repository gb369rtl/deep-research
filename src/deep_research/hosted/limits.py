"""Every limit of the hosted version (PUBLIC_MODE=1), in one place. The pages show them where they matter."""

from __future__ import annotations

from dataclasses import dataclass

ANTHROPIC_API = "https://api.anthropic.com"  # where a visitor's key is sent, and nowhere else


@dataclass(frozen=True)
class Limits:
    concurrent_runs: int = 2  # runs working at once on this server (planning, or searching to checking)
    runs_per_ip_per_hour: int = 10
    key_checks_per_ip_per_hour: int = 30
    run_seconds: int = 600  # one run's work is stopped after this long
    session_idle_seconds: int = 1800  # a session with no request for this long is deleted, with everything in it
    sessions: int = 200  # sessions held at once
    question_chars: int = 600
    pages: int = 8  # pages a visitor may list for one run
    page_bytes: int = 4_000_000
    page_seconds: float = 20.0
    cap_default_usd: float = 0.50
    cap_max_usd: float = 5.00
    sweep_seconds: float = 15.0  # how often idle sessions and over-long runs are looked for
    # Check my draft: a check counts as a run (places, per-address limit, time limit, spend cap on a key).
    check_sources: int = 30  # cited addresses one check reads
    check_citations: int = 200  # claim-and-source pairs one check reads
    draft_chars: int = 200_000  # pasted draft
    upload_bytes: int = 3_000_000  # an uploaded draft (Markdown, text, DOCX or PDF)
    # Your own files as sources: at most this many in one upload, each at most file_bytes, and session_file_bytes in all.
    # Files stay in memory until their session ends (about 6 MiB of memory for each MB of text, and a run on them about
    # as much again), so all sessions together hold at most total_file_bytes: measured against the 600 MB limit.
    files: int = 6
    file_bytes: int = 3_000_000
    session_file_bytes: int = 20_000_000
    total_file_bytes: int = 24_000_000

    @property
    def run_minutes(self) -> int:
        return round(self.run_seconds / 60)

    @property
    def idle_minutes(self) -> int:
        return round(self.session_idle_seconds / 60)


LIMITS = Limits()

# What a visitor may choose for the supervisor, the searchers and the writer, with its price per million
# tokens (input, output; from llm/prices.json). The checker is always Claude Haiku 5.5: its job is narrow.
MODELS = {
    "claude-haiku-5-5": ("Claude Haiku 5.5", 0.10, 0.50),
    "claude-sonnet-5-5": ("Claude Sonnet 5.5", 2.00, 10.00),
    "claude-opus-5-5": ("Claude Opus 5.5", 4.00, 20.00),
}
DEFAULT_MODEL = "claude-haiku-5-5"
CHECKER = "claude-haiku-5-5"

# The question and the six public pages of the recorded real runs (RESULTS.md), offered to try.
EXAMPLE_QUESTION = (
    "How has the US federal minimum wage changed since 1938, and what does the evidence say about its effect on employment?"
)
EXAMPLE_PAGES = (
    "https://en.wikipedia.org/wiki/Minimum_wage_in_the_United_States",
    "https://en.wikipedia.org/wiki/Fair_Labor_Standards_Act_of_1938",
    "https://www.dol.gov/agencies/whd/minimum-wage/history",
    "https://www.bls.gov/opub/reports/minimum-wage/2023/home.htm",
    "https://en.wikipedia.org/wiki/Minimum_wage",
    "https://en.wikipedia.org/wiki/David_Card",
)
