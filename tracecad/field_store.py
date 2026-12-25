"""Requests, states and files of the field calculations that follow Lab runs, kept beside the Lab results.

The page, agents and the command line ask here; tracecad.field_jobs calculates. A row belongs to one stored result and
leaves with it. Its token names one request, so work for a request that was replaced can never be published.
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
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from . import field_traces, lab_results
from .fields import Options

_LOG = logging.getLogger(__name__)

MAX_BYTES = 128 * 1024 * 1024
REMEMBERED = ("placement", "stack")
MAX_PRECISE = 8  # Waiting requests for one net's precise impedance, per project.
ACTIVE = ("recording", "calculating")
FIELD_LOCK, IMPEDANCE_LOCK = "fields.lock", "impedance.lock"  # No project slug has a dot, so neither is a project's lock.
ALL_NETS = "*"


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


@lru_cache(maxsize=1)  # Only an answer is kept: after an error ngspice is asked again.
def _solver() -> str:
    from .sim.backends.ngspice import _version

    executable = shutil.which("ngspice")
    try:
        return _version(executable) if executable else "missing"
    except ValueError as error:
        raise SolverUnknown("ngspice did not say its version. Try again.") from error


def _field_methods() -> str:
    from .fields import METHOD as fields_method
    from .sim.record import METHOD as record_method

    return f"{record_method} {fields_method} ngspice-{_solver()}"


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
            frozenset({"F.Cu", "B.Cu", *(f"In{index}.Cu" for index in inner)}))
    return _facts[place]


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def fields_key(store, name: str, row: dict) -> str:
    """Everything the numbers depend on. The result id already covers the revision and the waveform."""
    return _digest(row["result"], _facts_of(store, name, row["revision"]).board_sha256, row["options"], _field_methods())


def traces_key(store, name: str, row: dict) -> str:
    """What the traces depend on: the mesh and the stack change none of them."""
    return _digest(row["result"], json.loads(row["options"]).get("placement"), _field_methods())


def impedance_key(revision: str, stack: dict) -> str:
    return _digest(revision, stack, _impedance_method())


def folder(store, name: str) -> Path:
    return store.evidence_dir(name).parent / "lab-fields"


def data_path(store, name: str, result: str) -> Path:
    return folder(store, name) / f"{result}.trcf"


def traces_path(store, name: str, result: str) -> Path:
    return folder(store, name) / f"{result}.traces"


def board_path(store, name: str, revision: str) -> Path:
    return folder(store, name) / f"{revision}.kicad_pcb"


@contextmanager
def transaction(store, name: str):
    """One writer at a time over the rows and the files they stand for."""
    directory = folder(store, name)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "fields.sqlite3", timeout=5, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS fields (
                result TEXT PRIMARY KEY, revision TEXT, token TEXT, state TEXT, code TEXT, reason TEXT, options TEXT, key TEXT,
                progress REAL, requested REAL, started REAL, finished REAL, attempts INTEGER, summary TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS impedance (
                key TEXT, net TEXT, revision TEXT, stack TEXT, state TEXT, reason TEXT, payload TEXT, requested REAL,
                finished REAL, PRIMARY KEY (key, net))""")
            db.execute("CREATE TABLE IF NOT EXISTS remembered (option TEXT PRIMARY KEY, value TEXT)")
            yield db
        except BaseException:
            if db.in_transaction:  # A full disk ends it before.
                db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")


def query(store, name: str, statement: str, values: tuple = ()) -> list[dict]:
    """Read without creating anything for a project that has no field data."""
    return [dict(row) for row in lab_results.read_rows(folder(store, name) / "fields.sqlite3", statement, values, timeout=5)]


def _row(store, name: str, result: str) -> dict | None:
    rows = query(store, name, "SELECT * FROM fields WHERE result = ?", (result,))
    return rows[0] if rows else None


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
    if bench in facts.digital:
        return Reason(Code.DIGITAL_BENCH, f"Bench {bench} is digital: it has logic levels but no currents.")
    if not facts.routed:
        return Reason(Code.NOT_ROUTED, "The board of this revision is not routed. Route it, then run the Lab again.")
    return None


def _is_current(store, name: str, row: dict) -> bool:
    return row["key"] == fields_key(store, name, row)


def _settled(store, name: str, row: dict | None, options: dict | None) -> bool:
    """Whether a request changes nothing. A Lab run (options None) also keeps what somebody asked for by hand."""
    if row is None or row["state"] == "none":
        return False
    if options is not None and json.loads(row["options"]) != options:
        return False
    if row["state"] in ACTIVE:
        return held(store, FIELD_LOCK)
    if row["state"] == "ready":
        files = (data_path(store, name, row["result"]), traces_path(store, name, row["result"]),
                 board_path(store, name, row["revision"]))
        return _is_current(store, name, row) and all(path.is_file() for path in files)
    return row["state"] == "waiting" or (options is None and _is_current(store, name, row))


