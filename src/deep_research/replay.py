"""Replay pages: static HTML of recorded runs, in the app's own templates and CSS.

    deep-research replay [--data replay/data] [--out _site]

`replay/live.json` names the hosted version, `{"url": "https://..."}`, or
`{"url": ""}` until it is deployed: the landing page puts "Try it live" first,
or says the live version is being deployed and points to "Run it yourself".

`replay/data/replays.json` lists what to show, in order, with a line and a
note for each. A run exported with `deep-research export` (a JSON file)
becomes its run page, its plan as approved and its Markdown export, rendered
by the same code as the app (`pages.py`) from a read-only store over the file.
A Markdown file of a run whose data is gone is shown as the file it is.

Nothing on the pages talks to a server: the passages the margin opens are in
the page, controls are shown in their recorded state and disabled, and every
page says at the top that it is a recorded run, replayed, not live. Paths are
relative, so the site works under any prefix (GitHub Pages serves it under
/deep-research/), and the fonts and CSS come from the site itself.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from markupsafe import Markup, escape

from . import demo
from .config import ROLE_LABELS, ROLES, Config, RoleModel, demo_config
from .costs import Estimate, unpriced
from .llm.factory import parse_spec
from .pages import environment, passage_body, run_context, run_markdown
from .snapshot import SnapshotStore, load

SITE = "https://gb369rtl.github.io/deep-research/"
REPO = "https://github.com/gb369rtl/deep-research"
LINKS = {
    "repo": REPO,
    "quick_start": f"{REPO}#quick-start",
    "problem": f"{REPO}#the-problem",
    "results": f"{REPO}/blob/main/RESULTS.md",
}
CC_BY_SA = "https://creativecommons.org/licenses/by-sa/4.0/"
MODEL_NAMES = {"anthropic:claude-opus-5-5": "Claude Opus 5.5", "anthropic:claude-haiku-5-5": "Claude Haiku 5.5"}
STATIC = Path(__file__).resolve().parent / "web" / "static"


@dataclass
class Entry:
    """One replay on the landing page."""

    id: str
    href: str  # the replay's page, relative to the site's top
    question: str
    date: str  # the day it was recorded, UTC
    models: str  # who answered: the models per role, or the stand-in
    real: bool  # recorded with real models, not the stand-in
    line: str  # one line on what the replay shows
    outcome: str
    cost: str
    also: list[tuple[str, str]] = field(default_factory=list)  # (label, href) of its other pages


def model_line(settings: dict[str, Any]) -> str:
    """Which models answered, by role: "Claude Opus 5.5 (supervisor, writer) and Claude Haiku 5.5 (searchers, checker)"."""
    if settings.get("mode") == "demo":
        return "stand-in models (scripted, on an invented corpus)"
    by_model: dict[str, list[str]] = {}
    models = settings.get("models") or {}
    for role in ROLES:
        if role in models:
            by_model.setdefault(MODEL_NAMES.get(models[role], models[role]), []).append(ROLE_LABELS[role].lower())
    return " and ".join(f"{name} ({', '.join(roles)})" for name, roles in by_model.items())


def band(date: str, models: str, *, demo_run: bool) -> str:
    who = "stand-in models, not real ones" if demo_run else models
    return f"Recorded run, {date}, {who}; replayed: not live."


def about(*parts: str | Markup) -> Markup | None:
    """The line under the band: what this page is, beyond the band. Plain text is escaped."""
    kept = [p for p in parts if p]
    return Markup("<span>") + Markup(" ").join(escape(p) for p in kept) + Markup("</span>") if kept else None


def config_of(settings: dict[str, Any]) -> Config:
    """What the server that made the run researched with, from the run's settings (never a key)."""
    if settings.get("mode") == "demo":
        return demo_config()
    roles = []
    for role, spec in (settings.get("models") or {}).items():
        try:
            provider, model = parse_spec(spec)
        except ValueError:
            provider, model = "", ""
        roles.append(RoleModel(role, spec, provider, model))
    problems = tuple(settings.get("problems") or ())
    search_problems = problems if not settings.get("web_search", True) else ()
    return Config(mode=settings.get("mode") or "live", search=settings.get("search") or "", roles=tuple(roles), search_problems=search_problems)


def _walk(value: Any, fn) -> Any:
    if isinstance(value, dict):
        return {k: _walk(v, fn) for k, v in value.items()}
    if isinstance(value, list):
        return [_walk(v, fn) for v in value]
    return fn(value) if isinstance(value, str) else value


def corpus_name(path: str) -> str:
    return path.strip("/").replace("/", "-") + ".html"


