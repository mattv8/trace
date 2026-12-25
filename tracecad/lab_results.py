"""Bounded per-project storage for circuit simulation reports."""

import hashlib
import json
import sqlite3
import time
import zlib
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

MAX_REPORT = 8 * 1024 * 1024
MAX_TOTAL = 64 * 1024 * 1024
MAX_RESULTS = 50


def _path(store, name):
    return store.evidence_dir(name).parent / "lab-results" / "results.sqlite3"


def _summary(report):
    checks = report.get("checks", [])
    counts = {status: sum(check.get("status") == status for check in checks)
              for status in ("pass", "fail", "unknown")}
    fault = {}
    if report.get("fault_case"):
        fault = {"fault_case": report["fault_case"], "stimulus_sha256": (report.get("stimulus") or {}).get("sha256")}
    return {**fault, **{key: report.get(key) for key in ("status", "engine", "axis", "settings", "waveform_sha256")},
            "checks": counts, "check_status": {c["name"]: c["status"] for c in checks
                                               if "name" in c and "status" in c},
            "traces": [trace["name"] for trace in report.get("traces", []) if "name" in trace],
            "points": len(report.get("x", []))}


def remember(store, name: str, revision: str, source: str, body: str, report: dict | None = None) -> str | None:
    """Store a report and return its id, or None when it is too large to keep. `report` saves reading the body again."""
    raw = body.encode("utf-8")
    if len(raw) > MAX_REPORT:
        return None
    digest = hashlib.sha256(f"{revision}\n".encode() + raw).hexdigest()
    compressed = zlib.compress(raw)
    summary = json.dumps(_summary(json.loads(body) if report is None else report))
    path = _path(store, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS results "
                   "(id TEXT PRIMARY KEY, revision TEXT, created REAL, source TEXT, summary TEXT, report BLOB)")
        db.execute("INSERT OR REPLACE INTO results VALUES (?, ?, ?, ?, ?, ?)",
                   (digest, revision, time.time(), source, summary, compressed))
        rows = db.execute("SELECT id, revision, length(report) FROM results "
                          "ORDER BY created DESC, rowid DESC").fetchall()
        total = evicted = 0
        for index, (old_id, old_revision, size) in enumerate(rows):
            total += size
            if index >= MAX_RESULTS or total > MAX_TOTAL:
                db.execute("DELETE FROM results WHERE id = ? AND revision = ?", (old_id, old_revision))
                evicted += 1
    if evicted:
        from .field_store import prune

        prune(store, name)
    return digest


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
        raise FileNotFoundError("Result not found")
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
                design = store.inspect(name, revision)["design"]
            except (OSError, ValueError):
                pass
        additional = archived_diagnostics(report, design)
    return {"id": result_id, "revision": revision, "created": _created(created), "source": source,
            "report": report, "additional_diagnostics": additional}