def _request(store, name: str, entry: dict, options: dict | None) -> None:
    result = entry["id"]
    if _settled(store, name, _row(store, name, result), options):
        return
    chosen = remembered(store, name, entry["revision"]) if options is None else options
    with transaction(store, name) as db:
        db.execute("UPDATE fields SET state = 'none', code = ?, reason = ? WHERE state = 'waiting' AND result != ?",
                   (REPLACED.code, REPLACED.text, result))
        db.execute("""INSERT OR REPLACE INTO fields (result, revision, token, state, options, progress, requested, attempts)
                      VALUES (?, ?, ?, 'waiting', ?, 0, ?, 0)""",
                   (result, entry["revision"], uuid.uuid4().hex, json.dumps(chosen, sort_keys=True), time.time()))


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
                db.execute("INSERT OR REPLACE INTO remembered VALUES (?, ?)", (option, json.dumps(value, sort_keys=True)))
            else:
                db.execute("DELETE FROM remembered WHERE option = ?", (option,))


def follow(store, name: str, result: str, design: dict) -> None:
    """After a Lab run: ask for its fields if the circuit can have any."""
    if design.get("simulation_spec") is None:
        return
    entry = lab_results.get_summary(store, name, result)
    if refusal(store, name, entry) is None:
        _request(store, name, entry, None)


def start(store, name: str, result: str, options: object) -> dict:
    """Start or restart the calculation of one result with these options, and return its state.

    A placement or stack that is not named comes from what the project remembers; an empty one means the automatic
    choice. `remember` keeps for the project those that are named, or only the listed ones, and forgets an empty one.
    """
    wanted, kept = _split(options)
    entry = lab_results.get_summary(store, name, result)
    _check_names(_facts_of(store, name, entry["revision"]), wanted)
    can_have_fields = refusal(store, name, entry) is None
    if can_have_fields:
        _field_methods()  # Asked first: without the solver's version nothing may be remembered either.
    if kept:
        _remember(store, name, kept)
    if can_have_fields:
        known = {key: value for key, value in remembered(store, name, entry["revision"]).items() if key not in options}
        _request(store, name, entry, {**known, **wanted})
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
    return {"state": state_name, "code": reason and reason.code, "reason": reason and reason.text, "elapsed_s": None,
            "progress": 0.0, "options": {}, "summary": None, **more}


def _standing(store, name: str, entry: dict, row: dict | None) -> tuple[str, Reason | None]:
    if row is None:
        refused = refusal(store, name, entry)
        return ("refused", refused) if refused else ("none", NOT_CALCULATED)
    if row["state"] in ACTIVE and not held(store, FIELD_LOCK):
        return "waiting", INTERRUPTED
    if row["state"] == "ready" and not _is_current(store, name, row):
        return "none", OUTDATED
    if row["state"] == "ready" and not data_path(store, name, row["result"]).is_file():
        return "none", EVICTED
    if row["state"] == "waiting":
        return "waiting", QUEUED
    return row["state"], Reason(Code(row["code"]), row["reason"]) if row["code"] else None


def state(store, name: str, result: str) -> dict:
    entry = lab_results.get_summary(store, name, result)
    row = _row(store, name, result)
    standing, reason = _standing(store, name, entry, row)
    if row is None:
        return _answer(standing, reason)
    options = json.loads(row["options"])
    if standing == "none":
        return _answer(standing, reason, options=options)
    elapsed = round((row["finished"] or time.time()) - (row["started"] or row["requested"]), 1)
    return _answer(standing, reason, options=options, progress=row["progress"], elapsed_s=elapsed,
                   summary=json.loads(row["summary"]) if row["summary"] else None)


def with_states(store, name: str, results: list[dict]) -> list[dict]:
    """The listed results, each with the state of its fields."""
    try:
        rows = {row["result"]: row for row in query(store, name, "SELECT * FROM fields")}
    except sqlite3.Error as error:
        return _without_states(name, results, error)

    def known(entry: dict) -> str:
        try:
            return _standing(store, name, entry, rows.get(entry["id"]))[0]
        except (OSError, ValueError):
            return "none"  # The revision of an old result can no longer be read.

    try:
        return [{**entry, "fields": known(entry)} for entry in results]
    except SolverUnknown as error:  # Once for all of them: each question can take seconds.
        return _without_states(name, results, error)


def _without_states(name: str, results: list[dict], error: Exception) -> list[dict]:
    _LOG.warning("Field states of %s cannot be read: %s", name, type(error).__name__)
    return [{**entry, "fields": "none"} for entry in results]


def data(store, name: str, result: str) -> bytes:
    if state(store, name, result)["state"] != "ready":
        raise FileNotFoundError("no field data")
    return data_path(store, name, result).read_bytes()


