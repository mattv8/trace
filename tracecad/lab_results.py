"""Bounded per-project storage for circuit simulation reports."""

import hashlib
import json
import logging
import re
import sqlite3
import time
import zlib
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

_LOG = logging.getLogger(__name__)

MAX_REPORT = 8 * 1024 * 1024
MAX_TOTAL = 256 * 1024 * 1024
MAX_RESULTS = 128
MAX_BULK_TOTAL = 512 * 1024 * 1024
MAX_BULK_RESULTS = 512
MAX_EVICTED_RESULTS = 500


class ResultNotFound(FileNotFoundError):
    """The authorized project's Lab result is not stored."""


def _path(store, name):
    return store.evidence_dir(name).parent / "lab-results" / "results.sqlite3"


def path(store, name: str) -> Path:
    return _path(store, name)


def summary_of(report):
    checks = report.get("checks", [])
    counts = {status: sum(check.get("status") == status for check in checks)
              for status in ("pass", "fail", "unknown")}
    fault = {}
    if report.get("fault_case"):
        fault = {"fault_case": report["fault_case"], "stimulus_sha256": (report.get("stimulus") or {}).get("sha256")}
    # Legacy reports name no purpose or suite, so these keys appear only when the report has them.
    bench = {key: report[key] for key in ("purpose", "diagnostic_suite_digest") if key in report}
    return {**fault, **bench, **{key: report.get(key) for key in ("status", "engine", "axis", "settings", "waveform_sha256")},
            "checks": counts, "check_status": {c["name"]: c["status"] for c in checks
                                               if "name" in c and "status" in c},
            "traces": [trace["name"] for trace in report.get("traces", []) if "name" in trace],
            "points": len(report.get("x", []))}


def is_too_large(body: str) -> bool:
    return len(body.encode("utf-8")) > MAX_REPORT


def result_id(revision: str, body: str) -> str:
    return hashlib.sha256(f"{revision}\n".encode() + body.encode("utf-8")).hexdigest()


def remember(store, name: str, revision: str, source: str, body: str, report: dict | None = None, *,
             run_seconds: float | None = None, bulk: bool = False) -> str | None:
    """Store a report and return its id, or None when it is too large to keep. `report` saves reading the body again."""
    if is_too_large(body):
        return None
    digest = result_id(revision, body)
    stored_report = json.loads(body) if bulk or report is None else report
    summary = summary_of(stored_report if report is None else report)
    case = stored_report.get("campaign_case") if bulk and isinstance(stored_report, dict) else None
    run_id = case.get("run_id") if isinstance(case, dict) and case.get("revision") == revision else None
    if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
        run_id = None
    if run_seconds is not None:
        summary["run_seconds"] = round(run_seconds, 1)
    path = _path(store, name)
    path.parent.mkdir(exist_ok=True)  # Never the folder of a project that is gone.
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS results "
                   "(id TEXT PRIMARY KEY, revision TEXT, created REAL, source TEXT, summary TEXT, report BLOB, "
                   "bulk INTEGER NOT NULL DEFAULT 0)")
        if "bulk" not in {row[1] for row in db.execute("PRAGMA table_info(results)")}:
            db.execute("ALTER TABLE results ADD COLUMN bulk INTEGER NOT NULL DEFAULT 0")
        db.execute("CREATE TABLE IF NOT EXISTS evicted_results (id TEXT PRIMARY KEY, evicted_at REAL NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS bulk_evicted_results (id TEXT PRIMARY KEY, evicted_at REAL NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS batch_result_runs (run_id TEXT PRIMARY KEY, result_id TEXT NOT NULL)")
        if run_id:
            previous = db.execute("SELECT result_id FROM batch_result_runs WHERE run_id=?", (run_id,)).fetchone()
            if previous and previous[0] != digest:
                raise ValueError("batch run already has a different result")
            db.execute("INSERT OR IGNORE INTO batch_result_runs VALUES (?, ?)", (run_id, digest))
        existing = db.execute("SELECT bulk FROM results WHERE id = ?", (digest,)).fetchone()
        if bulk and existing and not existing[0]:
            return digest
        db.execute("INSERT OR REPLACE INTO results (id, revision, created, source, summary, report, bulk) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (digest, revision, time.time(), source, json.dumps(summary), zlib.compress(body.encode("utf-8")), bulk))
        db.execute("DELETE FROM evicted_results WHERE id = ?", (digest,))
        db.execute("DELETE FROM bulk_evicted_results WHERE id = ?", (digest,))
        evicted = _make_room(db, digest, bulk)
    if evicted:
        _prune_fields(store, name)
    return digest


def _prune_fields(store, name: str) -> None:
    """The result is stored by now, so nothing here may look like a failure to store it. The next eviction tries again."""
    from .field_store import prune

    try:
        prune(store, name)
    except (sqlite3.Error, OSError) as error:
        _LOG.warning("Fields of removed results of %s: %s", name, type(error).__name__)


def _make_room(db: sqlite3.Connection, newest: str, bulk: bool) -> int:
    """Remove the oldest results that are too many, those of long runs last, and return how many. The newest stays."""
    from . import lab_runs

    rows = db.execute("""SELECT id, length(report) FROM results WHERE bulk = ?
                         ORDER BY id = ? DESC, coalesce(json_extract(summary, '$.run_seconds'), 0) > ? DESC, created DESC, rowid DESC""",
                      (bulk, newest, lab_runs.LONG_SECONDS)).fetchall()
    max_results = MAX_BULK_RESULTS if bulk else MAX_RESULTS
    max_total = MAX_BULK_TOTAL if bulk else MAX_TOTAL
    history = "bulk_evicted_results" if bulk else "evicted_results"
    total = evicted = 0
    for index, (old, size) in enumerate(rows):
        total += size
        if index >= max_results or total > max_total:
            db.execute(f"INSERT OR REPLACE INTO {history} VALUES (?, ?)", (old, time.time()))
            db.execute("DELETE FROM batch_result_runs WHERE result_id = ?", (old,))
            db.execute("DELETE FROM results WHERE id = ?", (old,))
            evicted += 1
    db.execute(f"DELETE FROM {history} WHERE id IN (SELECT id FROM {history} "
               "ORDER BY evicted_at DESC, rowid DESC LIMIT -1 OFFSET ?)", (MAX_EVICTED_RESULTS,))
    return evicted


def for_batch_run(store, name: str, run_id: str) -> dict | None:
    """Read the retained result of a batch run, without relying on its expiring Lab row."""
    path = _path(store, name)
    if not path.is_file():
        return None
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=5)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='batch_result_runs'").fetchone():
            return None
        row = db.execute("SELECT results.id, results.revision, results.report FROM batch_result_runs "
                         "JOIN results ON results.id=batch_result_runs.result_id WHERE batch_result_runs.run_id=?",
                         (run_id,)).fetchone()
    if row is None:
        return None
    return {"id": row[0], "revision": row[1], "report": json.loads(zlib.decompress(row[2]))}