def relocate_demo(data: dict[str, Any]) -> dict[str, Any]:
    """The demo's invented pages were served on the recording machine (127.0.0.1); point their addresses at the copies on this site."""
    bases = {f"{u.scheme}://{u.netloc}" for u in (urlsplit(p["url"]) for p in data.get("pages", [])) if u.hostname == "127.0.0.1"}
    moves = {base + path: SITE + "demo-corpus/" + corpus_name(path) for base in bases for path in demo.CORPUS}
    return _walk(data, lambda s: moves.get(s, s))


def licence_of(url: str) -> dict[str, str] | None:
    """The credit a quoted passage needs: Wikipedia's text is CC BY-SA 4.0, by the article's contributors."""
    if (urlsplit(url).hostname or "").endswith("wikipedia.org"):
        return {"name": "CC BY-SA 4.0", "url": CC_BY_SA, "authors": "Wikipedia contributors", "authors_url": url.split("#", 1)[0] + "?action=history"}
    return None


def licence_note(urls: list[str]) -> Markup | None:
    """The page's line on the licence of the text it quotes, when any comes from Wikipedia."""
    if not any(licence_of(u) for u in urls):
        return None
    gov = any((urlsplit(u).hostname or "").endswith(("dol.gov", "bls.gov")) for u in urls)
    return Markup(
        "Text quoted from Wikipedia is by Wikipedia contributors and available under "
        f'<a href="{CC_BY_SA}" rel="license">CC BY-SA 4.0</a>; each passage links to its article, whose history lists its authors.'
        + (" The Department of Labor and Bureau of Labor Statistics pages are works of the US government." if gov else "")
    )


def _cost(value: float | None) -> str:
    if value is None:
        return "not known"
    return "<$0.01" if 0 < value < 0.01 else f"${value:.2f}"


def _outcome(run: dict[str, Any], data: dict[str, Any]) -> str:
    report = run.get("report") or {}
    check = report.get("check") or {}
    if report and check.get("first_round"):
        first = check["first_round"]
        return f"{check['released']['facts']} facts released after the check ({first['supported']} of {first['facts']} passed its first round), {check['removed']} removed"
    findings = len(data.get("findings", []))
    took = (data.get("timings") or {}).get("total_s")
    after = f" after {took:.0f} s" if took else ""
    return f"{run['status']}{after}: {findings} unchecked findings"


def write_page(out: Path, rel: str, html: str) -> Path:
    path = out / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")
    return path


def _root(rel: str) -> str:
    """The relative path from a page at `rel` (under the site's top) back to the top."""
    return "../" * rel.count("/") or "./"


def run_pages(data: dict[str, Any], spec: dict[str, Any], out: Path) -> tuple[Entry, list[Path]]:
    """A run's page, its plan as approved and its Markdown export."""
    settings = data["run"].get("settings") or {}
    demo_run = settings.get("mode") == "demo"
    if demo_run:
        data = relocate_demo(data)
    snap = SnapshotStore([data])
    run_id = data["run"]["id"]
    run = snap.run(run_id)
    config = config_of(settings)
    date = run["started_at"].strftime("%Y-%m-%d")
    models = model_line(settings)
    written = []

    rel = f"runs/{run_id}/index.html"
    context = run_context(snap, run)
    passages = {}
    for pid, p in snap.passages(context["numbers"]).items():
        body = passage_body(pid, p)
        if licence_of(p["url"]):
            body["licence"] = licence_of(p["url"])
        passages[str(pid)] = body
    plan_link = Markup('<a href="plan/">Its plan as approved</a>.') if any(e["kind"] == "approved" for e in snap.events(run_id)) else ""
    replay = LINKS | {
        "band": band(date, models, demo_run=demo_run),
        "about": about(spec.get("note", ""), plan_link),
        "passages": passages,
        "licence": licence_note([p["url"] for p in snap.passages(context["numbers"]).values()]),
    }
    html = environment(config, root=_root(rel)).get_template("run.html").render(context | {"replay": replay})
    written.append(write_page(out, rel, html))
    markdown = run_markdown(snap, run)
    if markdown:
        written.append(write_page(out, f"runs/{run_id}/report.md", markdown))

    also = []
    approved = next((e["data"] for e in snap.events(run_id) if e["kind"] == "approved"), None)
    if approved:
        prel = f"runs/{run_id}/plan/index.html"
        planned = run | {"status": "awaiting_plan", "report": None, "plan": approved.get("plan") or run.get("plan")}
        est = Estimate.from_dict(approved["estimate"]) if approved.get("estimate") else None
        pcontext = run_context(snap, planned, estimate=est, unpriced=unpriced(settings.get("models") or {}))
        preplay = LINKS | {
            "band": band(date, models, demo_run=demo_run),
            "about": about("This is the run's plan as approved, with its choices and the cost estimate shown, before the search started.", Markup('<a href="../">The run</a>.')),
            "passages": {}, "licence": None,
        }
        html = environment(config, root=_root(prel)).get_template("run.html").render(pcontext | {"replay": preplay})
        written.append(write_page(out, prel, html))
        also.append(("the plan as approved", f"runs/{run_id}/plan/"))
    also.append(("Markdown export", f"runs/{run_id}/report.md"))

    if demo_run:
        written += corpus_pages(out)
    entry = Entry(
        id=run_id, href=f"runs/{run_id}/", question=run["question"], date=date, models=models, real=not demo_run,
        line=spec.get("line", ""), outcome=_outcome(run, data), cost=_cost(run.get("cost_usd")), also=also,
    )
    return entry, written


