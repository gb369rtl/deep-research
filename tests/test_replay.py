"""The replay site: static pages of the recorded runs in replay/data, with no server, no database and no keys."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from deep_research import cli
from deep_research.pages import passage_body
from deep_research.replay import CC_BY_SA, build, check_site
from deep_research.snapshot import SnapshotStore, load

DATA = Path(__file__).resolve().parent.parent / "replay" / "data"
MANIFEST = json.loads((DATA / "replays.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    out = tmp_path_factory.mktemp("replay") / "_site"
    build(DATA, out)
    return out


def pages(site: Path) -> dict[str, str]:
    return {str(p.relative_to(site)): p.read_text(encoding="utf-8") for p in sorted(site.rglob("*.html"))}


def embedded(html: str) -> dict[str, dict]:
    m = re.search(r'<script type="application/json" id="passages">(.*?)</script>', html, re.S)
    return json.loads(m.group(1)) if m else {}


def test_the_site_builds_from_the_committed_data_and_every_link_resolves(site):
    assert check_site(site) == []
    built = pages(site)
    assert "index.html" in built
    for spec in MANIFEST["replays"]:
        run_id = spec.get("id") or spec["file"].rsplit(".", 1)[0]
        assert f"runs/{run_id}/index.html" in built and (site / "runs" / run_id / "report.md").is_file()
    # The fonts and the stylesheet come from the site itself.
    assert (site / "static" / "apparatus.css").is_file() and list((site / "static" / "fonts").glob("*.woff2"))
    assert not any("fonts.googleapis.com" in html or "fonts.gstatic.com" in html for html in built.values())


def test_no_page_uses_an_absolute_path(site):
    for name, html in pages(site).items():
        assert not re.search(r'(?:href|src|action)="/(?!/)', html), name
    for css in site.rglob("*.css"):
        assert not re.search(r"url\(\s*[\"']?/(?!/)", css.read_text(encoding="utf-8")), css


def test_every_page_says_it_is_a_recorded_run_replayed_not_live(site):
    for name, html in pages(site).items():
        assert "replayed: not live" in html, name
    landing = pages(site)["index.html"]
    band = re.search(r'<p class="replay-band" role="note">(.*?)</p>', landing).group(1)
    assert "Claude Opus 5.5" in band and "stand-in models for the demo" in band


def test_real_model_runs_come_first_and_the_stand_in_is_labelled(site):
    built = pages(site)
    rows = re.findall(r'<td class="q"><a href="runs/(\w+)/">.*?</td>\s*<td class="num">(.*?)</td>', built["index.html"], re.S)
    kinds = ["stand-in" if "stand-in" in cell else "real" for _, cell in rows]
    assert kinds and "real" in kinds and kinds == sorted(kinds, key=lambda k: k == "stand-in")
    for run_id, cell in rows:
        band = re.search(r'<p class="replay-band" role="note">(.*?)</p>', built[f"runs/{run_id}/index.html"]).group(1)
        if "stand-in" in cell:
            page = built[f"runs/{run_id}/index.html"]
            assert band.endswith("stand-in models, not real ones; replayed: not live.") and "Demo: invented corpus, scripted models" in page
            # The invented pages open as copies on this site, not at the recording machine's address.
            assert "127.0.0.1" not in page and "demo-corpus/" in page
        else:
            assert "Claude Opus 5.5" in band and "stand-in" not in band


def test_pages_that_quote_wikipedia_give_its_licence(site):
    quoting = 0
    for name, html in pages(site).items():
        passages = embedded(html)
        wiki = [p for p in passages.values() if "wikipedia.org" in p["url"]]
        if wiki or ("wikipedia.org/wiki/" in html and name.startswith("runs/") and "/plan/" not in name):
            quoting += 1
            assert f'href="{CC_BY_SA}"' in html and "Wikipedia contributors" in html, name
        for p in wiki:
            assert p["licence"] == {"name": "CC BY-SA 4.0", "url": CC_BY_SA, "authors": "Wikipedia contributors", "authors_url": p["url"] + "?action=history"}
    assert quoting >= 2


def test_the_margin_carries_the_passages_the_app_would_serve(site):
    for spec in MANIFEST["replays"]:
        if not spec["file"].endswith(".json"):
            continue
        data = load(DATA / spec["file"])
        if data["run"]["settings"].get("mode") == "demo":
            continue  # its addresses are moved to the copies on this site
        snap = SnapshotStore([data])
        html = (site / "runs" / data["run"]["id"] / "index.html").read_text(encoding="utf-8")
        passages = embedded(html)
        marks = {m for m in re.findall(r'data-passage="(\d+)"', html)}
        assert marks and marks == set(passages)
        for pid, body in passages.items():
            expected = passage_body(int(pid), snap.passages([int(pid)])[int(pid)])
            assert {k: v for k, v in body.items() if k != "licence"} == expected


def test_controls_are_shown_as_recorded_and_disabled(site):
    for name, html in pages(site).items():
        if not name.startswith("runs/") or "data-replay" not in html:
            continue
        assert " action=" not in html, name  # nothing posts anywhere
        if "/plan/" in name:
            assert '<fieldset class="frozen" disabled>' in html and 'contenteditable="false"' in html
            assert 'In the replay this is not live; <a href="https://github.com/gb369rtl/deep-research#quick-start">run it yourself</a>' in html
            assert re.search(r'id="cap" type="number"[^>]*value="[\d.]+"', html)  # the spend cap as it was set


def test_the_data_is_small_and_holds_no_keys():
    total = sum(p.stat().st_size for p in DATA.rglob("*") if p.is_file())
    assert total < 10 * 1024 * 1024
    for p in DATA.rglob("*"):
        if p.is_file():
            text = p.read_text(encoding="utf-8")
            assert not re.search(r"sk-ant-|sk-[A-Za-z0-9]{20,}|API_KEY=\S|budget-gate|Bearer ", text), p.name


def test_the_checker_finds_broken_links_and_absolute_paths(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "index.html").write_text('<a href="a/">ok</a> <a href="missing.html">x</a> <link href="/static/x.css"> <a href="#top">t</a> <p id="here"></p> <a href="#here">h</a>')
    (tmp_path / "a" / "index.html").write_text('<a href="../index.html#here">back</a> <a href="https://example.org/">out</a>')
    assert check_site(tmp_path) == [
        "index.html: missing.html does not resolve",
        "index.html: absolute path /static/x.css",
        "index.html: #top names no element on its page",
    ]


def test_the_command_builds_and_refuses_to_empty_another_folder(tmp_path, capsys):
    assert cli.main(["replay", "--data", str(DATA), "--out", str(tmp_path / "_site")]) == 0
    assert "pages and" in capsys.readouterr().err
    other = tmp_path / "notes"
    other.mkdir()
    (other / "keep.txt").write_text("mine")
    assert cli.main(["replay", "--data", str(DATA), "--out", str(other)]) == 2
    assert (other / "keep.txt").read_text() == "mine"


def front_door(site: Path) -> str:
    html = (site / "index.html").read_text(encoding="utf-8")
    return re.search(r'<nav class="front-door".*?</nav>', html, re.S).group(0)


def test_the_landing_page_puts_try_it_live_first_once_deployed(tmp_path):
    live = tmp_path / "live.json"
    live.write_text(json.dumps({"url": "https://deep-research.example.org/"}))
    out = tmp_path / "_site"
    build(DATA, out, live)
    door = front_door(out)
    first = re.findall(r'<a class="act[^"]*" href="([^"]+)">([^<]+)</a>', door)
    assert first[0] == ("https://deep-research.example.org/", "Try it live")
    assert [label for _, label in first] == ["Try it live", "See a recorded run", "Run it yourself"]
    assert "being deployed" not in door and check_site(out) == []


def test_the_committed_live_json_names_the_hosted_app():
    url = json.loads((DATA.parent / "live.json").read_text())["url"]
    assert url == "https://deep-research.geetam.dev/"


def test_the_landing_page_says_the_live_version_is_being_deployed_until_it_is(tmp_path):
    none_yet = tmp_path / "none-yet.json"
    none_yet.write_text(json.dumps({"url": ""}))
    out = tmp_path / "_site"
    build(DATA, out, none_yet)
    door = front_door(out)
    first = re.findall(r'<a class="act[^"]*" href="([^"]+)">([^<]+)</a>', door)
    assert first[0] == ("#run-it", "Live version: being deployed")  # points to Run it yourself
    assert [label for _, label in first][1:] == ["See a recorded run", "Run it yourself"]
    assert check_site(out) == []  # #run-it and the recorded run resolve
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"url": "http://deep-research.example.org/"}))
    with pytest.raises(ValueError, match="https"):
        build(DATA, tmp_path / "_other", bad)


def test_every_page_has_a_content_security_policy_and_no_third_party_script(site):
    for name, html in pages(site).items():
        assert '<meta http-equiv="Content-Security-Policy"' in html, name
        assert "script-src 'self'" in html or "default-src 'none'" in html, name
        for src in re.findall(r'<script[^>]*\bsrc="([^"]+)"', html):
            assert not re.match(r"(https?:)?//", src), (name, src)


def check_door(site: Path) -> str:
    html = (site / "index.html").read_text(encoding="utf-8")
    return re.search(r'<section class="also-door" id="check-door".*?</section>', html, re.S).group(0)


def test_check_my_draft_is_a_live_entry_point_once_deployed(tmp_path):
    live = tmp_path / "live.json"
    live.write_text(json.dumps({"url": "https://deep-research.example.org/"}))
    out = tmp_path / "_site"
    build(DATA, out, live)
    door = check_door(out)
    assert '<a class="act" href="https://deep-research.example.org/check">Check my draft</a>' in door
    assert "deep-research check" in door  # the command line, for a draft on your own machine
    assert check_site(out) == []


def test_check_my_draft_before_deploy_points_to_a_recorded_check(tmp_path):
    none_yet = tmp_path / "none-yet.json"
    none_yet.write_text(json.dumps({"url": ""}))
    out = tmp_path / "_site"
    build(DATA, out, none_yet)
    door = check_door(out)
    assert "being deployed" in door and 'href="checks/' in door
    assert check_site(out) == []


def test_a_recorded_check_replays_with_its_downloads(site):
    pages_ = sorted((site / "checks").glob("*/index.html"))
    assert pages_, "the replay has a recorded draft check"
    html = pages_[0].read_text(encoding="utf-8")
    assert "Recorded check" in html and "replayed: not live" in html and "word match" in html.lower()
    assert 'id="check-data"' in html and 'src="../../static/check.js"' in html
    folder = pages_[0].parent
    for name in ("check.json", "check.csv", "check.md", "check.html"):
        assert (folder / name).is_file(), name
    offline = (folder / "check.html").read_text(encoding="utf-8")
    assert "replayed: not live" in offline and "<style>" in offline


def test_the_landing_page_shows_how_to_use_it_with_your_own_ai_tool(site):
    html = (site / "index.html").read_text(encoding="utf-8")
    door = re.search(r'<section class="also-door" id="own-tool".*?</section>', html, re.S).group(0)
    assert "/plugin marketplace add gb369rtl/deep-research" in door and "/plugin install deep-research@deep-research" in door
    assert "deep-research-mcp" in door and "[mcp_servers.deep-research]" in door and '"mcpServers"' in door
    assert "store_page" in door and "check_claim" in door and "no API key" in door
    assert 'href="https://github.com/gb369rtl/deep-research#use-it-with-your-own-ai-tool"' in door
    # Beyond the agents' tools: the research itself on a model you host, and a report kept true from cron.
    assert "export DEEP_RESEARCH_MODEL=local:qwen3:8b" in door and "no key and no API cost" in door and 'href="https://github.com/gb369rtl/deep-research#run-it-on-a-model-you-host"' in door
    assert "deep-research recheck --from run.json" in door and "deep-research watch" in door
