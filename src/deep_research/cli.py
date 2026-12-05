"""Command line.

    deep-research serve [--host 127.0.0.1] [--port 8000]   the web app
    deep-research demo                                     the web app on an invented corpus; no keys
    deep-research ask "question" [--yes] [--sources URL ...] one run in the terminal; prints the report
    deep-research ingest URL [URL ...]                     fetch and store pages (stage 1 on its own)
    deep-research check DRAFT [--out report.html] [--no-model] check every citation in a draft against its source
    deep-research export RUN_ID [--out run.json]           a finished or stopped run as JSON, for the replay
    deep-research replay [--data replay/data] [--out _site]  static pages of recorded runs, for GitHub Pages
    deep-research eval consistency --k 3 --n 5             run each question k times; how much do the runs agree?

Settings come from the environment: DEEP_RESEARCH_DSN (PostgreSQL), DEEP_RESEARCH_SEARCH
(tavily, exa or brave, with its key), and the model keys. Models per role default to
Claude Opus 5.5, with Claude Haiku 5.5 as the checker; override with --supervisor,
--searcher, --writer and --checker (provider:model), or DEEP_RESEARCH_SUPERVISOR and
the like.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from .exportpack import FORMATS as EXPORT_PACK
from .graph import Roles

ROLE_NAMES = ("supervisor", "searcher", "writer", "checker")


def _roles(args: argparse.Namespace) -> Roles:
    from .config import roles_from

    return roles_from({role: getattr(args, role, None) for role in (*ROLE_NAMES, "model")})


def _database_down(exc: Exception) -> int:
    from urllib.parse import urlsplit

    from .service import dsn_from_env

    if dsn_from_env().startswith("sqlite://"):
        print(f"Cannot open the SQLite database named by DEEP_RESEARCH_DSN ({dsn_from_env()}): {exc}", file=sys.stderr)
        return 2
    where = urlsplit(dsn_from_env())
    print(
        f"Cannot reach PostgreSQL at {where.hostname}:{where.port or 5432} (set by DEEP_RESEARCH_DSN).\n"
        "Start it with `docker compose up -d postgres`, or point DEEP_RESEARCH_DSN at your own database.",
        file=sys.stderr,
    )
    print(f"  ({type(exc).__name__}: {str(exc).strip().splitlines()[0] if str(exc).strip() else ''})", file=sys.stderr)
    return 2


def _run_server(make_service, host: str, port: int, banner: str) -> int:
    import sqlite3

    import psycopg
    import uvicorn

    from .api import create_app

    try:
        service = make_service()
    except (psycopg.OperationalError, sqlite3.OperationalError) as exc:
        return _database_down(exc)
    cfg = service.config
    print(banner.format(url=f"http://{host}:{port}/"), flush=True)
    if cfg.mode == "live":
        print(f"  search: {cfg.search}", *(f"  {r.role}: {r.spec}" for r in cfg.roles), sep="\n", flush=True)
    for problem in cfg.problems:
        print(f"  not ready: {problem}", file=sys.stderr)
    uvicorn.run(create_app(service), host=host, port=port, log_level="warning")
    return 0


# Variables the hosted version removes from its own environment at start: visitors bring their own key,
# and no key, profile or endpoint of the server's may be picked up by a client by accident.
SERVER_CREDENTIALS = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_PROFILE", "ANTHROPIC_CONFIG_DIR",
    "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "TAVILY_API_KEY", "EXA_API_KEY", "BRAVE_API_KEY",
)
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def drop_server_credentials(environ) -> list[str]:
    """Remove the server's own keys and endpoints from `environ`; returns the names removed (never the values)."""
    return [v for v in SERVER_CREDENTIALS if environ.pop(v, None) is not None]


def anthropic_url(environ) -> str | None:
    """Where visitors' keys are sent: api.anthropic.com, or a loopback test endpoint; None for anything else."""
    from urllib.parse import urlsplit

    from .hosted.limits import ANTHROPIC_API

    url = environ.get("DEEP_RESEARCH_ANTHROPIC_URL", "").strip() or ANTHROPIC_API
    return url if url == ANTHROPIC_API or urlsplit(url).hostname in LOOPBACK else None


def public_mode() -> bool:
    import os

    return os.environ.get("PUBLIC_MODE", "").strip().lower() in ("1", "true", "yes")