def _current_traces(store, name: str, result: str) -> tuple[Path, str]:
    """The trace file of a result, and the key it must carry to belong to the present request and method."""
    lab_results.get_summary(store, name, result)
    row = _row(store, name, result)
    if row is None:
        raise FileNotFoundError(result)
    return traces_path(store, name, result), traces_key(store, name, row)


def traces(store, name: str, result: str) -> dict:
    lab_results.get_summary(store, name, result)
    try:
        return field_traces.listing(*_current_traces(store, name, result))
    except FileNotFoundError:
        return {"traces": [], "moments": []}


def trace(store, name: str, result: str, trace_id: str) -> bytes:
    path, key = _current_traces(store, name, result)
    return field_traces.read(path, key, trace_id)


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


def impedance(store, name: str, result: str, net: str) -> dict:
    """kisi's values for one net: the precise ones when there are any, otherwise the quick ones."""
    empty = {"net": net, "precise": False, "segments": [], "pairs": [], "crosstalk": [], "vias": [], "elapsed_s": None}
    _known_net(store, name, lab_results.get_summary(store, name, result)["revision"], net)
    current = state(store, name, result)
    if current["state"] != "ready":
        waits = current["state"] in {"waiting", *ACTIVE}
        return {**empty, "state": "waiting" if waits else "unavailable",
                "reason": "Impedance follows the field calculation of this result, which is not ready."}
    _, rows = _impedance_rows(store, name, _row(store, name, result), net)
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


def start_impedance(store, name: str, result: str, net: str) -> dict:
    """Ask for the precise values of one net."""
    _known_net(store, name, lab_results.get_summary(store, name, result)["revision"], net)
    if state(store, name, result)["state"] != "ready":
        raise FieldsNotReady
    row = _row(store, name, result)
    key, rows = _impedance_rows(store, name, row, net)
    with transaction(store, name) as db:
        waiting = db.execute("SELECT count(*) FROM impedance WHERE state = 'waiting' AND net != ?", (ALL_NETS,)).fetchone()[0]
        if waiting >= MAX_PRECISE and net not in rows:
            raise RuntimeError("too many impedance requests are waiting")
        _ask_impedance(db, row, key, net)
        _ask_impedance(db, row, key, ALL_NETS)
    return impedance(store, name, result, net)


def publish(store, name: str, row: dict, work: Path, summary: dict) -> bool:
    """Make a finished calculation readable, unless its request or its result is gone."""
    with transaction(store, name) as db:
        done = {**row, "summary": json.dumps(summary)}
        changed = db.execute("""UPDATE fields SET state = 'ready', code = NULL, reason = NULL, progress = 1, finished = ?, summary = ?
                                WHERE result = ? AND token = ?""",
                             (time.time(), done["summary"], row["result"], row["token"])).rowcount
        if changed:
            os.replace(work / "data.trcf", data_path(store, name, row["result"]))
            _ask_impedance(db, done, impedance_key(row["revision"], used_stack(done)), ALL_NETS)
    prune(store, name)
    return bool(changed)


def is_wanted(store, name: str, row: dict) -> bool:
    return bool(query(store, name, "SELECT 1 FROM fields WHERE result = ? AND token = ?", (row["result"], row["token"])))


def adopt(store, name: str, row: dict, source: Path, target: Path) -> None:
    """Keep a finished part of a calculation, such as its traces, while the rest goes on."""
    with transaction(store, name) as db:
        if db.execute("SELECT 1 FROM fields WHERE result = ? AND token = ?", (row["result"], row["token"])).fetchone():
            os.replace(source, target)


def update(store, name: str, row: dict, **values) -> bool:
    """Change the row of one request; False when a newer request or a deletion ended it."""
    columns = ", ".join(f"{column} = ?" for column in values)
    with transaction(store, name) as db:
        return bool(db.execute(f"UPDATE fields SET {columns} WHERE result = ? AND token = ?",
                               (*values.values(), row["result"], row["token"])).rowcount)


def put_back(store, name: str, row: dict, attempts: int) -> bool:
    """Let a calculation that was stopped wait again. False when a newer request waits already and takes its place."""
    with transaction(store, name) as db:
        newer = db.execute("SELECT 1 FROM fields WHERE state = 'waiting' AND result != ?", (row["result"],)).fetchone()
        state_name, reason = ("none", REPLACED) if newer else ("waiting", None)
        db.execute("""UPDATE fields SET state = ?, code = ?, reason = ?, progress = 0, started = NULL, attempts = ?
                      WHERE result = ? AND token = ?""",
                   (state_name, reason and reason.code, reason and reason.text, attempts, row["result"], row["token"]))
    return not newer


