"""Persistent, transaction-bound firmware evidence."""

import errno
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
import time
import uuid
from collections.abc import Iterable
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from tracecad.firmware import records
from tracecad.firmware import work as works
from tracecad.firmware.live import session_check
from tracecad.firmware.models import LONGEST_NS, check_evidence
from tracecad.firmware.records import (
    MAX_BATCH_EVENTS,
    MAX_PAGE_EVENTS,
    MAX_SERIAL_BYTES,
    MAX_SERIAL_PAGE,
    LastSerial,
)
from tracecad.firmware.refusals import Refusal

MAX_RUNS = 10000
_PROVENANCE_COLUMNS = ("source_project_id", "source_project", "source_revision", "source_ref")
MAX_EVENTS = 10000
MAX_TRACE_BYTES = 2 * 1024 * 1024
QUALIFICATION_MAX_EVENTS = 500_000
QUALIFICATION_MAX_TRACE_BYTES = 32 * 1024 * 1024
MAX_COMMANDS = 1024
MAX_JSON_BYTES = 262144
MAX_PENDING = 8
MAX_SCENARIOS = 64
MAX_EXCEPTIONS = 1024
QUEUED_LIMIT_SECONDS = 24 * 60 * 60
SESSION_KINDS = ("start", "live")
INTERACTIVE = ("experiment", "live")
MAX_SESSIONS = 50
MAX_ENDED = 20  # In a list, of the runs that did not end by themselves.
KEPT_SECONDS = 24 * 60 * 60
LOCKED_SECONDS = 30  # So long everybody waits for a writer.
PURGE_ROWS = 5000
LEAST_GAP_SECONDS = 0.15  # SQLite looks every 0.1 s whether it can go on, so everybody who waits gets a look in each gap.
LONG_SERIAL_BYTES = 4 * 1024 * 1024
_EVENT_BYTES = "coalesce((SELECT sum(length(CAST(event AS BLOB))) FROM events WHERE run_id=runs.id), 0)"
IS_RUBBISH = "run_id NOT IN (SELECT id FROM runs)"
RUBBISH = f"SELECT run_id FROM work WHERE {IS_RUBBISH} LIMIT 1"
IS_DISPOSABLE = "kind IN ('experiment','start','live') AND status NOT IN ('queued','running')"
RUN_OVERHEAD_BYTES = 64 * 1024  # What the rows and pages of a removed run may free beyond its contents and events.
EVENT_OVERHEAD_BYTES = 256  # SQLite's row and index entries take more room than the text of a small event.
BUILD_PARTS = ("bootloader", "partitions", "firmware")
_CLASSIC_BUILD_PROFILE = "qemu-esp32"
MAX_MARKS = 2000
EVIDENCE_STOPPED = "stopped before the run ended"
NOT_IN_ORDER = 'Read this recording from the start with "after": its events are not stored in the order of time.'
WORKER_GONE = "worker stopped before the run ended"
UNTAKEN = "No worker took it for a day."
FIRST_LEDGER_BYTES = 256 * 1024  # A new ledger is 32 pages of 4 KiB; this leaves room for its schema to grow.


def interactive(kind: str) -> bool:
    return kind in INTERACTIVE


def accepts_commands(run: dict) -> bool:
    """Only classic ESP32 accepts commands alongside the saved script."""
    from tracecad.firmware.inventory import is_classic_esp32_target

    return interactive(run["kind"]) and is_classic_esp32_target(run["target"])


class CapacityReached(ValueError):
    pass


@dataclass(frozen=True)
class Capacity:
    """The fixed size of a record that is evidence. Of its serial output only the beginning is stored."""

    events: int
    trace_bytes: int


def _json(value: object) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(text.encode()) > MAX_JSON_BYTES:
        raise ValueError("record too large")
    return text


def _hex(value: str, length: int) -> None:
    if not isinstance(value, str) or not re.fullmatch(rf"[0-9a-f]{{{length}}}", value):
        raise ValueError("invalid digest or revision")


def _check_build_part(part: str, sha256: str, size: int) -> None:
    if part not in BUILD_PARTS:
        raise ValueError("invalid build part")
    _hex(sha256, 64)
    if type(size) is not int or size <= 0:
        raise ValueError("invalid build part size")


def _build_bootloader_offset(profile: str) -> int:
    # The checking worker opens ledgers without loading the design engine.
    from tracecad.esp32.flash import bootloader_offset

    return bootloader_offset(profile)


def stage_image_transfer(root: Path, source_path: Path, digest: str, expected_size: int):
    _hex(digest, 64)
    source_path = Path(source_path)
    source_stat = source_path.lstat()
    if not stat.S_ISREG(source_stat.st_mode):
        raise ValueError("image must be a regular file")
    data = source_path.read_bytes()
    if source_stat.st_size != expected_size or len(data) != expected_size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("image size or digest mismatch")
    destination = Path(root) / "images" / digest
    if destination.exists() or destination.is_symlink():
        existing = destination.lstat()
        if (not stat.S_ISREG(existing.st_mode) or existing.st_size != expected_size
                or hashlib.sha256(destination.read_bytes()).hexdigest() != digest):
            raise ValueError("existing image size or digest mismatch")
        return None, True, True, (existing.st_dev, existing.st_ino)
    fd, name = tempfile.mkstemp(dir=root, prefix=".stage-")
    os.close(fd)
    staged = Path(name)
    try:
        staged.unlink()
        linked = False
        if not source_stat.st_mode & 0o222:
            try:
                os.link(source_path, staged)
                linked = True
            except OSError as error:
                if error.errno not in (errno.EXDEV, errno.EPERM, errno.EMLINK, errno.EACCES,
                                       errno.ENOTSUP, errno.EOPNOTSUPP):
                    raise
        if not linked:
            with staged.open("xb") as output:
                output.write(data)
            staged.chmod(0o444)
        current = staged.lstat()
        if (not stat.S_ISREG(current.st_mode) or current.st_size != expected_size
                or hashlib.sha256(staged.read_bytes()).hexdigest() != digest):
            raise ValueError("image changed during staging")
        return staged, linked, False, (source_stat.st_dev, source_stat.st_ino)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


def _is_count(value: object, least: int, most: int = LONGEST_NS) -> bool:
    return type(value) is int and least <= value <= most


@contextmanager
def _reading(path: Path, timeout: float):
    """A transaction that never holds up a writer for longer than its caller reads, and creates nothing."""
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True, timeout=timeout, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN")
        yield db
    finally:
        db.close()