def corpus_pages(out: Path) -> list[Path]:
    """Copies of the demo's invented pages, so the demo run's source addresses open here."""
    written = []
    for path in demo.CORPUS:
        html = demo.page_html(path)
        html = re.sub(r'href="/([^"]+)"', lambda m: f'href="{corpus_name("/" + m.group(1))}"', html)  # its canonical link, made relative
        notice = (
            '<p style="margin:0 0 16px;padding:7px 12px;background:#1A1A1C;color:#FCFCFC;font:500 13px/20px system-ui,sans-serif">'
            "An invented page of the deep-research demo corpus, as the demo served it to its scripted searchers; replayed: not live. "
            '<a style="color:#FCFCFC" href="../index.html">The replay</a></p>'
        )
        # These pages run nothing: their structured data is JSON, not script, and the notice's style is inline.
        csp = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'
        html = html.replace("<head>", "<head>" + csp, 1).replace("<body>", "<body>" + notice, 1)
        written.append(write_page(out, "demo-corpus/" + corpus_name(path), html))
    return written


def file_page(spec: dict[str, Any], data_dir: Path, out: Path) -> tuple[Entry, list[Path]]:
    """A run whose data is gone, shown as the Markdown file it exported."""
    run_id = spec["id"]
    text = (data_dir / spec["file"]).read_text(encoding="utf-8")
    models = model_line({"models": spec["models"]})
    rel = f"runs/{run_id}/index.html"
    urls = re.findall(r"\]\((https?://[^)\s]+)\)", text)
    replay = LINKS | {"band": band(spec["date"], models, demo_run=False), "about": about(spec.get("note", "")), "licence": licence_note(urls)}
    context = {"title": spec["title"], "question": spec["question"], "text": text, "md": "report.md", "replay": replay, "intro": spec.get("intro", "")}
    html = environment(Config(mode="replay", search=""), root=_root(rel)).get_template("replay_file.html").render(context)
    written = [write_page(out, rel, html), write_page(out, f"runs/{run_id}/report.md", text)]
    entry = Entry(
        id=run_id, href=f"runs/{run_id}/", question=spec["question"], date=spec["date"], models=models, real=True,
        line=spec.get("line", ""), outcome=spec.get("outcome", ""), cost=spec.get("cost", ""), also=[("Markdown file", f"runs/{run_id}/report.md")],
    )
    return entry, written


def check_pages(data: dict[str, Any], spec: dict[str, Any], out: Path) -> tuple[dict[str, Any], list[Path]]:
    """A recorded draft check: its page, rendered by the app's own template, and the four downloads beside it."""
    from .drafts.export import summary_line, to_csv, to_json, to_markdown
    from .drafts.page import check_context, standalone_html

    if data.get("format") != "deep-research draft check":
        raise ValueError(f"{spec['file']} is not a draft check exported as JSON.")
    check_id = data["id"]
    date = data["started_at"][:10]
    who = f"judged by {data['judge']}" if data["method"] == "model" else "word match (no model)"
    band_text = f"Recorded check, {date}, {who}; replayed: not live."
    rel = f"checks/{check_id}/index.html"
    record = {"id": check_id, "status": data["status"], "data": data, "name": data["draft"].get("name", "")}
    replay = LINKS | {"band": band_text, "about": about(spec.get("note", "")), "passages": {}, "licence": licence_note([s["url"] for s in data["sources"]])}
    html = environment(Config(mode="replay", search=""), root=_root(rel)).get_template("check.html").render(check_context(record) | {"replay": replay})
    written = [write_page(out, rel, html)]
    folder = f"checks/{check_id}/"
    written.append(write_page(out, folder + "check.json", to_json(data)))
    written.append(write_page(out, folder + "check.csv", to_csv(data)))
    written.append(write_page(out, folder + "check.md", to_markdown(data)))
    written.append(write_page(out, folder + "check.html", standalone_html(data, band=band_text + " A single file: it works offline.")))
    entry = {"href": f"checks/{check_id}/", "title": data["draft"]["title"], "date": date, "who": who, "line": spec.get("line", ""),
             "summary": summary_line(data["summary"])}
    return entry, written


