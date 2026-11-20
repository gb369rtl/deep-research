"""Command line.

    deep-research serve [--port 8000]                 the web app
    deep-research ask "question" [--yes]              one run in the terminal; prints the report
    deep-research ingest URL [URL ...]                fetch and store pages (stage 1 on its own)

Settings come from the environment: DEEP_RESEARCH_DSN (PostgreSQL), DEEP_RESEARCH_SEARCH
(tavily, exa or brave, with its key), and the model keys. Models per role default to
Claude Opus 5.5, with Claude Haiku 5.5 as the checker; override with --supervisor,
--searcher, --writer and --checker (provider:model).
"""

from __future__ import annotations

import argparse
import sys

from .graph import Roles


def _roles(args: argparse.Namespace) -> Roles:
    r = Roles()
    for role in ("supervisor", "searcher", "writer", "checker"):
        if getattr(args, role, None):
            setattr(r, role, getattr(args, role))
    return r


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .api import create_app
    from .service import ResearchService, deps_from_env

    app = create_app(ResearchService(deps_from_env(_roles(args))))
    print(f"deep-research on http://{args.host}:{args.port}/")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    from .agents.writer import Draft, Sentence, to_markdown
    from .checking import build_research_graph
    from .graph import resume, start
    from .service import deps_from_env

    deps = deps_from_env(_roles(args))
    deps.emit = lambda kind, data: print(f"  {kind}: {', '.join(f'{k}={v}' for k, v in data.items() if k != 'plan')}", file=sys.stderr)
    graph = build_research_graph(deps, review_plan=not args.yes)
    run_id, result = start(graph, deps, args.question)
    if "__interrupt__" in result:
        proposed = result["__interrupt__"][0].value["plan"]
        print("Proposed plan:", *[f"  {i}. {q}" for i, q in enumerate(proposed, 1)], sep="\n", file=sys.stderr)
        answer = input("Press Enter to accept, or type sub-questions separated by ' | ': ").strip()
        resume(graph, deps, run_id, [q.strip() for q in answer.split("|")] if answer else None)
    report = deps.store.run(run_id)["report"]
    draft = Draft(report["title"], [Sentence(**{k: s[k] for k in ("section", "order", "text", "kind", "claim", "passage_ids")}) for s in report["sentences"]], report["disagreements"], report["not_found"])
    rows = deps.store.passages(pid for s in draft.sentences for pid in s.passage_ids)
    print(to_markdown(draft, rows, report["could_not_confirm"]))
    print(f"Run {run_id}; cost {deps.store.run(run_id)['cost_usd']}", file=sys.stderr)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    import os

    import uvicorn

    from .api import create_app
    from .demo import demo_deps
    from .service import ResearchService

    dsn = os.environ.get("DEEP_RESEARCH_DSN", "postgresql://postgres:research@127.0.0.1:5432/research")
    app = create_app(ResearchService(demo_deps(dsn)))
    print(f"deep-research demo (scripted models, invented corpus) on http://{args.host}:{args.port}/")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    from .service import deps_from_env

    deps = deps_from_env()
    for url in args.urls:
        page = deps.store.save_page(deps.fetcher.fetch(url))
        print(f"{page.status:<18} {len(page.passage_ids):>3} passages  {url}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deep-research", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def roles(p: argparse.ArgumentParser) -> None:
        for role in ("supervisor", "searcher", "writer", "checker"):
            p.add_argument(f"--{role}", help=f"provider:model for the {role}")

    serve = sub.add_parser("serve", help="run the web app")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    roles(serve)
    serve.set_defaults(func=cmd_serve)
    ask = sub.add_parser("ask", help="research one question in the terminal")
    ask.add_argument("question")
    ask.add_argument("--yes", action="store_true", help="accept the proposed plan without asking")
    roles(ask)
    ask.set_defaults(func=cmd_ask)
    demo = sub.add_parser("demo", help="the web app with scripted models and an invented corpus; no keys needed")
    demo.add_argument("--host", default="127.0.0.1")
    demo.add_argument("--port", type=int, default=8000)
    demo.set_defaults(func=cmd_demo)
    ingest = sub.add_parser("ingest", help="fetch and store pages")
    ingest.add_argument("urls", nargs="+")
    ingest.set_defaults(func=cmd_ingest)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