def _has_table(db, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _protected_images(db, revision: str) -> set[str]:
    """The images that must stay: those the revision uses, its evidence and those of open runs."""
    return {row[0] for row in db.execute(
        "SELECT image FROM assignments WHERE revision=? UNION "
        "SELECT image FROM runs WHERE status IN ('queued','running') UNION "
        "SELECT image FROM runs WHERE kind='qualification' AND revision=?", (revision, revision)
    )}


def _is_shared(info: os.stat_result, shared_inodes: set[tuple[int, int]] | None) -> bool:
    """Whether another project's image of the same owner, or a second name, keeps the bytes of this image."""
    return (info.st_dev, info.st_ino) in shared_inodes if shared_inodes is not None else info.st_nlink > 1


def _serial_size(db, run_id: str) -> int:
    parts = records.serial_bytes(db, run_id) if _has_table(db, "serial_parts") else 0
    if parts:
        return parts
    old = (db.execute("SELECT length(content) FROM serial WHERE run_id=?", (run_id,)).fetchone()
           if _has_table(db, "serial") else None)
    return old[0] if old else 0


def _event_count(db, run_id: str) -> int:
    work = works.row_of(db, run_id) if works.is_kept(db) else None
    if work is not None and work["last_seq"] > 0:
        return work["last_seq"]
    return db.execute("SELECT count(*) FROM events WHERE run_id=?", (run_id,)).fetchone()[0]


def _known(db, run_id: str) -> sqlite3.Row:
    row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        raise KeyError("run not found")
    return row


def _followed(db, row) -> dict:
    """A run with its times, its number of events and how far it is."""
    work = works.row_of(db, row["id"]) if works.is_kept(db) else None
    events = work["last_seq"] if work is not None else 0
    if not events:
        events = db.execute("SELECT coalesce(max(seq),0) FROM events WHERE run_id=?", (row["id"],)).fetchone()[0]
    return {**Ledger._run(row), **{name: row[name] for name in ("submitted", "claimed", "finished")},
            "events": events, "work": works.shown(work)}


def _endings(db, run_ids: list[str]) -> dict[str, str]:
    if not works.is_kept(db):
        return {}
    places = ",".join("?" * len(run_ids))
    return dict(tuple(row) for row in db.execute(
        f"""SELECT run_id,ending FROM work JOIN runs ON runs.id=run_id
            WHERE ending!=? AND status NOT IN ('queued','running') AND run_id IN ({places})""", (works.DONE, *run_ids)))


def _trace(db, run_id: str, after: int, limit: int) -> dict:
    if not _is_count(after, 0) or not _is_count(limit, 1, MAX_PAGE_EVENTS):
        raise ValueError("invalid trace cursor or limit")
    _known(db, run_id)
    return records.page(db, run_id, after, limit)


def _check_order(db, run) -> None:
    """Refuse a record that nobody can enter at a time. Older versions stored the events of every look by their source.

    `Ledger.record` alone keeps the levels of the pins. Evidence of older versions has a count of its events too, but any
    other run with one was written by `Ledger.record`, even if no pin was in it."""
    work = works.row_of(db, run["id"]) if works.is_kept(db) else None
    is_ordered = work is not None and (
        work["levels"] != "{}" or (run["kind"] != "qualification" and work["last_seq"] > 0)
        or not records.page(db, run["id"], 0, 1)["events"])
    if not is_ordered:
        raise Refusal("not-in-order", NOT_IN_ORDER)


def _early_result(run, work) -> tuple[str, list[dict]] | None:
    """What a run says whose end was decided before it was done, whatever happened to its worker afterwards."""
    if work is None or work["ending"] not in works.EARLY:
        return None
    if run["kind"] == "qualification":
        return "error", [{"status": "error", "detail": EVIDENCE_STOPPED}]
    has_begun = run["claimed"] is not None
    return "unknown", [session_check(work["ending"].lower(), int(work["seconds"] * 1000) if has_begun else None)]


def _serial_page(db, run_id: str, after: int, limit: int) -> dict:
    if not _is_count(after, 0) or not _is_count(limit, 1, MAX_SERIAL_PAGE):
        raise ValueError("invalid serial cursor or limit")
    _known(db, run_id)
    return records.serial_page(db, run_id, after, limit)


def _input_state(db, run_id: str) -> dict[str, set[int]]:
    row = works.row_of(db, run_id) if works.is_kept(db) else None
    if row is not None and row["levels"] != "{}":
        events = [event for _, event in works.levels_of(row).values()]
    elif row is None or row["last_seq"]:
        events = [json.loads(item["event"]) for item in
                  db.execute("SELECT event FROM events WHERE run_id=? ORDER BY seq", (run_id,))]
    else:
        events = []
    latest = {}
    for event in events:
        kind = event.get("kind")
        gpio = event.get("gpio", event.get("pin"))
        if kind in ("gpio", "analog", "input") and type(gpio) is int:
            latest[kind, gpio] = event
    analog = {gpio for (kind, gpio) in latest if kind == "analog"}
    digital = {gpio for (kind, gpio) in latest if kind == "input"}
    outputs = {gpio for (kind, gpio), event in latest.items() if kind == "gpio" and event["level"] != "Z"}
    if _has_table(db, "commands"):
        for item in db.execute("SELECT command FROM commands WHERE run_id=?", (run_id,)):
            command = json.loads(item["command"])
            (analog if "mv" in command else digital).add(command["gpio"])
    return {"analog": analog, "digital": digital, "outputs": outputs}


def _same_net(gpio: int, others: set[int], pins: dict[str, str] | None) -> bool:
    if pins is None:
        return gpio in others
    net = pins.get(str(gpio))
    return net is not None and any(pins.get(str(other)) == net for other in others)


def _disposable(db) -> list[dict]:
    rows = db.execute(f"SELECT id,kind,scenario,ref,trace_bytes FROM runs WHERE {IS_DISPOSABLE} ORDER BY seq").fetchall()
    return [{"id": row["id"], "kind": row["kind"], "scenario": json.loads(row["scenario"])["id"],
             "ref": row["ref"], "estimated_bytes": row["trace_bytes"] + _serial_size(db, row["id"])}
            for row in rows]


def _scenario_notes(db, revision: str) -> dict[str, dict[str, dict[str, str]]]:
    result: dict[str, dict[str, dict[str, str]]] = {}
    for row in db.execute("SELECT ref,id,title,summary FROM scenario_notes WHERE revision=?", (revision,)):
        result.setdefault(row["ref"], {})[row["id"]] = {
            key: row[key] for key in ("title", "summary") if row[key]
        }
    return result


def _validate_scenario_notes(title: str | None, summary: str | None) -> tuple[str | None, str | None]:
    result = []
    for value, limit in ((title, 120), (summary, 500)):
        if value is not None:
            if not isinstance(value, str) or len(value) > limit:
                raise ValueError("invalid scenario note")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("invalid scenario note") from None
            value = value.strip() or None
        result.append(value)
    return tuple(result)


def _save_scenario_note(db, revision: str, ref: str, scenario_id: str, title: str | None, summary: str | None) -> None:
    existing = db.execute("SELECT title,summary FROM scenario_notes WHERE revision=? AND ref=? AND id=?",
                          (revision, ref, scenario_id)).fetchone()
    if existing is not None:
        title = existing["title"] if title is None else title
        summary = existing["summary"] if summary is None else summary
    title, summary = _validate_scenario_notes(title, summary)
    if title is None and summary is None:
        db.execute("DELETE FROM scenario_notes WHERE revision=? AND ref=? AND id=?", (revision, ref, scenario_id))
    else:
        db.execute("INSERT OR REPLACE INTO scenario_notes VALUES (?,?,?,?,?)", (revision, ref, scenario_id, title, summary))


class Ledger:
    @staticmethod
    def read_assignments(root: Path, revision: str) -> dict[str, str]:
        """Read assigned image digests without creating or migrating a ledger."""
        _hex(revision, 32)
        path = Path(root) / "ledger.sqlite3"
        if not path.exists():
            return {}
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT ref, image FROM assignments WHERE revision=?", (revision,))
            assignments = dict(rows)
        for image in assignments.values():
            _hex(image, 64)
        return assignments

    def __init__(self, root: Path):
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.path = root / "ledger.sqlite3"
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS assignments (
                    revision TEXT NOT NULL, ref TEXT NOT NULL, target TEXT NOT NULL,
                    image TEXT NOT NULL, PRIMARY KEY(revision, ref));
                CREATE TABLE IF NOT EXISTS uploads (
                    revision TEXT NOT NULL, ref TEXT NOT NULL, image TEXT NOT NULL,
                    uploaded REAL NOT NULL, from_revision TEXT, PRIMARY KEY(revision, ref));
                CREATE TABLE IF NOT EXISTS scenarios (
                    revision TEXT NOT NULL, ref TEXT NOT NULL, id TEXT NOT NULL,
                    digest TEXT NOT NULL, scenario TEXT NOT NULL,
                    PRIMARY KEY(revision, ref, id));
                CREATE TABLE IF NOT EXISTS scenario_notes (
                    revision TEXT NOT NULL, ref TEXT NOT NULL, id TEXT NOT NULL,
                    title TEXT, summary TEXT, PRIMARY KEY(revision, ref, id));
                CREATE TABLE IF NOT EXISTS runs (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
                    revision TEXT NOT NULL, design_sha256 TEXT NOT NULL, ref TEXT NOT NULL,
                    target TEXT NOT NULL, image TEXT NOT NULL, scenario TEXT NOT NULL,
                    digest TEXT NOT NULL, kind TEXT NOT NULL, origin TEXT NOT NULL,
                    status TEXT NOT NULL, checks TEXT NOT NULL, engine TEXT NOT NULL,
                    claimed REAL);
                CREATE TABLE IF NOT EXISTS events (
                    run_id TEXT NOT NULL, seq INTEGER NOT NULL, event TEXT NOT NULL,
                    PRIMARY KEY(run_id, seq));
                CREATE TABLE IF NOT EXISTS serial (
                    run_id TEXT PRIMARY KEY, content BLOB NOT NULL, bytes INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS commands (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                    command TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS exceptions (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, revision TEXT NOT NULL,
                    record TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS run_transitions (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                    transition TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS command_faults (
                    run_id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS build_parts (
                    image TEXT NOT NULL,
                    part TEXT NOT NULL CHECK (part IN ('bootloader', 'partitions', 'firmware')),
                    sha256 TEXT NOT NULL, offset INTEGER NOT NULL, size INTEGER NOT NULL,
                    PRIMARY KEY(image, part));
                CREATE INDEX IF NOT EXISTS build_parts_lookup ON build_parts(part, sha256, size);
                CREATE INDEX IF NOT EXISTS commands_run_id ON commands(run_id);
                CREATE INDEX IF NOT EXISTS run_transitions_run_id ON run_transitions(run_id);
            """ + works.TABLE + records.TABLES)
            # executescript commits the transaction, so the column checks need their own write lock.
            db.execute("BEGIN IMMEDIATE")
            upload_columns = {row["name"] for row in db.execute("PRAGMA table_info(uploads)")}
            for column in _PROVENANCE_COLUMNS:
                if column not in upload_columns:
                    db.execute(f"ALTER TABLE uploads ADD COLUMN {column} TEXT")
            if "circuit_sha256" not in {row["name"] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("ALTER TABLE runs ADD COLUMN circuit_sha256 TEXT")
            if "finished" not in {row["name"] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("ALTER TABLE runs ADD COLUMN finished REAL")
            if "trace_bytes" not in {row["name"] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("ALTER TABLE runs ADD COLUMN trace_bytes INTEGER NOT NULL DEFAULT 0")
                db.execute(
                    f"UPDATE runs SET trace_bytes = {_EVENT_BYTES}"
                )
            if "dispatched" not in {row["name"] for row in db.execute("PRAGMA table_info(commands)")}:
                db.execute("ALTER TABLE commands ADD COLUMN dispatched INTEGER NOT NULL DEFAULT 0")
            if "submitted" not in {row["name"] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("ALTER TABLE runs ADD COLUMN submitted REAL")

    @contextmanager
    def _db(self, timeout: float = LOCKED_SECONDS):
        db = sqlite3.connect(self.path, timeout=timeout, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            if db.in_transaction:
                db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def _read(self):
        return _reading(self.path, timeout=LOCKED_SECONDS)

    @staticmethod
    def _run(row):
        if row is None:
            raise KeyError("run not found")
        run = dict(row)
        run.pop("claimed")
        run.pop("finished")
        run.pop("submitted")
        run.pop("trace_bytes")
        run["scenario"] = json.loads(run["scenario"])
        run["checks"] = json.loads(run["checks"])
        return run

    def assign(self, revision: str, ref: str, target: str, image: str, *,
               from_revision: str | None = None,
               parts: list[tuple[str, str, int, int]] | None = None) -> None:
        """Assign an image. `parts` lists the (part, sha256, offset, size) it was built from."""
        with self._db() as db:
            self._assign(db, revision, ref, target, image, from_revision, parts=parts)

    @staticmethod
    def _assign(db, revision, ref, target, image, from_revision, provenance=None, parts=None):
        _hex(revision, 32)
        _hex(image, 64)
        if from_revision is not None:
            _hex(from_revision, 32)
        if not ref or not target:
            raise ValueError("ref and target are required")
        parts = parts or []
        for part, sha256, offset, size in parts:
            _check_build_part(part, sha256, size)
            if type(offset) is not int or offset < 0:
                raise ValueError("invalid build part offset")
        db.execute("INSERT OR REPLACE INTO assignments VALUES (?, ?, ?, ?)", (revision, ref, target, image))
        provenance = provenance or {}
        db.execute(
            f"""INSERT OR REPLACE INTO uploads
               (revision, ref, image, uploaded, from_revision, {", ".join(_PROVENANCE_COLUMNS)})
               VALUES (?, ?, ?, ?, ?, {", ".join("?" for _ in _PROVENANCE_COLUMNS)})""",
            (revision, ref, image, time.time(), from_revision, *(provenance.get(key) for key in _PROVENANCE_COLUMNS)),
        )
        db.executemany("INSERT OR REPLACE INTO build_parts (image,part,sha256,offset,size) VALUES (?,?,?,?,?)",
                       [(image, *part) for part in parts])

    def scenario_notes(self, revision: str) -> dict[str, dict[str, dict[str, str]]]:
        _hex(revision, 32)
        with self._read() as db:
            return _scenario_notes(db, revision)

    def adopt(self, revision, ref, target, image, scenarios: list[dict], *,
              from_revision, provenance: dict | None = None, notes: dict[str, dict[str, str]] | None = None) -> None:
        for note in (notes or {}).values():
            _validate_scenario_notes(note.get("title"), note.get("summary"))
        with self._db() as db:
            self._assign(db, revision, ref, target, image, from_revision, provenance)
            for scenario in scenarios:
                self._save_scenario(db, revision, ref, scenario)
                if notes and scenario["id"] in notes:
                    note = notes[scenario["id"]]
                    _save_scenario_note(db, revision, ref, scenario["id"], note.get("title"), note.get("summary"))

    def uploads_of(self, revision: str) -> dict[str, dict]:
        _hex(revision, 32)
        with self._db() as db:
            return {row["ref"]: {
                        "image": row["image"], "uploaded": row["uploaded"], "from_revision": row["from_revision"],
                        **{key: row[key] for key in _PROVENANCE_COLUMNS if row[key] is not None},
                    }
                    for row in db.execute("SELECT * FROM uploads WHERE revision=?", (revision,))}

    def assignments(self) -> list[dict]:
        with self._db() as db:
            return [dict(row) for row in db.execute("SELECT * FROM assignments")]

    def save_scenario(self, revision: str, ref: str, scenario: dict, *,
                      title: str | None = None, summary: str | None = None) -> str:
        _validate_scenario_notes(title, summary)
        with self._db() as db:
            value = self._save_scenario(db, revision, ref, scenario)
            if title is not None or summary is not None:
                _save_scenario_note(db, revision, ref, scenario["id"], title, summary)
            return value

    @staticmethod
    def _save_scenario(db, revision, ref, scenario):
        _hex(revision, 32)
        if not ref or not isinstance(scenario, dict) or not isinstance(scenario.get("id"), str) or not scenario["id"]:
            raise ValueError("scenario id and ref are required")
        text = _json(scenario)
        digest = hashlib.sha256(text.encode()).hexdigest()
        existing = db.execute("SELECT 1 FROM scenarios WHERE revision=? AND ref=? AND id=?",
                              (revision, ref, scenario["id"])).fetchone()
        count = db.execute("SELECT count(*) FROM scenarios WHERE revision=? AND ref=?", (revision, ref)).fetchone()[0]
        if existing is None and count >= MAX_SCENARIOS:
            raise ValueError("scenario capacity reached")
        db.execute("INSERT OR REPLACE INTO scenarios VALUES (?, ?, ?, ?, ?)",
                   (revision, ref, scenario["id"], digest, text))
        return digest

    def scenario_ids(self, revision: str) -> dict[str, list[str]]:
        _hex(revision, 32)
        with self._db() as db:
            rows = db.execute("SELECT ref,id FROM scenarios WHERE revision=? ORDER BY ref,id", (revision,))
            result = {}
            for row in rows:
                result.setdefault(row["ref"], []).append(row["id"])
            return result

    @staticmethod
    def _check_run_capacity(db) -> None:
        if db.execute("SELECT count(*) FROM runs").fetchone()[0] >= MAX_RUNS:
            raise Refusal("runs-full", "run capacity reached")
        if db.execute("SELECT count(*) FROM runs WHERE status IN ('queued','running')").fetchone()[0] >= MAX_PENDING:
            raise Refusal("queue-full", "pending run capacity reached")

    def check_run_capacity(self) -> None:
        """Refuse a run the queue cannot take, before anything is reclaimed for it."""
        with self._db() as db:
            self._check_run_capacity(db)

    def enqueue(self, revision: str, design_sha256: str, ref: str, scenario_id: str,
                kind: str, origin: str, *, source_run: str | None = None,
                circuit_sha256: str | None = None, run_id: str | None = None,
                work: dict | None = None) -> dict:
        """Put a run into the queue. `work` says who asked, how, and how many seconds it may take."""
        _hex(revision, 32)
        _hex(design_sha256, 64)
        if circuit_sha256 is not None:
            _hex(circuit_sha256, 64)
        if run_id is not None:
            _hex(run_id, 32)
        if kind not in ("qualification", "experiment") or origin not in ("hosted", "local"):
            raise ValueError("invalid run kind or origin")
        if source_run is not None and kind != "experiment":
            raise ValueError("source run requires an experiment")
        with self._db() as db:
            self._check_run_capacity(db)
            assignment = db.execute("SELECT * FROM assignments WHERE revision=? AND ref=?", (revision, ref)).fetchone()
            if assignment is None:
                raise ValueError("assignment missing")
            if source_run is not None:
                source_row = db.execute("SELECT * FROM runs WHERE id=?", (source_run,)).fetchone()
                source = self._run(source_row)
                if (source["revision"] != revision or source["ref"] != ref
                        or source["design_sha256"] != design_sha256
                        or source["scenario"].get("id") != scenario_id
                        or source["target"] != assignment["target"]):
                    raise ValueError("source run does not match current configuration")
                image = source["image"]
                scenario_text = source_row["scenario"]
                digest = source["digest"]
            else:
                scenario = db.execute("SELECT * FROM scenarios WHERE revision=? AND ref=? AND id=?",
                                      (revision, ref, scenario_id)).fetchone()
                if scenario is None:
                    raise ValueError("scenario missing")
                image = assignment["image"]
                scenario_text = scenario["scenario"]
                digest = scenario["digest"]
            if kind == "qualification":
                check_evidence(json.loads(scenario_text))
            run_id = run_id or uuid.uuid4().hex
            db.execute(
                """INSERT INTO runs (id,revision,design_sha256,ref,target,image,scenario,digest,
                   kind,origin,status,checks,engine,circuit_sha256,submitted)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'queued','[]','',?,?)""",
                (run_id, revision, design_sha256, ref, assignment["target"], image,
                 scenario_text, digest, kind, origin, circuit_sha256, time.time()),
            )
            if work is not None:
                works.insert(db, run_id, work)
            return self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())

    def enqueue_session(self, revision: str, design_sha256: str, ref: str, scenario: dict,
                        kind: str, origin: str, *, circuit_sha256: str | None = None,
                        run_id: str | None = None, work: dict | None = None) -> dict:
        _hex(revision, 32)
        _hex(design_sha256, 64)
        if circuit_sha256 is not None:
            _hex(circuit_sha256, 64)
        if run_id is not None:
            _hex(run_id, 32)
        if kind not in (*SESSION_KINDS, "experiment") or origin not in ("hosted", "local"):
            raise ValueError("invalid run kind or origin")
        if not ref or not isinstance(scenario, dict) or not isinstance(scenario.get("id"), str) or not scenario["id"]:
            raise ValueError("scenario id and ref are required")
        text = _json(scenario)
        digest = hashlib.sha256(text.encode()).hexdigest()
        with self._db() as db:
            self._check_run_capacity(db)
            assignment = db.execute("SELECT * FROM assignments WHERE revision=? AND ref=?", (revision, ref)).fetchone()
            if assignment is None:
                raise ValueError("assignment missing")
            if kind in SESSION_KINDS:
                rows = db.execute(
                    "SELECT id FROM runs WHERE kind IN ('start','live') AND status NOT IN ('queued','running') "
                    "ORDER BY seq"
                ).fetchall()
                for row in rows[:max(0, len(rows) - MAX_SESSIONS + 1)]:
                    self._delete_run(db, row["id"])
            run_id = run_id or uuid.uuid4().hex
            db.execute(
                """INSERT INTO runs (id,revision,design_sha256,ref,target,image,scenario,digest,
                   kind,origin,status,checks,engine,circuit_sha256,submitted)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'queued','[]','',?,?)""",
                (run_id, revision, design_sha256, ref, assignment["target"], assignment["image"],
                 text, digest, kind, origin, circuit_sha256, time.time()),
            )
            if work is not None:
                works.insert(db, run_id, work)
            return self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())

    def get(self, run_id: str) -> dict:
        with self._read() as db:
            return self._run(_known(db, run_id))

    def active(self, kind: str) -> list[dict]:
        with self._read() as db:
            rows = db.execute("SELECT * FROM runs WHERE kind=? AND status IN ('queued','running') ORDER BY seq", (kind,))
            return [self._run(row) for row in rows]

    def recent(self, revision: str) -> list[dict]:
        """The last hundred runs of a revision, and open ones that are older."""
        _hex(revision, 32)
        with self._read() as db:
            rows = db.execute("""SELECT * FROM runs WHERE revision=:revision AND (status IN ('queued','running') OR seq IN
                (SELECT seq FROM runs WHERE revision=:revision ORDER BY seq DESC LIMIT 100)) ORDER BY seq DESC""",
                              {"revision": revision})
            return [self._run(row) for row in rows]

    def older(self, revision: str, limit: int = 30) -> list[dict]:
        _hex(revision, 32)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("invalid limit")
        with self._read() as db:
            rows = db.execute("SELECT * FROM runs WHERE revision!=? ORDER BY seq DESC LIMIT ?", (revision, limit))
            return [self._run(row) for row in rows]

    def run_times(self, run_ids) -> dict[str, dict]:
        if len(run_ids) > 200:
            raise ValueError("too many run ids")
        if not run_ids:
            return {}
        placeholders = ",".join("?" for _ in run_ids)
        with self._read() as db:
            rows = db.execute(
                f"SELECT id,submitted,claimed,finished FROM runs WHERE id IN ({placeholders})", tuple(run_ids)
            )
            return {row["id"]: {"submitted": row["submitted"], "started": row["claimed"],
                                "finished": row["finished"]} for row in rows}

    def endings(self, run_ids: list[str]) -> dict[str, str]:
        """How those runs ended that did not end by themselves."""
        with self._read() as db:
            return _endings(db, run_ids)

    def queued(self, origin: str) -> list[dict]:
        """The runs that wait for a worker, oldest first."""
        with self._read() as db:
            rows = db.execute("SELECT * FROM runs WHERE origin=? AND status='queued' ORDER BY seq", (origin,)).fetchall()
            return [_followed(db, row) for row in rows]

    def claim(self, origin: str, run_id: str | None = None, *, timeout: float = LOCKED_SECONDS) -> dict | None:
        """Begin the oldest run that may begin, or this one if it may. Raises sqlite3.OperationalError, and begins none, if
        the ledger stays locked for longer than `timeout` seconds."""
        if origin not in ("hosted", "local"):
            raise ValueError("invalid origin")
        with self._db(timeout) as db:
            row = db.execute(
                """SELECT candidate.* FROM runs candidate
                   WHERE candidate.origin=:origin AND candidate.status='queued'
                   AND (:run_id IS NULL OR candidate.id=:run_id)
                   AND (candidate.kind!='qualification' OR NOT EXISTS (
                       SELECT 1 FROM runs active WHERE active.kind='qualification'
                       AND active.status='running'
                       AND (active.design_sha256=candidate.design_sha256 OR
                           (active.circuit_sha256 IS NOT NULL
                            AND active.circuit_sha256=candidate.circuit_sha256))
                       AND active.ref=candidate.ref AND active.target=candidate.target
                       AND active.digest=candidate.digest))
                   ORDER BY candidate.seq LIMIT 1""", {"origin": origin, "run_id": run_id}
            ).fetchone()
            if row is None:
                return None
            db.execute("UPDATE runs SET status='running', claimed=? WHERE id=?", (time.time(), row["id"]))
            db.execute("UPDATE work SET state='running', waits_for=NULL, ahead=0 WHERE run_id=?", (row["id"],))
            if row["kind"] not in SESSION_KINDS:
                db.execute("INSERT INTO run_transitions (run_id,transition) VALUES (?,'start')", (row["id"],))
            return self._run(_known(db, row["id"]))

    def exchange(self, run_id: str, **progress) -> dict:
        """Write how far an open run is, and return its row of `work`: who asked for Stop, and how long it may take now.

        A run of an older version gets its row here, and takes `max_seconds` if it has none."""
        with self._db() as db:
            _known(db, run_id)
            return works.exchange(db, run_id, progress)

    def mark_seen(self, run_ids: Iterable[str]) -> None:
        """Keep those of these runs that still wait from ending as runs that no worker has seen."""
        with self._db() as db:
            works.mark_seen(db, run_ids)

    def settle(self, run_id: str, code: str, seconds: float) -> str | None:
        """Decide once how a run ends. Returns the code that counts, or None if a run at its limit has got more time."""
        with self._db() as db:
            _known(db, run_id)
            return works.settle(db, run_id, code, seconds)

    def ask_to_stop(self, run_id: str, by: str) -> bool:
        """Whether a worker still has to end the run. One that waits ends here."""
        with self._db() as db:
            run = _known(db, run_id)
            if run["status"] not in ("queued", "running") or not works.ask_to_stop(db, run_id, by):
                return False
            if run["status"] == "running":
                return True
            works.settle(db, run_id, works.STOPPED)
            status, checks = _early_result(run, works.row_of(db, run_id))
            self._end(db, run, status, checks, checks[0]["detail"])
            return False

    def raise_open(self, seconds: float, run_id: str | None = None) -> None:
        """Give all open runs at least so much time, or only this one."""
        with self._db() as db:
            works.raise_limits(db, seconds, run_id)

    def expire(self, live: set[str]) -> None:
        """End the running runs whose worker is gone. The caller holds the staging lock and names all the others."""
        with self._db() as db:
            for row in db.execute("SELECT id FROM runs WHERE status='running'").fetchall():
                if row["id"] not in live:
                    self._abandon(db, row["id"], WORKER_GONE, time.time())

    def append(self, run_id: str, events: list[dict]) -> None:
        if not isinstance(events, list) or any(not isinstance(event, dict) for event in events):
            raise ValueError("events must be a list of objects")
        texts = [_json(event) for event in events]
        with self._db() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            run = self._run(row)
            if run["status"] != "running":
                raise ValueError("run is not running")
            count = db.execute("SELECT count(*) FROM events WHERE run_id=?", (run_id,)).fetchone()[0]
            if count + len(texts) > MAX_EVENTS:
                raise CapacityReached("event capacity reached")
            size = sum(len(text.encode()) for text in texts)
            if row["trace_bytes"] + size > MAX_TRACE_BYTES:
                raise CapacityReached("trace capacity reached")
            db.executemany("INSERT INTO events VALUES (?, ?, ?)",
                           [(run_id, count + i + 1, text) for i, text in enumerate(texts)])
            db.execute("UPDATE runs SET trace_bytes=trace_bytes+? WHERE id=?", (size, run_id))
            db.execute("UPDATE work SET last_seq=? WHERE run_id=?", (count + len(texts), run_id))

    def record(self, run_id: str, events: list[dict], serial: bytes, *, capacity: Capacity | None = None) -> None:
        """Add to the record of a run. Its events come in the order of time. Without a capacity it has no fixed size.

        Raises CapacityReached, and adds nothing, if the events do not fit."""
        if len(events) > MAX_BATCH_EVENTS or not isinstance(serial, bytes):
            raise ValueError("invalid batch")
        texts = [_json(event) for event in events]
        size = sum(len(text.encode()) for text in texts)
        with self._db() as db:
            run = _known(db, run_id)
            if run["status"] != "running":
                raise ValueError("run is not running")
            works.ensure(db, run_id)
            if capacity is not None and works.row_of(db, run_id)["last_seq"] + len(texts) > capacity.events:
                raise CapacityReached("event capacity reached")
            if capacity is not None and run["trace_bytes"] + size > capacity.trace_bytes:
                raise CapacityReached("trace capacity reached")
            if texts:
                records.add_events(db, run_id, texts, events)
                db.execute("UPDATE runs SET trace_bytes=trace_bytes+? WHERE id=?", (size, run_id))
            if serial and capacity is None:
                records.add_serial(db, run_id, serial)
            elif serial:
                records.add_beginning(db, run_id, serial, records.printed_bytes(db, run_id) + len(serial))

    def keep_last_serial(self, run_id: str, last: LastSerial) -> None:
        """Add what a failed run printed last. Of evidence only the beginning of the output is kept.

        If a piece before it was lost, only the size of the whole output is noted."""
        with self._db() as db:
            run = _known(db, run_id)
            if run["status"] != "running":
                raise ValueError("run is not running")
            works.ensure(db, run_id)
            beginning = b""
            if run["kind"] == "qualification":
                beginning = last.data if last.start == records.printed_bytes(db, run_id) else b""
            elif last.data and last.start == records.serial_bytes(db, run_id):
                records.add_serial(db, run_id, last.data)
            records.add_beginning(db, run_id, beginning, last.printed)

    def trace(self, run_id: str, after: int = 0, limit: int = MAX_PAGE_EVENTS) -> dict:
        with self._read() as db:
            return _trace(db, run_id, after, limit)

    def seek(self, run_id: str, from_ns: int, limit: int = MAX_PAGE_EVENTS) -> dict:
        """A page of `trace` that starts at this time. Its `state` has the last events of every pin before it.

        Every record can be read from time 0. Any other time takes a record in the order of time."""
        if not _is_count(from_ns, 0) or not _is_count(limit, 1, MAX_PAGE_EVENTS):
            raise ValueError("invalid trace cursor or limit")
        with self._read() as db:
            run = _known(db, run_id)
            if from_ns:
                _check_order(db, run)
            return records.seek(db, run_id, from_ns, limit)

    def marks(self, run_id: str, from_ns: int, to_ns: int, most: int = MAX_MARKS) -> dict:
        """Places in a long record with the last events of every pin, for an overview, and the number of events between the times."""
        if not _is_count(from_ns, 0) or not _is_count(to_ns, from_ns) or not _is_count(most, 1, MAX_MARKS):
            raise ValueError("invalid times")
        with self._read() as db:
            _check_order(db, _known(db, run_id))
            return records.marks(db, run_id, from_ns, to_ns, most)

    def serial(self, run_id: str, after: int | None = None, limit: int = 65536) -> dict:
        """The beginning of the output as text, or with `after` a piece of it in base64."""
        with self._read() as db:
            if after is not None:
                return _serial_page(db, run_id, after, limit)
            _known(db, run_id)
            return records.serial_text(db, run_id)

    def finish(self, run_id: str, status: str, checks: list[dict], engine: str,
               serial: bytes | None = None) -> None:
        if status not in ("pass", "fail", "unknown", "error") or not isinstance(checks, list) or not isinstance(engine, str):
            raise ValueError("invalid result")
        if serial is not None and not isinstance(serial, bytes):
            raise ValueError("invalid serial")
        with self._db() as db:
            run = _known(db, run_id)
            if run["status"] != "running":
                raise ValueError("run is not running")
            if status == "error":
                works.lose_result(db, run_id, works.CRASHED)
                status, checks = _early_result(run, works.row_of(db, run_id)) or (status, checks)
            status, checks = self._with_commands(db, run, status, checks)
            if serial is not None and status != "error":
                db.execute("INSERT INTO serial VALUES (?, ?, ?)",
                           (run_id, serial[:MAX_SERIAL_BYTES], len(serial)))
            self._end(db, run, status, checks, engine)

    def _with_commands(self, db, run, status: str, checks: list[dict]) -> tuple[str, list[dict]]:
        """The result of a run once its inputs are counted: those that never arrived, and those that arrived wrong."""
        run_id, work = run["id"], works.row_of(db, run["id"])
        if work is not None and work["ending"] not in (None, works.DONE):
            self._drop_commands(db, run_id)
        if interactive(run["kind"]) and (
            (run["kind"] == "experiment"
             and db.execute("SELECT 1 FROM commands WHERE run_id=? LIMIT 1", (run_id,)).fetchone())
            or db.execute("SELECT 1 FROM command_faults WHERE run_id=?", (run_id,)).fetchone()
        ):
            status = "error"
            checks = [{"status": "error", "detail": "Unobserved interactive commands"}]
        if run["kind"] == "live":
            db.execute("DELETE FROM commands WHERE run_id=?", (run_id,))
        return status, checks

    @staticmethod
    def _drop_commands(db, run_id: str) -> None:
        """Inputs that had not arrived when the run was ended are no fault of it."""
        from tracecad.firmware.runs import dropped_text

        dropped = db.execute("DELETE FROM commands WHERE run_id=?", (run_id,)).rowcount
        if dropped:
            work, note = works.row_of(db, run_id), dropped_text(dropped)
            reason = f"{work['reason']} {note}" if work is not None and work["reason"] else note
            db.execute("UPDATE work SET reason=? WHERE run_id=?", (reason, run_id))

    @staticmethod
    def _end(db, run, status: str, checks: list[dict], engine: str, now: float | None = None) -> None:
        """Close an open run, its record and its row of `work`."""
        run_id = run["id"]
        db.execute("UPDATE runs SET status=?, checks=?, engine=?, finished=? WHERE id=?",
                   (status, _json(checks), engine, time.time() if now is None else now, run_id))
        records.keep_beginning(db, run_id)
        works.close(db, run_id, works.CRASHED if status == "error" else works.DONE)
        if run["kind"] not in SESSION_KINDS:
            db.execute("INSERT INTO run_transitions (run_id,transition) VALUES (?,'finish')", (run_id,))

    def _abandon(self, db, run_id: str, detail: str, now: float) -> None:
        run = db.execute("SELECT * FROM runs WHERE id=? AND status='running'", (run_id,)).fetchone()
        if run is None:
            return
        works.lose_result(db, run_id, works.INTERRUPTED)
        status, checks = "error", [{"status": "error", "detail": detail}]
        if early := _early_result(run, works.row_of(db, run_id)):
            status, checks = self._with_commands(db, run, *early)
        self._end(db, run, status, checks, detail, now)

    def abandon(self, run_id: str) -> None:
        with self._db() as db:
            self._abandon(db, run_id, WORKER_GONE, time.time())

    def expire_queued(self, max_age_s: float, now: float | None = None) -> None:
        """End hosted queued runs that no worker has seen for max_age_s; without a submission time they count from now."""
        if not isinstance(max_age_s, (int, float)) or max_age_s <= 0:
            raise ValueError("invalid queue limit")
        moment = time.time() if now is None else now
        with self._db() as db:
            db.execute("UPDATE runs SET submitted=? WHERE status='queued' AND origin='hosted' AND submitted IS NULL",
                       (moment,))
            stale = db.execute(
                """SELECT * FROM runs WHERE status='queued' AND origin='hosted'
                   AND max(submitted, coalesce((SELECT seen FROM work WHERE run_id=runs.id), 0))<=?""",
                (moment - max_age_s,),
            ).fetchall()
            for run in stale:
                db.execute("UPDATE work SET reason=? WHERE run_id=?", (UNTAKEN, run["id"]))
                detail = "no firmware worker took this run"
                self._end(db, run, "error", [{"status": "error", "detail": detail}], detail, moment)

    def usage(self, run_id: str) -> dict:
        """For the books. Waiting and pauses count only where nobody has kept the time of work."""
        with self._read() as db:
            row = _known(db, run_id)
            work = works.row_of(db, run_id)
            started, finished = row["claimed"], row["finished"]
            worked = None
            if started is not None and finished is not None:
                worked = work["seconds"] if work is not None and row["kind"] != "qualification" else finished - started
            return {
                "status": row["status"],
                "started_at": int(started) if started is not None else None,
                "finished_at": int(finished) if finished is not None else None,
                "duration_ms": max(0, int(worked * 1000)) if worked is not None else None,
            }

    @staticmethod
    def _database_bytes(db) -> int:
        pages = db.execute("PRAGMA page_count").fetchone()[0] - db.execute("PRAGMA freelist_count").fetchone()[0]
        return pages * db.execute("PRAGMA page_size").fetchone()[0]

    @staticmethod
    def _retained_usage(db, root: Path, inodes: dict[tuple[int, int], int] | None = None) -> tuple[int, dict[tuple[int, int], int]]:
        """What the owner of the project pays for. The rest of a removed record is on its way out and counts no more."""
        has_work = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'work'").fetchone()
        left = db.execute(f"SELECT coalesce(sum(left_bytes),0) FROM work WHERE {IS_RUBBISH}").fetchone()[0] if has_work else 0
        return Ledger._database_bytes(db) - left, Ledger._image_usage(root) if inodes is None else inodes

    @staticmethod
    def _image_usage(root: Path) -> dict[tuple[int, int], int]:
        """The stored images, by inode. An image is charged once however many names it has."""
        inodes = {}
        images = root / "images"
        if images.is_dir():
            for path in images.iterdir():
                if path.is_file() and not path.is_symlink():
                    stat = path.stat()
                    inodes[(stat.st_dev, stat.st_ino)] = stat.st_size
        return inodes

    def _retained_bytes(self, db) -> int:
        size, inodes = self._retained_usage(db, self.root)
        return size + sum(inodes.values())

    def retained_usage(self) -> tuple[int, dict[tuple[int, int], int]]:
        with self._read() as db:
            return self._retained_usage(db, self.root)

    def retained_bytes(self) -> int:
        with self._read() as db:
            return self._retained_bytes(db)

    def disposable(self) -> list[dict]:
        """List completed non-evidence runs and their retained content estimate."""
        with self._db() as db:
            return _disposable(db)

    def clear_selected(self, ids: list[str]) -> int:
        """Remove the whole selection only if every run remains disposable."""
        with self._db() as db:
            for run_id in ids:
                row = db.execute(
                    f"SELECT 1 FROM runs WHERE id=? AND {IS_DISPOSABLE}", (run_id,)
                ).fetchone()
                if row is None:
                    raise ValueError("run is missing or protected")
            before = self._retained_bytes(db)
            for run_id in set(ids):
                self._delete_run(db, run_id)
            return before - self._retained_bytes(db)

    @staticmethod
    def _delete_run(db, run_id: str) -> None:
        """Remove a run from all lists. A long record goes in pieces, by `purge`."""
        work, output = works.row_of(db, run_id), records.serial_bytes(db, run_id)
        if work is not None and (work["last_seq"] > PURGE_ROWS or output > LONG_SERIAL_BYTES):
            # Its rows take more room than their contents, so this promises too little rather than too much.
            db.execute("UPDATE work SET left_bytes=?+(SELECT trace_bytes FROM runs WHERE id=run_id) WHERE run_id=?", (output, run_id))
        else:
            for table in ("events", "serial_parts", "marks", "work"):
                db.execute(f"DELETE FROM {table} WHERE run_id=?", (run_id,))
        for table in ("commands", "command_faults", "run_transitions", "serial"):
            db.execute(f"DELETE FROM {table} WHERE run_id=?", (run_id,))
        db.execute("DELETE FROM runs WHERE id=?", (run_id,))

    def purge(self, rows: int = PURGE_ROWS) -> bool:
        """Remove a piece of what removed runs left. Whether there is more."""
        with self._read() as db:
            if db.execute(RUBBISH).fetchone() is None:
                return False
        with self._db() as db:
            began = time.monotonic()
            has_more = self._purge(db, rows)
        if has_more:  # SQLite keeps no queue. Writers who wait only get in if this leaves gaps.
            time.sleep(max(LEAST_GAP_SECONDS, time.monotonic() - began))
        return has_more

    def _purge(self, db, rows: int) -> bool:
        if (row := db.execute(RUBBISH).fetchone()) is None:
            return False
        before = self._database_bytes(db)
        if records.remove_some(db, row["run_id"], rows):
            db.execute("DELETE FROM work WHERE run_id=?", (row["run_id"],))
        else:
            db.execute("UPDATE work SET left_bytes=max(0,left_bytes-?) WHERE run_id=?",
                       (before - self._database_bytes(db), row["run_id"]))
        return db.execute(RUBBISH).fetchone() is not None

    def reclaim(self, revision: str, needed: int, shared_inodes: set[tuple[int, int]] | None = None) -> int:
        """Remove only reclaimable data, so image errors leave a safe partial result without evidence loss."""
        _hex(revision, 32)
        with self._db() as db:
            if needed <= 0:
                return 0
            before_db, inodes = self._retained_usage(db, self.root)
            image_bytes = sum(inodes.values())
            before = before_db + image_bytes
            images = self.root / "images"
            files = []
            if images.is_dir():
                for path in images.iterdir():
                    if path.is_file() and not path.is_symlink():
                        stat = path.stat()
                        files.append((stat.st_mtime, path.name, path))
            rows = db.execute(
                f"SELECT id FROM runs WHERE {IS_DISPOSABLE} ORDER BY coalesce(finished, claimed, 0), seq"
            ).fetchall()

            freed = 0
            db.execute("SAVEPOINT reclaim")
            for row in rows:
                self._delete_run(db, row["id"])
                database_bytes, _ = self._retained_usage(db, self.root, inodes)
                freed = before - (database_bytes + image_bytes)
                if freed >= needed:
                    break
            protected = _protected_images(db, revision)
            selected = []
            expected = freed
            remaining = {}
            for _, _, path in files:
                info = path.stat()
                key = (info.st_dev, info.st_ino)
                remaining[key] = remaining.get(key, 0) + 1
            for _, name, path in sorted(files):
                if expected < needed and name not in protected:
                    info = path.stat()
                    key = (info.st_dev, info.st_ino)
                    if _is_shared(info, shared_inodes):
                        continue
                    remaining[key] -= 1
                    selected.append(path)
                    if remaining[key] == 0:  # The last name of an unshared image: its bytes come back.
                        expected += info.st_size
            if expected < needed:
                db.execute("ROLLBACK TO reclaim")
                freed, selected = 0, []
            db.execute("RELEASE reclaim")
        remaining = {}
        for _, _, path in files:
            try:
                info = path.stat()
            except OSError:
                continue
            key = (info.st_dev, info.st_ino)
            remaining[key] = remaining.get(key, 0) + 1
        unlinked_digests = []
        for path in selected:
            try:
                info = path.stat()
                path.unlink()
            except OSError:
                continue
            unlinked_digests.append(path.name)
            key = (info.st_dev, info.st_ino)
            remaining[key] -= 1
            if (key not in shared_inodes and remaining[key] == 0
                    if shared_inodes is not None else info.st_nlink <= 1):
                freed += info.st_size
        if unlinked_digests:
            with self._db() as db:
                db.executemany("DELETE FROM build_parts WHERE image=?", [(digest,) for digest in unlinked_digests])
        return freed

    def pending(self) -> int:
        with self._read() as db:
            return db.execute("SELECT count(*) FROM runs WHERE status IN ('queued', 'running')").fetchone()[0]

    def inject(self, run_id: str, gpio: int, level: int | None = None, *, mv: int | None = None,
               pins: dict[str, str] | None = None) -> None:
        if (level is None) == (mv is None) or type(gpio) is not int or gpio < 0:
            raise ValueError("invalid GPIO command")
        if mv is not None:
            if not 32 <= gpio <= 39 or type(mv) is not int or not 0 <= mv <= 3300:
                raise ValueError("invalid GPIO command")
            command = {"gpio": gpio, "mv": mv}
        else:
            if type(level) is not int or level not in (0, 1):
                raise ValueError("invalid GPIO command")
            command = {"gpio": gpio, "level": level}
        with self._db() as db:
            run = self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            if mv is not None and run["kind"] != "live":
                raise ValueError("analog input requires a live run")
            work = works.row_of(db, run_id)
            has_ended = run["status"] != "running" or work is not None and not work["takes_inputs"]
            if not accepts_commands(run) or has_ended:
                raise ValueError("run is not a running experiment")
            state = _input_state(db, run_id)
            if mv is None:
                conflicts = state["analog"] | {item["gpio"] for item in run["scenario"].get("analog") or []}
            else:
                conflicts = state["digital"] | state["outputs"]
            if _same_net(gpio, conflicts, pins):
                message = "GPIO cannot be driven as analog now" if mv is not None else "GPIO cannot be driven now"
                raise Refusal("not-injectable", message)
            count = db.execute("SELECT count(*) FROM commands WHERE run_id=?", (run_id,)).fetchone()[0]
            if count >= MAX_COMMANDS:
                raise ValueError("command capacity reached")
            db.execute("INSERT INTO commands (run_id,command) VALUES (?,?)",
                       (run_id, _json(command)))

    def end_inputs(self, run_id: str) -> None:
        """Take no new input for this run, as if it had ended. Those that were taken before still count."""
        with self._db() as db:
            _known(db, run_id)
            works.end_inputs(db, run_id)

    def commands(self, run_id: str) -> list[dict]:
        with self._db() as db:
            run = self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            if not accepts_commands(run) or run["status"] != "running":
                raise ValueError("run is not a running experiment")
            rows = db.execute("SELECT command FROM commands WHERE run_id=? AND dispatched=0 ORDER BY seq",
                              (run_id,)).fetchall()
            db.execute("UPDATE commands SET dispatched=1 WHERE run_id=? AND dispatched=0", (run_id,))
            return [json.loads(row["command"]) for row in rows]

    def acknowledge(self, run_id: str, gpio: int, level: int | None = None, *, mv: int | None = None) -> None:
        """Acknowledge the next dispatched command after observing its live input."""
        matched = False
        with self._db() as db:
            run = self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            if not accepts_commands(run) or run["status"] != "running":
                raise ValueError("run is not a running experiment")
            row = db.execute(
                "SELECT seq,command FROM commands WHERE run_id=? AND dispatched=1 ORDER BY seq LIMIT 1",
                (run_id,),
            ).fetchone()
            expected = ({"gpio": gpio, "level": level} if level is not None and mv is None else
                        {"gpio": gpio, "mv": mv} if mv is not None and level is None else None)
            if row is not None and expected is not None and json.loads(row["command"]) == expected:
                db.execute("DELETE FROM commands WHERE seq=?", (row["seq"],))
                matched = True
            else:
                db.execute("INSERT OR IGNORE INTO command_faults VALUES (?)", (run_id,))
        if not matched:
            raise ValueError("unexpected interactive input observation")

    def snapshot(self, revision: str) -> dict:
        _hex(revision, 32)
        with self._read() as db:
            return self._snapshot(db, revision)

    @contextmanager
    def frozen(self, revision: str):
        _hex(revision, 32)
        with self._db() as db:
            yield self._snapshot(db, revision)

    @staticmethod
    def _snapshot(db, revision: str) -> dict:
        assignments = {row["ref"]: {"target": row["target"], "image": row["image"]}
                       for row in db.execute("SELECT * FROM assignments WHERE revision=?", (revision,))}
        scenarios = {}
        for row in db.execute("SELECT * FROM scenarios WHERE revision=?", (revision,)):
            scenarios.setdefault(row["ref"], {})[row["id"]] = {
                "digest": row["digest"], "scenario": json.loads(row["scenario"])}
        runs = [Ledger._run(row) for row in db.execute(
            "SELECT * FROM runs WHERE revision=? AND kind='qualification' ORDER BY seq", (revision,))]
        history = [Ledger._run(row) for row in db.execute(
            "SELECT * FROM runs WHERE kind='qualification' ORDER BY seq")]
        transitions = {}
        for row in db.execute("SELECT run_id,transition,seq FROM run_transitions ORDER BY seq"):
            transitions.setdefault(row["run_id"], {})[row["transition"]] = row["seq"]
        for run in history:
            run["started_order"] = transitions.get(run["id"], {}).get("start")
            run["finished_order"] = transitions.get(run["id"], {}).get("finish")
        exceptions = [json.loads(row["record"]) for row in db.execute(
            "SELECT record FROM exceptions WHERE revision=? ORDER BY seq", (revision,))]
        return {"assignments": assignments, "scenarios": scenarios, "runs": runs,
                "history": history, "exceptions": exceptions}

    def decide_exception(self, revision: str, decision) -> dict:
        """Evaluate and insert a decision under the same write transaction."""
        _hex(revision, 32)
        with self._db() as db:
            record = decision(self._snapshot(db, revision))
            self._insert_exception(db, record)
            return self._snapshot(db, revision)

    def exception(self, record: dict) -> None:
        with self._db() as db:
            self._insert_exception(db, record)

    def _insert_exception(self, db, record: dict) -> None:
        if not isinstance(record, dict):
            raise TypeError("invalid exception")
        _hex(record.get("revision"), 32)
        count = db.execute(
            "SELECT count(*) FROM exceptions WHERE revision=?", (record["revision"],)
        ).fetchone()[0]
        if count >= MAX_EXCEPTIONS:
            raise ValueError("exception capacity reached")
        db.execute("INSERT INTO exceptions (revision,record) VALUES (?,?)", (record["revision"], _json(record)))


class Reader:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.path = self.root / "ledger.sqlite3"

    def scenario_notes(self, revision: str) -> dict[str, dict[str, dict[str, str]]]:
        _hex(revision, 32)
        if not self.path.exists():
            return {}
        try:
            with self._db() as db:
                return _scenario_notes(db, revision)
        except sqlite3.OperationalError as error:
            message = str(error).lower()
            if "no such table" in message and "scenario_notes" in message:
                return {}
            raise

    def retained_usage(self) -> tuple[int, dict[tuple[int, int], int]]:
        """Images count even before the ledger exists: an interrupted transfer can leave one behind."""
        if not self.path.exists():
            return 0, Ledger._image_usage(self.root)
        with self._db() as db:
            return Ledger._retained_usage(db, self.root)

    @contextmanager
    def _db(self):
        if not self.path.exists():
            raise KeyError("run not found")
        with _reading(self.path, timeout=5) as db:
            yield db

    def _read_with_timeout(self, timeout: float = 0.5):
        return _reading(self.path, timeout=timeout)

    def find_build_part(self, part: str, sha256: str, size: int, *,
                        profile: str = _CLASSIC_BUILD_PROFILE, timeout: float = 0.5) -> list[dict]:
        """The stored images of this profile that contain this part, and where."""
        _check_build_part(part, sha256, size)
        offset = _build_bootloader_offset(profile)
        if not self.path.exists():
            return []
        with self._read_with_timeout(timeout) as db:
            if not _has_table(db, "build_parts"):
                return []
            return [dict(row) for row in db.execute(
                """SELECT item.image,item.offset,item.size FROM build_parts item
                   JOIN build_parts boot ON boot.image=item.image AND boot.part='bootloader'
                   WHERE item.part=? AND item.sha256=? AND item.size=? AND boot.offset=?
                   ORDER BY item.image""", (part, sha256, size, offset))]

    def find_assembled_image(self, boot_sha: str, part_sha: str, app_sha: str, *,
                             profile: str = _CLASSIC_BUILD_PROFILE, timeout: float = 0.5) -> list[str]:
        """The stored images of this profile built from exactly these three parts."""
        for digest in (boot_sha, part_sha, app_sha):
            _hex(digest, 64)
        offset = _build_bootloader_offset(profile)
        if not self.path.exists():
            return []
        with self._read_with_timeout(timeout) as db:
            if not _has_table(db, "build_parts"):
                return []
            return [row["image"] for row in db.execute(
                """SELECT boot.image FROM build_parts boot
                   JOIN build_parts partitions ON partitions.image=boot.image AND partitions.part='partitions'
                   JOIN build_parts firmware ON firmware.image=boot.image AND firmware.part='firmware'
                   WHERE boot.part='bootloader' AND boot.sha256=? AND partitions.sha256=? AND firmware.sha256=?
                     AND boot.offset=?
                   ORDER BY boot.image""", (boot_sha, part_sha, app_sha, offset))]

    def reclaimable_upper_bound(self, revision: str,
                                shared_inodes: set[tuple[int, int]] | None = None) -> tuple[int, int]:
        """An estimate of the most bytes `Ledger.reclaim` can free, and the number of images it can remove."""
        db_upper_bytes, images_bytes, image_count = self.reclaimable_breakdown(revision, shared_inodes)
        return db_upper_bytes + images_bytes, image_count

    def reclaimable_breakdown(self, revision: str,
                              shared_inodes: set[tuple[int, int]] | None = None) -> tuple[int, int, int]:
        """The most bytes that `Ledger.reclaim` can free from runs, those of images, and the number of these images."""
        _hex(revision, 32)
        if not self.path.exists():
            return 0, *self._removable_images(set(), shared_inodes)
        with self._db() as db:
            return self._disposable_bytes(db), *self._removable_images(_protected_images(db, revision), shared_inodes)

    def _disposable_bytes(self, db) -> int:
        has_trace_bytes = any(row["name"] == "trace_bytes" for row in db.execute("PRAGMA table_info(runs)"))
        # A ledger of an older version has no such column, and a reader does not add it.
        trace_bytes = "trace_bytes" if has_trace_bytes else _EVENT_BYTES
        runs = db.execute(f"SELECT id,{trace_bytes} AS trace_bytes FROM runs WHERE {IS_DISPOSABLE}").fetchall()
        estimate = sum(2 * (run["trace_bytes"] + _serial_size(db, run["id"]))
                       + EVENT_OVERHEAD_BYTES * _event_count(db, run["id"]) + RUN_OVERHEAD_BYTES for run in runs)
        return min(max(0, Ledger._retained_usage(db, self.root)[0]), estimate)

    def _removable_images(self, protected: set[str], shared_inodes: set[tuple[int, int]] | None) -> tuple[int, int]:
        """The bytes and names of the images that nothing keeps. One protected name keeps all names of an inode."""
        images = self.root / "images"
        if not images.is_dir():
            return 0, 0
        sizes, kept, names = {}, set(), []
        for path in images.iterdir():
            if not path.is_file() or path.is_symlink():
                continue
            info = path.stat()
            key = (info.st_dev, info.st_ino)
            sizes[key] = info.st_size
            names.append(key)
            if path.name in protected or _is_shared(info, shared_inodes):
                kept.add(key)
        return (sum(size for key, size in sizes.items() if key not in kept),
                sum(key not in kept for key in names))

    def snapshot(self, revision: str) -> dict:
        _hex(revision, 32)
        if not self.path.exists():
            return {"assignments": {}, "scenarios": {}, "runs": [], "history": []}
        with self._db() as db:
            return Ledger._snapshot(db, revision)

    def run(self, run_id) -> dict:
        with self._db() as db:
            return Ledger._run(_known(db, run_id))

    def events(self, run_id, after: int = 0, limit: int = MAX_PAGE_EVENTS) -> dict:
        with self._db() as db:
            return _trace(db, run_id, after, limit)

    def serial(self, run_id: str, after: int, limit: int = 65536) -> dict:
        with self._db() as db:
            return _serial_page(db, run_id, after, limit)

    def levels(self, run_id) -> dict[int, object]:
        with self._db() as db:
            _known(db, run_id)
            return records.levels(db, run_id)

    def input_state(self, run_id: str) -> dict[str, set[int]]:
        with self._db() as db:
            _known(db, run_id)
            return _input_state(db, run_id)

    def followed(self, run_id: str) -> dict:
        """A run with `submitted`, `claimed`, `finished`, the number of its `events` and its row of `work`."""
        with self._db() as db:
            return _followed(db, _known(db, run_id))

    def open_and_recent(self) -> list[dict]:
        """All open runs, and the last ones of a day that did not end by themselves, newest first."""
        with self._db() as db:
            rows = db.execute("SELECT * FROM runs WHERE status IN ('queued','running')").fetchall()
            if works.is_kept(db):
                rows += db.execute(
                    """SELECT runs.* FROM runs JOIN work ON work.run_id=runs.id
                       WHERE status NOT IN ('queued','running') AND ending!=? AND finished>=? ORDER BY finished DESC LIMIT ?""",
                    (works.DONE, time.time() - KEPT_SECONDS, MAX_ENDED)).fetchall()
            return [_followed(db, row) for row in sorted(rows, key=lambda row: -row["seq"])]

    def endings(self, run_ids: list[str]) -> dict[str, str]:
        """How those runs ended that did not end by themselves."""
        with self._db() as db:
            return _endings(db, run_ids)
