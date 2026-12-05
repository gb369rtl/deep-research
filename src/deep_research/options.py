"""What a person chooses for one run, in the plan editor or the API: which sources it may read.

A run either searches the web, optionally only on some sites or never on others,
reads only the pages the person lists ("my sources"), or reads only files the
person uploaded ("my files", files.py). The listed pages are
fetched with the same robots.txt rules as any page, stored, and cited the same
way; that mode needs no search key, only a model key.

Every rule here is checked in code: a search result outside the run's sources
is removed before a searcher sees it, and a page that redirects outside them is
not read.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from .labels import KINDS, NAMES

MODES = ("web", "mine", "files")
MAX_URLS = 20
MAX_FILES = 20
MAX_DOMAINS = 30
MAX_CAP = 10_000
MAX_CONSTRAINTS = 8
MAX_CONSTRAINT_CHARS = 200
EARLIEST = "1990-01-01"

_DOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*$")


class OptionsError(ValueError):
    """A choice that cannot be used; the message is a sentence for the person."""


def normalise_domain(text: str) -> str | None:
    """`https://www.who.int/news`, `*.gov.uk` or `.gov` become `who.int`, `gov.uk` and `gov`; None if it is not a domain."""
    t = text.strip().lower()
    if "://" in t:
        t = urlsplit(t).hostname or ""
    t = t.split("/", 1)[0].split(":", 1)[0].strip(".")
    t = t.removeprefix("*.").removeprefix("www.").strip(".")
    return t if t and _DOMAIN.match(t) else None


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def on_domain(host: str, domain: str) -> bool:
    """`news.who.int` is on `who.int`; anything ending in `.gov` is on `gov`."""
    return host == domain or host.endswith("." + domain)


def parse_day(text: str) -> str | None:
    """`2025`, `2025-03` or `2025-03-18` as the first day it names, `2025-01-01`; None if it is not a date."""
    m = re.fullmatch(r"(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?", text.strip())
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2) or 1), int(m.group(3) or 1)
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def source_date(published: str | None, modified: str | None = None) -> str | None:
    """The date a page counts as having: the later of when it was published and when it was last modified, as YYYY-MM-DD (None if undated)."""
    days = [d for d in (parse_day(str(x)[:10]) for x in (published, modified) if x) if d]
    return max(days) if days else None


def _items(value: Any) -> list[str]:
    """A list, or text with one item per line or separated by commas."""
    if value is None:
        return []
    if isinstance(value, str):
        value = re.split(r"[\n,]", value)
    return [str(v).strip() for v in value if str(v).strip()]


@dataclass(frozen=True)
class RunOptions:
    mode: str = "web"
    urls: tuple[str, ...] = ()
    allow: tuple[str, ...] = ()
    deny: tuple[str, ...] = ()
    prefer: tuple[str, ...] = ()  # source types (labels.KINDS) opened first
    avoid: tuple[str, ...] = ()  # source types a web run does not read
    contested: bool | None = None  # the person's choice; None follows the supervisor's judgement
    judged: bool = False  # the supervisor judged the question contested
    against: str = ""  # the sub-question that looks for evidence against the likely answer
    spend_cap_usd: float | None = None  # the run stops before any call that could take it past this
    estimate: tuple[float, float] | None = None  # (typical, full budget) in US dollars, as shown before the search
    files: tuple[int, ...] = ()  # in "files" mode: the stored pages of the person's uploaded files
    published_after: str = ""  # YYYY-MM-DD: web and listed pages must have been published or modified on or after this day
    constraints: tuple[str, ...] = ()  # what the answer must satisfy ("remote", "under $20"); tested after the citation check
    constraints_set: bool = False  # the person chose the constraints (even none); else the supervisor's stand

    @property
    def is_contested(self) -> bool:
        """The run looks for evidence against its main finding, and its report has a section for it."""
        return self.judged if self.contested is None else self.contested

    @property
    def mine(self) -> bool:
        """The run reads only sources the person chose (listed pages or uploaded files), from the store."""
        return self.mode in ("mine", "files")

    @property
    def own_files(self) -> bool:
        return self.mode == "files"

    def permits(self, url: str) -> bool:
        """Whether a page at `url` may be read in a web run: never on a denied site, and only on an allowed one when there are any."""
        host = host_of(url)
        if any(on_domain(host, d) for d in self.deny):
            return False
        return not self.allow or any(on_domain(host, d) for d in self.allow)

    def too_old(self, published: str | None, modified: str | None = None) -> bool:
        """The page is dated, and its date is before the recency window. A page with no date is not too old: it is flagged, not removed."""
        if not self.published_after:
            return False
        day = source_date(published, modified)
        return day is not None and day < self.published_after

    def avoids(self, kind: str) -> bool:
        """A web run does not read an avoided type; a run over listed pages reads every page it was given."""
        return not self.mine and kind in self.avoid

    def types_rule(self) -> str:
        """One sentence on the run's type preferences, or nothing."""
        bits = []
        if self.prefer:
            bits.append("prefers " + ", ".join(NAMES[k] for k in self.prefer))
        if self.avoid and not self.mine:
            bits.append("avoids " + ", ".join(NAMES[k] for k in self.avoid))
        return "; ".join(bits)

    def describe(self) -> str:
        """One sentence on what the run reads, for the searcher's prompt and the report's receipt."""
        if self.own_files:
            n = len(self.files)
            return f"only your {n} {'file' if n == 1 else 'files'}"
        if self.mine:
            n = len(self.urls)
            since = f", of those only the ones published or updated since {self.published_after}" if self.published_after else ""
            return f"only the {n} {'page' if n == 1 else 'pages'} you listed{since}"
        bits = []
        if self.allow:
            bits.append("only on " + ", ".join(self.allow))
        if self.deny:
            bits.append("never on " + ", ".join(self.deny))
        if self.published_after:
            bits.append(f"only pages published or updated since {self.published_after}")
        return "the web" + (", " + "; ".join(bits) if bits else "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode, "urls": list(self.urls), "allow": list(self.allow), "deny": list(self.deny),
            "prefer": list(self.prefer), "avoid": list(self.avoid),
            "contested": self.contested, "judged": self.judged, "against": self.against,
            "spend_cap_usd": self.spend_cap_usd, "estimate": list(self.estimate) if self.estimate else None,
            "files": list(self.files), "published_after": self.published_after,
            "constraints": list(self.constraints), "constraints_set": self.constraints_set,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> RunOptions:
        """Read options already checked by `parse_options` (from the store or the graph state)."""
        data = data or {}
        mode = data.get("mode") if data.get("mode") in MODES else "web"
        return cls(
            mode, tuple(data.get("urls") or ()), tuple(data.get("allow") or ()), tuple(data.get("deny") or ()),
            tuple(k for k in data.get("prefer") or () if k in KINDS), tuple(k for k in data.get("avoid") or () if k in KINDS),
            data.get("contested") if isinstance(data.get("contested"), bool) else None, data.get("judged") is True, str(data.get("against") or ""),
            data.get("spend_cap_usd"), tuple(data["estimate"]) if data.get("estimate") else None,
            tuple(int(f) for f in data.get("files") or ()),
            str(data.get("published_after") or ""), tuple(str(c) for c in data.get("constraints") or ()), data.get("constraints_set") is True,
        )


def _domains(value: Any, label: str) -> tuple[str, ...]:
    raw = _items(value)
    bad = [d for d in raw if normalise_domain(d) is None]
    if bad:
        raise OptionsError(f"These are not site names for “{label}”: {', '.join(bad[:5])}. Write a domain such as who.int, or a suffix such as gov.uk.")
    out = tuple(dict.fromkeys(normalise_domain(d) for d in raw))  # type: ignore[misc]
    if len(out) > MAX_DOMAINS:
        raise OptionsError(f"List at most {MAX_DOMAINS} sites for “{label}”.")
    return out  # type: ignore[return-value]


def _urls(value: Any) -> tuple[str, ...]:
    raw = _items(value) if not isinstance(value, str) else [line.strip() for line in value.splitlines() if line.strip()]
    bad = [u for u in raw if urlsplit(u).scheme not in ("http", "https") or not urlsplit(u).hostname]
    if bad:
        raise OptionsError(f"These lines are not web addresses: {', '.join(bad[:5])}. Each needs to start with http:// or https://.")
    out = tuple(dict.fromkeys(raw))
    if len(out) > MAX_URLS:
        raise OptionsError(f"List at most {MAX_URLS} pages; this list has {len(out)}.")
    return out


def _kinds(value: Any, label: str) -> tuple[str, ...]:
    raw = [k.lower() for k in _items(value)]
    bad = [k for k in raw if k not in KINDS]
    if bad:
        raise OptionsError(f"Unknown source types to {label}: {', '.join(bad)}. The types are {', '.join(KINDS)}.")
    return tuple(dict.fromkeys(raw))


def parse_options(body: Mapping[str, Any] | None, *, web_search: bool = True, judged: RunOptions | None = None) -> RunOptions:
    """Check what the plan editor, the API or the command line sent, and say in a sentence what is wrong.

    `judged` is what the run already holds (the supervisor's judgement and its
    sub-question against the likely answer); the person's choices go on top.
    """
    opts = _parse(body or {}, web_search)
    contested = (body or {}).get("contested")
    if contested is not None and not isinstance(contested, bool):
        raise OptionsError("Say whether the question is contested with true or false.")
    against = " ".join(str((body or {}).get("against") or "").split())
    if len(against) > 500:
        raise OptionsError("Keep the sub-question that looks for evidence against under 500 characters.")
    cap = (body or {}).get("spend_cap_usd")
    if cap is not None:
        try:
            cap = round(float(cap), 4)
        except (TypeError, ValueError):
            raise OptionsError("Write the spend cap as an amount in US dollars, such as 2.50.") from None
        if not 0 < cap <= MAX_CAP:
            raise OptionsError(f"Set a spend cap above $0 and at most ${MAX_CAP:,}, or leave it empty for no cap.")
    held = judged or RunOptions()
    after = _published_after(body, opts)
    constraints = _constraints(body)
    return replace(
        opts, contested=contested, judged=held.judged, against=against or held.against, spend_cap_usd=cap, published_after=after,
        # The supervisor's reading of the question's constraints stands unless the person sent their own list (which may be empty).
        constraints=constraints if constraints is not None else held.constraints, constraints_set=constraints is not None,
    )


def _published_after(body: Mapping[str, Any], opts: RunOptions) -> str:
    raw = str(body.get("published_after") or "").strip()
    if not raw:
        return ""
    day = parse_day(raw)
    if day is None:
        raise OptionsError("Write the earliest date as a year, a month or a day: 2025, 2025-03 or 2025-03-18.")
    if day < EARLIEST or day > date.today().isoformat():
        raise OptionsError(f"Choose a date between {EARLIEST} and today for the earliest a source may be published or updated.")
    if opts.own_files:
        raise OptionsError("Your own files carry no dates, so a recency window cannot apply to them. Leave the date empty, or choose pages.")
    return day


def _constraints(body: Mapping[str, Any]) -> tuple[str, ...] | None:
    """The constraints the person sent (a list, or text with one per line); None when they sent none, so the supervisor's stand."""
    if "constraints" not in body or body.get("constraints") is None:
        return None
    given = body.get("constraints")
    lines = given.split("\n") if isinstance(given, str) else [str(c) for c in given]  # one constraint a line: a comma stays inside one
    raw = [" ".join(c.split()) for c in lines if c.strip()]
    if any(len(c) > MAX_CONSTRAINT_CHARS for c in raw):
        raise OptionsError(f"Keep each constraint under {MAX_CONSTRAINT_CHARS} characters.")
    out = tuple(dict.fromkeys(raw))
    if len(out) > MAX_CONSTRAINTS:
        raise OptionsError(f"List at most {MAX_CONSTRAINTS} constraints.")
    return out


def _parse(body: Mapping[str, Any], web_search: bool) -> RunOptions:
    sources = body.get("sources") or {}
    prefer, avoid = _kinds(body.get("prefer"), "prefer"), _kinds(body.get("avoid"), "avoid")
    clash = [k for k in prefer if k in avoid]
    if clash:
        raise OptionsError(f"A source type cannot be both preferred and avoided: {', '.join(NAMES[k] for k in clash)}.")
    mode = str(sources.get("mode") or ("web" if web_search else "mine"))
    if mode not in MODES:
        raise OptionsError("Choose to search the web, to read only the pages you list, or to read only your files.")
    if mode == "files":
        try:
            files = tuple(dict.fromkeys(int(f) for f in sources.get("files") or ()))
        except (TypeError, ValueError):
            raise OptionsError("Choose your files again: they are sent as the numbers the upload gave back.") from None
        if not files:
            raise OptionsError("Upload at least one file to research only your own files.")
        if len(files) > MAX_FILES:
            raise OptionsError(f"Choose at most {MAX_FILES} files for one run.")
        return RunOptions("files", prefer=prefer, avoid=avoid, files=files)
    if mode == "mine":
        urls = _urls(sources.get("urls"))
        if not urls:
            raise OptionsError("List at least one page address to research only your own sources.")
        return RunOptions("mine", urls, prefer=prefer, avoid=avoid)
    if not web_search:
        raise OptionsError(
            "This server has no search key, so it can only read pages you list. "
            "Choose “Only pages I list”, or set a search key and restart the server."
        )
    allow, deny = _domains(sources.get("allow"), "only these sites"), _domains(sources.get("deny"), "never these sites")
    both = sorted(set(allow) & set(deny))
    if both:
        raise OptionsError(f"A site cannot be both allowed and denied: {', '.join(both)}.")
    return RunOptions("web", (), allow, deny, prefer, avoid)
