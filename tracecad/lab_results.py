"""Bounded per-project storage for circuit simulation reports."""

import hashlib
import json
import sqlite3
import time
import zlib
from contextlib import closing
from datetime import UTC, datetime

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


def remember(store, name: str, revision: str, source: str, body: str) -> None:
    raw = body.encode("utf-8")
    if len(raw) > MAX_REPORT:
        return
    digest = hashlib.sha256(f"{revision}\n".encode() + raw).hexdigest()
    compressed = zlib.compress(raw)
    summary = json.dumps(_summary(json.loads(body)))
    path = _path(store, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS results "
                   "(id TEXT PRIMARY KEY, revision TEXT, created REAL, source TEXT, summary TEXT, report BLOB)")
        db.execute("INSERT OR REPLACE INTO results VALUES (?, ?, ?, ?, ?, ?)",
                   (digest, revision, time.time(), source, summary, compressed))
        rows = db.execute("SELECT id, revision, length(report) FROM results "
                          "ORDER BY created DESC, rowid DESC").fetchall()
        total = 0
        for index, (old_id, old_revision, size) in enumerate(rows):
            total += size
            if index >= MAX_RESULTS or total > MAX_TOTAL:
                db.execute("DELETE FROM results WHERE id = ? AND revision = ?", (old_id, old_revision))


def _created(value):
    return datetime.fromtimestamp(value, UTC).isoformat().replace("+00:00", "Z")


def list_results(store, name: str) -> list[dict]:
    path = _path(store, name)
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
        rows = db.execute("SELECT id, revision, created, source, summary FROM results "
                          "ORDER BY created DESC, rowid DESC").fetchall()
    return [{"id": digest, "revision": revision, "created": _created(created), "source": source,
             **json.loads(summary)} for digest, revision, created, source, summary in rows]


def get_result(store, name: str, digest: str) -> dict:
    path = _path(store, name)
    if not path.is_file():
        raise FileNotFoundError("Result not found")
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
        row = db.execute("SELECT id, revision, created, source, report FROM results WHERE id = ? "
                         "ORDER BY created DESC, rowid DESC LIMIT 1", (digest,)).fetchone()
    if row is None:
        raise FileNotFoundError("Result not found")
    result_id, revision, created, source, data = row
    report = {**json.loads(zlib.decompress(data)), "revision": revision}
    additional = []
    if report.get("status") == "simulated" and "bench" in report.get("settings", {}):
        from .sim.service import archived_diagnostics

        design = None
        if "models" not in report:
            try:
                design = store.inspect(name, revision)["design"]
            except (FileNotFoundError, ValueError):
                pass
        additional = archived_diagnostics(report, design)
    return {"id": result_id, "revision": revision, "created": _created(created), "source": source,
            "report": report, "additional_diagnostics": additional}
