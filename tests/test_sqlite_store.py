"""The SQLite store: the same rows as PostgreSQL, in a file or in memory.

The whole suite also runs on it with DEEP_RESEARCH_TEST_STORE=sqlite (CI does
both); these cases cover what only SQLite has: a store in memory that is gone
when closed, and a file that keeps the runs.
"""

from __future__ import annotations

from datetime import datetime

from deep_research.fetch.fetcher import FetchResult
from deep_research.sqlite_store import SqliteStore
from deep_research.store import Store, open_store

TEXT = ("The survey counted 1,240 nesting pairs in spring 2025, up from 1,117 in 2023. " * 3).strip()


def page(url: str = "https://example.org/a") -> FetchResult:
    return FetchResult(url, url, "ok", "text/html", "A page", TEXT, "2025-04-02", source_type="news", source_reason="a rule")


def test_open_store_reads_the_dsn(tmp_path):
    assert isinstance(open_store("sqlite:///:memory:"), SqliteStore)
    assert isinstance(open_store(f"sqlite:///{tmp_path / 'r.db'}"), SqliteStore)
    assert open_store(f"sqlite:///{tmp_path / 'r.db'}").path == str(tmp_path / "r.db")
    assert Store.__name__ == "Store"  # anything else is PostgreSQL


def test_rows_come_back_as_postgresql_returns_them():
    s = SqliteStore()
    s.create_run("r1", "How many pairs?", {"mode": "live", "models": {"writer": "anthropic:claude-haiku-5-5"}})
    s.update_run("r1", plan=["one", "two"], options={"mode": "mine", "urls": ["https://example.org/a"]}, tier="simple")
    stored = s.save_page(page(), run_id="r1", searcher="your list")
    again = s.save_page(page(), run_id="r1", searcher="searcher-1.1")
    assert stored.id == again.id and stored.passage_ids == again.passage_ids and stored.passage_ids
    s.add_findings("r1", "one", "searcher-1.1", [{"claim": "1,240 pairs.", "passage_ids": stored.passage_ids[:1]}])
    s.event("r1", "fetch", {"url": "https://example.org/a", "status": "ok"})
    run = s.run("r1")
    assert run["plan"] == ["one", "two"] and run["options"]["mode"] == "mine" and isinstance(run["started_at"], datetime)
    assert run["started_at"].tzinfo is not None
    assert s.findings("r1")[0]["passage_ids"] == stored.passage_ids[:1]
    p = s.passages(stored.passage_ids)[stored.passage_ids[0]]
    assert p["url"] == "https://example.org/a" and p["source_type"] == "news" and isinstance(p["fetched_at"], datetime)
    assert s.events("r1")[0]["data"] == {"url": "https://example.org/a", "status": "ok"}
    assert s.runs()[0]["sources"] == 1 and s.runs()[0]["mode"] == "live"
    s.update_run("r1", status="done", cost_usd=0.01, report={"searchers": [{}, {}]})
    assert s.recorded_costs({"writer": "anthropic:claude-haiku-5-5"}) == [(0.01, 2)]
    assert s.stop_run("r1") is False  # already finished


def test_a_store_in_memory_is_gone_once_closed():
    s = SqliteStore()
    s.create_run("r1", "A question only this store holds", {})
    assert "A question only this store holds" in s.dump()
    assert SqliteStore().run("r1") is None  # another store in memory is another database
    s.close()
    assert s.closed and not s.ping()


def test_a_file_keeps_the_runs(tmp_path):
    path = tmp_path / "research.db"
    s = SqliteStore(str(path))
    s.create_run("r1", "Kept?", {})
    s.close()
    assert SqliteStore(str(path)).run("r1")["question"] == "Kept?"
