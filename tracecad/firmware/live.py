"""Transient, non-evidence state for live firmware sessions."""

import logging
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

MAX_SESSIONS = 20
MAX_SERIAL_BYTES = 256 * 1024
LIVE_SECONDS = 60
UNATTENDED_SECONDS = 120  # A browser lets a hidden page act once a minute.
# Older versions also ended a session with the last two.
REASONS = ("stopped", "limit", "unattended", "storage", "disk", "memory", "output", "pin-limit", "output-limit")
_LOG = logging.getLogger(__name__)


def session_check(reason: str, elapsed_ms: int | None = None) -> dict:
    if reason not in REASONS:
        raise ValueError("invalid reason")
    result = {"kind": "session", "status": "unknown", "detail": reason}
    if elapsed_ms is not None:
        result["elapsed_ms"] = elapsed_ms
    return result


def _validate_run(run_id: str) -> None:
    if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ValueError("invalid run")


class LiveStore:
    """Transient state of live sessions: stop requests, poll times and serial bytes. Not evidence."""

    def __init__(self, root: Path):
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "live.sqlite3"
        self._existing = False
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                run_id TEXT PRIMARY KEY, created REAL NOT NULL, last_poll REAL NOT NULL,
                began REAL, stop INTEGER NOT NULL DEFAULT 0, ended REAL, reason TEXT,
                serial BLOB NOT NULL DEFAULT X'', truncated INTEGER NOT NULL DEFAULT 0)""")

    @classmethod
    def existing(cls, root: Path) -> "LiveStore | None":
        path = Path(root) / "live.sqlite3"
        if not path.exists():
            return None
        store = cls.__new__(cls)
        store.path = path
        store._existing = True
        return store

    @contextmanager
    def _db(self, *, read: bool = False):
        try:
            if self._existing:
                db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw",
                                     uri=True, timeout=5, isolation_level=None)
            else:
                db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        except sqlite3.OperationalError:
            if not self._existing or self.path.exists():
                raise
            yield None
            return
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN" if read else "BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def create(self, run_id: str) -> None:
        _validate_run(run_id)
        now = time.time()
        with self._db() as db:
            if db is None:
                return
            db.execute("INSERT OR IGNORE INTO sessions (run_id,created,last_poll) VALUES (?,?,?)",
                       (run_id, now, now))

    def prune(self) -> None:
        with self._db() as db:
            if db is None:
                return
            db.execute("""DELETE FROM sessions WHERE run_id IN (
                SELECT run_id FROM sessions ORDER BY created DESC, rowid DESC LIMIT -1 OFFSET ?)""",
                       (MAX_SESSIONS,))

    def prune_best_effort(self) -> None:
        try:
            self.prune()
        except (sqlite3.Error, OSError) as error:
            _LOG.warning("Live session prune failed: %s", type(error).__name__)

    def discard(self, run_id: str) -> None:
        _validate_run(run_id)
        with self._db() as db:
            if db is not None:
                db.execute("DELETE FROM sessions WHERE run_id=?", (run_id,))

    def session(self, run_id: str) -> dict | None:
        _validate_run(run_id)
        with self._db(read=True) as db:
            if db is None:
                return None
            row = db.execute(
                "SELECT created,last_poll,began,stop,ended,reason,length(serial) AS bytes,truncated "
                "FROM sessions WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["stop"] = bool(result["stop"])
            result["truncated"] = bool(result["truncated"])
            return result

    def seen(self, run_id: str) -> None:
        _validate_run(run_id)
        with self._db() as db:
            if db is None:
                return
            db.execute("UPDATE sessions SET last_poll=? WHERE run_id=?", (time.time(), run_id))

    def begin(self, run_id: str) -> None:
        _validate_run(run_id)
        with self._db() as db:
            if db is None:
                return
            db.execute("UPDATE sessions SET began=? WHERE run_id=? AND began IS NULL", (time.time(), run_id))

    def append(self, run_id: str, data: bytes) -> None:
        _validate_run(run_id)
        if not isinstance(data, bytes):
            raise TypeError("invalid data")
        if not data:
            return
        with self._db() as db:
            if db is None:
                return
            row = db.execute("SELECT serial,truncated FROM sessions WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                return
            remaining = max(0, MAX_SERIAL_BYTES - len(row["serial"]))
            serial = row["serial"] + data[:remaining]
            db.execute("UPDATE sessions SET serial=?, truncated=? WHERE run_id=?",
                       (serial, bool(row["truncated"]) or len(data) > remaining, run_id))

    def request_stop(self, run_id: str) -> bool:
        _validate_run(run_id)
        with self._db() as db:
            if db is None:
                return False
            return bool(db.execute("UPDATE sessions SET stop=1 WHERE run_id=?", (run_id,)).rowcount)

    def stop_requested(self, run_id: str) -> bool:
        _validate_run(run_id)
        with self._db(read=True) as db:
            if db is None:
                return False
            row = db.execute("SELECT stop FROM sessions WHERE run_id=?", (run_id,)).fetchone()
            return bool(row["stop"]) if row is not None else False

    def end(self, run_id: str, reason: str) -> None:
        _validate_run(run_id)
        if reason not in REASONS:
            raise ValueError("invalid reason")
        with self._db() as db:
            if db is None:
                return
            db.execute("UPDATE sessions SET ended=?, reason=? WHERE run_id=? AND ended IS NULL",
                       (time.time(), reason, run_id))

    def end_best_effort(self, run_id: str, reason: str) -> None:
        try:
            self.end(run_id, reason)
        except (sqlite3.Error, OSError) as error:
            _LOG.warning("Live session end failed: %s", type(error).__name__)

    def read(self, run_id: str, offset: int) -> dict:
        _validate_run(run_id)
        with self._db(read=True) as db:
            row = (db.execute("SELECT serial,truncated FROM sessions WHERE run_id=?", (run_id,)).fetchone()
                   if db is not None else None)
            serial = row["serial"] if row is not None else b""
            if type(offset) is not int or not 0 <= offset <= len(serial):
                raise ValueError("invalid offset")
            return {"data": serial[offset:], "next": len(serial), "bytes": len(serial),
                    "truncated": bool(row["truncated"]) if row is not None else False}
