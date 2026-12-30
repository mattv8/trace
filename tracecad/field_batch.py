"""Bounded, resumable batches of Copper Fields calculations.

Each item settles once its outcome is known. An attempt follows the calculation row by its token, so a batch never changes
what another batch has settled, and status() only reads.
"""

import json
import logging
import re
import sqlite3
import time
import uuid
from pathlib import Path

from . import field_store, lab_results
from .fields.options import Options

MAX_BATCH_RESULTS = 64
_RESULT = re.compile(r"[0-9a-f]{64}\Z")
_LOG = logging.getLogger(__name__)
_RESUMABLE = (field_store.STOPPED.code, field_store.REPLACED.code)


def _tables(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS field_batches
                  (id TEXT PRIMARY KEY, created REAL, updated REAL, options TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS field_batch_items
                  (batch_id TEXT, ordinal INTEGER, result TEXT, queued_once INTEGER DEFAULT 0,
                   attempt_token TEXT, reused INTEGER DEFAULT 0, settled_state TEXT, settled_code TEXT,
                   settled_reason TEXT, settled_has_summary INTEGER, settled_error_pct REAL,
                   settled_scope TEXT, settled_error_state TEXT,
                   PRIMARY KEY (batch_id, ordinal))""")


def _has_items(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'field_batch_items'").fetchone() is not None


_NO_SNAPSHOT = (0, None, None, None)
_SETTLE_SQL = """settled_state = ?, settled_code = ?, settled_reason = ?, settled_has_summary = ?,
                 settled_error_pct = ?, settled_scope = ?, settled_error_state = ?"""


def _snapshot(summary: dict | str | None) -> tuple[int, float | None, str | None, str | None]:
    """What a settled item keeps of its summary: whether there is one, the mesh error, and the qualifiers that say what
    that error covers. A restricted scope's number must never pass for a full board's."""
    if isinstance(summary, str):
        summary = json.loads(summary)
    limits = (summary or {}).get("limits", {})
    scope = limits.get("scope")
    error_state = limits.get("availability", {}).get("mesh_convergence", {}).get("state")
    return int(bool(summary)), limits.get("mesh", {}).get("error_pct"), json.dumps(scope) if scope else None, error_state


def _same_options(row: dict, options: dict) -> bool:
    """The one way options are compared, for rows and for batches: a time limit is not an option of its own."""
    return field_store._without_limit(row) == field_store._without_limit({"options": field_store._as_text(options)})


def on_field_settled(db: sqlite3.Connection, result: str, token: str | None, state: str, code: str | None,
                     reason: str | None, summary: dict | str | None) -> None:
    """Record how one attempt of a calculation ended, for each item that follows it. It runs in the transaction that ends
    the attempt, so the outcome and the fields row change together."""
    if token is None or not _has_items(db):
        return
    db.execute(f"""UPDATE field_batch_items SET {_SETTLE_SQL}
                   WHERE result = ? AND attempt_token = ? AND settled_state IS NULL""",
               (state, code, reason, *_snapshot(summary), result, token))


def _settle(db: sqlite3.Connection, item: dict, state: str, code: str | None, reason: str | None,
            summary: dict | str | None = None) -> None:
    db.execute(f"""UPDATE field_batch_items SET {_SETTLE_SQL}
                   WHERE batch_id = ? AND ordinal = ? AND settled_state IS NULL""",
               (state, code, reason, *_snapshot(summary), item["batch_id"], item["ordinal"]))


def _settle_in_place(store, name: str, item: dict, state: str, code: str, reason: str) -> None:
    with field_store.transaction(store, name) as db:
        _settle(db, item, state, code, reason)


def _attach(db: sqlite3.Connection, item: dict, row: dict) -> None:
    """Follow the calculation of this row as the attempt of the item. A row that is ready already settles it, as reused."""
    db.execute("UPDATE field_batch_items SET attempt_token = ?, queued_once = 1 WHERE batch_id = ? AND ordinal = ?",
               (row["token"], item["batch_id"], item["ordinal"]))
    if row["state"] == "ready":
        db.execute("UPDATE field_batch_items SET reused = 1 WHERE batch_id = ? AND ordinal = ?", (item["batch_id"], item["ordinal"]))
        _settle(db, item, "ready", None, None, row["summary"])


def _queue(store, name: str, db: sqlite3.Connection, item: dict, entry: dict, options: dict) -> int:
    """Queue one item in the transaction its caller holds, so the fields row and the item change together. Returns 1 when
    the item now follows a calculation that it asked for."""
    if reason := field_store.refusal(store, name, entry):
        _settle(db, item, "refused", reason.code, reason.text)
        return 0
    row = field_store._first(db, "SELECT * FROM fields WHERE result = ?", item["result"])
    if row is not None and row["state"] == "ready" and field_store._settled(store, name, row, options):
        _attach(db, item, row)
        return 0
    if row is not None and (row["state"] in field_store.ACTIVE or (row["state"] == "waiting" and row["explicit"])):
        if _same_options(row, options):
            _attach(db, item, row)
            return 1
        return 0  # The other calculation finishes first; then this batch calculates its own options.
    field_store._check_names(field_store._facts_of(store, name, entry["revision"]), options)
    known = {key: value for key, value in field_store.remembered(store, name, entry["revision"]).items() if key not in options}
    merged = {**known, **options}
    field_store.request_in(store, name, db, entry, merged, merged)
    row = field_store._first(db, "SELECT * FROM fields WHERE result = ?", item["result"])
    if row is not None:
        _attach(db, item, row)
    return 1


def _reconcile(store, name: str, item: dict) -> None:
    """An attempt whose fields row belongs to another request ended without an outcome of its own. Record that here."""
    with field_store.transaction(store, name) as db:
        row = field_store._first(db, "SELECT token FROM fields WHERE result = ?", item["result"])
        if row is None or row["token"] != item["attempt_token"]:
            _settle(db, item, "superseded", field_store.REPLACED.code, field_store.REPLACED.text)


def _advance_item(store, name: str, item: dict) -> int:
    result = item["result"]
    try:
        entry = lab_results.get_summary(store, name, result)
    except FileNotFoundError:
        _settle_in_place(store, name, item, "superseded", "RESULT_MISSING", "Lab result was removed.")
        return 0
    if item["attempt_token"] is not None:
        _reconcile(store, name, item)
        return 0
    options = json.loads(item["options"])
    field_store._field_methods()  # Asked before the transaction, as `start` does: the solver's version is slow.
    try:
        with field_store.transaction(store, name) as db:
            queued = _queue(store, name, db, item, entry, options)
    except field_store.ExplicitWaitingCapacity:
        return 0
    except ValueError as error:
        _settle_in_place(store, name, item, "refused", "INVALID_OPTIONS", str(error))
        return 0
    field_store._tidy(store, name, field_store.remove_unnamed)
    return queued


def _unfinished(store, name: str) -> list[dict]:
    """Items without a settled outcome, oldest batch first. Settled ones are never read again."""
    with field_store.transaction(store, name) as db:
        _tables(db)
        return [dict(row) for row in db.execute("""SELECT i.*, b.options FROM field_batch_items i
                                                   JOIN field_batches b ON b.id = i.batch_id
                                                   WHERE i.settled_state IS NULL ORDER BY b.created, i.ordinal""")]


def advance(store, name: str) -> int:
    """Queue unfinished items of this project's batches while explicit slots are free. Returns how many took a slot or
    started following one. An item whose result vanished, or whose options are refused now, settles and the rest go on."""
    queued = 0
    for item in _unfinished(store, name):
        queued += _advance_item(store, name, item)
    return queued


def _has_unfinished(store, name: str) -> bool:
    if not field_store.query(store, name, "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'field_batch_items'"):
        return False
    return bool(field_store.query(store, name, "SELECT 1 FROM field_batch_items WHERE settled_state IS NULL LIMIT 1"))


def advance_pending(store) -> int:
    """Advance every project whose batches have unfinished items, whatever its open rows. A restarted worker finds its
    batches this way, without anyone asking for their status."""
    queued = 0
    for database in (Path(store.root) / "projects").glob("*/lab-fields/fields.sqlite3"):
        name = database.parent.parent.name
        try:
            if _has_unfinished(store, name):
                queued += advance(store, name)
        except (OSError, ValueError, sqlite3.Error) as error:
            _LOG.warning("Field batch cannot advance: project=%s error=%s", name, type(error).__name__)
    return queued


def _entry(store, name: str, result: str) -> dict:
    try:
        return lab_results.get_summary(store, name, result)
    except FileNotFoundError:
        raise ValueError(f"Lab result {result} not found") from None


def _create(store, name: str, results: list[str] | None, options: dict | None) -> str:
    if not isinstance(results, list) or not 1 <= len(results) <= MAX_BATCH_RESULTS:
        raise ValueError("results must contain 1 to 64 unique result IDs")
    if any(not isinstance(result, str) or not _RESULT.fullmatch(result) for result in results):
        raise ValueError("each result must be a 64-character lowercase hex ID")
    if len(set(results)) != len(results):
        raise ValueError("results must be unique")
    supplied = {} if options is None else options
    Options.from_json(supplied)
    chosen = field_store.checked_options(supplied)
    for result in results:  # Refused up front: a batch that cannot be calculated leaves no row behind.
        entry = _entry(store, name, result)
        if reason := field_store.refusal(store, name, entry):
            raise ValueError(f"{result[:12]}: {reason.text}")
        field_store._check_names(field_store._facts_of(store, name, entry["revision"]), chosen)
    batch_id = uuid.uuid4().hex
    now = time.time()
    with field_store.transaction(store, name) as db:
        _tables(db)
        db.execute("INSERT INTO field_batches VALUES (?, ?, ?, ?)", (batch_id, now, now, json.dumps(chosen)))
        db.executemany("INSERT INTO field_batch_items (batch_id, ordinal, result) VALUES (?, ?, ?)",
                       ((batch_id, i, result) for i, result in enumerate(results)))
    return batch_id


def _resume(store, name: str, batch_id: str) -> None:
    """Items that were stopped or replaced wait again. Those that settled otherwise stay as they are."""
    with field_store.transaction(store, name) as db:
        _tables(db)
        if not db.execute("SELECT 1 FROM field_batches WHERE id = ?", (batch_id,)).fetchone():
            raise FileNotFoundError("Field batch not found")
        db.execute(f"""UPDATE field_batch_items SET attempt_token = NULL, queued_once = 0, settled_state = NULL,
                       settled_code = NULL, settled_reason = NULL, settled_has_summary = NULL, settled_error_pct = NULL,
                       settled_scope = NULL, settled_error_state = NULL
                       WHERE batch_id = ? AND settled_code IN ({', '.join('?' * len(_RESUMABLE))})""",
                   (batch_id, *_RESUMABLE))


def submit_or_resume(store, name: str, results: list[str] | None = None, *,
                     batch_id: str | None = None, options: dict | None = None) -> dict:
    store.evidence_dir(name)
    if batch_id is None:
        batch_id = _create(store, name, results, options)
    else:
        if results is not None or options is not None:
            raise ValueError("results and options cannot be changed when resuming a batch")
        _resume(store, name, batch_id)
    advance(store, name)
    return status(store, name, batch_id)


def _batch_rows(store, name: str, batch_id: str) -> tuple[list[dict], int]:
    """Read only: a project without field data has no batch, and nothing is created to say so."""
    if not (field_store.folder(store, name) / "fields.sqlite3").is_file():
        raise ValueError("Copper Fields batch not found")
    tables = {row["name"] for row in field_store.query(store, name, "SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "field_batches" not in tables or not field_store.query(store, name, "SELECT 1 FROM field_batches WHERE id = ?", (batch_id,)):
        raise ValueError("Copper Fields batch not found")
    items = field_store.query(store, name, "SELECT * FROM field_batch_items WHERE batch_id = ? ORDER BY ordinal", (batch_id,))
    open_count = field_store.query(
        store, name, "SELECT count(*) AS total FROM fields WHERE explicit = 1 AND state IN ('waiting', 'recording', 'calculating')"
    )[0]["total"]
    return items, open_count


def _shown(result: str, entry: dict | None, state: str, code: str | None, reason: str | None, snapshot: tuple) -> dict:
    has_summary, error_pct, scope, error_state = snapshot
    settings = (entry or {}).get("settings") or {}
    return {"result": result, "bench": settings.get("bench"), "corner": settings.get("corner"),
            "revision": (entry or {}).get("revision"), "state": state, "code": code, "reason": reason,
            "has_summary": bool(has_summary), "error_pct": error_pct, "scope": json.loads(scope) if scope else None,
            "error_state": error_state}


def _waits_for_slot(store, name: str, result: str, live_state: str) -> bool:
    """Whether an item without an attempt still has to take a slot. A calculation that runs or waits explicitly is listed
    as its live state."""
    if live_state in ("recording", "calculating"):
        return False
    row = field_store._row(store, name, result)
    return not (live_state == "waiting" and row is not None and row["explicit"])


def _case(store, name: str, item: dict) -> dict:
    result = item["result"]
    try:
        entry = lab_results.get_summary(store, name, result)
    except FileNotFoundError:
        return _shown(result, None, "superseded", "RESULT_MISSING", "Lab result is no longer retained.", _NO_SNAPSHOT)
    live = field_store.state(store, name, result)
    settled = item["settled_state"]
    settled_snapshot = (item["settled_has_summary"], item["settled_error_pct"], item["settled_scope"], item["settled_error_state"])
    if settled == "ready":
        if live["state"] == "evicted":  # The retained summary still says what its error covers.
            snapshot = _snapshot(live["summary"]) if live["summary"] else settled_snapshot
            return _shown(result, entry, "evicted", live["code"], live["reason"], snapshot)
        return _shown(result, entry, "ready", None, None, settled_snapshot)
    if settled is not None:
        return _shown(result, entry, settled, item["settled_code"], item["settled_reason"], settled_snapshot)
    if item["attempt_token"] is None and _waits_for_slot(store, name, result, live["state"]):
        return _shown(result, entry, "queued_for_slot", None, None, _NO_SNAPSHOT)
    state_name = "superseded" if live["state"] == "none" else live["state"]
    return _shown(result, entry, state_name, live["code"], live["reason"], _snapshot(live["summary"]))


def status(store, name: str, batch_id: str) -> dict:
    """Return batch progress. Read only: it never queues anything; submit_or_resume and the worker fill slots."""
    items, open_count = _batch_rows(store, name, batch_id)
    counts = dict.fromkeys(("total", "ready", "running", "waiting", "queued_for_slot", "evicted",
                            "superseded", "failed", "refused"), 0)
    cases = []
    for item in items:
        case = _case(store, name, item)
        category = {"recording": "running", "calculating": "running"}.get(case["state"], case["state"])
        counts[category] += 1
        counts["total"] += 1
        cases.append(case)
    active = counts["running"] + counts["waiting"]
    overall = "running" if active else "waiting_capacity" if counts["queued_for_slot"] else "completed"
    available = max(0, field_store.MAX_EXPLICIT_WAITING - open_count)
    return {"id": batch_id, "project": name, "status": overall, "counts": counts,
            "queue": {"explicit_open": open_count, "max_explicit_waiting": field_store.MAX_EXPLICIT_WAITING,
                      "available_slots": available, "next_poll_s": 1 if overall != "completed" else None},
            "cases": cases}
