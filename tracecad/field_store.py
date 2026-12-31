"""Requests, states and files of the field calculations that follow Lab runs, kept beside the Lab results.

The page, agents and the command line ask here; tracecad.field_jobs calculates. A row belongs to one stored result and
leaves with it. Its token names one request, so work for a request that was replaced can never be published.

Beside the fields lie the records: the currents that a Lab run left, from which its fields are calculated.
"""

import fcntl
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import time
import uuid
from collections import Counter, deque
from collections.abc import Callable
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from . import field_traces, lab_results, lab_runs
from .fields import Options
from .lab_runs import texts

_LOG = logging.getLogger(__name__)

MAX_BYTES = 128 * 1024 * 1024
MAX_RECORD_BYTES = 256 * 1024 * 1024
REMEMBERED = ("placement", "stack")
FILES = {".trcf", ".traces", ".kicad_pcb"}
MAX_PRECISE = 8  # Waiting requests for one net's precise impedance, per project.
ACTIVE = ("recording", "calculating")
OPEN = ("waiting", *ACTIVE)
HANDOVER_SECONDS = 600  # Until then a new record waits for the request that follows it, however many others come.
SETTLED_NS = 2 * 10**9  # Older than any file system's clock tick, so a later change shows in the time of the file.
FIELD_LOCK, IMPEDANCE_LOCK = "fields.lock", "impedance.lock"  # No project slug has a dot, so neither is a project's lock.
ALL_NETS = "*"
NO_STATE = {"fields": "none", "fields_code": None}


class Code(StrEnum):
    """Why a calculation has the state it has. The page chooses its text and action by these names."""

    NOT_CALCULATED = "NOT_CALCULATED"
    REPLACED = "REPLACED"
    EVICTED = "EVICTED"
    OUTDATED = "OUTDATED"
    QUEUED = "QUEUED"
    INTERRUPTED = "INTERRUPTED"
    BUILT_IN_MODEL = "BUILT_IN_MODEL"
    PRIVATE_MODEL = "PRIVATE_MODEL"
    NO_WAVEFORM = "NO_WAVEFORM"
    FIRMWARE_LOOP = "FIRMWARE_LOOP"
    DIGITAL_BENCH = "DIGITAL_BENCH"
    NOT_ROUTED = "NOT_ROUTED"
    NOT_FILLED = "NOT_FILLED"
    NOT_REPRODUCED = "NOT_REPRODUCED"
    NOT_CALCULABLE = "NOT_CALCULABLE"
    TOO_LARGE = "TOO_LARGE"
    TIMEOUT = "TIMEOUT"
    CRASHED = "CRASHED"
    STOPPED_TWICE = "STOPPED_TWICE"
    STOPPED = "STOPPED"
    RECORDING = "RECORDING"
    NOT_RECORDED = "NOT_RECORDED"
    TOO_MANY_SAMPLES = "TOO_MANY_SAMPLES"


@dataclass(frozen=True)
class Reason:
    code: Code
    text: str


NOT_CALCULATED = Reason(Code.NOT_CALCULATED, "Nobody has asked for the fields of this result yet.")
REPLACED = Reason(Code.REPLACED, "A newer request took its place. Start it again to see this result's fields.")
EVICTED = Reason(Code.EVICTED, "Its data was removed, usually to make room for newer results. Start it again to see this result's fields.")
OUTDATED = Reason(Code.OUTDATED, "Calculated with another version of the solver or the method. Start it again.")
QUEUED = Reason(Code.QUEUED, "Waiting for its turn. Previews, checks and manufacturing files go first.")
INTERRUPTED = Reason(Code.INTERRUPTED, "The worker stopped in the middle. The calculation starts again when the worker is back.")
STOPPED = Reason(Code.STOPPED, "The calculation was stopped.")


class InvalidOptions(ValueError):
    """The text names the option and what is wrong with it."""


class SolverUnknown(RuntimeError):
    """The version of ngspice is part of every key, so without it nothing can be called current or outdated."""


class FieldsNotReady(RuntimeError):
    """The precise impedance needs the stack that the calculation used, so nothing can be stored before it ends."""

    def __init__(self):
        super().__init__("The fields of this result are not ready. Ask for the precise impedance once they are.")


def checked_options(options: object) -> dict:
    """The options that are set, or InvalidOptions with the sentence of the calculation that names the wrong value."""
    try:
        Options.from_json(options)
    except ValueError as error:
        raise InvalidOptions(str(error)) from None
    checked = {option: value for option, value in options.items() if value is not None}
    if "stack" in checked:
        checked["stack"] = {key: value for key, value in checked["stack"].items() if key != "assumed"}
    try:
        # Whatever is stored has to be readable again, or every later answer about it fails.
        json.dumps(checked, allow_nan=False, ensure_ascii=False).encode()
    except (TypeError, ValueError):
        raise InvalidOptions("options: cannot be written as JSON in UTF-8") from None
    return checked


_worker_store = ContextVar("field_worker_store", default=None)


@contextmanager
def worker_solver(store):
    """Hosted requests read the same solver version as the offline process without launching ngspice."""
    token = _worker_store.set(store)
    try:
        yield
    finally:
        _worker_store.reset(token)


@lru_cache(maxsize=1)  # Only an answer is kept: after an error ngspice is asked again.
def _solver() -> str:
    from .sim.backends.ngspice import _version

    executable = shutil.which("ngspice")
    try:
        return _version(executable) if executable else "missing"
    except ValueError as error:
        raise SolverUnknown("ngspice did not say its version. Try again.") from error


def solver() -> str:
    return _solver()


def _field_methods() -> str:
    from .fields import METHOD as fields_method
    from .lab_runs.worker import solver_version
    from .sim.record import METHOD as record_method

    store = _worker_store.get()
    version = _solver() if store is None else solver_version(store)
    return f"{record_method} {fields_method} ngspice-{version}"


def _impedance_method() -> str:
    from .impedance import METHOD

    return METHOD


@dataclass(frozen=True)
class Facts:
    """What the states need to know about one revision, which never changes."""

    board_sha256: str
    general: bool
    private: str | None
    digital: frozenset[str]
    routed: bool
    nets: frozenset[str]
    parts: frozenset[str]
    copper: frozenset[str]
    benches: frozenset[str]  # Release benches. A result of one of these never looks at a companion suite.


_facts: dict[tuple[str, str, str], Facts] = {}
MAX_FACTS = 256


def _facts_of(store, name: str, revision: str) -> Facts:
    place = str(store.root), name, revision
    if place not in _facts:
        design = store.inspect(name, revision)["design"]
        board = (store.source(name, revision) / "board.kicad_pcb").read_bytes()
        spec = design.get("simulation_spec") or {}
        private = sorted(f"{ref} uses the private model {binding['model']}" for ref, binding in spec.get("bindings", {}).items()
                         if binding["model"].startswith("private-"))
        if len(_facts) >= MAX_FACTS:
            _facts.clear()
        inner = range(1, design.get("layers", 2) - 1)
        _facts[place] = Facts(
            hashlib.sha256(board).hexdigest(), bool(spec), private[0] if private else None,
            frozenset(bench["id"] for bench in spec.get("testbenches", []) if bench["analysis"] == "digital"),
            any(copper in board for copper in (b"(segment", b"(arc")),
            frozenset(net for part in design["components"] for net in part["pins"].values() if net),
            frozenset(part["ref"] for part in design["components"]),
            frozenset({"F.Cu", "B.Cu", *(f"In{index}.Cu" for index in inner)}),
            frozenset(bench["id"] for bench in spec.get("testbenches", [])))
    return _facts[place]


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def fields_key(store, name: str, row: dict) -> str:
    """Everything the numbers depend on. The result id already covers the revision and the waveform. How long the
    calculation may take only decides how fine they are, which the summary says."""
    return _digest(row["result"], _facts_of(store, name, row["revision"]).board_sha256, _as_text(_without_limit(row)), _field_methods())