def cmd_serve_public(host: str, port: int) -> int:
    """The hosted version: visitors' own keys or the stand-in, sessions in memory, redacted logs, one port."""
    import logging
    import os
    import threading

    import uvicorn

    from .hosted.app import create_public_app
    from .hosted.keys import install_log_redaction
    from .hosted.limits import ANTHROPIC_API
    from .hosted.sessions import Hosted

    dropped = drop_server_credentials(os.environ)
    url = anthropic_url(os.environ)
    if url is None:
        print("DEEP_RESEARCH_ANTHROPIC_URL may only name this machine (a test stub or the budget gate); visitors' keys go to api.anthropic.com and nowhere else.", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    install_log_redaction()
    threading.excepthook = lambda a: logging.getLogger("deep_research").error("thread %s failed", a.thread.name if a.thread else "?", exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    if dropped:
        logging.getLogger("deep_research").warning("public mode: ignoring %s from the environment; visitors bring their own key", ", ".join(dropped))
    if url != ANTHROPIC_API:
        logging.getLogger("deep_research").warning("public mode: model calls go to %s (a local test endpoint), not api.anthropic.com", url)
    app = create_public_app(Hosted(anthropic_url=url))
    print(f"deep-research, hosted version (PUBLIC_MODE=1), on http://{host}:{port}/", flush=True)
    uvicorn.run(
        app, host=host, port=port, proxy_headers=True, forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "*"),
        access_log=False, log_config=None, server_header=False, timeout_graceful_shutdown=10,
    )
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .config import any_key_set, live_config
    from .service import ResearchService, deps_from_env, dsn_from_env

    if public_mode():
        return cmd_serve_public(args.host, args.port)
    roles = _roles(args)
    if args.demo_without_keys and not any_key_set(roles=roles):
        from .demo import demo_service

        note = "No model or search key was set, so this server started the demo. Set a model key (and a search key to search the web), then restart it, for real research."
        return _run_server(
            lambda: demo_service(dsn_from_env(), note),
            args.host, args.port, "deep-research demo (no keys set: scripted models, invented corpus) on {url}",
        )
    return _run_server(lambda: ResearchService(deps_from_env(roles), config=live_config(roles, check_local=True)), args.host, args.port, "deep-research on {url}")


def cmd_ask(args: argparse.Namespace) -> int:
    import sqlite3
    from dataclasses import replace

    import psycopg

    from .agents.supervisor import MAX_FOLLOW_UPS, TIERS
    from .checking import build_research_graph, summarise_usage
    from .config import live_config
    from .costs import RunStopped, estimate, unpriced
    from .export import gathered_markdown, local_note, money, number_citations, number_findings, outcome, report_markdown
    from .graph import RunProblem, new_run_id, resume, start
    from .options import OptionsError, RunOptions, parse_options
    from .service import deps_from_env

    from pathlib import Path

    roles = _roles(args)
    cfg = live_config(roles, check_local=True)
    files: list[tuple[str, bytes]] = []
    for name in args.files or []:
        try:
            files.append((Path(name).name, Path(name).read_bytes()))
        except OSError as exc:
            print(f"Cannot read {name}: {exc.strerror or exc}.", file=sys.stderr)
            return 2
    own = bool(args.sources or files)
    # Reading only listed pages or files needs a model key; searching the web needs a search key as well.
    if not cfg.ready or (not own and not cfg.web_search):
        problems = cfg.model_problems if own else cfg.problems
        print("Not ready to research:", *(f"  {p}" for p in problems), sep="\n", file=sys.stderr)
        if not own and cfg.ready:
            print("  Or research only pages you choose, which needs no search key: --sources URL [URL ...]", file=sys.stderr)
        return 2
    models = cfg.public()["models"]
    pages = []  # your files, read into text before anything else; stored once the database is reached
    if files:
        from .files import FileError, read_file

        for name, data in files:
            try:
                page = read_file(data, name)
            except FileError as exc:
                print(exc, file=sys.stderr)
                return 2
            print(f"  file: {name}: " + ("read" if page.ok else f"not read ({page.error})"), file=sys.stderr)
            if page.ok:
                pages.append(page)
        if not pages:
            print("None of the files could be read as text.", file=sys.stderr)
            return 2
    try:
        mode = "files" if files else "mine" if args.sources else "web"
        options = parse_options(
            {
                "sources": {"mode": mode, "urls": args.sources or [], "files": list(range(1, len(pages) + 1)), "allow": args.allow or [], "deny": args.deny or []},
                "prefer": args.prefer or [], "avoid": args.avoid or [], "contested": args.contested, "spend_cap_usd": args.spend_cap,
                "published_after": args.since, "constraints": args.constraint,
            },
            web_search=cfg.web_search,
        )
        if options.spend_cap_usd is not None and unpriced(models):
            raise OptionsError(f"A spend cap needs a price for every model, and prices.json has none for {', '.join(unpriced(models))}.")
    except OptionsError as exc:
        print(exc, file=sys.stderr)
        return 2
    try:
        deps = deps_from_env(roles)
    except (psycopg.OperationalError, sqlite3.OperationalError) as exc:
        return _database_down(exc)
    if pages:  # the files as stored pages: the run may read and cite these and nothing else
        options = replace(options, files=tuple(deps.store.save_page(page).id for page in pages))
    deps.emit = lambda kind, data: print(f"  {kind}: {', '.join(f'{k}={v}' for k, v in data.items() if k != 'plan')}", file=sys.stderr)
    # The run always pauses at the plan, so the estimate is shown before anything is searched.
    graph = build_research_graph(deps, review_plan=True)
    run_id = new_run_id()
    try:
        _, result = start(graph, deps, args.question, run_id=run_id, settings=cfg.public(), options=options)
        if "__interrupt__" in result:
            proposed = result["__interrupt__"][0].value["plan"]
            held = RunOptions.from_dict(deps.store.run(run_id)["options"])
            print("Proposed plan:", *[f"  {i}. {q}" for i, q in enumerate(proposed, 1)], sep="\n", file=sys.stderr)
            if held.is_contested:
                print(f"  +  evidence against: {held.against}", file=sys.stderr)
            tier = TIERS.get(deps.store.run(run_id)["tier"] or "", TIERS["comparative"])
            est = estimate(models, tier.budget, spent=deps.meter(run_id).spent, history=deps.store.recorded_costs(models), follow_ups=MAX_FOLLOW_UPS)
            n = len(proposed) + (1 if held.is_contested else 0)
            if est is None:
                print(f"Estimate: not known; prices.json has no price for {', '.join(unpriced(models))}.", file=sys.stderr)
            elif est.local:
                print(f"Estimate: no API cost. {est.basis}", file=sys.stderr)
            else:
                print(f"Estimate: about {money(est.typical(n))}, up to {money(est.full(n))} at the full budget (model calls only). {est.basis}", file=sys.stderr)
            if options.spend_cap_usd is not None:
                print(f"Spend cap: {money(options.spend_cap_usd)}.", file=sys.stderr)
            answer = "" if args.yes else input("Press Enter to accept, or type sub-questions separated by ' | ': ").strip()
            if est is not None:
                options = replace(options, estimate=(round(est.typical(n), 4), round(est.full(n), 4)))
            plan = [q.strip() for q in answer.split("|")] if answer else None
            resume(graph, deps, run_id, plan, options, est.to_dict(n) if est else None)  # the estimate as printed above
    except RunProblem as exc:
        deps.store.update_run(run_id, status="failed", error=str(exc))
        print(exc, file=sys.stderr)
        return 1
    except RunStopped:
        # The spend cap: keep what was gathered, say why, and print it (the report, if checking had finished a round).
        rows = deps.usage_so_far(run_id)
        by_role, total = summarise_usage(rows) if rows else ({}, None)
        hit = deps.meter(run_id).hit
        stage = (deps.store.run(run_id) or {}).get("status", "")
        if deps.store.stop_run(run_id, usage=by_role, cost_usd=total):
            data = {"stage": stage, "by": "cap"}
            if hit is not None:
                data |= {"cap": hit.cap, "spent": hit.spent, "next": hit.next_call, "role": hit.role}
            deps.store.event(run_id, "stopped", data)
        run = deps.store.run(run_id)
        ended = outcome(run, deps.store.events(run_id))
        if run.get("report"):
            print(report_markdown(run, deps.store.passages(number_citations(run["report"])), ended))
        else:
            findings = deps.store.findings(run_id)
            print(gathered_markdown(run, findings, deps.store.run_pages(run_id), deps.store.passages(number_findings(findings)), ended["ending"], ended["note"]))
        print(f"Run {run_id}: {ended['ending']} {ended['note']}", file=sys.stderr)
        return 3
    except Exception as exc:  # anything else: record the run as failed, with what it cost, as the web app does
        from .explain import explain, technical

        stage = str((deps.store.run(run_id) or {}).get("status") or "").replace("_", " ")
        rows = deps.usage_so_far(run_id)
        by_role, total = summarise_usage(rows) if rows else ({}, None)
        sentence = explain(exc, stage)
        deps.store.update_run(run_id, status="failed", error=sentence, usage=by_role or None, cost_usd=total)
        deps.store.event(run_id, "failed", {"stage": stage, "detail": technical(exc)})
        print(f"Run {run_id} failed: {sentence} Cost so far: {money(total)}.", file=sys.stderr)
        print(f"  {technical(exc)}", file=sys.stderr)
        return 1
    run = deps.store.run(run_id)
    # The same Markdown as the web page's export, so the terminal and the download agree.
    print(report_markdown(run, deps.store.passages(number_citations(run["report"]))))
    note = local_note(run.get("usage"))
    print(f"Run {run_id}; cost {note if note == 'local model, no API cost' else money(run['cost_usd']) + (f' ({note})' if note else '')}", file=sys.stderr)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from .demo import demo_service
    from .service import dsn_from_env

    return _run_server(
        lambda: demo_service(dsn_from_env()),
        args.host, args.port, "deep-research demo (scripted models, invented corpus) on {url}",
    )


def cmd_eval(args: argparse.Namespace) -> int:
    import json
    from pathlib import Path

    from .eval import questions as qs
    from .llm import make_llm
    from .options import RunOptions
    from .service import deps_from_env

    out = Path(args.out)
    if args.step == "questions":
        frames = qs.sample_frames(qs.fetch_frames(), args.n)
        own = qs.load(Path(args.own)) if args.own else []
        qs.save(frames + own, out / "questions.jsonl")
        print(f"{len(frames)} FRAMES + {len(own)} own questions -> {out / 'questions.jsonl'}")
        return 0
    if args.step in ("judge", "ablate") and not args.judge:
        sys.exit("--judge is required: a model from a different family than the checker, as provider:model")
    deps = deps_from_env(_roles(args))
    options = RunOptions(spend_cap_usd=args.spend_cap) if args.spend_cap else None
    if args.step == "run":
        from .eval.run import run_questions

        run_questions(qs.load(out / "questions.jsonl"), deps, out, options=options)
    elif args.step == "consistency":
        from .eval.consistency import repeat_runs, summarize_consistency

        repeat_runs(qs.load(out / "questions.jsonl")[: args.n], deps, out, args.k, options=options)
        print(json.dumps(summarize_consistency(deps.store, out), indent=2))
    elif args.step == "judge":
        from .eval.run import judge_runs

        print(json.dumps(judge_runs(qs.load(out / "questions.jsonl"), deps, lambda role: make_llm(args.judge), out), indent=2))
    elif args.step == "ablate":
        from .eval.run import ablate

        print(json.dumps(ablate(deps, lambda role: make_llm(args.judge), out), indent=2))
    elif args.step == "planted":
        from .eval.planted import make_pairs, save

        save(make_pairs(deps.store.all_passages(), n=args.n), out / "planted_pairs.jsonl")
        print(f"pairs -> {out / 'planted_pairs.jsonl'}")
    elif args.step == "calibrate":
        from .eval.calibrate import calibrate
        from .eval.planted import load

        pairs = [p for f in args.pairs for p in load(Path(f))]
        result = calibrate(lambda role: make_llm(args.checker or "anthropic:claude-haiku-5-5"), pairs)
        (out / f"calibration-{(args.checker or 'haiku').replace(':', '_').replace('/', '_')}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result, indent=2))
    return 0


def check_fetcher(allow_private: bool = False):
    """The fetcher a draft check reads its sources with: public addresses only, unless the person allows their own network."""
    import httpx

    from .fetch.fetcher import Fetcher
    from .fetch.guard import Guard

    if allow_private:
        return Fetcher(httpx.Client(timeout=20.0, follow_redirects=True), max_bytes=8_000_000, max_seconds=30.0)
    guard = Guard()
    return Fetcher(guard.client(), max_bytes=8_000_000, max_seconds=30.0, check=guard.check_url)


def cmd_check(args: argparse.Namespace) -> int:
    """Check my draft, in the terminal: every citation read against the words of its source."""
    import os
    from pathlib import Path

    from .drafts.check import CheckOptions, check_draft
    from .drafts.export import summary_line, to_csv, to_json, to_markdown
    from .drafts.parse import DraftError, parse_bytes
    from .llm import has_credentials, make_llm
    from .config import key_hint
    from .llm.factory import parse_spec
    from .sqlite_store import SqliteStore

    try:
        data = sys.stdin.buffer.read() if args.draft == "-" else Path(args.draft).read_bytes()
        draft = parse_bytes(data, "draft.md" if args.draft == "-" else Path(args.draft).name)
    except DraftError as exc:
        print(exc, file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Cannot read {args.draft}: {exc.strerror or exc}.", file=sys.stderr)
        return 2
    judge, judge_name = None, ""
    if not args.no_model:
        spec = args.checker or os.environ.get("DEEP_RESEARCH_CHECKER") or "anthropic:claude-haiku-5-5"
        try:
            provider, _ = parse_spec(spec)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
        if has_credentials(provider):
            judge, judge_name = (lambda: make_llm(spec)), spec
        else:
            print(
                f"No key for the checker ({spec}): set {key_hint(provider)} to have a model judge each citation. "
                "This check is a word match only; pass --no-model to say so on purpose.",
                file=sys.stderr,
            )
    options = CheckOptions(max_sources=args.max_sources, judge=judge, judge_name=judge_name)
    if draft.sources:
        print(f"Reading {min(len(draft.sources), args.max_sources)} sources cited by {len(draft.cited)} sentences...", file=sys.stderr)
    result = check_draft(draft, fetcher=check_fetcher(args.allow_private), store=SqliteStore(":memory:"), options=options,
                         name="" if args.draft == "-" else Path(args.draft).name)
    fmt = args.format or (Path(args.out).suffix.lstrip(".").lower() if args.out else "md")
    writers = {"json": to_json, "csv": to_csv, "md": to_markdown, "markdown": to_markdown}
    if fmt == "html":
        from .drafts.page import standalone_html

        writers["html"] = standalone_html
    if fmt not in writers:
        print(f"Unknown format {fmt!r}: use json, csv, md or html.", file=sys.stderr)
        return 2
    text = writers[fmt](result)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"-> {args.out}", file=sys.stderr)
    else:
        print(text)
    print(summary_line(result["summary"]), file=sys.stderr)
    s = result["summary"]
    if args.strict and (s["citations"] != s["supported"] or s["no_citation"]):
        return 1
    return 0


def _saved_run(args: argparse.Namespace) -> dict[str, Any] | int:
    """The run to re-check as `deep-research export` writes it: from a JSON file (--from) or the database. An int is an exit code."""
    import json
    import sqlite3
    from pathlib import Path

    import psycopg

    from .snapshot import export_run
    from .service import dsn_from_env
    from .store import open_store

    if args.source:
        try:
            return json.loads(Path(args.source).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"Cannot read {args.source}: {getattr(exc, 'strerror', None) or exc}.", file=sys.stderr)
            return 2
    if not args.run_id:
        print("Name the run to re-check (its id), or a run saved as JSON with --from FILE.", file=sys.stderr)
        return 2
    try:
        store = open_store(dsn_from_env())
    except (psycopg.OperationalError, sqlite3.OperationalError) as exc:
        return _database_down(exc)
    if store.run(args.run_id) is None:
        print(f"There is no run {args.run_id} in this database.", file=sys.stderr)
        return 2
    return export_run(store, args.run_id)


def _recheck_options(args: argparse.Namespace):
    """The options for a re-check: the checker model if its key is set (or --no-model says not to), else the word match."""
    import os

    from .llm import has_credentials, make_llm
    from .config import key_hint
    from .llm.factory import parse_spec
    from .recheck import RecheckOptions

    judge, judge_name = None, ""
    if not args.no_model:
        spec = args.checker or os.environ.get("DEEP_RESEARCH_CHECKER") or "anthropic:claude-haiku-5-5"
        try:
            provider, _ = parse_spec(spec)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return None
        if has_credentials(provider):
            judge, judge_name = (lambda: make_llm(spec)), spec
        else:
            print(f"No key for the checker ({spec}): set {key_hint(provider)} to have a model judge the claims whose sources changed. "
                  "This re-check uses the word match; pass --no-model to say so on purpose.", file=sys.stderr)
    return RecheckOptions(max_sources=args.max_sources, judge=judge, judge_name=judge_name)


def cmd_recheck(args: argparse.Namespace) -> int:
    """Re-check a saved report: read every page it cites again and say which claims still stand."""
    from pathlib import Path

    from .recheck import RecheckError, has_changes, recheck, summary_line, to_csv, to_json, to_markdown
    from .sqlite_store import SqliteStore

    data = _saved_run(args)
    if isinstance(data, int):
        return data
    options = _recheck_options(args)
    if options is None:
        return 2
    try:
        result = recheck(data, fetcher=check_fetcher(args.allow_private), store=SqliteStore(":memory:"), options=options)
    except RecheckError as exc:
        print(exc, file=sys.stderr)
        return 2
    text = {"md": to_markdown, "json": to_json, "csv": to_csv}[args.format](result)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"-> {args.out}", file=sys.stderr)
    else:
        print(text, end="")
    print(summary_line(result["summary"]), file=sys.stderr)
    return 1 if args.fail_on_change and has_changes(result) else 0


def cmd_watch(args: argparse.Namespace) -> int:
    """Re-check a saved report and keep each re-check as the next version in a folder, never overwriting one.

    Made to run from cron: it prints the digest only when something the report rests on differs from the last re-check,
    so a mail from cron means a claim moved.
    """
    import json
    import re
    from pathlib import Path

    from .recheck import RecheckError, has_changes, recheck, to_json, to_markdown
    from .sqlite_store import SqliteStore

    data = _saved_run(args)
    if isinstance(data, int):
        return data
    options = _recheck_options(args)
    if options is None:
        return 2
    folder = Path(args.dir)
    folder.mkdir(parents=True, exist_ok=True)
    versions = sorted(int(m.group(1)) for f in folder.glob("recheck-v*.json") if (m := re.fullmatch(r"recheck-v(\d+)\.json", f.name)))
    version = (versions[-1] if versions else 1) + 1
    previous = json.loads((folder / f"recheck-v{versions[-1]}.json").read_text(encoding="utf-8")) if versions else None
    if not (folder / "report-v1.json").exists():
        (folder / "report-v1.json").write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    try:
        result = recheck(data, fetcher=check_fetcher(args.allow_private), store=SqliteStore(":memory:"), options=options, version=version)
    except RecheckError as exc:
        print(exc, file=sys.stderr)
        return 2
    (folder / f"recheck-v{version}.json").write_text(to_json(result), encoding="utf-8")
    digest = to_markdown(result, previous)
    (folder / f"recheck-v{version}.md").write_text(digest, encoding="utf-8")

    def state(r: dict[str, Any] | None) -> dict[int, str]:
        return {x["index"]: x["change"] for x in (r or {}).get("sentences", []) if x["change"] in ("weaker", "no_longer_supported", "source_gone")}

    moved = state(result) != state(previous)
    if args.always or (has_changes(result) and moved):
        print(digest, end="")
    print(f"version {version} -> {folder}/recheck-v{version}.md", file=sys.stderr)
    return 1 if args.fail_on_change and has_changes(result) else 0


def cmd_ingest(args: argparse.Namespace) -> int:
    from .service import deps_from_env

    deps = deps_from_env()
    for url in args.urls:
        page = deps.store.save_page(deps.fetcher.fetch(url))
        print(f"{page.status:<18} {len(page.passage_ids):>3} passages  {url}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    import sqlite3
    from pathlib import Path

    import psycopg

    from .pages import FINISHED, STATUS_WORDS
    from .service import dsn_from_env
    from .snapshot import SnapshotStore, export_run, load, write
    from .store import open_store

    fmt = args.format
    if args.source:  # a run exported earlier as JSON: no database needed
        if fmt == "json":
            print("--from reads a run already exported as JSON; choose another --format.", file=sys.stderr)
            return 2
        try:
            data = load(Path(args.source))
        except (OSError, ValueError) as exc:
            print(exc, file=sys.stderr)
            return 2
        store: Any = SnapshotStore([data])
        run = store.run(data["run"]["id"])
    else:
        if not args.run_id:
            print("Name the run to export (its id), or a run exported as JSON with --from FILE.", file=sys.stderr)
            return 2
        try:
            store = open_store(dsn_from_env())
        except (psycopg.OperationalError, sqlite3.OperationalError) as exc:
            return _database_down(exc)
        run = store.run(args.run_id)
        if run is None:
            print(f"There is no run {args.run_id} in this database.", file=sys.stderr)
            return 2
    if run["status"] not in FINISHED:
        print(f"Run {run['id']} is still {STATUS_WORDS.get(run['status'], run['status'])}; export it once it is done, stopped or failed.", file=sys.stderr)
        return 2
    if fmt != "json":
        from .exportpack import ExportError, build
        from .pages import run_markdown

        try:
            if fmt == "md":
                text = run_markdown(store, run)
                content = (text or "").encode("utf-8")
            else:
                content = build(store, run, fmt)[0]
        except ExportError as exc:
            print(exc, file=sys.stderr)
            return 2
        if args.out == "-":
            if fmt == "docx":
                print("A Word file is binary: choose a file with --out.", file=sys.stderr)
                return 2
            sys.stdout.write(content.decode("utf-8"))
            return 0
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        print(f"Run {run['id']} ({run['status']}): {fmt} -> {args.out} ({len(content) / 1024:.0f} KB)", file=sys.stderr)
        return 0
    data = export_run(store, run["id"])
    if args.out == "-":
        import json

        print(json.dumps(data, ensure_ascii=False, indent=1))
        return 0
    size = write(data, Path(args.out))
    print(f"Run {run['id']} ({run['status']}): {len(data['passages'])} passages, {len(data['pages'])} pages, {len(data['events'])} events -> {args.out} ({size / 1024:.0f} KB)", file=sys.stderr)
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .replay import build, check_site

    out = Path(args.out)
    try:
        written = build(Path(args.data), out, Path(args.live) if args.live else None)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    problems = check_site(out)
    pages = sum(1 for p in written if p.suffix == ".html")
    print(f"{pages} pages and {len(written) - pages} other files -> {out}/", file=sys.stderr)
    for problem in problems:
        print(f"  broken: {problem}", file=sys.stderr)
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deep-research", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def roles(p: argparse.ArgumentParser) -> None:
        p.add_argument("--model", help="provider:model for every role not set below (or DEEP_RESEARCH_MODEL); local:qwen3:8b runs the whole thing on a model you host, with no API cost")
        for role in ROLE_NAMES:
            p.add_argument(f"--{role}", help=f"provider:model for the {role} (or DEEP_RESEARCH_{role.upper()})")

    serve = sub.add_parser("serve", help="run the web app")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument(
        "--demo-without-keys", action="store_true",
        help="start the demo instead when no search or model key is set (the Docker image does this)",
    )
    roles(serve)
    serve.set_defaults(func=cmd_serve)
    ask = sub.add_parser("ask", help="research one question in the terminal")
    ask.add_argument("question")
    ask.add_argument("--yes", action="store_true", help="accept the proposed plan without asking (it and the estimate are still printed)")
    ask.add_argument("--spend-cap", type=float, metavar="USD", help="stop before any model call that could take the run past this many US dollars")
    ask.add_argument("--sources", nargs="+", metavar="URL", help="read only these pages (fetched once, robots.txt obeyed); needs no search key")
    ask.add_argument("--files", nargs="+", metavar="FILE", help="read and cite only these files (PDF, DOCX, Markdown, text, HTML); nothing is fetched or searched")
    ask.add_argument("--allow", nargs="+", metavar="SITE", help="search the web, but read only pages on these sites (who.int, gov.uk, gov)")
    ask.add_argument("--deny", nargs="+", metavar="SITE", help="search the web, but never read pages on these sites")
    ask.add_argument("--prefer", nargs="+", metavar="TYPE", help="source types to open first: official, research, news, reference, company, blog, forum, unknown")
    ask.add_argument("--avoid", nargs="+", metavar="TYPE", help="source types a web search does not read")
    ask.add_argument("--constraint", action="append", metavar="TEXT", help="a requirement the answer must meet, such as 'remote' or 'under $20' (repeat it); every fact is tested against them after the citation check, and a conflict moves it under Not confirmed")
    ask.add_argument("--since", metavar="DATE", help="read only sources published or updated since this date (2025, 2025-03 or 2025-03-18); code removes what rests on older ones")
    ask.add_argument(
        "--contested", action=argparse.BooleanOptionalAction, default=None,
        help="look (or, with --no-contested, do not look) for evidence against the likely answer; by default the supervisor decides",
    )
    roles(ask)
    ask.set_defaults(func=cmd_ask)
    demo = sub.add_parser("demo", help="the web app with scripted models and an invented corpus; no keys needed")
    demo.add_argument("--host", default="127.0.0.1")
    demo.add_argument("--port", type=int, default=8000)
    demo.set_defaults(func=cmd_demo)
    ev = sub.add_parser("eval", help="measure: questions, run, judge, ablate, planted, calibrate, consistency")
    ev.add_argument("step", choices=["questions", "run", "judge", "ablate", "planted", "calibrate", "consistency"])
    ev.add_argument("--out", default="eval/latest", help="directory for this evaluation")
    ev.add_argument("--n", type=int, default=20, help="questions: FRAMES sample size; planted: number of pairs; consistency: the first N questions")
    ev.add_argument("--k", type=int, default=3, help="consistency: runs per question")
    ev.add_argument("--spend-cap", type=float, metavar="USD", help="run and consistency: stop any one run before it could pass this many US dollars")
    ev.add_argument("--own", help="questions: a JSON Lines file of your own questions")
    ev.add_argument(
        "--judge",
        help="judge and ablate: provider:model of the independent judge, from a different family than the checker (e.g. openai:<model> or gemini:<model>)",
    )
    ev.add_argument("--pairs", nargs="*", default=[], help="calibrate: labelled pair files")
    roles(ev)
    ev.set_defaults(func=cmd_eval)
    chk = sub.add_parser("check", help="check every citation in a draft (Markdown, text, DOCX, PDF) against its source")
    chk.add_argument("draft", help="the draft's file, or - for standard input (Markdown or text)")
    chk.add_argument("--out", help="write the result here; the format follows the suffix: .md, .json, .csv or .html (default: Markdown on standard output)")
    chk.add_argument("--format", choices=["md", "json", "csv", "html"], help="the output format, when --out's suffix does not say")
    chk.add_argument("--no-model", action="store_true", help="the word match only: no model judges whether a source supports its claim")
    chk.add_argument("--checker", metavar="PROVIDER:MODEL", help="the model that judges each citation (default DEEP_RESEARCH_CHECKER, else anthropic:claude-haiku-5-5)")
    chk.add_argument("--max-sources", type=int, default=30, help="read at most this many cited addresses (default 30)")
    chk.add_argument("--allow-private", action="store_true", help="also read addresses on this machine or its private network (refused by default)")
    chk.add_argument("--strict", action="store_true", help="exit 1 unless every citation is supported and every figure is cited (for CI)")
    chk.set_defaults(func=cmd_check)
    for name, func, text in (
        ("recheck", cmd_recheck, "re-check a saved report: read every page it cites again, and say which claims still stand"),
        ("watch", cmd_watch, "re-check a saved report on a schedule (cron): each re-check is kept as the next version, and the digest is printed only when a claim moved"),
    ):
        rc = sub.add_parser(name, help=text)
        rc.add_argument("run_id", nargs="?", help="the run's id (omit with --from)")
        rc.add_argument("--from", dest="source", help="a run saved as JSON (`deep-research export RUN_ID --out run.json`): no database needed")
        rc.add_argument("--checker", help="the model that judges claims whose sources changed, as provider:model (default DEEP_RESEARCH_CHECKER, else Claude Haiku 5.5 if its key is set)")
        rc.add_argument("--no-model", action="store_true", help="use the word match only, even if a key is set")
        rc.add_argument("--max-sources", type=int, default=30, help="pages read again (default 30)")
        rc.add_argument("--allow-private", action="store_true", help="read pages on your own network too (default: public addresses only)")
        rc.add_argument("--fail-on-change", action="store_true", help="exit 1 if any claim is weaker, unsupported or without its source")
        if name == "recheck":
            rc.add_argument("--format", choices=["md", "json", "csv"], default="md")
            rc.add_argument("--out", help="write here instead of standard output")
        else:
            rc.add_argument("--dir", required=True, help="the folder that keeps report-v1.json and recheck-v2.json, recheck-v2.md, recheck-v3.json, ...")
            rc.add_argument("--always", action="store_true", help="print the digest every time, not only when a claim moved")
        rc.set_defaults(func=func)
    ingest = sub.add_parser("ingest", help="fetch and store pages")
    ingest.add_argument("urls", nargs="+")
    ingest.set_defaults(func=cmd_ingest)
    export = sub.add_parser("export", help="write a finished or stopped run as JSON, or as a file to keep: one HTML file, Word, BibTeX, RIS, a claims CSV or Markdown")
    export.add_argument("run_id", nargs="?", help="the run's id (omit with --from)")
    export.add_argument("--format", choices=["md", *EXPORT_PACK], default="json", help="json (default: everything the page needs), md, html, docx, bib, ris or csv")
    export.add_argument("--from", dest="source", help="a run already exported as JSON: build the file from it, with no database")
    export.add_argument("--out", default="-", help="the file to write (default: standard output)")
    export.set_defaults(func=cmd_export)
    rep = sub.add_parser("replay", help="render the recorded runs in replay/data as static pages (no server, no keys)")
    rep.add_argument("--data", default="replay/data", help="the folder with replays.json and the recorded runs")
    rep.add_argument("--live", help="live.json, naming the hosted version (default: the one beside --data)")
    rep.add_argument("--out", default="_site", help="the folder to write the site to (emptied first)")
    rep.set_defaults(func=cmd_replay)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
