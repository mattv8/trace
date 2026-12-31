"""Durable, bounded progress for simulation campaigns."""

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .campaign_manifest import MAX_CASES, MAX_MANIFEST_BYTES

MAX_CAMPAIGNS = 32
MAX_CHECK_BYTES = 64 * 1024
MAX_CHECKS = 256
MAX_SUMMARY_BYTES = 128 * 1024


@contextmanager
def _write_db(path: Path, timeout: float):
    db = sqlite3.connect(path, timeout=timeout)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def _json(value: object) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError("invalid JSON") from error


def _checks_text(checks: list) -> str:
    if not isinstance(checks, list) or len(checks) > MAX_CHECKS or not all(isinstance(c, dict) for c in checks):
        raise ValueError("invalid checks")
    # A check is a compact record, not a container for raw samples.
    if any(isinstance(value, (dict, list)) for check in checks for value in check.values()):
        raise ValueError("checks must be compact")
    if any(key.lower() in {"waveform", "samples", "trace"} for check in checks for key in check):
        raise ValueError("waveforms are not checks")
    text = _json(checks)
    if len(text.encode()) > MAX_CHECK_BYTES:
        raise ValueError("checks exceed size limit")
    return text


def _summary_text(summary: dict | None) -> str | None:
    if summary is None:
        return None
    if not isinstance(summary, dict):
        raise ValueError("invalid summary")  # noqa: TRY004 - validation contract
    text = _json(summary)

    def reject_waveforms(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"x", "waveform", "samples"} or (
                    key == "traces" and (
                        isinstance(item, dict) or isinstance(item, (list, tuple))
                        and any(isinstance(trace, (dict, list, tuple)) for trace in item)
                    )
                ):
                    raise ValueError("summary contains waveform data")
                reject_waveforms(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                reject_waveforms(item)

    reject_waveforms(summary)
    if len(text.encode()) > MAX_SUMMARY_BYTES:
        raise ValueError("summary exceeds size limit")
    return text


@contextmanager
def _readonly(path: Path):
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        yield db
    finally:
        db.close()


def _has_tables(db: sqlite3.Connection, *names: str) -> bool:
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return all(name in tables for name in names)


def read_case_by_result(path: Path, result_id: str) -> dict | None:
    if not path.is_file() or not isinstance(result_id, str) or not result_id:
        return None
    with _readonly(path) as db:
        if not _has_tables(db, "campaigns", "cases"):
            return None
        columns = {row[1] for row in db.execute("PRAGMA table_info(cases)")}
        summary_column = "cases.summary" if "summary" in columns else "NULL"
        row = db.execute(
            f"SELECT campaigns.id AS campaign_id, campaigns.revision, campaigns.manifest, "
            f"cases.ordinal, cases.status, cases.result_id, cases.checks, {summary_column} AS summary "
            "FROM cases JOIN campaigns ON cases.campaign=campaigns.id WHERE cases.result_id=? LIMIT 1",
            (result_id,),
        ).fetchone()
        if row is None:
            return None
        manifest = json.loads(row["manifest"])
        return {
            "campaign_id": row["campaign_id"], "revision": row["revision"], "ordinal": row["ordinal"],
            "case": manifest["cases"][row["ordinal"]], "status": row["status"], "result_id": row["result_id"],
            "checks": json.loads(row["checks"]) if row["checks"] else None,
            "summary": json.loads(row["summary"]) if row["summary"] else None,
        }


def read_manifest_readonly(path: Path, campaign_id: str) -> dict | None:
    if not path.is_file():
        return None
    with _readonly(path) as db:
        if not _has_tables(db, "campaigns"):
            return None
        row = db.execute("SELECT manifest FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
        return json.loads(row["manifest"]) if row else None


class CampaignLedger:
    DEFAULT_TIMEOUT = 30.0

    def __init__(self, path: Path, *, timeout: float = DEFAULT_TIMEOUT):
        self.path = path
        self.timeout = timeout
        with self._db() as db:
            # One transaction, so concurrent openers of a legacy file cannot both add the column.
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS campaigns (
                    id TEXT PRIMARY KEY, revision TEXT NOT NULL, manifest TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS cases (
                    campaign TEXT NOT NULL, ordinal INTEGER NOT NULL, status TEXT NOT NULL,
                    run_id TEXT, claimed REAL, result_id TEXT, checks TEXT,
                    PRIMARY KEY (campaign, ordinal),
                    FOREIGN KEY (campaign) REFERENCES campaigns(id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS used_runs (
                    campaign TEXT NOT NULL, run_id TEXT NOT NULL,
                    PRIMARY KEY (campaign, run_id),
                    FOREIGN KEY (campaign) REFERENCES campaigns(id)
                )
            """)
            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS one_running_campaign
                    ON cases(campaign) WHERE status = 'running'
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(cases)")}
            if "summary" not in columns:
                db.execute("ALTER TABLE cases ADD COLUMN summary TEXT")

    def _db(self):
        return _write_db(self.path, self.timeout)

    def add(self, manifest: dict) -> None:
        if not isinstance(manifest, dict):
            raise TypeError("invalid manifest")
        text = _json(manifest)
        cases = manifest.get("cases")
        if (len(text.encode()) > MAX_MANIFEST_BYTES
                or not isinstance(manifest.get("id"), str) or not manifest["id"]
                or not isinstance(manifest.get("revision"), str) or not manifest["revision"]
                or not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CASES
                or any(not isinstance(case, dict) or not isinstance(case.get("bench"), str)
                       or not isinstance(case.get("corner"), str) for case in cases)):
            raise ValueError("invalid manifest")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT manifest FROM campaigns WHERE id=?", (manifest["id"],)).fetchone()
            if existing:
                if existing["manifest"] != text:
                    raise ValueError("campaign manifest is immutable")
                return
            if db.execute("SELECT count(*) FROM campaigns").fetchone()[0] >= MAX_CAMPAIGNS:
                raise ValueError("campaign capacity reached")
            db.execute("INSERT INTO campaigns VALUES (?, ?, ?)", (manifest["id"], manifest["revision"], text))
            db.executemany("INSERT INTO cases(campaign, ordinal, status) VALUES (?, ?, 'missing')",
                           [(manifest["id"], ordinal) for ordinal in range(len(cases))])

    def manifest(self, id: str) -> dict:
        with self._db() as db:
            row = db.execute("SELECT manifest FROM campaigns WHERE id=?", (id,)).fetchone()
            if row is None:
                raise ValueError("unknown campaign")
            return json.loads(row["manifest"])

    @staticmethod
    def _status(db: sqlite3.Connection, id: str) -> dict:
        row = db.execute("SELECT manifest FROM campaigns WHERE id=?", (id,)).fetchone()
        if row is None:
            raise ValueError("unknown campaign")
        manifest = json.loads(row["manifest"])
        records = db.execute("SELECT * FROM cases WHERE campaign=? ORDER BY ordinal", (id,)).fetchall()
        cases = []
        for case, record in zip(manifest["cases"], records, strict=True):
            result = {"bench": case["bench"], "corner": case["corner"], "status": record["status"]}
            for key in ("run_id", "result_id"):
                if record[key] is not None:
                    result[key] = record[key]
            if record["checks"] is not None:
                result["checks"] = json.loads(record["checks"])
            cases.append(result)
        statuses = [case["status"] for case in cases]
        completed = sum(value in ("pass", "fail", "unknown") for value in statuses)
        if completed != len(cases):
            status = "incomplete"
        elif "fail" in statuses:
            status = "fail"
        elif "unknown" in statuses:
            status = "unknown"
        else:
            status = "pass"
        return {"id": id, "revision": manifest["revision"], "total": len(cases),
                "completed": completed, "status": status, "cases": cases}

    def status(self, id: str) -> dict:
        with self._db() as db:
            db.execute("BEGIN")
            return self._status(db, id)

    def list(self, revision: str) -> list[dict]:
        with self._db() as db:
            db.execute("BEGIN")
            rows = db.execute("SELECT id FROM campaigns WHERE revision=? ORDER BY rowid", (revision,)).fetchall()
            return [self._status(db, row["id"]) for row in rows]

    def claim(self, id: str, run_id: str) -> int | None:
        if not isinstance(run_id, str) or not run_id or len(run_id) > 256:
            raise ValueError("invalid run id")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM campaigns WHERE id=?", (id,)).fetchone() is None:
                raise ValueError("unknown campaign")
            if db.execute("SELECT 1 FROM used_runs WHERE campaign=? AND run_id=?", (id, run_id)).fetchone():
                raise ValueError("run id already used")
            if db.execute("SELECT 1 FROM cases WHERE campaign=? AND status='running'", (id,)).fetchone():
                return None
            row = db.execute("SELECT ordinal FROM cases WHERE campaign=? AND status='missing' ORDER BY ordinal LIMIT 1",
                             (id,)).fetchone()
            if row is None:
                return None
            db.execute("INSERT INTO used_runs VALUES (?, ?)", (id, run_id))
            db.execute("UPDATE cases SET status='running', run_id=?, claimed=? WHERE campaign=? AND ordinal=?",
                       (run_id, time.time(), id, row["ordinal"]))
            return row["ordinal"]

    def finish(self, id: str, run_id: str, status: str, checks: list, result_id: str | None = None,
               summary: dict | None = None) -> None:
        if status not in ("missing", "pass", "fail", "unknown"):
            raise ValueError("invalid case status")
        if result_id is not None and (not isinstance(result_id, str) or not result_id or len(result_id) > 256):
            raise ValueError("invalid result id")
        text = _checks_text(checks)
        summary_text = _summary_text(summary)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if status == "missing":
                values = (status, None, None, None, None, None, id, run_id)
            else:
                values = (status, run_id, None, result_id, text, summary_text, id, run_id)
            changed = db.execute(
                "UPDATE cases SET status=?, run_id=?, claimed=?, result_id=?, checks=?, summary=? "
                "WHERE campaign=? AND run_id=? AND status='running'", values,
            ).rowcount
            if changed != 1:
                raise ValueError("run is not active")

    def stage_summary(self, id: str, run_id: str, summary: dict | None) -> None:
        summary_text = _summary_text(summary)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE cases SET summary=? WHERE campaign=? AND run_id=? AND status='running'",
                       (summary_text, id, run_id))

    def staged_summary(self, id: str, run_id: str) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT summary FROM cases WHERE campaign=? AND run_id=? AND status='running'",
                             (id, run_id)).fetchone()
        return json.loads(row["summary"]) if row and row["summary"] else None

    def running(self, id: str) -> tuple[str, float] | None:
        with self._db() as db:
            if db.execute("SELECT 1 FROM campaigns WHERE id=?", (id,)).fetchone() is None:
                raise ValueError("unknown campaign")
            row = db.execute("SELECT run_id, claimed FROM cases WHERE campaign=? AND status='running'", (id,)).fetchone()
            return (row["run_id"], row["claimed"]) if row else None