def live_url(path: Path) -> str:
    """The hosted version's address from `live.json`: "" until it is deployed. Only an https address is accepted."""
    if not path.is_file():
        return ""
    url = str(json.loads(path.read_text(encoding="utf-8")).get("url") or "").strip()
    if url and urlsplit(url).scheme != "https":
        raise ValueError(f"{path}: the live address must start with https:// (it is {url!r}), or be empty until the app is deployed.")
    return url


def build(data_dir: Path, out: Path, live_file: Path | None = None) -> list[Path]:
    """Render every replay listed in `replays.json`, the landing page and the static files into `out`.

    `live_file` is `live.json` (by default the one beside `data_dir`), naming the hosted version.
    """
    manifest = json.loads((data_dir / "replays.json").read_text(encoding="utf-8"))
    live = live_url(live_file if live_file is not None else data_dir.parent / "live.json")
    if out.exists() and any(out.iterdir()):
        if not (out / "static" / "apparatus.css").is_file():
            raise ValueError(f"{out} is not empty and is not an earlier replay build; choose another folder for --out.")
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    shutil.copytree(STATIC, out / "static")
    entries, written = [], []
    for spec in manifest["replays"]:
        if spec["file"].endswith(".json"):
            entry, pages = run_pages(load(data_dir / spec["file"]), spec, out)
        else:
            entry, pages = file_page(spec, data_dir, out)
        entries.append(entry)
        written += pages
    checks = []
    for spec in manifest.get("checks", []):
        entry, pages = check_pages(json.loads((data_dir / spec["file"]).read_text(encoding="utf-8")), spec, out)
        checks.append(entry)
        written += pages
    # Real-model recordings first, then the stand-in; each group in the order the manifest gives.
    entries.sort(key=lambda e: not e.real)
    dates = sorted({e.date for e in entries})
    real = list(dict.fromkeys(m for e in entries if e.real for m in re.findall(r"Claude \w+ [\d.]+", e.models)))
    who = (" and ".join(real) if real else "") + (", and the stand-in models for the demo" if any(not e.real for e in entries) else "")
    landing = LINKS | {"band": f"Recorded runs of {' and '.join(dates)}, with {who}; replayed: not live.", "about": None, "licence": None}
    html = environment(Config(mode="replay", search=""), root="./").get_template("replay_home.html").render(
        replay=landing, entries=entries, headline=manifest.get("headline", []), live=live, first=entries[0] if entries else None, checks=checks,
    )
    written.append(write_page(out, "index.html", html))
    return written


# ---- checking the built site ---------------------------------------------------


class _Refs(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.refs: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name in ("href", "src", "action") and value is not None:
                self.refs.append(value)
            if name == "id" and value:
                self.ids.add(value)


def check_site(out: Path) -> list[str]:
    """Problems with the built site: an internal link or asset that does not resolve, or an absolute /path.

    Links to the site's own public address count as internal. Fragments are
    checked against the ids on the page they point to.
    """
    problems: list[str] = []
    ids: dict[Path, set[str]] = {}
    refs: dict[Path, list[str]] = {}
    for page in sorted(out.rglob("*.html")):
        parser = _Refs()
        parser.feed(page.read_text(encoding="utf-8"))
        ids[page], refs[page] = parser.ids, parser.refs
    for css in sorted(out.rglob("*.css")):
        refs[css] = re.findall(r"url\(\s*[\"']?([^\"')]+)[\"']?\s*\)", css.read_text(encoding="utf-8"))

    def target(page: Path, ref: str) -> Path | None:
        if ref.startswith(SITE):
            return out / ref[len(SITE):]
        parts = urlsplit(ref)
        if parts.scheme or parts.netloc or ref.startswith(("mailto:", "data:", "javascript:")):
            return None
        return (page.parent / unquote(parts.path)) if parts.path else page

    for page, found in refs.items():
        where = page.relative_to(out)
        for ref in found:
            if ref.startswith("/") and not ref.startswith("//"):
                problems.append(f"{where}: absolute path {ref}")
                continue
            path = target(page, ref)
            if path is None:
                continue
            if path.is_dir() or ref.split("#", 1)[0].endswith("/"):
                path = path / "index.html"
            if not path.resolve().is_file() or out.resolve() not in path.resolve().parents:
                problems.append(f"{where}: {ref} does not resolve")
                continue
            fragment = urlsplit(ref).fragment
            if fragment and path.suffix == ".html":
                if path.resolve() not in {p.resolve() for p in ids}:
                    continue
                known = next(v for p, v in ids.items() if p.resolve() == path.resolve())
                if fragment not in known:
                    problems.append(f"{where}: {ref} names no element on its page")
    return problems