def prune(store, name: str) -> None:
    """Drop what belongs to deleted results, then the oldest files until the project fits its budget."""
    directory = folder(store, name)
    if not (directory / "fields.sqlite3").is_file():
        return
    with transaction(store, name) as db:
        kept = lab_results.ids(store, name)
        gone = [row["result"] for row in db.execute("SELECT result FROM fields") if row["result"] not in kept]
        db.executemany("DELETE FROM fields WHERE result = ?", [(result,) for result in gone])
        rows = db.execute("SELECT result, revision, state, coalesce(finished, requested) AS age FROM fields ORDER BY age, requested").fetchall()
        revisions = {row["revision"] for row in rows}
        wanted = {".trcf": {row["result"] for row in rows if row["state"] == "ready"},
                  ".traces": {row["result"] for row in rows}, ".kicad_pcb": revisions}
        for path in directory.iterdir():
            if path.suffix in wanted and path.stem not in wanted[path.suffix]:
                path.unlink(missing_ok=True)
        for revision in {row["revision"] for row in db.execute("SELECT revision FROM impedance")} - revisions:
            db.execute("DELETE FROM impedance WHERE revision = ?", (revision,))
        _fit(db, directory, rows)


def _fit(db, directory: Path, rows: list) -> None:
    """Remove the oldest first until the rest fits: boards that no result shows, then results and impedance values. A board
    goes with the last result that shows it. The newest result stays in any case, and so does what is being calculated."""
    sizes = {path: path.stat().st_size for path in directory.iterdir()
             if path.suffix in {".trcf", ".traces", ".kicad_pcb"}}
    impedances = db.execute("""SELECT key, net, length(payload) AS size, coalesce(finished, requested) AS age
                               FROM impedance WHERE payload IS NOT NULL""").fetchall()
    total = sum(sizes.values()) + sum(item["size"] for item in impedances)
    shown = Counter(row["revision"] for row in rows if row["state"] in {"ready", "waiting", *ACTIVE})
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
        if "key" in item.keys():  # noqa: SIM118 - a sqlite3.Row iterates over its values
            total -= item["size"]
            db.execute("DELETE FROM impedance WHERE key = ? AND net = ?", (item["key"], item["net"]))
        elif item["result"] != newest and item["state"] not in ACTIVE:
            total -= _remove_result(db, directory, item, sizes)
            if item["state"] == "ready":
                shown[item["revision"]] -= 1
                if not shown[item["revision"]]:
                    total -= remove_board(item["revision"])


def _remove_result(db, directory: Path, row: sqlite3.Row, sizes: dict[Path, int]) -> int:
    """Remove the files of one result and return how many bytes that frees."""
    files = directory / f"{row['result']}.trcf", directory / f"{row['result']}.traces"
    for path in files:
        path.unlink(missing_ok=True)
    if row["state"] == "ready":
        db.execute("UPDATE fields SET state = 'none', code = ?, reason = ?, summary = NULL WHERE result = ?",
                   (EVICTED.code, EVICTED.text, row["result"]))
    return sum(sizes.get(path, 0) for path in files)


def describe(store, name: str, result: str, net: str | None = None) -> dict:
    """The state with its ranked places as text, for agents and the command line."""
    entry, current = lab_results.get_summary(store, name, result), state(store, name, result)
    summary = current["summary"] or {}
    places = [place for place in summary.get("places", [])
              if net is None or net in (place.get("net"), place.get("other_net"))]
    settings = lab_results.listed_settings(entry.get("settings")) or {}
    run = ", ".join(str(settings[key]) for key in ("bench", "corner") if settings.get(key))
    lines = [f"Fields of result {result[:12]} ({run or 'Lab run'}): {current['state']}"
             + (f". {current['reason']}" if current["reason"] else "")]
    lines += [_place_line(index, place) for index, place in enumerate(places, 1)]
    if summary and not places:
        lines.append("No ranked place" + (f" on {net}." if net else "."))
    for other, known in sorted(summary.get("nets", {}).items()):
        if known.get("state") != "ok" and net in (None, other):
            lines.append(f"{other}: {known.get('state')}" + (f", {known['reason']}" if known.get("reason") else ""))
    lines += [f"Limit: {note}" for note in summary.get("limits", {}).get("notes", [])]
    if summary:
        lines.append("Calculated, not measured, and no qualification evidence.")
    answer = {"result_id": result, "revision": entry["revision"], "settings": settings, **current, "text": "\n".join(lines)}
    if net is not None:
        answer["summary"] = {"places": places, "nets": {net: summary.get("nets", {}).get(net)}} if summary else None
        answer["impedance"] = impedance(store, name, result, net)
    return answer


def _place_line(index: int, place: dict) -> str:
    at = ", ".join(f"{value:.2f}" for value in place["at_mm"])
    layer = f" on {place['layer']}" if place.get("layer") else ""
    return f"{index}. {place['text']} At ({at}) mm{layer}."
