"""How far a firmware run is, what it may use and how it ended: one row per run, beside the evidence and never part of it.

Every function works inside the transaction of its caller. A row without a run is what a removed run left behind;
`left_bytes` is how much of its record is still there.
"""

import json
import sqlite3
import time
from collections.abc import Iterable

DONE = "DONE"
STOPPED = "STOPPED"
LIMIT = "LIMIT"
CRASHED = "CRASHED"
INTERRUPTED = "INTERRUPTED"
UNATTENDED = "UNATTENDED"
STATES = {
    DONE: "done", STOPPED: "stopped", UNATTENDED: "stopped", LIMIT: "limit", "STORAGE": "memory", "DISK": "memory",
    "MEMORY": "memory", "OUTPUT": "memory", CRASHED: "failed", INTERRUPTED: "interrupted",
}
EARLY = frozenset(STATES) - {DONE, CRASHED, INTERRUPTED}  # Ends that somebody or a limit decided.
OPEN_STATES = ("waiting", "running")
PROGRESS = ("state", "waits_for", "ahead", "seconds", "reached_ns", "reason", "seen")
OPEN_RUNS = "SELECT id FROM runs WHERE status IN ('queued','running')"
REQUEST = ("member", "source", "max_seconds")
TABLE = """
    CREATE TABLE IF NOT EXISTS work (
        run_id TEXT PRIMARY KEY, member TEXT, source TEXT, state TEXT NOT NULL DEFAULT 'waiting',
        waits_for TEXT, ahead INTEGER NOT NULL DEFAULT 0, seconds REAL NOT NULL DEFAULT 0,
        reached_ns INTEGER, max_seconds REAL, stop_by TEXT,
        ending TEXT, reason TEXT, seen REAL, last_seq INTEGER NOT NULL DEFAULT 0,
        levels TEXT NOT NULL DEFAULT '{}', left_bytes INTEGER NOT NULL DEFAULT 0,
        takes_inputs INTEGER NOT NULL DEFAULT 1);
"""


def is_kept(db: sqlite3.Connection) -> bool:
    """Whether this ledger has the table. A reader never adds it to an older one."""
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='work'").fetchone() is not None


def row_of(db: sqlite3.Connection, run_id: str) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM work WHERE run_id=?", (run_id,)).fetchone()


def shown(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return {name: value for name, value in dict(row).items() if name not in ("levels", "left_bytes", "takes_inputs")}


def insert(db: sqlite3.Connection, run_id: str, request: dict) -> None:
    if set(request) - set(REQUEST):
        raise ValueError("invalid work")
    db.execute("INSERT INTO work (run_id,member,source,max_seconds) VALUES (?,?,?,?)",
               (run_id, *(request.get(name) for name in REQUEST)))


def ensure(db: sqlite3.Connection, run_id: str) -> None:
    """Give a run of an older version its row."""
    running = "SELECT CASE status WHEN 'running' THEN 'running' ELSE 'waiting' END FROM runs WHERE id=?"
    db.execute(f"INSERT OR IGNORE INTO work (run_id,state) VALUES (?,({running}))", (run_id, run_id))


def exchange(db: sqlite3.Connection, run_id: str, progress: dict) -> dict:
    """Write how far an open run is and return its row, with what others have asked for meanwhile."""
    if set(progress) - {*PROGRESS, "max_seconds"} or progress.get("state", "running") not in OPEN_STATES:
        raise ValueError("invalid progress")
    ensure(db, run_id)
    values = {"seen": time.time(), **progress}
    first_limit = values.pop("max_seconds", None)
    columns = ",".join(f"{name}=?" for name in values)
    db.execute(f"UPDATE work SET {columns}, max_seconds=coalesce(max_seconds,?) WHERE run_id=? AND run_id IN ({OPEN_RUNS})",
               (*values.values(), first_limit, run_id))
    return shown(row_of(db, run_id))


def mark_seen(db: sqlite3.Connection, run_ids: Iterable[str]) -> None:
    """A worker has looked at these runs. Those that no longer wait stay as they are."""
    now = time.time()
    for run_id in run_ids:
        if db.execute("SELECT 1 FROM runs WHERE id=? AND status='queued'", (run_id,)).fetchone():
            ensure(db, run_id)
            db.execute("UPDATE work SET seen=? WHERE run_id=?", (now, run_id))


def end_inputs(db: sqlite3.Connection, run_id: str) -> None:
    """Its emulator has ended, so nobody can apply an input any more."""
    ensure(db, run_id)
    db.execute("UPDATE work SET takes_inputs=0 WHERE run_id=?", (run_id,))


def settle(db: sqlite3.Connection, run_id: str, code: str, seconds: float | None = None) -> str | None:
    """Decide once how a run ends, and return the code that counts. None: it has got more time and goes on."""
    if code not in STATES:
        raise ValueError("invalid ending")
    ensure(db, run_id)
    row = row_of(db, run_id)
    if row["ending"] is not None:
        return row["ending"]
    worked = row["seconds"] if seconds is None else max(row["seconds"], seconds)
    if row["stop_by"] is not None and code != CRASHED:
        code = STOPPED
    elif code == LIMIT and (row["max_seconds"] is None or row["max_seconds"] > worked):
        return None
    db.execute("UPDATE work SET ending=?, seconds=? WHERE run_id=?", (code, worked, run_id))
    return code


def lose_result(db: sqlite3.Connection, run_id: str, code: str) -> None:
    """A run ends without a result, for this reason unless another was decided before. So it is done no more."""
    if row_of(db, run_id) is not None:
        db.execute("UPDATE work SET ending=NULL WHERE run_id=? AND ending=?", (run_id, DONE))
        settle(db, run_id, code)


def close(db: sqlite3.Connection, run_id: str, otherwise: str) -> str | None:
    """The run is over. `otherwise` is its ending if nobody has settled it."""
    row = row_of(db, run_id)
    if row is None:
        return None
    ending = row["ending"] or otherwise
    db.execute("UPDATE work SET ending=?, state=?, waits_for=NULL, ahead=0 WHERE run_id=?",
               (ending, STATES[ending], run_id))
    return ending


def ask_to_stop(db: sqlite3.Connection, run_id: str, by: str) -> bool:
    """Whether the run still had time to listen."""
    ensure(db, run_id)
    return bool(db.execute("UPDATE work SET stop_by=coalesce(stop_by,?) WHERE run_id=? AND ending IS NULL",
                           (by, run_id)).rowcount)


def raise_limits(db: sqlite3.Connection, seconds: float, run_id: str | None = None) -> None:
    """Give open runs at least so much. Runs without a limit of their own keep none."""
    db.execute(f"""UPDATE work SET max_seconds=max(max_seconds,:seconds)
                  WHERE max_seconds IS NOT NULL AND ending IS NULL AND (:run_id IS NULL OR run_id=:run_id)
                  AND run_id IN ({OPEN_RUNS})""",
               {"seconds": seconds, "run_id": run_id})


def levels_of(row: sqlite3.Row) -> dict[str, list]:
    """The last events of every pin by name, each with its number in the record."""
    return json.loads(row["levels"])