def was_evicted(store, name: str, digest: str) -> bool:
    path = _path(store, name)
    if not path.is_file():
        return False
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=5)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        return any(db.execute(f"SELECT 1 FROM {table} WHERE id = ?", (digest,)).fetchone() is not None
                   for table in ("evicted_results", "bulk_evicted_results") if table in tables)


def read_rows(path: Path, statement: str, values: tuple = (), timeout: float = 1) -> list[sqlite3.Row]:
    """Read a database that a writer may have left at any point. One without a file or without tables is empty.

    The connection may write: the first reader after a writer was killed in a commit has to undo what that writer left."""
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=timeout)) as db:
        db.row_factory = sqlite3.Row
        # Asked first: after a failed read, another process may just have created the tables.
        if db.execute("SELECT 1 FROM sqlite_master").fetchone() is None:
            return []
        return db.execute(statement, values).fetchall()


def ids(store, name: str) -> set[str]:
    return {row["id"] for row in read_rows(_path(store, name), "SELECT id FROM results")}


def waveform_ids(store, name: str, result_ids: list[str]) -> set[str]:
    """Find retained results with waveform samples, without loading report bodies."""
    if len(result_ids) > 32:
        raise ValueError("too many result ids")
    if not result_ids:
        return set()
    placeholders = ",".join("?" for _ in result_ids)
    rows = read_rows(_path(store, name), f"SELECT id, summary FROM results WHERE id IN ({placeholders})",
                     tuple(result_ids))
    available = set()
    for row in rows:
        summary = json.loads(row["summary"])
        if summary.get("points") and summary.get("traces"):
            available.add(row["id"])
    return available


def listed_settings(settings: dict | None) -> dict | None:
    """The settings for a list. The points of a generator can take 200 kB, so only their number and digest are named; the
    digest tells two waves apart."""
    if not isinstance(settings, dict) or not isinstance(points := settings.get("gen_points"), str):
        return settings
    return {**{key: value for key, value in settings.items() if key != "gen_points"},
            "gen_points_count": sum(bool(pair.strip()) for pair in points.split(";")), "gen_points_sha256": hashlib.sha256(points.encode()).hexdigest()}


def get_summary(store, name: str, digest: str) -> dict:
    """What is stored about one result beside its report, with the complete settings of the run."""
    rows = read_rows(_path(store, name), "SELECT revision, summary FROM results WHERE id = ?", (digest,))
    if not rows:
        raise ResultNotFound("Result not found")
    return {"id": digest, "revision": rows[0]["revision"], **json.loads(rows[0]["summary"])}


def _created(value):
    return datetime.fromtimestamp(value, UTC).isoformat().replace("+00:00", "Z")


def list_results(store, name: str) -> list[dict]:
    rows = read_rows(_path(store, name), "SELECT id, revision, created, source, summary FROM results "
                                         "ORDER BY created DESC, rowid DESC")
    listed = []
    for digest, revision, created, source, stored in rows:
        summary = json.loads(stored)
        summary["settings"] = listed_settings(summary.get("settings"))
        listed.append({"id": digest, "revision": revision, "created": _created(created), "source": source, **summary})
    return listed


def get_result(store, name: str, digest: str) -> dict:
    rows = read_rows(_path(store, name), "SELECT id, revision, created, source, report FROM results WHERE id = ? "
                                         "ORDER BY created DESC, rowid DESC LIMIT 1", (digest,))
    if not rows:
        raise FileNotFoundError("Result not found")
    result_id, revision, created, source, data = rows[0]
    report = {**json.loads(zlib.decompress(data)), "revision": revision}
    additional = []
    if report.get("status") == "simulated" and "bench" in report.get("settings", {}):
        from .sim.service import archived_diagnostics

        design = None
        if "models" not in report:
            try:
                inspect_fn = getattr(store, "inspect_readonly", store.inspect)
                design = inspect_fn(name, revision)["design"]
            except (OSError, ValueError):
                pass
        additional = archived_diagnostics(report, design)
    return {"id": result_id, "revision": revision, "created": _created(created), "source": source,
            "report": report, "additional_diagnostics": additional}
