"""The store on SQLite: the same methods as `store.Store`, for a server without PostgreSQL.

Two uses:

- **Self-hosting without PostgreSQL:** `DEEP_RESEARCH_DSN=sqlite:///path/to/research.db`
  keeps every run in one file.
- **The hosted version (`PUBLIC_MODE=1`):** each visitor's session gets its own
  store in memory (`SqliteStore(":memory:")`). Nothing is written to disk, one
  session cannot reach another's rows because they are in different databases,
  and closing the store when the session ends deletes everything in it.

One connection per store, shared by the run's threads under a lock, so the
parallel searchers can write at once. Rows come back as PostgreSQL returns
them: JSON columns as Python values, times as aware UTC datetimes, passage id
lists as lists of ints.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from .fetch.fetcher import FetchResult
from .fetch.passages import split_passages
from .store import FINISHED, StoredPage

SCHEMA = """
create table if not exists runs (
    id           text primary key,
    question     text not null,
    tier         text,
    plan         text,
    settings     text,
    status       text not null,
    report       text,
    usage        text,
    cost_usd     real,
    error        text,
    started_at   text not null,
    finished_at  text,
    options      text
);
create table if not exists pages (
    id             integer primary key autoincrement,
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
    fetched_at     text not null,
    source_type    text,
    source_reason  text,
    canonical_url  text
);
create unique index if not exists pages_url_hash on pages (url, coalesce(text_hash, status));
create table if not exists passages (
    id          integer primary key autoincrement,
    page_id     integer not null references pages(id),
    ord         integer not null,
    start_char  integer not null,
    end_char    integer not null,
    text        text not null,
    unique (page_id, ord)
);
create table if not exists run_pages (
    run_id   text not null references runs(id),
    page_id  integer not null references pages(id),
    searcher text,
    query    text,
    primary key (run_id, page_id)
);
create table if not exists findings (
    id           integer primary key autoincrement,
    run_id       text not null references runs(id),
    sub_question text not null,
    claim        text not null,
    passage_ids  text not null,
    searcher     text
);
create table if not exists claims (
    id           integer primary key autoincrement,
    run_id       text not null references runs(id),
    section      text not null,
    ord          integer not null,
    round        integer not null,
    sentence     text not null,
    claim        text not null,
    passage_ids  text not null,
    verdict      text,
    quote        text,
    reason       text,
    judge        text
);
create table if not exists events (
    seq     integer primary key autoincrement,
    run_id  text not null,
    kind    text not null,
    data    text,
    at      text not null
);
create index if not exists events_run on events (run_id, seq);
create table if not exists checks (
    id          text primary key,
    name        text,
    status      text not null,
    data        text,
    created_at  text not null,
    updated_at  text not null
);
"""

TABLES = ("checks", "events", "claims", "findings", "run_pages", "passages", "pages", "runs")
_JSON = {"plan", "settings", "report", "usage", "options", "data", "passage_ids"}
_TIMES = {"started_at", "finished_at", "fetched_at", "at", "created_at", "updated_at"}
_CHUNK = 500  # ids per `in (...)` query


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _value(key: str, value: Any) -> Any:
    if value is None:
        return None
    if key in _JSON:
        return json.loads(value)
    if key in _TIMES:
        return datetime.fromisoformat(value)
    return value


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: _value(k, row[k]) for k in row.keys()}


def _chunks(ids: list[int]) -> Iterable[list[int]]:
    for i in range(0, len(ids), _CHUNK):
        yield ids[i:i + _CHUNK]


def _marks(n: int) -> str:
    return ", ".join("?" * n)


class SqliteStore:
    """`path` is a file, or ":memory:" for a store that lives and dies with this object."""

    def __init__(self, path: str = ":memory:"):
        self.path = path
        self.dsn = f"sqlite:///{path}"
        self.closed = False
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            if path != ":memory:":
                self._db.execute("pragma journal_mode = wal")
            self._db.execute("pragma foreign_keys = on")
            self._db.executescript(SCHEMA)

    # plumbing -----------------------------------------------------------
    def _all(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [_row(r) for r in self._db.execute(sql, tuple(params)).fetchall()]  # type: ignore[misc]

    def _one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        with self._lock:
            return _row(self._db.execute(sql, tuple(params)).fetchone())

    def _exec(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, tuple(params))

    def close(self) -> None:
        """Close the database; a store in memory is gone with everything in it."""
        with self._lock:
            if not self.closed:
                self._db.close()
                self.closed = True

    def dump(self) -> str:
        """Every row as SQL text, for tests that check what was written."""
        with self._lock:
            return "\n".join(self._db.iterdump())

    def clear(self) -> None:
        """Empty every table (the tests use it between cases)."""
        with self._lock:
            for table in TABLES:
                self._db.execute(f"delete from {table}")  # noqa: S608 - fixed table names
            self._db.execute("delete from sqlite_sequence")

    def ping(self) -> bool:
        try:
            self._one("select 1 as ok")
            return True
        except sqlite3.Error:
            return False

    # runs ---------------------------------------------------------------
    def create_run(self, run_id: str, question: str, settings: dict[str, Any]) -> None:
        self._exec(
            "insert into runs (id, question, settings, status, started_at) values (?, ?, ?, 'planning', ?) on conflict (id) do nothing",
            (run_id, question, json.dumps(settings), now()),
        )

    def update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols, vals = [], []
        for k, v in fields.items():
            cols.append(f"{k} = ?")
            vals.append(json.dumps(v) if k in _JSON else v)
        if fields.get("status") in FINISHED:
            cols.append("finished_at = ?")
            vals.append(now())
        # A stopped run stays stopped: a step that was already under way cannot move it on.
        guard = " and status <> 'stopped'" if "status" in fields else ""
        self._exec(f"update runs set {', '.join(cols)} where id = ?{guard}", (*vals, run_id))  # noqa: S608 - column names from the code

    def stop_run(self, run_id: str, *, usage: dict[str, Any] | None = None, cost_usd: float | None = None) -> bool:
        cur = self._exec(
            """
            update runs set status = 'stopped', finished_at = ?, usage = coalesce(?, usage), cost_usd = coalesce(?, cost_usd)
            where id = ? and status not in ('done', 'failed', 'stopped')
            """,
            (now(), json.dumps(usage) if usage else None, cost_usd, run_id),
        )
        return cur.rowcount > 0

    def unfinished_runs(self) -> list[dict[str, Any]]:
        return self._all("select id, status from runs where status not in ('done', 'failed', 'stopped') order by started_at")

    def run(self, run_id: str) -> dict[str, Any] | None:
        return self._one("select * from runs where id = ?", (run_id,))

    def runs(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._all(
            """
            select r.id, r.question, r.status, r.cost_usd, r.started_at, r.finished_at,
                   coalesce(json_extract(r.settings, '$.mode'), '') as mode,
                   (select count(*) from run_pages rp join pages g on g.id = rp.page_id
                    where rp.run_id = r.id and g.status = 'ok') as sources
            from runs r order by r.started_at desc limit ?
            """,
            (limit,),
        )

    def recorded_costs(self, models: dict[str, str], limit: int = 20) -> list[tuple[float, int]]:
        rows = self._all(
            "select cost_usd, settings, report from runs where status = 'done' and cost_usd is not null order by finished_at desc",
        )
        out = []
        for r in rows:
            settings = r["settings"] or {}
            if settings.get("mode") == "live" and settings.get("models") == models:
                out.append((r["cost_usd"], len((r["report"] or {}).get("searchers") or [])))
        return out[:limit]

    def count_runs(self) -> int:
        return self._one("select count(*) as n from runs")["n"]  # type: ignore[index]

    # pages and passages -------------------------------------------------
    def save_page(self, result: FetchResult, *, run_id: str | None = None, searcher: str = "", query: str = "") -> StoredPage:
        """Store a fetched page and its passages once; later calls with the same text return the stored copy."""
        text_hash = result.text_hash if result.ok else None
        with self._lock:
            self._db.execute("begin immediate")
            try:
                row = self._db.execute(
                    "select id from pages where url = ? and coalesce(text_hash, status) = coalesce(?, ?)",
                    (result.url, text_hash, result.status),
                ).fetchone()
                if row is not None:
                    page_id = row["id"]
                    self._db.execute(
                        "update pages set source_type = coalesce(source_type, ?), source_reason = coalesce(source_reason, ?) where id = ?",
                        (result.source_type or None, result.source_reason or None, page_id),
                    )
                else:
                    page_id = self._db.execute(
                        """
                        insert into pages (url, final_url, status, content_type, title, text, text_hash, published_date, modified_date,
                                           error, fetched_at, source_type, source_reason, canonical_url)
                        values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            result.url, result.final_url, result.status, result.content_type, result.title,
                            result.text if result.ok else None, text_hash, result.published, result.modified, result.error, now(),
                            result.source_type or None, result.source_reason or None, result.canonical,
                        ),
                    ).lastrowid
                    if result.ok:
                        self._db.executemany(
                            "insert or ignore into passages (page_id, ord, start_char, end_char, text) values (?, ?, ?, ?, ?)",
                            [(page_id, p.order, p.start, p.end, p.text) for p in split_passages(result.text)],
                        )
                if run_id:
                    self._db.execute(
                        "insert or ignore into run_pages (run_id, page_id, searcher, query) values (?, ?, ?, ?)",
                        (run_id, page_id, searcher, query),
                    )
                ids = [r["id"] for r in self._db.execute("select id from passages where page_id = ? order by ord", (page_id,)).fetchall()]
                self._db.execute("commit")
            except BaseException:
                self._db.execute("rollback")
                raise
        return StoredPage(int(page_id), result.url, result.status, result.title, ids)  # type: ignore[arg-type]

    def passages(self, ids: Iterable[int]) -> dict[int, dict[str, Any]]:
        wanted = list(dict.fromkeys(int(i) for i in ids))
        out: dict[int, dict[str, Any]] = {}
        for chunk in _chunks(wanted):
            for r in self._all(
                f"""
                select p.id, p.page_id, p.ord, p.start_char, p.end_char, p.text,
                       g.url, g.final_url, g.title, g.fetched_at, g.published_date, g.modified_date, g.source_type, g.source_reason, g.canonical_url, g.text_hash
                from passages p join pages g on g.id = p.page_id
                where p.id in ({_marks(len(chunk))})
                """,  # noqa: S608 - placeholders only
                chunk,
            ):
                out[r["id"]] = r
        return out

    def all_passages(self, limit: int = 20_000) -> dict[int, dict[str, Any]]:
        return {r["id"]: r for r in self._all("select id, page_id, text from passages order by id limit ?", (limit,))}

    def listed_pages(self, page_ids: Iterable[int]) -> list[dict[str, Any]]:
        ids = list(dict.fromkeys(int(i) for i in page_ids))
        if not ids:
            return []
        rows = {
            r["id"]: r
            for r in self._all(
                f"""
                select id, url, final_url, content_type, title, text, published_date, modified_date, source_type, source_reason
                from pages where id in ({_marks(len(ids))}) and status = 'ok'
                """,  # noqa: S608 - placeholders only
                ids,
            )
        }
        for r in rows.values():
            r["passages"] = [p["text"] for p in self._all("select text from passages where page_id = ? order by ord", (r["id"],))]
        return [rows[i] for i in ids if i in rows]

    def run_page_texts(self, run_id: str) -> list[dict[str, Any]]:
        return self._all(
            """
            select g.id, g.url, g.final_url, g.title, g.text, g.text_hash, g.published_date, g.canonical_url, g.fetched_at
            from run_pages r join pages g on g.id = r.page_id where r.run_id = ? and g.status = 'ok' order by g.id
            """,
            (run_id,),
        )

    def link_page(self, run_id: str, page_id: int, *, searcher: str = "", query: str = "") -> None:
        """Count a page already stored (an uploaded file) as one the run read."""
        self._exec("insert or ignore into run_pages (run_id, page_id, searcher, query) values (?, ?, ?, ?)", (run_id, page_id, searcher, query))

    def passages_of_page(self, page_id: int) -> list[int]:
        return [r["id"] for r in self._all("select id from passages where page_id = ? order by ord", (page_id,))]

    def run_passage_ids(self, run_id: str) -> set[int]:
        rows = self._all("select p.id from passages p join run_pages r on r.page_id = p.page_id where r.run_id = ?", (run_id,))
        return {r["id"] for r in rows}

    def run_pages(self, run_id: str) -> list[dict[str, Any]]:
        return self._all(
            """
            select g.id, g.url, g.final_url, g.title, g.status, g.fetched_at, g.published_date, g.modified_date, g.source_type, g.source_reason, g.text_hash,
                   r.searcher, r.query
            from run_pages r join pages g on g.id = r.page_id where r.run_id = ? order by g.id
            """,
            (run_id,),
        )

    # findings, claims, events -------------------------------------------
    def add_findings(self, run_id: str, sub_question: str, searcher: str, findings: list[dict[str, Any]]) -> None:
        with self._lock:
            self._db.executemany(
                "insert into findings (run_id, sub_question, claim, passage_ids, searcher) values (?, ?, ?, ?, ?)",
                [(run_id, sub_question, f["claim"], json.dumps([int(i) for i in f["passage_ids"]]), searcher) for f in findings],
            )

    def findings(self, run_id: str) -> list[dict[str, Any]]:
        return self._all("select * from findings where run_id = ? order by id", (run_id,))

    def add_claim(self, run_id: str, **row: Any) -> int:
        values = {"run_id": run_id, "verdict": None, "quote": None, "reason": None, "judge": None, **row}
        values["passage_ids"] = json.dumps([int(i) for i in values["passage_ids"]])
        columns = ("run_id", "section", "ord", "round", "sentence", "claim", "passage_ids", "verdict", "quote", "reason", "judge")
        cur = self._exec(
            f"insert into claims ({', '.join(columns)}) values ({_marks(len(columns))})",  # noqa: S608 - fixed column names
            [values[k] for k in columns],
        )
        return int(cur.lastrowid)  # type: ignore[arg-type]

    def claims(self, run_id: str) -> list[dict[str, Any]]:
        return self._all("select * from claims where run_id = ? order by round, section, ord", (run_id,))

    def event(self, run_id: str, kind: str, data: dict[str, Any]) -> None:
        self._exec("insert into events (run_id, kind, data, at) values (?, ?, ?, ?)", (run_id, kind, json.dumps(data, default=str), now()))

    def events(self, run_id: str, after: int = 0) -> list[dict[str, Any]]:
        return self._all("select * from events where run_id = ? and seq > ? order by seq", (run_id, after))

    # draft checks ("Check my draft") ---------------------------------------
    def save_check(self, check_id: str, status: str, data: dict[str, Any], *, name: str = "") -> None:
        stamp = now()
        self._exec(
            """
            insert into checks (id, name, status, data, created_at, updated_at) values (?, ?, ?, ?, ?, ?)
            on conflict (id) do update set status = excluded.status, data = excluded.data, updated_at = excluded.updated_at
            """,
            (check_id, name, status, json.dumps(data, default=str), stamp, stamp),
        )

    def check(self, check_id: str) -> dict[str, Any] | None:
        return self._one("select * from checks where id = ?", (check_id,))

    def checks(self, limit: int = 100) -> list[dict[str, Any]]:
        out = []
        for r in self._all("select id, name, status, created_at, data from checks order by created_at desc limit ?", (limit,)):
            data = r.pop("data") or {}
            out.append({**r, "summary": data.get("summary"), "title": (data.get("draft") or {}).get("title"), "method": data.get("method")})
        return out
