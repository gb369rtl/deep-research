from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
import uuid

import pytest
from web import LONG, Site, article, tiny_pdf


def _docker_ok() -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True, timeout=30).returncode == 0


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# DEEP_RESEARCH_TEST_STORE=sqlite runs every test on the SQLite store (a file per test session) instead of PostgreSQL.
SQLITE = os.environ.get("DEEP_RESEARCH_TEST_STORE", "").lower() == "sqlite"


@pytest.fixture(scope="session")
def pg_dsn(tmp_path_factory):
    """A throwaway PostgreSQL in Docker, or the one named in DEEP_RESEARCH_TEST_DSN (or a SQLite file, with DEEP_RESEARCH_TEST_STORE=sqlite)."""
    if SQLITE:
        yield f"sqlite:///{tmp_path_factory.mktemp('sqlite') / 'research.db'}"
        return
    if os.environ.get("DEEP_RESEARCH_TEST_DSN"):
        yield os.environ["DEEP_RESEARCH_TEST_DSN"]
        return
    if not _docker_ok():
        pytest.skip("needs Docker (or DEEP_RESEARCH_TEST_DSN) for PostgreSQL")
    import psycopg

    port = _free_port()
    name = f"dr-test-pg-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-e", "POSTGRES_PASSWORD=test", "-e", "POSTGRES_DB=research",
         "-p", f"127.0.0.1:{port}:5432", "postgres:19-alpine"],
        check=True, capture_output=True, timeout=300,
    )
    dsn = f"postgresql://postgres:test@127.0.0.1:{port}/research"
    try:
        for _ in range(60):
            try:
                with psycopg.connect(dsn, connect_timeout=2):
                    break
            except psycopg.OperationalError:
                time.sleep(1)
        else:
            pytest.fail("PostgreSQL did not start")
        yield dsn
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


@pytest.fixture
def store(pg_dsn):
    """A store on a fresh schema-less database state: tables are emptied between tests."""
    import psycopg

    from deep_research.store import Store, open_store

    if SQLITE:
        s = open_store(pg_dsn)
        s.clear()
        return s
    s = Store(pg_dsn)
    with psycopg.connect(pg_dsn, autocommit=True) as db:
        db.execute("truncate checks, events, claims, findings, run_pages, passages, pages, runs restart identity cascade")
    return s


@pytest.fixture(scope="session")
def sites():
    """Site A obeys a normal robots.txt; site B's robots.txt errors (crawling disallowed); site C has none."""
    a = Site(
        {
            "/robots.txt": (200, "text/plain", b"User-agent: *\nDisallow: /private\nAllow: /private/ok\n"),
            "/survey": (200, "text/html", article("Annual survey of the northern population", [LONG * 8, LONG * 6, "Short closing note on method and the twelve sites."], published="2025-03-10", modified="2026-01-05")),
            "/private/secret": (200, "text/html", article("Private", [LONG * 3])),
            "/private/ok": (200, "text/html", article("Allowed exception", [LONG * 3])),
            "/login": (200, "text/html", b'<html><body><form><input type="password" name="p"></form><p>Please log in to continue.</p></body></html>'),
            "/members": (403, "text/html", b"Forbidden"),
            "/paid": (402, "text/html", b"Payment required"),
            "/report.pdf": (200, "application/pdf", tiny_pdf("Population survey report: counts rose eleven percent between the two most recent spring surveys at all twelve sites.")),
            "/image.png": (200, "image/png", b"\x89PNG\r\n\x1a\n" + b"0" * 100),
            "/big": (200, "text/html", b"<p>" + b"x" * 300_000 + b"</p>"),
        }
    )
    b = Site({"/robots.txt": (503, "text/plain", b"down"), "/page": (200, "text/html", article("B", [LONG * 3]))})
    c = Site({"/page": (200, "text/html", article("C page", [LONG * 3]))})
    yield {"a": a, "b": b, "c": c}
    for s in (a, b, c):
        s.close()
