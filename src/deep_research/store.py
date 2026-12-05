"""The store: PostgreSQL holds every page read, its passages, the findings, the claims and the verdicts.

Writes are idempotent where LangGraph may repeat them: a node re-runs from its
start after a retry, so saving the same page twice must not create a second copy.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import psycopg
from psycopg.rows import dict_row

from .fetch.fetcher import FetchResult
from .fetch.passages import split_passages

SCHEMA = """
create table if not exists runs (
    id           text primary key,
    question     text not null,
    tier         text,
    plan         jsonb,
    settings     jsonb,
    status       text not null,
    report       jsonb,
    usage        jsonb,
    cost_usd     double precision,
    error        text,
    started_at   timestamptz not null default now(),
    finished_at  timestamptz
);
alter table runs add column if not exists options jsonb;

create table if not exists pages (
    id             bigserial primary key,
    url            text not null,
    final_url      text not null,
    status         text not null,
    content_type   text,
    title          text,
    text           text,
    text_hash      text,
    published_date text,
    modified_date  text,
    error          text,
    fetched_at     timestamptz not null default now()
);
create unique index if not exists pages_url_hash on pages (url, coalesce(text_hash, status));
alter table pages add column if not exists source_type text;
alter table pages add column if not exists source_reason text;
alter table pages add column if not exists canonical_url text;
create table if not exists passages (
    id          bigserial primary key,
    page_id     bigint not null references pages(id),
    ord         integer not null,
    start_char  integer not null,
    end_char    integer not null,
    text        text not null,
    unique (page_id, ord)
);
create table if not exists run_pages (
    run_id   text not null references runs(id),
    page_id  bigint not null references pages(id),
    searcher text,
    query    text,
    primary key (run_id, page_id)
);
create table if not exists findings (
    id           bigserial primary key,
    run_id       text not null references runs(id),
    sub_question text not null,
    claim        text not null,
    passage_ids  bigint[] not null,
    searcher     text
);
create table if not exists claims (
    id           bigserial primary key,
    run_id       text not null references runs(id),
    section      text not null,
    ord          integer not null,
    round        integer not null,
    sentence     text not null,
    claim        text not null,
    passage_ids  bigint[] not null,
    verdict      text,
    quote        text,
    reason       text,
    judge        text
);
create table if not exists events (
    seq     bigserial primary key,
    run_id  text not null,
    kind    text not null,
    data    jsonb,
    at      timestamptz not null default now()
);
create table if not exists checks (
    id          text primary key,
    name        text,
    status      text not null,
    data        jsonb,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now()
);
"""


FINISHED = ("done", "failed", "stopped")


@dataclass(frozen=True)
class StoredPage:
    id: int
    url: str
    status: str
    title: str
    passage_ids: list[int]


class Store:
    def __init__(self, dsn: str):
        self.dsn = dsn
        with self._conn() as db:
            db.execute(SCHEMA)

    def _conn(self) -> psycopg.Connection:
        # Times are shown and exported as UTC, whatever the server's own time zone is.
        return psycopg.connect(self.dsn, row_factory=dict_row, autocommit=True, options="-c TimeZone=UTC")

    def ping(self) -> bool:
        """True when the database answers; the health check uses it."""
        try:
            with psycopg.connect(self.dsn, autocommit=True, connect_timeout=3) as db:
                db.execute("select 1")
            return True
        except psycopg.Error:
            return False

    # runs ---------------------------------------------------------------
    def create_run(self, run_id: str, question: str, settings: dict[str, Any]) -> None:
        with self._conn() as db:
            db.execute(
                "insert into runs (id, question, settings, status) values (%s, %s, %s, 'planning') on conflict (id) do nothing",
                (run_id, question, json.dumps(settings)),
            )

    def update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols, vals = [], []
        for k, v in fields.items():
            cols.append(f"{k} = %s")
            vals.append(json.dumps(v) if k in ("plan", "settings", "report", "usage", "options") else v)
        if fields.get("status") in FINISHED:
            cols.append("finished_at = now()")
        # A stopped run stays stopped: a step that was already under way cannot move it on.
        guard = " and status <> 'stopped'" if "status" in fields else ""
        with self._conn() as db:
            db.execute(f"update runs set {', '.join(cols)} where id = %s{guard}", (*vals, run_id))

    def stop_run(self, run_id: str, *, usage: dict[str, Any] | None = None, cost_usd: float | None = None) -> bool:
        """Mark a run stopped, with what it cost so far, unless it already finished. True if it changed."""
        with self._conn() as db:
            row = db.execute(
                """
                update runs set status = 'stopped', finished_at = now(),
                       usage = coalesce(%s::jsonb, usage), cost_usd = coalesce(%s, cost_usd)
                where id = %s and status not in ('done', 'failed', 'stopped') returning id
                """,
                (json.dumps(usage) if usage else None, cost_usd, run_id),
            ).fetchone()
        return row is not None

    def unfinished_runs(self) -> list[dict[str, Any]]:
        with self._conn() as db:
            return db.execute("select id, status from runs where status not in ('done', 'failed', 'stopped') order by started_at").fetchall()

    def run(self, run_id: str) -> dict[str, Any] | None:
        with self._conn() as db:
            return db.execute("select * from runs where id = %s", (run_id,)).fetchone()

    def runs(self, limit: int = 100) -> list[dict[str, Any]]:
        """The newest runs first, each with the number of pages it read and could store (its sources)."""
        with self._conn() as db:
            return db.execute(
                """
                select r.id, r.question, r.status, r.cost_usd, r.started_at, r.finished_at,
                       coalesce(r.settings->>'mode', '') as mode,
                       (select count(*) from run_pages rp join pages g on g.id = rp.page_id
                        where rp.run_id = r.id and g.status = 'ok') as sources
                from runs r order by r.started_at desc limit %s
                """,
                (limit,),
            ).fetchall()

    def recorded_costs(self, models: dict[str, str], limit: int = 20) -> list[tuple[float, int]]:
        """(cost, searchers) of the latest finished real runs that used exactly these models, for the estimate."""
        with self._conn() as db:
            rows = db.execute(
                """
                select cost_usd, jsonb_array_length(coalesce(report->'searchers', '[]'::jsonb)) as searchers
                from runs where status = 'done' and cost_usd is not null and settings->>'mode' = 'live'
                  and settings->'models' = %s::jsonb
                order by finished_at desc limit %s
                """,
                (json.dumps(models), limit),
            ).fetchall()
        return [(r["cost_usd"], r["searchers"]) for r in rows]

    def count_runs(self) -> int:
        with self._conn() as db:
            return db.execute("select count(*) as n from runs").fetchone()["n"]

    # pages and passages -------------------------------------------------
    def save_page(self, result: FetchResult, *, run_id: str | None = None, searcher: str = "", query: str = "") -> StoredPage:
        """Store a fetched page and its passages once; later calls with the same text return the stored copy."""
        with self._conn() as db, db.transaction():
            row = db.execute(
                """
                insert into pages (url, final_url, status, content_type, title, text, text_hash, published_date, modified_date, error, source_type, source_reason, canonical_url)
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                on conflict (url, coalesce(text_hash, status)) do update set
                    source_type = coalesce(pages.source_type, excluded.source_type),
                    source_reason = coalesce(pages.source_reason, excluded.source_reason)
                returning id, (xmax = 0) as inserted
                """,
                (
                    result.url, result.final_url, result.status, result.content_type, result.title,
                    result.text if result.ok else None, result.text_hash if result.ok else None,
                    result.published, result.modified, result.error,
                    result.source_type or None, result.source_reason or None, result.canonical,
                ),
            ).fetchone()
            page_id = row["id"]
            if row["inserted"] and result.ok:
                for p in split_passages(result.text):
                    db.execute(
                        "insert into passages (page_id, ord, start_char, end_char, text) values (%s, %s, %s, %s, %s) on conflict do nothing",
                        (page_id, p.order, p.start, p.end, p.text),
                    )
            if run_id:
                db.execute(
                    "insert into run_pages (run_id, page_id, searcher, query) values (%s, %s, %s, %s) on conflict do nothing",
                    (run_id, page_id, searcher, query),
                )
            ids = [r["id"] for r in db.execute("select id from passages where page_id = %s order by ord", (page_id,)).fetchall()]
        return StoredPage(page_id, result.url, result.status, result.title, ids)

    def passages(self, ids: Iterable[int]) -> dict[int, dict[str, Any]]:
        ids = list(dict.fromkeys(int(i) for i in ids))
        if not ids:
            return {}
        with self._conn() as db:
            rows = db.execute(
                """
                select p.id, p.page_id, p.ord, p.start_char, p.end_char, p.text,
                       g.url, g.final_url, g.title, g.fetched_at, g.published_date, g.modified_date, g.source_type, g.source_reason, g.canonical_url, g.text_hash
                from passages p join pages g on g.id = p.page_id
                where p.id = any(%s)
                """,
                (ids,),
            ).fetchall()
        return {r["id"]: r for r in rows}

    def all_passages(self, limit: int = 20_000) -> dict[int, dict[str, Any]]:
        """Every stored passage (id, page and text), for building calibration pairs."""
        with self._conn() as db:
            rows = db.execute("select id, page_id, text from passages order by id limit %s", (limit,)).fetchall()
        return {r["id"]: r for r in rows}

    def listed_pages(self, page_ids: Iterable[int]) -> list[dict[str, Any]]:
        """Stored pages with their text and their passages' texts in order, in the order of `page_ids`."""
        ids = list(dict.fromkeys(int(i) for i in page_ids))
        if not ids:
            return []
        with self._conn() as db:
            rows = {r["id"]: r for r in db.execute(
                "select id, url, final_url, content_type, title, text, published_date, modified_date, source_type, source_reason from pages where id = any(%s) and status = 'ok'",
                (ids,),
            ).fetchall()}
            for r in rows.values():
                r["passages"] = [p["text"] for p in db.execute("select text from passages where page_id = %s order by ord", (r["id"],)).fetchall()]
        return [rows[i] for i in ids if i in rows]

    def run_page_texts(self, run_id: str) -> list[dict[str, Any]]:
        """The pages a run read and stored, with their text, dates and canonical address, in the order they were first stored."""
        with self._conn() as db:
            return db.execute(
                """
                select g.id, g.url, g.final_url, g.title, g.text, g.text_hash, g.published_date, g.canonical_url, g.fetched_at
                from run_pages r join pages g on g.id = r.page_id where r.run_id = %s and g.status = 'ok' order by g.id
                """,
                (run_id,),
            ).fetchall()

    def link_page(self, run_id: str, page_id: int, *, searcher: str = "", query: str = "") -> None:
        """Count a page already stored (an uploaded file) as one the run read."""
        with self._conn() as db:
            db.execute(
                "insert into run_pages (run_id, page_id, searcher, query) values (%s, %s, %s, %s) on conflict do nothing",
                (run_id, page_id, searcher, query),
            )

    def passages_of_page(self, page_id: int) -> list[int]:
        with self._conn() as db:
            return [r["id"] for r in db.execute("select id from passages where page_id = %s order by ord", (page_id,)).fetchall()]

    def run_passage_ids(self, run_id: str) -> set[int]:
        with self._conn() as db:
            rows = db.execute(
                "select p.id from passages p join run_pages r on r.page_id = p.page_id where r.run_id = %s", (run_id,)
            ).fetchall()
        return {r["id"] for r in rows}

    def run_pages(self, run_id: str) -> list[dict[str, Any]]:
        with self._conn() as db:
            return db.execute(
                """
                select g.id, g.url, g.final_url, g.title, g.status, g.fetched_at, g.published_date, g.modified_date, g.source_type, g.source_reason, g.text_hash,
                       r.searcher, r.query
                from run_pages r join pages g on g.id = r.page_id where r.run_id = %s order by g.id
                """,
                (run_id,),
            ).fetchall()

    # findings, claims, events -------------------------------------------
    def add_findings(self, run_id: str, sub_question: str, searcher: str, findings: list[dict[str, Any]]) -> None:
        with self._conn() as db:
            for f in findings:
                db.execute(
                    "insert into findings (run_id, sub_question, claim, passage_ids, searcher) values (%s, %s, %s, %s, %s)",
                    (run_id, sub_question, f["claim"], [int(i) for i in f["passage_ids"]], searcher),
                )

    def findings(self, run_id: str) -> list[dict[str, Any]]:
        with self._conn() as db:
            return db.execute("select * from findings where run_id = %s order by id", (run_id,)).fetchall()

    def add_claim(self, run_id: str, **row: Any) -> int:
        with self._conn() as db:
            return db.execute(
                """
                insert into claims (run_id, section, ord, round, sentence, claim, passage_ids, verdict, quote, reason, judge)
                values (%(run_id)s, %(section)s, %(ord)s, %(round)s, %(sentence)s, %(claim)s, %(passage_ids)s, %(verdict)s, %(quote)s, %(reason)s, %(judge)s)
                returning id
                """,
                {"run_id": run_id, "verdict": None, "quote": None, "reason": None, "judge": None, **row},
            ).fetchone()["id"]

    def claims(self, run_id: str) -> list[dict[str, Any]]:
        with self._conn() as db:
            return db.execute("select * from claims where run_id = %s order by round, section, ord", (run_id,)).fetchall()

    def event(self, run_id: str, kind: str, data: dict[str, Any]) -> None:
        with self._conn() as db:
            db.execute("insert into events (run_id, kind, data) values (%s, %s, %s)", (run_id, kind, json.dumps(data, default=str)))

    def events(self, run_id: str, after: int = 0) -> list[dict[str, Any]]:
        with self._conn() as db:
            return db.execute("select * from events where run_id = %s and seq > %s order by seq", (run_id, after)).fetchall()

    # draft checks ("Check my draft") ---------------------------------------
    def save_check(self, check_id: str, status: str, data: dict[str, Any], *, name: str = "") -> None:
        with self._conn() as db:
            db.execute(
                """
                insert into checks (id, name, status, data) values (%s, %s, %s, %s)
                on conflict (id) do update set status = excluded.status, data = excluded.data, updated_at = now()
                """,
                (check_id, name, status, json.dumps(data, default=str)),
            )

    def check(self, check_id: str) -> dict[str, Any] | None:
        with self._conn() as db:
            return db.execute("select * from checks where id = %s", (check_id,)).fetchone()

    def checks(self, limit: int = 100) -> list[dict[str, Any]]:
        """The newest draft checks first, with their summaries (not their whole results)."""
        with self._conn() as db:
            return db.execute(
                "select id, name, status, created_at, data->'summary' as summary, data->'draft'->>'title' as title, data->>'method' as method "
                "from checks order by created_at desc limit %s",
                (limit,),
            ).fetchall()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def open_store(dsn: str):
    """The store `dsn` names: `sqlite:///path/to/file.db` (or `sqlite:///:memory:`) for SQLite, anything else for PostgreSQL."""
    if dsn.startswith("sqlite://"):
        from .sqlite_store import SqliteStore

        return SqliteStore(dsn.removeprefix("sqlite://").removeprefix("/") or ":memory:")
    return Store(dsn)
