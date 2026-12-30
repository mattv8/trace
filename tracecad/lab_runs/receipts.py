"""Durable, minimal settlement receipts for offline hosted Lab runs."""

import logging
import sqlite3
import threading
import time
from contextlib import closing, contextmanager

import psycopg

from tracecad.identity.db import audit, connect

from . import rows

_LOG = logging.getLogger(__name__)
_BATCH = 100


@contextmanager
def settling(store, dsn: str | None):
    """A result is published independently of web availability. Settle it even if nobody polls."""
    if dsn is None:
        yield
        return
    stopped = threading.Event()

    def follow():
        while not stopped.is_set():
            try:
                reconcile(store, dsn)
            except OSError as error:
                _LOG.warning("Cannot list Lab receipts: %s", type(error).__name__)
            stopped.wait(2)

    thread = threading.Thread(target=follow, name="lab-receipts", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopped.set()


def open_jobs(dsn: str) -> list[tuple[str, str]]:
    """Snapshot before accepting requests. A later publication may still be between PostgreSQL and SQLite."""
    with connect(dsn) as db:
        return [(row["slug"], row["job_id"]) for row in db.execute(
            """SELECT p.slug, j.job_id FROM job_usage j JOIN projects p ON p.id=j.project_id
               WHERE j.status='running' AND j.job_kind LIKE 'simulation:%'""")]


def recover(store, dsn: str, previous: list[tuple[str, str]]) -> None:
    """Close starts lost before publication and legacy runs. The worker closes every published offline run."""
    from . import ending

    for name, job_id in previous:
        found = rows.read(store, name, "usage=?", (job_id,))
        if found:
            row = found[0]
            if row["on_server"] == rows.OFFLINE or row["state"] in ("waiting", "running"):
                continue
            _settle(dsn, name, (job_id, row["seconds"], ending.has_succeeded(store, name, row), row["ended"]))
        elif job_id not in pending(store, name):
            _settle(dsn, name, (job_id, 0, False, time.time()))


def record(db: sqlite3.Connection, job_id: str, seconds: float, succeeded: bool) -> None:
    """Write in the same SQLite transaction that ends the run."""
    db.execute("""CREATE TABLE IF NOT EXISTS usage_receipts (
        job_id TEXT PRIMARY KEY, seconds REAL NOT NULL, succeeded INTEGER NOT NULL, ended REAL NOT NULL)""")
    db.execute("INSERT OR IGNORE INTO usage_receipts VALUES (?, ?, ?, ?)",
               (job_id, seconds, int(succeeded), time.time()))


def _read(store, name: str, limit: int | None = None) -> list[tuple]:
    path = rows.folder(store, name) / "runs.sqlite3"
    if not path.is_file():
        return []
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0)) as db:
            query = "SELECT job_id, seconds, succeeded, ended FROM usage_receipts ORDER BY RANDOM()"
            return db.execute(query + (" LIMIT ?" if limit is not None else ""),
                              (limit,) if limit is not None else ()).fetchall()
    except sqlite3.OperationalError as error:
        if str(error) == "no such table: usage_receipts":
            return []
        raise


def pending(store, name: str) -> set[str]:
    """Read all unsettled ids, failing closed on unreadable databases."""
    return {receipt[0] for receipt in _read(store, name)}


def _settle(dsn: str, name: str, receipt: tuple) -> bool:
    job_id, seconds, succeeded, ended = receipt
    with connect(dsn, write=True) as db:
        # Match the lock order of accounting.close_usage and project transfers.
        if not db.execute("SELECT id FROM projects WHERE slug=%s FOR UPDATE SKIP LOCKED", (name,)).fetchone():
            return False
        row = db.execute(
            """SELECT j.id, j.user_id, j.project_id, j.status, a.source
               FROM job_usage j JOIN projects p ON p.id = j.project_id
               JOIN LATERAL (
                   SELECT source FROM audit_events
                   WHERE action = 'simulation.start' AND target_type = 'job'
                     AND target_id = j.job_id AND actor_user_id = j.user_id AND project_id = j.project_id
                   ORDER BY created_at, id LIMIT 1
               ) a ON true
               WHERE j.job_id = %s AND p.slug = %s AND j.job_kind LIKE 'simulation:%%'
               FOR UPDATE OF j SKIP LOCKED""", (job_id, name),
        ).fetchone()
        if row is None:
            return False
        if row["status"] not in {"running", "ready", "failed"}:
            return False
        if row["status"] == "running":
            db.execute("UPDATE job_usage SET status=%s, finished_at=%s, duration_ms=%s WHERE id=%s AND status='running'",
                       ("ready" if succeeded else "failed", int(ended), int(seconds * 1000), row["id"]))
            audit(db, row["user_id"], "simulation.finish", project_id=row["project_id"],
                  target_type="job", target_id=job_id, source=row["source"],
                  outcome="success" if succeeded else "failure")
        return True


def _acknowledge(store, name: str, receipt: tuple) -> None:
    path = rows.folder(store, name) / "runs.sqlite3"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=0)) as db, db:
        db.execute("DELETE FROM usage_receipts WHERE job_id=? AND seconds=? AND succeeded=? AND ended=?", receipt)


def reconcile(store, dsn: str) -> None:
    """Settle bounded project batches without holding SQLite locks across PostgreSQL work."""
    for name in rows.projects(store):
        try:
            batch = _read(store, name, _BATCH)
        except (sqlite3.Error, OSError, ValueError) as error:
            _LOG.warning("Cannot read Lab receipts for %s: %s", name, type(error).__name__)
            continue
        for receipt in batch:
            try:
                if _settle(dsn, name, receipt):
                    _acknowledge(store, name, receipt)
            except (sqlite3.Error, OSError, ValueError, psycopg.Error) as error:
                _LOG.warning("Cannot settle Lab receipt for %s: %s", name, type(error).__name__)
