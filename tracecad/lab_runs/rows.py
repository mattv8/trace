"""The rows of Lab runs, one database per project, and the locks that tell whether the process of a run still lives.

Only the owner of a row writes its state. Anybody with the right may ask it to stop or to take longer: `stop_by` and
`max_seconds` are for that. An open row whose owner's lock is free or missing is over.
"""

import fcntl
import os
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from pathlib import Path

from .. import lab_results
from ..store import _slug

KEPT_SECONDS = 24 * 3600.0
MAX_ENDED = 20  # In a list, of the runs that left no result.
MAX_WAITING = 20
FOLDER_TRIES = 100
OPEN = "state IN ('waiting', 'running')"
_EXPIRED = f"NOT {OPEN} AND ended < ?"
COLUMNS = {
    "id": "TEXT PRIMARY KEY", "owner": "TEXT NOT NULL", "home": "TEXT NOT NULL", "member": "TEXT", "usage": "TEXT", "kind": "TEXT NOT NULL",
    "private": "INTEGER NOT NULL", "on_server": "INTEGER NOT NULL", "request": "TEXT NOT NULL", "revision": "TEXT NOT NULL",
    "settings": "TEXT NOT NULL", "profile": "TEXT NOT NULL", "source": "TEXT NOT NULL", "state": "TEXT NOT NULL", "ahead": "INTEGER NOT NULL",
    "created": "REAL NOT NULL", "started": "REAL", "ended": "REAL", "seconds": "REAL NOT NULL", "max_seconds": "REAL",
    "own_limit": "INTEGER NOT NULL", "progress": "REAL", "reached": "TEXT", "needs_seconds": "INTEGER", "result": "TEXT", "submitted": "TEXT",
    "report_until": "REAL", "reason": "TEXT", "stop_by": "TEXT",
}


class TooManyWaiting(RuntimeError):
    def __init__(self):
        super().__init__(f"{MAX_WAITING} simulations of this project are waiting already. Stop some of them, or start this one later.")


class NoProject(FileNotFoundError):
    """The project's folder is gone. Nothing may bring it back."""


def folder(store, name: str) -> Path:
    return Path(store.root) / "projects" / _slug(name) / "lab-runs"


def has_project(store, name: str) -> bool:
    return (folder(store, name).parent / "head.json").is_file()


def make_folder(store, name: str, *below: str, then: Callable[[Path], None] = lambda _: None) -> Path:
    """Create the folder of the runs and those below it, but never the project's. Another process may remove an empty one
    in the same moment; what `then` puts into it keeps it."""
    base = folder(store, name)
    for _ in range(FOLDER_TRIES):
        try:
            directory = base
            directory.mkdir(mode=0o700, exist_ok=True)
            for part in below:
                directory = directory / part
                directory.mkdir(mode=0o700, exist_ok=True)
            then(directory)
            return directory
        except FileNotFoundError:
            if not base.parent.is_dir():
                break
    raise NoProject(name)


def _database(store, name: str) -> Path:
    return folder(store, name) / "runs.sqlite3"


@contextmanager
def _transaction(path: Path, mode: str, timeout: float) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=timeout, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute(f"CREATE TABLE IF NOT EXISTS runs ({', '.join(' '.join(column) for column in COLUMNS.items())})")
            db.execute("CREATE TABLE IF NOT EXISTS project (only INTEGER PRIMARY KEY CHECK (only = 1), max_seconds REAL NOT NULL)")
            yield db
        except BaseException:
            if db.in_transaction:  # A full disk ends it before.
                db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")


@contextmanager
def _created(store, name: str) -> Iterator[sqlite3.Connection]:
    make_folder(store, name, then=lambda directory: (directory / "runs.sqlite3").touch(mode=0o600))
    with _transaction(_database(store, name), "rw", timeout=5) as db:
        yield db


@contextmanager
def existing(store, name: str, timeout: float = 5) -> Iterator[sqlite3.Connection | None]:
    """The database for a change, or None if there is none. Never creates anything."""
    path = _database(store, name)
    if not path.is_file():
        yield None
        return
    with _transaction(path, "rw", timeout) as db:
        yield db


def read(store, name: str, condition: str = "1", values: tuple = ()) -> list[dict]:
    statement = f"SELECT * FROM runs WHERE {condition} ORDER BY created DESC, rowid DESC"
    return [dict(row) for row in lab_results.read_rows(_database(store, name), statement, values, timeout=5)]


def project_limit(store, name: str) -> float | None:
    rows = lab_results.read_rows(_database(store, name), "SELECT max_seconds FROM project", timeout=5)
    return rows[0]["max_seconds"] if rows else None


def set_project_limit(store, name: str, max_seconds: float) -> None:
    with _created(store, name) as db:
        _set_number(db, max_seconds)


def _set_number(db: sqlite3.Connection, max_seconds: float) -> None:
    db.execute("INSERT OR REPLACE INTO project VALUES (1, ?)", (max_seconds,))
    db.execute(f"UPDATE runs SET max_seconds = max(max_seconds, ?) WHERE {OPEN} AND NOT own_limit AND max_seconds IS NOT NULL", (max_seconds,))