def _as_text(options: dict) -> str:
    return json.dumps(options, sort_keys=True)


def _without_limit(row: dict) -> dict:
    return {option: value for option, value in json.loads(row["options"]).items() if option != "max_seconds"}


def _same_options(row: dict, options: dict) -> bool:
    return _without_limit(row) == _without_limit({"options": _as_text(options)})


def traces_key(row: dict) -> str:
    """What the traces depend on: the mesh and the stack change none of them. Two records of one run can differ in the
    samples that were left out."""
    key = _digest(row["result"], json.loads(row["options"]).get("placement"), _field_methods())
    return key_with_record(key, row["record"]) if row["record"] else key


def key_with_record(key: str, record_sha256: str) -> str:
    return _digest(key, record_sha256)


def impedance_key(revision: str, stack: dict) -> str:
    return _digest(revision, stack, _impedance_method())


def folder(store, name: str) -> Path:
    return store.evidence_dir(name).parent / "lab-fields"


def _data_name(row: dict | sqlite3.Row) -> str:
    """Each calculation has a file of its own, so that a summary never meets the data of another one."""
    return f"{_data_id(row)}.trcf"


def _traces_name(row: dict | sqlite3.Row) -> str:
    return f"{row['traces'] or row['result']}.traces"


def data_path(store, name: str, row: dict) -> Path:
    return folder(store, name) / _data_name(row)


def traces_path(store, name: str, row: dict) -> Path:
    return folder(store, name) / _traces_name(row)


def board_path(store, name: str, revision: str) -> Path:
    return folder(store, name) / f"{revision}.kicad_pcb"


def record_paths(store, name: str, result: str) -> tuple[Path, Path]:
    """The currents of a run, and what proves that they are its own."""
    records = folder(store, name) / "records"
    return records / f"{result}.raw", records / f"{result}.json"


SCHEMA = 3
MAX_EXPLICIT_WAITING = 8


class ExplicitWaitingCapacity(ValueError):
    """The project already has the maximum number of explicit waiting requests."""


class ResultDiagnostic(FileNotFoundError):
    """An authorized missing result has an actionable diagnostic."""


_TABLES = (
    """CREATE TABLE IF NOT EXISTS fields (
        result TEXT PRIMARY KEY, revision TEXT, token TEXT, state TEXT, code TEXT, reason TEXT, options TEXT, key TEXT,
        progress REAL, requested REAL, started REAL, finished REAL, attempts INTEGER, summary TEXT)""",
    """CREATE TABLE IF NOT EXISTS impedance (
        key TEXT, net TEXT, revision TEXT, stack TEXT, state TEXT, reason TEXT, payload TEXT, requested REAL,
        finished REAL, PRIMARY KEY (key, net))""",
    "CREATE TABLE IF NOT EXISTS remembered (option TEXT PRIMARY KEY, value TEXT)",
    """CREATE TABLE IF NOT EXISTS earlier (
        result TEXT PRIMARY KEY, options TEXT, key TEXT, requested REAL, started REAL, finished REAL, summary TEXT, data TEXT,
        traces TEXT)""",
)
_EARLIER = ("options", "key", "requested", "started", "finished", "summary", "data", "traces", "record")
# Columns that came later. `data` and `traces` name files; without them the files have the name of the result. `record` is
# the digest of the record that the traces come from.
_ADDED = {
    "fields": {"limit_s": "REAL", "ended_by": "TEXT", "needs_seconds": "REAL", "data": "TEXT", "traces": "TEXT", "record": "TEXT",
               "explicit": "INTEGER NOT NULL DEFAULT 0"},
    "earlier": {"record": "TEXT"},
}


def _is_current_schema(db: sqlite3.Connection) -> bool:
    return db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA


def _prepare(db: sqlite3.Connection) -> None:
    """Create the tables, or bring those of an earlier version up to date. The transaction lets one process at a time do it."""
    if _is_current_schema(db):
        return
    for table in _TABLES:
        db.execute(table)
    for table, added in _ADDED.items():
        known = {column["name"] for column in db.execute(f"PRAGMA table_info({table})")}
        for column, kind in added.items():
            if column not in known:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    db.execute(f"PRAGMA user_version = {SCHEMA}")


