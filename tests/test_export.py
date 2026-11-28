"""Export: a finished report as Markdown with numbered citations and their addresses, and a page that prints cleanly."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from test_api import wait_for
from test_checking import PLANTED_STUBBORN
from test_config import scripted_deps
from test_graph import corpus  # noqa: F401  (fixture)

from deep_research.api import create_app
from deep_research.config import demo_config
from deep_research.export import esc, gathered_markdown
from deep_research.service import ResearchService


def finished_run(store, docs, config=None):
    service = ResearchService(scripted_deps(store, docs), config=config)
    http = TestClient(create_app(service))
    run_id = service.start("How is the northern population changing?")
    wait_for(http, run_id, {"awaiting_plan"})
    service.approve(run_id, ["What is known about predators?", "What is known about winter range?"])
    service.wait(run_id)
    assert wait_for(http, run_id, {"done", "failed"}) == "done"
    return http, run_id


def test_markdown_has_numbered_citations_and_their_addresses(store, corpus):  # noqa: F811
    http, run_id = finished_run(store, corpus[1], demo_config())
    resp = http.get(f"/runs/{run_id}/report.md")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/markdown")
    assert re.fullmatch(rf'attachment; filename="report-{run_id}\.md"', resp.headers["content-disposition"])
    md = resp.text
    assert md.startswith("# Report\n") and "> Question: How is the northern population changing?" in md
    assert "Made with the demo: an invented corpus and scripted models." in md

    body, sources = md.split("## Not confirmed", 1)[0], md.split("## Sources", 1)[1].split("## How this was made", 1)[0]
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", body)}
    listed = dict(re.findall(r"^(\d+)\. \[[^\]]+\]\((http://127\.0\.0\.1:\d+/\d+)\) — 127\.0\.0\.1:\d+; fetched \d{4}-\d\d-\d\d \d\d:\d\d UTC\. Passage \d+\.$", sources, re.M))
    assert cited and cited == {int(n) for n in listed}
    # The planted false sentence is struck under Not confirmed, never in the text.
    assert PLANTED_STUBBORN not in body and f"~~{PLANTED_STUBBORN}~~" in md
    assert "- Released:" in md and "- Cost: $0.00." in md

    # Numbers match the page: the first mark on the page is [1] for the same passage the export lists first.
    page = http.get(f"/runs/{run_id}").text
    first = re.search(r'data-passage="(\d+)" data-sentence="\d+" aria-label="Show passage 1"', page)
    assert first and f"Passage {first.group(1)}." in sources.split("\n2.", 1)[0]


def test_the_report_page_offers_markdown_and_print(store, corpus):  # noqa: F811
    http, run_id = finished_run(store, corpus[1])
    page = http.get(f"/runs/{run_id}").text
    assert f'<a href="/runs/{run_id}/report.md" download>Markdown, with numbered sources</a>' in page
    assert "data-print hidden>Print, or save as PDF</button>" in page
    assert 'class="print-only print-meta">Question: How is the northern population changing?' in page
    assert re.search(r'<span class="print-url">http://127\.0\.0\.1:\d+/\d+</span>', page)
    css = http.get("/static/apparatus.css").text
    print_rules = css.split("@media print", 1)[1]
    assert ".masthead, .outline-col, .margin" in print_rules and ".sources .print-url { display: block;" in print_rules


def test_an_unfinished_run_cannot_be_exported_yet(store, corpus):  # noqa: F811
    service = ResearchService(scripted_deps(store, corpus[1]))
    http = TestClient(create_app(service))
    run_id = service.start("Where do the birds winter?")
    wait_for(http, run_id, {"awaiting_plan"})
    resp = http.get(f"/runs/{run_id}/report.md")
    assert resp.status_code == 409 and "still waiting for your plan" in resp.json()["detail"]

    service.stop(run_id)
    md = http.get(f"/runs/{run_id}/report.md").text
    assert md.startswith("# Where do the birds winter?\n")
    assert "> Stopped at your request while waiting for your plan" in md and "None: no searcher had finished." in md
    assert http.get("/runs/nosuchrun/report.md").status_code == 404


def test_gathered_findings_cite_numbered_sources():
    at = datetime(2026, 11, 27, 14, 2, tzinfo=timezone.utc)
    run = {"id": "r1", "question": "Q?", "settings": {}, "cost_usd": None}
    findings = [{"sub_question": "Where?", "claim": "Birds nest at *twelve* sites.", "passage_ids": [7, 9]}]
    pages = [
        {"url": "https://example.org/a (1)", "title": "A [survey]", "status": "ok", "fetched_at": at},
        {"url": "https://example.org/login", "title": "", "status": "needs_login", "fetched_at": at},
    ]
    passages = {7: {"url": "https://example.org/a (1)", "title": "A [survey]", "fetched_at": at, "published_date": "2025-04-02"}}
    md = gathered_markdown(run, findings, pages, passages, "Stopped at your request while searching.")
    assert "- Birds nest at \\*twelve\\* sites.[1][2]" in md
    assert "1. [A \\[survey\\]](https://example.org/a%20%281%29) — example.org; fetched 2026-11-27 14:02 UTC; published 2025-04-02. Passage 7." in md
    assert "2. Passage 9 (no longer in the store)." in md
    assert "1 more address was tried and could not be read." in md and "Cost so far: not known." in md


def test_page_and_model_text_cannot_inject_markup():
    assert esc("a <script>x</script> | `b` [c](d)") == "a \\<script\\>x\\</script\\> \\| \\`b\\` \\[c\\](d)"


def test_the_fonts_are_served_by_the_app_itself(store, corpus):  # noqa: F811
    http = TestClient(create_app(ResearchService(scripted_deps(store, corpus[1]))))
    page = http.get("/").text
    assert "fonts.googleapis.com" not in page and "fonts.gstatic.com" not in page
    css = http.get("/static/apparatus.css").text
    for name in re.findall(r'url\("(fonts/[a-z-]+\.woff2)"\)', css):
        font = http.get(f"/static/{name}")
        assert font.status_code == 200 and font.content[:4] == b"wOF2"
    assert css.count("@font-face") == 4 and http.get("/static/fonts/Literata-OFL.txt").status_code == 200