def raise_limit(store, name: str, run: str | None, max_seconds: float, default: float) -> float:
    """Give the project at least so much, and this run as well. Returns the project's number."""
    with _created(store, name) as db:
        db.execute(f"UPDATE runs SET max_seconds = max(max_seconds, ?) WHERE id = ? AND {OPEN} AND max_seconds IS NOT NULL", (max_seconds, run))
        row = db.execute("SELECT max_seconds FROM project").fetchone()
        present = row["max_seconds"] if row else default
        if present < max_seconds:
            _set_number(db, max_seconds)
        return max(present, max_seconds)


def insert(store, name: str, row: dict) -> list[Path]:
    """Add a run. One that has to wait for its first place is refused if too many do so already. Returns the folders of
    runs that nobody can ask for any more."""
    with _created(store, name) as db:
        expired = _delete_expired(store, name, db)
        if row["state"] == "waiting" and row["started"] is None:
            waiting = db.execute("SELECT count(*) FROM runs WHERE state = 'waiting' AND started IS NULL").fetchone()[0]
            if waiting >= MAX_WAITING:
                raise TooManyWaiting
        db.execute(f"INSERT INTO runs ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})", tuple(row[column] for column in COLUMNS))
    return expired


def _delete_expired(store, name: str, db: sqlite3.Connection) -> list[Path]:
    since = (time.time() - KEPT_SECONDS,)
    old = db.execute(f"SELECT home, id FROM runs WHERE {_EXPIRED}", since).fetchall()
    db.execute(f"DELETE FROM runs WHERE {_EXPIRED}", since)
    return [folder(store, name) / known["home"] / known["id"] for known in old]


def delete_expired(store, name: str) -> list[Path]:
    """Forget the runs that nobody can ask for any more, and return their folders."""
    if not read(store, name, _EXPIRED, (time.time() - KEPT_SECONDS,)):
        return []
    with existing(store, name) as db:
        return _delete_expired(store, name, db) if db is not None else []


def change(db: sqlite3.Connection, run: str, owner: str, values: dict, condition: str = "1") -> bool:
    """Change an open row of this owner. False if there is none."""
    columns = ", ".join(f"{column} = ?" for column in values)
    return bool(db.execute(f"UPDATE runs SET {columns} WHERE id = ? AND owner = ? AND {OPEN} AND {condition}",
                           (*values.values(), run, owner)).rowcount)


def write(store, name: str, run: str, owner: str, values: dict, condition: str = "1") -> bool:
    with existing(store, name) as db:
        return db is not None and change(db, run, owner, values, condition)


def claim(store, name: str, run: str, owner: str, result: str) -> tuple[bool, str | None]:
    """Write the id of the result into an open row, unless somebody has asked for Stop first. Of the two, the one that
    comes first wins. Returns whether there is such a row, and who asked for Stop."""
    with existing(store, name) as db:
        if db is None:
            return False, None
        if change(db, run, owner, {"result": result}, "stop_by IS NULL"):
            return True, None
        row = db.execute(f"SELECT stop_by FROM runs WHERE id = ? AND owner = ? AND {OPEN}", (run, owner)).fetchone()
        return row is not None, row and row["stop_by"]


def ask_to_stop(store, name: str, run: str, by: str) -> None:
    with existing(store, name) as db:
        if db is not None:
            db.execute(f"UPDATE runs SET stop_by = ? WHERE id = ? AND {OPEN} AND stop_by IS NULL AND result IS NULL", (by, run))


def take_over(store, name: str, row: dict, owner: str) -> bool:
    """Become the owner of a row whose owner is gone. Of several who try, one succeeds."""
    return write(store, name, row["id"], row["owner"], {"owner": owner})


def projects(store) -> list[str]:
    """Those that have or had runs."""
    return [path.parent.name for path in (Path(store.root) / "projects").glob("*/lab-runs")]


class Owner:
    """This process, for as long as it holds its lock. The kernel frees the lock however the process ends."""

    def __init__(self, store):
        self.id = uuid.uuid4().hex
        directory = Path(store.root) / "locks"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / f"lab-{self.id}.lock"
        # Under its own name only once it is locked: before, a reader could take it for abandoned.
        unnamed = directory / f".lab-{self.id}.new"
        self._lock = unnamed.open("a")
        fcntl.flock(self._lock, fcntl.LOCK_EX)
        os.rename(unnamed, self.path)

    def release(self) -> None:
        self.path.unlink(missing_ok=True)
        self._lock.close()


def _is_free(lock: Path) -> bool:
    try:
        with lock.open() as handle:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return True
    except BlockingIOError:
        return False
    return True


def is_alive(store, owner: str) -> bool:
    return not _is_free(Path(store.root) / "locks" / f"lab-{owner}.lock")


def remove_lock(store, owner: str) -> None:
    """Of a process that is gone. Without its lock it counts as gone too."""
    if not is_alive(store, owner):
        (Path(store.root) / "locks" / f"lab-{owner}.lock").unlink(missing_ok=True)


def remove_abandoned_locks(store) -> None:
    locks = Path(store.root) / "locks"
    for path in locks.glob("lab-*.lock"):
        if _is_free(path):
            path.unlink(missing_ok=True)
    for path in locks.glob(".lab-*.new"):
        with suppress(FileNotFoundError):  # Its owner has just given it its name.
            if path.stat().st_mtime < time.time() - KEPT_SECONDS and _is_free(path):
                path.unlink()