@contextmanager
def _writing(directory: Path):
    with closing(sqlite3.connect(directory / "fields.sqlite3", timeout=5, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        try:
            _prepare(db)
            db.execute("CREATE TABLE IF NOT EXISTS evicted_backup (result TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            yield db
        except BaseException:
            if db.in_transaction:  # A full disk ends it before.
                db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")


@contextmanager
def transaction(store, name: str):
    """One writer at a time over the rows and the files they stand for. FileNotFoundError if the project is gone."""
    directory = folder(store, name)
    directory.mkdir(mode=0o700, exist_ok=True)
    with _writing(directory) as db:
        yield db


def _read(directory: Path, statement: str, values: tuple = ()) -> list[dict]:
    path = directory / "fields.sqlite3"
    if any(row["user_version"] != SCHEMA for row in lab_results.read_rows(path, "PRAGMA user_version", timeout=5)):
        with _writing(directory):
            pass  # Entering it is what brings the tables up to date.
    return [dict(row) for row in lab_results.read_rows(path, statement, values, timeout=5)]


def query(store, name: str, statement: str, values: tuple = ()) -> list[dict]:
    """Read without creating anything for a project that has no field data."""
    return _read(folder(store, name), statement, values)


def _row(store, name: str, result: str) -> dict | None:
    """The request of a result. `earlier` is the row of the fields that it had before, for as long as they are kept. Both
    come from one read, so they belong to the same moment."""
    columns = ", ".join(f"earlier.{column} AS earlier_{column}" for column in ("result", *_EARLIER))
    rows = query(store, name, f"SELECT fields.*, {columns} FROM fields LEFT JOIN earlier USING (result) WHERE fields.result = ?", (result,))
    if not rows:
        return None
    row = {column: value for column, value in rows[0].items() if not column.startswith("earlier_")}
    earlier = {column: rows[0][f"earlier_{column}"] for column in _EARLIER}
    return {**row, "earlier": {**row, **earlier, "state": "ready", "code": None, "reason": None} if rows[0]["earlier_result"] else None}


def _request_order(item: tuple[str, dict]) -> tuple:
    name, row = item
    return row.get("project_turn", 0), row["requested"], name, row.get("result", "")


class OpenRequests:
    """The open requests of all projects of a store. A database that had none is not read again before it changes, so that
    an idle worker costs one look at a file per project."""

    def __init__(self, root: Path, statement: str, *, fair: bool = False):
        self._projects = root / "projects"
        self._statement = statement
        self._fair = fair
        self._empty_since: dict[Path, int] = {}
        self.max_turn = 0

    def all(self) -> list[tuple[str, dict]]:
        found = []
        self.max_turn = 0
        for path in self._projects.glob("*/lab-fields/fields.sqlite3"):
            name = path.parent.parent.name
            try:
                changed = path.stat().st_mtime_ns
                if self._empty_since.get(path) == changed:
                    continue
                rows = _read(path.parent, self._statement)
                if rows and self._fair:
                    exists = _read(path.parent, "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'field_turn'")
                    turns = _read(path.parent, "SELECT last_claimed FROM field_turn") if exists else []
                    self.max_turn = max([self.max_turn, *(turn["last_claimed"] for turn in turns)])
                    for row in rows:
                        row["project_turn"] = turns[0]["last_claimed"] if turns else 0
            except (OSError, ValueError, sqlite3.Error) as error:
                _LOG.warning("Field requests of %s cannot be read: %s", name, type(error).__name__)
                continue
            found += [(name, row) for row in rows]
            if not rows and time.time_ns() - changed > SETTLED_NS:
                self._empty_since[path] = changed
        return found

    def next_request(self) -> tuple[str, dict] | None:
        return min(self.all(), key=_request_order, default=None)


@lru_cache(maxsize=8)
def open_fields(root: Path) -> OpenRequests:
    return OpenRequests(root, "SELECT * FROM fields WHERE state IN ('waiting', 'recording', 'calculating')", fair=True)


def _ahead(store, row: dict) -> int | None:
    """How many calculations of the whole site go before this one."""
    pending = list(open_fields(Path(store.root)).all())
    if not any(item["token"] == row["token"] for _, item in pending):
        return None
    ahead = 0
    if held(store, FIELD_LOCK):
        active = [(name, item) for name, item in pending if item["state"] in ACTIVE]
        if len(active) != 1:
            return None
        pending.remove(active[0])
        ahead = 1
    by_project = {}
    for name, item in sorted(pending, key=_request_order):
        by_project.setdefault(name, deque()).append(item)
    projects = deque(by_project.values())
    while projects:
        requests = projects.popleft()
        if requests.popleft()["token"] == row["token"]:
            return ahead
        if requests:
            projects.append(requests)
        ahead += 1
    return None


def held(store, lock_name: str) -> bool:
    """Whether a worker, or the calculation it left behind, still holds the lock."""
    try:
        with (Path(store.root) / "locks" / lock_name).open() as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def _diagnostic_digital(store, name: str, entry: dict, facts: Facts) -> frozenset[str]:
    """The digital benches of the companion suite that the entry ran with, or of the current one when it names none.

    A release result, or one whose bench is a release bench, never reads the companion suite. A damaged or locked companion
    index leaves a release result's fields alone."""
    from .sim import diagnostic_suite

    if entry.get("purpose") == "release" or (entry.get("settings") or {}).get("bench") in facts.benches:
        return frozenset()
    digest = entry.get("diagnostic_suite_digest")
    try:
        suite = (diagnostic_suite.get_snapshot(store, name, digest) if digest
                 else diagnostic_suite.current(store, name, entry["revision"]))
    except (sqlite3.Error, OSError, ValueError, KeyError) as error:
        _LOG.warning("Diagnostic benches of %s: %s", name, type(error).__name__)
        return frozenset()
    return frozenset(bench["id"] for bench in suite["spec"].get("testbenches", []) if bench["analysis"] == "digital")


def refusal(store, name: str, entry: dict) -> Reason | None:
    """Why no fields can follow this run, as far as its design and summary tell."""
    facts = _facts_of(store, name, entry["revision"])
    if entry.get("fault_case"):
        return Reason(Code.FIRMWARE_LOOP, "This run was driven by firmware. Fields are not calculated for firmware loops.")
    if not facts.general:
        return Reason(Code.BUILT_IN_MODEL, "This circuit runs on a built-in model. Fields need a circuit with a simulation_spec.")
    if facts.private:
        return Reason(Code.PRIVATE_MODEL, f"{facts.private}. Fields are not calculated for private models.")
    if entry.get("status") != "simulated" or not entry.get("waveform_sha256"):
        return Reason(Code.NO_WAVEFORM, "This run did not finish, so there are no currents to show.")
    bench = (entry.get("settings") or {}).get("bench")
    if bench in facts.digital or bench in _diagnostic_digital(store, name, entry, facts):
        return Reason(Code.DIGITAL_BENCH, f"Bench {bench} is digital: it has logic levels but no currents.")
    if not facts.routed:
        return Reason(Code.NOT_ROUTED, "The board of this revision is not routed. Route it, then run the Lab again.")
    return None


def _is_current(store, name: str, row: dict) -> bool:
    return row["key"] == fields_key(store, name, row)


def _settled(store, name: str, row: dict | None, options: dict | None) -> bool:
    """Whether a request changes nothing. A Lab run (options None) also keeps what somebody asked for by hand."""
    if row is None or row["state"] in ("none", "evicted"):
        return False
    if options is not None and not _same_options(row, options):
        return False
    if row["state"] in ACTIVE:
        return held(store, FIELD_LOCK)
    if row["state"] == "ready":
        files = (data_path(store, name, row), traces_path(store, name, row), board_path(store, name, row["revision"]))
        return _is_current(store, name, row) and all(path.is_file() for path in files) and not _gains_time(store, name, row, options)
    return row["state"] == "waiting" or (options is None and _is_current(store, name, row))


def _gains_time(store, name: str, row: dict, options: dict | None) -> bool:
    """Whether time ended this calculation, and a new one would get more of it."""
    summary = json.loads(row["summary"])
    if summary.get("limits", {}).get("mesh", {}).get("limited_by") != "time":
        return False
    return _limit_of(store, name, options or {}) > summary.get("limit_s", 0)


def _limit_of(store, name: str, options: dict) -> float:
    """The seconds that a calculation with these options may take: its own number, or that of the project."""
    return options.get("max_seconds") or lab_runs.limit(store, name)


def limit_now(store, name: str, row: dict) -> float:
    """A calculation that has started never gets less than it had."""
    return max(row["limit_s"] or 0, _limit_of(store, name, json.loads(row["options"])))


def time_limit(store, name: str, row: dict) -> float:
    """What a calculation that runs may take now. It asks again and again, because the number may be raised meanwhile."""
    present = _row(store, name, row["result"])
    if present is None or present["token"] != row["token"]:
        return row["limit_s"]  # It is about to be ended.
    limit = limit_now(store, name, present)
    if limit <= (present["limit_s"] or 0):
        return limit
    with transaction(store, name) as db:  # The lane and its calculation both ask. The slower one must not lower the number again.
        db.execute("UPDATE fields SET limit_s = max(coalesce(limit_s, 0), ?) WHERE result = ? AND token = ?", (limit, row["result"], row["token"]))
        kept = db.execute("SELECT limit_s FROM fields WHERE result = ? AND token = ?", (row["result"], row["token"])).fetchone()
    return kept["limit_s"] if kept else limit


def _request(store, name: str, entry: dict, options: dict | None) -> None:
    result = entry["id"]
    chosen = remembered(store, name, entry["revision"]) if options is None else options
    if _row(store, name, result) is not None:
        _field_methods()  # The solver can take seconds to say its version. Asked first, nobody waits for it in the transaction.
    with transaction(store, name) as db:
        request_in(store, name, db, entry, options, chosen)
    _tidy(store, name, remove_unnamed)


def request_in(store, name: str, db: sqlite3.Connection, entry: dict, options: dict | None, chosen: dict) -> None:
    """The request of `_request`, in a transaction its caller holds. Batches queue their items in the same one, with
    the fields row they wait for. ExplicitWaitingCapacity leaves the transaction without changes."""
    result = entry["id"]
    row = _first(db, "SELECT * FROM fields WHERE result = ?", result)
    explicit = options is not None
    if not explicit and row and row["explicit"]:
        return
    settled = _settled(store, name, row, options)
    needs_waiting_slot = not settled or (row and row["state"] in OPEN and not row["explicit"])
    if explicit and needs_waiting_slot and not (row and row["explicit"] and row["state"] == "waiting"):
        waiting = db.execute("SELECT count(*) FROM fields WHERE state IN ('waiting', 'recording', 'calculating') "
                             "AND explicit = 1 AND result != ?", (result,)).fetchone()[0]
        if waiting >= MAX_EXPLICIT_WAITING:
            raise ExplicitWaitingCapacity("Explicit Copper Fields waiting capacity reached for this project")
    if settled:
        if options is not None and row["state"] in OPEN:
            _set(db, result, {"options": _as_text(options), "explicit": 1})  # Only its own time limit can be another one.
        return
    earlier = _first(db, "SELECT * FROM earlier WHERE result = ?", result)
    if options is not None:
        _forget_missing_record(store, name, result)
    if row and earlier and _settled(store, name, {**row, **earlier, "state": "ready"}, chosen):
        _give_up(db, row, "none", None)
    else:
        _replace_request(store, name, db, entry, row, chosen, explicit)


def _replace_request(store, name: str, db: sqlite3.Connection, entry: dict, row: dict | None, chosen: dict, explicit: bool) -> None:
    """Ask for others in the place of what waits. The fields that the result has stay beside the new request."""
    result = entry["id"]
    if not explicit:
        for waiting in db.execute("SELECT * FROM fields WHERE state = 'waiting' AND result != ?", (result,)).fetchall():
            if not waiting["explicit"] and _gives_way(store, name, waiting["result"], result):
                _give_up(db, waiting, "none", REPLACED)
    if row and _standing(store, name, entry, row)[0] == "ready":
        columns = ", ".join(_EARLIER)
        db.execute(f"""INSERT OR REPLACE INTO earlier (result, {columns}) SELECT result, {columns} FROM fields
                       WHERE result = ? AND state = 'ready'""", (result,))
    elif row and _standing(store, name, entry, row)[0] == "evicted" and row["summary"]:
        saved = {column: row[column] for column in _EARLIER}
        db.execute("INSERT OR REPLACE INTO evicted_backup VALUES (?, ?)", (result, _as_text(saved)))
    db.execute("""INSERT OR REPLACE INTO fields (result, revision, token, state, options, progress, requested, attempts, traces, record, explicit)
                  VALUES (?, ?, ?, 'waiting', ?, 0, ?, 0, ?, ?, ?)""",
               (result, entry["revision"], uuid.uuid4().hex, _as_text(chosen), time.time(), row and row["traces"], row and row["record"], explicit))


def _first(db: sqlite3.Connection, statement: str, result: str) -> dict | None:
    row = db.execute(statement, (result,)).fetchone()
    return dict(row) if row else None


def _gives_way(store, name: str, waiting: str, newer: str) -> bool:
    """Whether a result that waits for its fields loses its place to a newer one. That of a long run does so only to the
    same bench and corner."""
    try:
        old = lab_results.get_summary(store, name, waiting)
    except FileNotFoundError:
        return True
    return not _is_long(old) or _case_of(old) == _case_of(lab_results.get_summary(store, name, newer))


def _is_long(entry: dict) -> bool:
    return (entry.get("run_seconds") or 0) > lab_runs.LONG_SECONDS


def _case_of(entry: dict) -> tuple:
    settings = entry.get("settings") or {}
    return entry.get("revision"), settings.get("bench"), settings.get("corner")


def _give_up(db: sqlite3.Connection, row: dict | sqlite3.Row, state_name: str, reason: Reason | None, *,
             ended_by: str | None = None, needs_seconds: float | None = None) -> None:
    """End a request without fields of its own. Those that the result had before come back, with the reason why no new ones
    came. The new token ends the work of a calculation that still runs."""
    values = {"token": uuid.uuid4().hex, "state": state_name, "code": reason and reason.code, "reason": reason and reason.text,
              "finished": time.time(), "ended_by": ended_by, "needs_seconds": needs_seconds}
    earlier = _first(db, "SELECT * FROM earlier WHERE result = ?", row["result"])
    kept_summary = None
    if earlier is not None:
        values |= {"state": "ready", "progress": 1, "attempts": 0, **{column: earlier[column] for column in _EARLIER}}
        kept_summary = earlier["summary"]
        db.execute("DELETE FROM earlier WHERE result = ?", (row["result"],))
    else:
        backup = _first(db, "SELECT payload FROM evicted_backup WHERE result = ?", row["result"])
        if backup is not None:
            values |= json.loads(backup["payload"])
            values |= {"state": "evicted", "code": EVICTED.code, "reason": EVICTED.text, "progress": 1, "attempts": 0}
    db.execute("DELETE FROM evicted_backup WHERE result = ?", (row["result"],))
    _set(db, row["result"], values)
    outcome = _attempt_outcome(state_name, reason, earlier is not None)
    _settle_attempt(db, row["result"], row["token"], outcome, reason and reason.code, reason and reason.text,
                    kept_summary if outcome == "ready" else None)


def _attempt_outcome(state_name: str, reason: Reason | None, restored: bool) -> str:
    """How an attempt of one calculation ended, for the batches that wait for it. Stopped or replaced ones may be resumed."""
    if reason is not None and reason.code in (Code.REPLACED, Code.STOPPED):
        return "superseded"
    if state_name == "none":
        return "ready" if restored else "superseded"
    return state_name


def _settle_attempt(db: sqlite3.Connection, result: str, token: str, state_name: str, code: str | None, reason: str | None,
                    summary: str | None) -> None:
    """Tell the batch items that wait for this attempt how it ended. The batch module decides what that means."""
    from . import field_batch  # The batch module builds on this one.

    field_batch.on_field_settled(db, result, token, state_name, code, reason, summary)


def _unfinished_batch_results(db: sqlite3.Connection) -> set[str]:
    """Results of batch items without a settled outcome. Their records are what the next calculations need."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'field_batch_items'").fetchone() is None:
        return set()
    return {row["result"] for row in db.execute("SELECT result FROM field_batch_items WHERE settled_state IS NULL")}


def _set(db: sqlite3.Connection, result: str, values: dict) -> None:
    db.execute(f"UPDATE fields SET {', '.join(f'{column} = ?' for column in values)} WHERE result = ?", (*values.values(), result))


def remembered(store, name: str, revision: str) -> dict:
    """The placement and stack that people chose for the project, for calculations nobody asked for by hand."""
    options = {row["option"]: json.loads(row["value"]) for row in query(store, name, "SELECT * FROM remembered")}
    if "stack" in options and set(options["stack"]["layers"]) != _facts_of(store, name, revision).copper:
        del options["stack"]  # The board has other layers now.
    return options


def _remember(store, name: str, options: dict) -> None:
    with transaction(store, name) as db:
        for option, value in options.items():
            if value:
                db.execute("INSERT OR REPLACE INTO remembered VALUES (?, ?)", (option, _as_text(value)))
            else:
                db.execute("DELETE FROM remembered WHERE option = ?", (option,))


def follow(store, name: str, result: str, design: dict) -> None:
    """After a Lab run: ask for its fields if the circuit can have any."""
    if design.get("simulation_spec") is None:
        return
    entry = lab_results.get_summary(store, name, result)
    if refusal(store, name, entry) is None:
        _request(store, name, entry, None)


def keep_record(store, name: str, result: str, source: Path) -> None:
    """Take `record.raw` and `record.json` that a Lab run left in this folder. Repeating it takes what is still there.

    From now on it is as new as any, whenever the run wrote it."""
    found = source / "record.raw", source / "record.json"
    if not any(path.is_file() for path in found):
        return
    kept = record_paths(store, name, result)
    with transaction(store, name) as db:
        if not has_record(store, name, result):
            _place_record(found, kept)
        handed_over = time.time_ns()
        for path in kept:
            if path.is_file():
                os.utime(path, ns=(handed_over, handed_over))
        _fit_records(store, name, db)


def _place_record(found: tuple[Path, Path], kept: tuple[Path, Path]) -> None:
    """The proof goes last. Whoever is ended in between leaves a pair that does not fit, which counts as no record."""
    kept[0].parent.mkdir(mode=0o700, exist_ok=True)
    for source, target in zip(found, kept, strict=True):
        if source.is_file():
            os.replace(source, target)


def replace_record(store, name: str, row: dict, found: tuple[Path, Path]) -> bool:
    """Put a record in the place of the one that is there, for as long as its request is wanted."""
    with transaction(store, name) as db:
        if wanted := _is_present(db, row):
            kept = record_paths(store, name, row["result"])
            if not found[0].is_file():
                kept[0].unlink(missing_ok=True)  # The run had no room for its currents this time.
            _place_record(found, kept)
    return wanted


def missing_record(store, name: str, result: str) -> str | None:
    """Why the run could not leave its currents, if it said so."""
    raw, proof = record_paths(store, name, result)
    try:
        said = None if raw.is_file() else json.loads(proof.read_text())
    except (OSError, ValueError):
        return None
    text = said.get("missing") if isinstance(said, dict) else None
    return text if text and isinstance(text, str) else None


def has_record(store, name: str, result: str) -> bool:
    """Whether both files are there. Only the calculation checks that they belong together and to the result."""
    return all(path.is_file() for path in record_paths(store, name, result))


def _forget_missing_record(store, name: str, result: str) -> None:
    """Somebody who starts the calculation by hand wants the run to try again."""
    if missing_record(store, name, result):
        record_paths(store, name, result)[1].unlink()


def stop(store, name: str, result: str, by: str | None) -> dict:
    """End a calculation that waits or runs, and return its state. What has ended already stays as it is."""
    lab_results.get_summary(store, name, result)
    if (row := _row(store, name, result)) and row["state"] in OPEN:
        with transaction(store, name) as db:
            row = _first(db, "SELECT * FROM fields WHERE result = ?", result)
            if row is not None and row["state"] in OPEN:
                _give_up(db, row, "none", STOPPED)
                _LOG.info("Field calculation stopped: project=%s result=%s by=%s", name, result[:12], by or "-")
        _tidy(store, name, remove_unnamed)
    return state(store, name, result)


def start(store, name: str, result: str, options: object) -> dict:
    """Start or restart the calculation of one result with these options, and return its state.

    A placement or stack that is not named comes from what the project remembers; an empty one means the automatic
    choice. `remember` keeps for the project those that are named, or only the listed ones, and forgets an empty one.
    """
    wanted, kept = _split(options)
    entry = _field_summary(store, name, result)
    _check_names(_facts_of(store, name, entry["revision"]), wanted)
    can_have_fields = refusal(store, name, entry) is None
    if can_have_fields:
        _field_methods()  # Asked first: without the solver's version nothing may be remembered either.
    if can_have_fields:
        known = {key: value for key, value in remembered(store, name, entry["revision"]).items() if key not in options}
        _request(store, name, entry, {**known, **wanted})
    if kept:
        _remember(store, name, kept)
    return state(store, name, result)


def _check_names(facts: Facts, options: dict) -> None:
    """Refuse what the options name but this revision does not have."""
    if "stack" in options and set(options["stack"]["layers"]) != facts.copper:
        raise InvalidOptions(f"stack: layers must be the copper layers of the board: {', '.join(sorted(facts.copper))}")
    for item in options.get("refine", ()):
        if item.get("net") is not None and item["net"] not in facts.nets:
            raise InvalidOptions(f"refine: the design has no net {item['net']}")
        if item.get("ref") is not None and item["ref"] not in facts.parts:
            raise InvalidOptions(f"refine: the design has no part {item['ref']}")


def _split(options: object) -> tuple[dict, dict]:
    """The options of this calculation, and what the project should keep of them."""
    if not isinstance(options, dict):
        return checked_options(options), {}
    kept = _kept(options)
    checked = checked_options({key: value for key, value in options.items() if value not in ({}, None) and key != "remember"})
    return checked, {key: checked.get(key) for key in kept}


def _kept(options: dict) -> list[str]:
    """The options that `remember` keeps: all it can keep and that are named, or those in its list."""
    remember = options.get("remember", False)
    if isinstance(remember, bool):
        return [key for key in REMEMBERED if remember and key in options]
    if not isinstance(remember, list) or not remember or any(key not in REMEMBERED for key in remember):
        raise InvalidOptions('remember: must be true, false or a list with "placement", "stack" or both')
    if missing := [key for key in remember if key not in options]:
        raise InvalidOptions(f"remember: lists {missing[0]}, which this request does not name")
    return remember


def newest(store, name: str) -> str:
    results = lab_results.list_results(store, name)
    if not results:
        raise FileNotFoundError("This project has no stored Lab result yet")
    return results[0]["id"]


def _answer(state_name: str, reason: Reason | None = None, **more) -> dict:
    return {"state": state_name, "code": reason and reason.code, "reason": reason and reason.text, "ended_by": None,
            "needs_seconds": None, "elapsed_s": None, "limit_s": None, "ahead": None, "progress": 0.0, "options": {},
            "summary": None, "data_id": None, "earlier": None, **more}


def _standing(store, name: str, entry: dict, row: dict | None) -> tuple[str, Reason | None]:
    if row is None:
        refused = refusal(store, name, entry)
        return ("refused", refused) if refused else ("none", NOT_CALCULATED)
    if row["state"] in ACTIVE and not held(store, FIELD_LOCK):
        return "waiting", INTERRUPTED
    if row["state"] in ("ready", "evicted") and not _is_current(store, name, row):
        return "none", OUTDATED
    if row["state"] == "evicted":
        return "evicted", EVICTED
    if row["state"] == "ready" and not data_path(store, name, row).is_file():
        return "evicted", EVICTED
    if row["state"] == "waiting":
        return "waiting", QUEUED
    return row["state"], Reason(Code(row["code"]), row["reason"]) if row["code"] else None


def state(store, name: str, result: str) -> dict:
    return _state_of(store, name, _field_summary(store, name, result), _row(store, name, result))


def _field_summary(store, name: str, result: str) -> dict:
    try:
        return lab_results.get_summary(store, name, result)
    except lab_results.ResultNotFound:
        if isinstance(result, str) and len(result) == 64 and all(c in "0123456789abcdef" for c in result):
            directory = Path(store.root) / "simulation-results" / name
            for path in directory.glob(f"*/{result}.json"):
                try:
                    with path.open("rb") as stream:
                        body = stream.read(256 * 1024 + 1)
                    if len(body) > 256 * 1024:
                        continue
                    summary = json.loads(body)
                    lab_result = summary.get("lab_result") if isinstance(summary, dict) else None
                except (OSError, ValueError):
                    continue
                message = "This is a simulation summary ID, not a Lab result ID; pass lab_result instead."
                if isinstance(lab_result, str):
                    message += f" Stored lab_result: {lab_result}"
                raise ResultDiagnostic(message) from None
            if lab_results.was_evicted(store, name, result):
                raise ResultDiagnostic("Lab result was evicted from retention history.") from None
        raise


def _state_of(store, name: str, entry: dict, row: dict | None) -> dict:
    standing, reason = _standing(store, name, entry, row)
    project = {"project_limit_s": lab_runs.limit(store, name)}
    if row is None:
        return _answer(standing, reason, **project)
    options = json.loads(row["options"])
    if standing == "none":
        return _answer(standing, reason, options=options, **project)
    elapsed = round((row["finished"] or time.time()) - (row["started"] or row["requested"]), 1)
    raw = _compact_summary(row["summary"]) if standing == "evicted" else row["summary"]  # Never serve an uncompacted one.
    summary = json.loads(raw) if raw else None
    return _answer(standing, reason, options=options, progress=row["progress"], elapsed_s=elapsed, summary=summary,
                   ended_by=row["ended_by"], needs_seconds=row["needs_seconds"], limit_s=_shown_limit(store, name, row, summary),
                   ahead=_ahead(store, row) if standing == "waiting" else None,
                   data_id=_data_id(row) if standing == "ready" else None, earlier=_kept_fields(store, name, entry, row), **project)


def _kept_fields(store, name: str, entry: dict, row: dict) -> dict | None:
    """What a page needs to go on showing the fields from before, while others are calculated."""
    earlier = row["earlier"]
    if earlier is None or _standing(store, name, entry, earlier)[0] != "ready":
        return None
    summary = json.loads(earlier["summary"])
    return {"data_id": _data_id(earlier), "options": json.loads(earlier["options"]), "summary": summary, "limit_s": summary.get("limit_s")}


def _shown_limit(store, name: str, row: dict, summary: dict | None) -> float | None:
    if row["state"] in OPEN:
        return limit_now(store, name, row)
    return summary.get("limit_s") if summary else row["limit_s"]


def with_states(store, name: str, results: list[dict]) -> list[dict]:
    """The listed results, each with the state of its fields and the code that says why."""
    try:
        rows = {row["result"]: row for row in query(store, name, "SELECT * FROM fields")}
    except sqlite3.Error as error:
        return _without_states(name, results, error)

    def known(entry: dict) -> dict:
        try:
            standing, reason = _standing(store, name, entry, rows.get(entry["id"]))
        except (OSError, ValueError):
            return NO_STATE  # The revision of an old result can no longer be read.
        return {"fields": standing, "fields_code": reason and reason.code}

    try:
        return [{**entry, **known(entry)} for entry in results]
    except SolverUnknown as error:  # Once for all of them: each question can take seconds.
        return _without_states(name, results, error)


def _without_states(name: str, results: list[dict], error: Exception) -> list[dict]:
    _LOG.warning("Field states of %s cannot be read: %s", name, type(error).__name__)
    return [{**entry, **NO_STATE} for entry in results]


def _reading[Found](read: Callable[[], Found]) -> Found:
    """What `read` finds. Between choosing a file and opening it, a newer calculation can take its place, so it looks twice."""
    try:
        return read()
    except FileNotFoundError:
        return read()


class NoSuchFields(FileNotFoundError):
    """The result has no fields, or no longer those that a state named."""


def _fields_named(store, name: str, entry: dict, data_id: str | None) -> dict:
    """The row of the ready fields. With `data_id` it is that of the fields with this id: the ready ones, or those that are
    kept while others are calculated."""
    row = _row(store, name, entry["id"])
    known = [row, row["earlier"]] if row and data_id else [row]
    for fields in filter(None, known):
        if data_id in (None, _data_id(fields)) and _standing(store, name, entry, fields)[0] == "ready":
            return fields
    raise NoSuchFields("no field data")


def data(store, name: str, result: str, data_id: str | None = None) -> bytes:
    """The ready fields of a result, or those of the state that named this `data_id`."""
    entry = lab_results.get_summary(store, name, result)
    return _reading(lambda: data_path(store, name, _fields_named(store, name, entry, data_id)).read_bytes())


def _data_id(row: dict | sqlite3.Row) -> str:
    return row["data"] or row["result"]


def _traces_named(store, name: str, entry: dict, data_id: str | None) -> tuple[Path, str]:
    """The trace file of a result, and the key it must carry to belong to its request and to the present method. With
    `data_id` it is that of the fields with this id."""
    row = _fields_named(store, name, entry, data_id) if data_id else _row(store, name, entry["id"])
    if row is None:
        raise FileNotFoundError(entry["id"])
    return traces_path(store, name, row), traces_key(row)


def traces(store, name: str, result: str, data_id: str | None = None) -> dict:
    entry = lab_results.get_summary(store, name, result)
    try:
        listing = _reading(lambda: field_traces.listing(*_traces_named(store, name, entry, data_id)))
    except NoSuchFields:
        raise
    except FileNotFoundError:
        listing = {"traces": [], "moments": []}
    return {"reason": None, **listing}


def trace(store, name: str, result: str, trace_id: str, data_id: str | None = None) -> bytes:
    entry = lab_results.get_summary(store, name, result)
    return _reading(lambda: field_traces.read(*_traces_named(store, name, entry, data_id), trace_id))


def used_stack(row: dict) -> dict:
    """The stack the calculation used, so that a trace never has two."""
    return {key: value for key, value in json.loads(row["summary"])["stack"].items() if key != "assumed"}


def _impedance_rows(store, name: str, row: dict, net: str) -> tuple[str, dict[str, dict]]:
    key = impedance_key(row["revision"], used_stack(row))
    rows = query(store, name, "SELECT * FROM impedance WHERE key = ? AND net IN (?, ?)", (key, ALL_NETS, net))
    return key, {item["net"]: item for item in rows}


def _known_net(store, name: str, revision: str, net: str) -> None:
    if net not in _facts_of(store, name, revision).nets:
        raise FileNotFoundError(net)


def impedance(store, name: str, result: str, net: str, data_id: str | None = None) -> dict:
    """kisi's values for one net: the precise ones when there are any, otherwise the quick ones. They belong to the stack of
    the ready fields, or of those with this `data_id`."""
    entry = lab_results.get_summary(store, name, result)
    _known_net(store, name, entry["revision"], net)
    if data_id:
        return _impedance_of(store, name, _fields_named(store, name, entry, data_id), net)
    row = _row(store, name, result)
    standing, _ = _standing(store, name, entry, row)
    if standing != "ready":
        waits = standing in OPEN
        return {**_no_impedance(net), "state": "waiting" if waits else "unavailable",
                "reason": "Impedance follows the field calculation of this result, which is not ready."}
    return _impedance_of(store, name, row, net)


def _no_impedance(net: str) -> dict:
    return {"net": net, "precise": False, "segments": [], "pairs": [], "crosstalk": [], "vias": [], "elapsed_s": None}


def _impedance_of(store, name: str, row: dict, net: str) -> dict:
    """The values for the stack of these ready fields."""
    empty = _no_impedance(net)
    _, rows = _impedance_rows(store, name, row, net)
    quick, precise = rows.get(ALL_NETS), rows.get(net)
    asked = precise or quick
    if asked is None:
        return {**empty, "state": "unavailable", "reason": "Not calculated with this version yet, or removed to make room. Ask for it again."}
    done = next((row for row in (precise, quick) if row and row["state"] == "ready"), None)
    values = json.loads(done["payload"]).get(net) if done else None
    if done and values is None:
        values = {"state": "unavailable", "reason": "This net has no trace that kisi can judge."}
    answer = {**empty, **(values or {}), "net": net, "elapsed_s": round((asked["finished"] or time.time()) - asked["requested"], 1)}
    if asked is not done:
        answer.update(state=asked["state"], reason=asked["reason"])
    return answer


def _ask_impedance(db, row: dict, key: str, net: str) -> None:
    db.execute("""INSERT INTO impedance (key, net, revision, stack, state, requested) VALUES (?, ?, ?, ?, 'waiting', ?)
                  ON CONFLICT (key, net) DO UPDATE SET state = 'waiting', reason = NULL, finished = NULL,
                      requested = excluded.requested
                  WHERE state IN ('failed', 'unavailable')""",
               (key, net, row["revision"], json.dumps(used_stack(row), sort_keys=True), time.time()))


def start_impedance(store, name: str, result: str, net: str, data_id: str | None = None) -> dict:
    """Ask for the precise values of one net, for the stack of the ready fields or of those with this `data_id`."""
    entry = lab_results.get_summary(store, name, result)
    _known_net(store, name, entry["revision"], net)

    def ready_fields() -> dict:
        try:
            return _fields_named(store, name, entry, data_id)
        except NoSuchFields:
            if data_id:
                raise
            raise FieldsNotReady from None

    ready_fields()  # Asked first, so that a refusal creates nothing.
    with transaction(store, name) as db:
        row = ready_fields()  # Others may have been published before this request could write.
        key, rows = _impedance_rows(store, name, row, net)
        waiting = db.execute("SELECT count(*) FROM impedance WHERE state = 'waiting' AND net != ?", (ALL_NETS,)).fetchone()[0]
        if waiting >= MAX_PRECISE and net not in rows:
            raise RuntimeError("too many impedance requests are waiting")
        _ask_impedance(db, row, key, net)
        _ask_impedance(db, row, key, ALL_NETS)
    return _impedance_of(store, name, row, net)


def publish(store, name: str, row: dict, work: Path, summary: dict) -> bool:
    """Make a finished calculation readable, unless its request or its result is gone."""
    done = {**row, "summary": json.dumps(summary), "data": row["token"]}
    with transaction(store, name) as db:
        if wanted := _is_present(db, row):
            os.replace(work / "data.trcf", data_path(store, name, done))
            _set(db, row["result"], {"state": "ready", "code": None, "reason": None, "progress": 1, "finished": time.time(),
                                     "summary": done["summary"], "data": done["data"]})
            db.execute("DELETE FROM earlier WHERE result = ?", (row["result"],))
            db.execute("DELETE FROM evicted_backup WHERE result = ?", (row["result"],))
            _settle_attempt(db, row["result"], row["token"], "ready", None, None, done["summary"])
            _ask_impedance(db, done, impedance_key(row["revision"], used_stack(done)), ALL_NETS)
    _tidy(store, name, prune)
    return wanted


def _is_present(db: sqlite3.Connection, row: dict) -> bool:
    return db.execute("SELECT 1 FROM fields WHERE result = ? AND token = ?", (row["result"], row["token"])).fetchone() is not None


def is_wanted(store, name: str, row: dict) -> bool:
    return bool(query(store, name, "SELECT 1 FROM fields WHERE result = ? AND token = ?", (row["result"], row["token"])))


def adopt(store, name: str, row: dict, source: Path, target: Path) -> None:
    """Keep a finished part of a calculation, such as its traces, while the rest goes on."""
    with transaction(store, name) as db:
        if _is_present(db, row):
            os.replace(source, target)


def adopt_traces(store, name: str, row: dict, source: Path, record_sha256: str) -> None:
    """Keep the traces of a request, beside those of the fields before it."""
    key = key_with_record(traces_key({**row, "record": None}), record_sha256)
    with transaction(store, name) as db:
        if _is_present(db, row):
            os.replace(source, folder(store, name) / f"{key}.traces")
            _set(db, row["result"], {"traces": key, "record": record_sha256})


def update(store, name: str, row: dict, **values) -> bool:
    """Change the row of one request; False when a newer request or a deletion ended it."""
    columns = ", ".join(f"{column} = ?" for column in values)
    with transaction(store, name) as db:
        return bool(db.execute(f"UPDATE fields SET {columns} WHERE result = ? AND token = ?",
                               (*values.values(), row["result"], row["token"])).rowcount)


def _next_turn(root: Path) -> int:
    turns = [time.time_ns()]
    for path in (root / "projects").glob("*/lab-fields/fields.sqlite3"):
        try:
            exists = _read(path.parent, "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'field_turn'")
            if exists:
                turns.extend(row["last_claimed"] + 1 for row in _read(path.parent, "SELECT last_claimed FROM field_turn"))
        except (OSError, sqlite3.Error) as error:
            _LOG.warning("Field turn cannot be read: %s", type(error).__name__)
    return max(turns)


def claim(store, name: str, row: dict, *, min_turn: int | None = None, **values) -> bool:
    """Fence a claim and persist its project turn in the same transaction."""
    turn = _next_turn(Path(store.root)) if min_turn is None else max(time.time_ns(), min_turn + 1)
    columns = ", ".join(f"{column} = ?" for column in values)
    with transaction(store, name) as db:
        changed = db.execute(f"UPDATE fields SET {columns} WHERE result = ? AND token = ? AND state = 'waiting'",
                             (*values.values(), row["result"], row["token"])).rowcount
        if changed:
            db.execute("CREATE TABLE IF NOT EXISTS field_turn (last_claimed INTEGER NOT NULL)")
            db.execute("DELETE FROM field_turn")
            db.execute("INSERT INTO field_turn VALUES (?)", (turn,))
        return bool(changed)


def end(store, name: str, row: dict, state_name: str, reason: Reason, *, ended_by: str | None = None,
        needs_seconds: float | None = None) -> None:
    """End one request without fields, unless a newer one or a deletion did so before."""
    has_earlier = False
    with transaction(store, name) as db:
        if _is_present(db, row):
            has_earlier = _first(db, "SELECT * FROM earlier WHERE result = ?", row["result"]) is not None
            _give_up(db, row, state_name, reason, ended_by=ended_by, needs_seconds=needs_seconds)
    _tidy(store, name, remove_unnamed if has_earlier else prune)


def _tidy(store, name: str, clean: Callable[[object, str], None]) -> None:
    """Remove files after something that is true already. If that fails, the next time removes the rest.

    Fields that have just come back can be the oldest of the project. Making room would take them away at once, so that is left
    to the next calculation that needs some."""
    try:
        clean(store, name)
    except Exception as error:  # noqa: BLE001 - no error here may undo a published result
        _LOG.warning("Field files of %s cannot be pruned: %s", name, type(error).__name__)


def put_back(store, name: str, row: dict, attempts: int) -> bool:
    """Let a calculation that was stopped wait again. False when a newer request waits already and takes its place."""
    with transaction(store, name) as db:
        if not _is_present(db, row):
            return False
        current = _first(db, "SELECT * FROM fields WHERE result = ?", row["result"])
        newer = db.execute("SELECT result FROM fields WHERE state = 'waiting' AND explicit = 0 AND requested > ? AND result != ?",
                           (row["requested"], row["result"])).fetchall()
        if is_replaced := not current["explicit"] and any(_gives_way(store, name, row["result"], other["result"]) for other in newer):
            _give_up(db, row, "none", REPLACED)
        else:
            _set(db, row["result"], {"state": "waiting", "code": None, "reason": None, "progress": 0, "started": None, "limit_s": None,
                                     "attempts": attempts})
    if is_replaced:
        _tidy(store, name, remove_unnamed)
    return not is_replaced


def remove_unnamed(store, name: str) -> None:
    """Remove files that no request names. Something that was ended in the wrong moment may have left them."""
    directory = folder(store, name)
    if (directory / "fields.sqlite3").is_file():
        with transaction(store, name) as db:
            _remove_unnamed(db, directory)


def _remove_unnamed(db: sqlite3.Connection, directory: Path) -> None:
    rows, earlier = (db.execute(f"SELECT * FROM {table}").fetchall() for table in ("fields", "earlier"))
    wanted = {_data_name(row) for row in [*(row for row in rows if row["state"] == "ready"), *earlier]}
    wanted |= {_traces_name(row) for row in [*rows, *earlier]} | {f"{row['revision']}.kicad_pcb" for row in rows}
    for path in directory.iterdir():
        if path.suffix in FILES and path.name not in wanted:
            path.unlink(missing_ok=True)


def prune(store, name: str) -> None:
    """Drop what belongs to deleted results, then the oldest files until the project fits its budgets."""
    directory = folder(store, name)
    if not (directory / "fields.sqlite3").is_file():
        return
    with transaction(store, name) as db:
        kept = lab_results.ids(store, name)
        for table in ("fields", "earlier", "evicted_backup"):
            gone = [(row["result"],) for row in db.execute(f"SELECT result FROM {table}") if row["result"] not in kept]
            db.executemany(f"DELETE FROM {table} WHERE result = ?", gone)
        _remove_unnamed(db, directory)
        rows = db.execute("SELECT *, coalesce(finished, requested) AS age FROM fields ORDER BY age, requested").fetchall()
        revisions = {row["revision"] for row in rows}
        for revision in {row["revision"] for row in db.execute("SELECT revision FROM impedance")} - revisions:
            db.execute("DELETE FROM impedance WHERE revision = ?", (revision,))
        _fit(db, directory, rows)
        _fit_records(store, name, db)


def _fit_records(store, name: str, db: sqlite3.Connection) -> None:
    """Remove the records of deleted results, then the oldest until the rest fits, those of long runs last. The newest stays in
    any case, and so do those whose fields wait, are being calculated, or will be asked for in a moment. What says why there is
    no record takes no room and stays as long as its result."""
    files: dict[str, list[Path]] = {}
    for path in sorted((folder(store, name) / "records").glob("*")):  # The proof before the record, so it is gone first.
        files.setdefault(path.stem, []).append(path)
    kept = lab_results.ids(store, name)
    for result in files.keys() - kept:
        _remove(files.pop(result))
    files = {result: paths for result, paths in files.items() if any(path.suffix == ".raw" for path in paths)}
    sizes = {result: sum(path.stat().st_size for path in paths) for result, paths in files.items()}
    if (total := sum(sizes.values())) <= MAX_RECORD_BYTES:
        return
    written = {result: max(path.stat().st_mtime_ns for path in paths) for result, paths in files.items()}
    rows = {row["result"]: row for row in db.execute("SELECT result, state, requested FROM fields")}
    needed = {max(written, key=written.get), *(result for result in files if _is_needed(rows.get(result), written[result]))}
    unfinished = _unfinished_batch_results(db)
    spare = sorted(files.keys() - needed, key=lambda item: (_is_long(lab_results.get_summary(store, name, item)), written[item]))
    for result in sorted(spare, key=lambda item: item in unfinished):  # Records of batch items that wait for a slot go last.
        if total <= MAX_RECORD_BYTES:
            return
        _remove(files[result])
        total -= sizes[result]


def _is_needed(row: sqlite3.Row | None, written_ns: int) -> bool:
    """Whether fields are or will be calculated from a record. One that is newer than the last request waits for the next."""
    if row is not None and row["state"] not in ("none", "evicted"):
        return row["state"] in OPEN
    is_asked_for = row is not None and row["requested"] >= written_ns / 10**9
    return not is_asked_for and time.time_ns() - written_ns < HANDOVER_SECONDS * 10**9


def _remove(paths: list[Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)


def _fit(db, directory: Path, rows: list) -> None:
    """Remove the oldest first until the rest fits: boards that no result shows, then results and impedance values. A board
    goes with the last result that shows it. The newest result stays in any case, and so does what waits or is being
    calculated, with the fields it had before."""
    sizes = {path: path.stat().st_size for path in directory.iterdir() if path.suffix in FILES}
    impedances = db.execute("""SELECT key, net, length(payload) AS size, coalesce(finished, requested) AS age
                               FROM impedance WHERE payload IS NOT NULL""").fetchall()
    total = sum(sizes.values()) + sum(item["size"] for item in impedances)
    shown = Counter(row["revision"] for row in rows if row["state"] in {"ready", *OPEN})
    newest = next((row["result"] for row in reversed(rows) if row["state"] == "ready"), None)

    def remove_board(revision: str) -> int:
        board = directory / f"{revision}.kicad_pcb"
        board.unlink(missing_ok=True)
        return sizes.get(board, 0)

    for revision in dict.fromkeys(row["revision"] for row in rows if not shown[row["revision"]]):
        if total <= MAX_BYTES:
            return
        total -= remove_board(revision)
    for item in sorted([*rows, *impedances], key=lambda item: item["age"]):
        if total <= MAX_BYTES:
            return
        if "net" in item.keys():  # noqa: SIM118 - a sqlite3.Row iterates over its values
            total -= item["size"]
            db.execute("DELETE FROM impedance WHERE key = ? AND net = ?", (item["key"], item["net"]))
        elif item["result"] != newest and item["state"] not in OPEN:
            total -= _remove_result(db, directory, item, sizes)
            if item["state"] == "ready":
                shown[item["revision"]] -= 1
                if not shown[item["revision"]]:
                    total -= remove_board(item["revision"])


def _compact_summary(raw_summary: str | dict | None) -> str | None:
    if raw_summary is None:
        return None
    summary = json.loads(raw_summary) if isinstance(raw_summary, str) else json.loads(json.dumps(raw_summary))
    compact = {key: summary[key] for key in ("analysis", "stack", "limits", "nets", "places", "connections") if key in summary}
    for key, limit in (("places", 12), ("connections", 16)):
        if isinstance(compact.get(key), list):
            compact[key] = compact[key][:limit]

    def encoded() -> str:
        return json.dumps(compact, ensure_ascii=True, separators=(",", ":"))

    text = encoded()
    if len(text.encode()) <= 32768:
        return text
    for key in ("connections", "places"):
        for item in compact.get(key, []):
            if isinstance(item, dict):
                for field in ("description", "reason", "note"):
                    if isinstance(item.get(field), str):
                        item[field] = item[field][:128]
    text = encoded()
    if len(text.encode()) <= 32768:
        return text
    # Arbitrarily large metadata must not defeat the storage cap.
    for key in ("nets", "limits", "stack", "connections", "places", "analysis"):
        if len(text.encode()) <= 32768:
            break
        if key in compact:
            value = compact[key]
            compact[key] = {} if isinstance(value, dict) else [] if isinstance(value, list) else None
        text = encoded()
    return text


def _remove_result(db, directory: Path, row: sqlite3.Row, sizes: dict[Path, int]) -> int:
    """Remove the files of one result and return how many bytes that frees."""
    files = [directory / _data_name(row), directory / _traces_name(row)]
    if row["state"] in ("ready", "evicted"):  # Committed first: a rollback leaves files that remove_unnamed sweeps later.
        db.execute("UPDATE fields SET state = 'evicted', code = ?, reason = ?, summary = ? WHERE result = ?",
                   (EVICTED.code, EVICTED.text, _compact_summary(row["summary"]), row["result"]))
    _remove(files)
    return sum(sizes.get(path, 0) for path in files)


def describe(store, name: str, result: str, net: str | None = None) -> dict:
    """The state with its ranked places as text, for agents and the command line."""
    entry, current = _field_summary(store, name, result), state(store, name, result)
    summary = current["summary"] or {}
    places = [place for place in summary.get("places", [])
              if net is None or net in (place.get("net"), place.get("other_net"))]
    settings = lab_results.listed_settings(entry.get("settings")) or {}
    run = ", ".join(str(settings[key]) for key in ("bench", "corner") if settings.get(key))
    lines = [f"Fields of result {result[:12]} ({run or 'Lab run'}): {current['state']}"
             + (f". {current['reason']}" if current["reason"] else "")]
    if current["state"] == "evicted" and summary:
        lines.append("Summary retained; raw field pictures were evicted.")
    lines += _course_lines(current)
    lines += [_place_line(index, place) for index, place in enumerate(places, 1)]
    if summary and not places:
        lines.append("No ranked place" + (f" on {net}." if net else "."))
    for other, known in sorted(summary.get("nets", {}).items()):
        if known.get("state") != "ok" and net in (None, other):
            lines.append(f"{other}: {known.get('state')}" + (f", {known['reason']}" if known.get("reason") else ""))
    lines += [f"Limit: {note}" for note in summary.get("limits", {}).get("notes", [])]
    limits = summary.get("limits", {})
    if limits.get("scope"):
        lines.append(f"Scope: {json.dumps(limits['scope'], ensure_ascii=False)}")
    convergence = limits.get("availability", {}).get("mesh_convergence")
    if summary and convergence:
        error = f", error {convergence['error_pct']}%" if convergence.get("error_pct") is not None else ""
        lines.append(f"Mesh convergence: {convergence.get('state')}{error}.")
    lines += [f"Recovery: {json.dumps(item, ensure_ascii=False)}" for item in limits.get("recovery_options", [])]
    if summary:
        lines.append("Calculated, not measured, and no qualification evidence.")
    answer = {"result_id": result, "revision": entry["revision"], "settings": settings, **current, "text": "\n".join(lines)}
    if net is not None:
        answer["summary"] = ({"places": places, "nets": {net: summary.get("nets", {}).get(net)}, "limits": summary.get("limits")}
                             if summary else None)  # The limits keep the scope and the uncertainty of every number.
        answer["impedance"] = impedance(store, name, result, net)
    return answer


def _course_lines(current: dict) -> list[str]:
    """How far a calculation is that waits or runs."""
    if current["state"] not in OPEN:
        return []
    limit = f"Time limit {texts.minutes_text(current['limit_s'])}"
    if current["state"] == "waiting":
        if current["ahead"] is None:
            return [f"Queue position unavailable. {limit}, which has not started."]
        return [f"Calculations that go first: {current['ahead']}. {limit}, which has not started."]
    step = "Simulating again for the currents" if current["state"] == "recording" else "Calculating"
    return [f"{step}: {texts.clock_text(current['elapsed_s'])}, {current['progress']:.0%}. {limit}."]


def _place_line(index: int, place: dict) -> str:
    at = ", ".join(f"{value:.2f}" for value in place["at_mm"])
    layer = f" on {place['layer']}" if place.get("layer") else ""
    return f"{index}. {place['text']} At ({at}) mm{layer}."
