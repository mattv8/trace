"""Per-project notes, independent of versioned board designs."""

import logging
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from typing import NamedTuple
from uuid import uuid4

import psycopg
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr
from starlette.concurrency import run_in_threadpool

from tracecad.firmware.refusals import Conflict, Refusal
from tracecad.firmware.routes import _parse_payload, _read_body
from tracecad.identity.context import current
from tracecad.identity.db import connect

MAX_TEXT = 8000
MAX_NOTES = 500
# 8,000 characters outside the BMP take 96,000 bytes when JSON-escaped.
_MAX_BODY_BYTES = 100_000
_ID = re.compile(r"^[0-9a-f]{32}$")
_LOG = logging.getLogger(__name__)
_SCHEMA = """CREATE TABLE IF NOT EXISTS notes (
    id TEXT PRIMARY KEY, text TEXT NOT NULL, revision TEXT NOT NULL, version INTEGER NOT NULL,
    created TEXT NOT NULL, edited TEXT, author_kind TEXT NOT NULL, author_client TEXT, author_id TEXT,
    editor_kind TEXT, editor_client TEXT, editor_id TEXT
)"""


class _Writer(NamedTuple):
    kind: str
    client: str | None
    account: str | None


def _writer(agent):
    principal = current()
    if principal:
        if principal.source == "web":
            return _Writer("person", None, principal.user_id)
        return _Writer("agent", principal.client, principal.user_id)
    if agent:
        return _Writer("agent", None, None)
    return _Writer("person", None, None)


def _normalized(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if "\x00" in text:
        raise ValueError("NUL in note")
    return text


def _text(text):
    text = _normalized(text)
    if not text:
        raise Refusal("note-empty", "Write some text first.")
    if len(text) > MAX_TEXT:
        raise Refusal("note-too-long", f"A note can have at most {MAX_TEXT:,} characters.")
    return text


def _validate_id(note_id):
    if not isinstance(note_id, str) or not _ID.fullmatch(note_id):
        raise FileNotFoundError("note not found")


def _timestamp():
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


@contextmanager
def _write(directory, schema=_SCHEMA):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(directory / "notes.sqlite3", timeout=5)) as db:
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute(schema)
            yield db
            change = db.execute("PRAGMA user_version").fetchone()[0] + 1
            db.execute(f"PRAGMA user_version = {change}")
            db.commit()
        except BaseException:
            db.rollback()
            raise


@contextmanager
def _read(directory):
    path = directory / "notes.sqlite3"
    if not path.exists():
        yield None
        return
    # A crash can leave a journal that only a writable connection can roll back.
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        yield db


def _names(rows):
    principal = current()
    ids = {row[key] for row in rows for key in ("author_id", "editor_id") if row[key]}
    if not principal or not ids:
        return {}
    with connect(principal.db) as conn:
        users = conn.execute("SELECT id, display_name FROM users WHERE id = ANY(%s)", (list(ids),)).fetchall()
    return {user["id"]: user["display_name"] for user in users}


def _render(row, names):
    principal = current()

    def writer(prefix):
        account = row[f"{prefix}_id"]
        return {"kind": row[f"{prefix}_kind"], "client": row[f"{prefix}_client"],
                "name": names.get(account), "mine": account == (principal.user_id if principal else None)}

    return {"id": row["id"], "text": row["text"], "revision": row["revision"], "version": row["version"],
            "created": row["created"], "edited": row["edited"], "author": writer("author"),
            "editor": writer("editor") if row["editor_kind"] is not None else None}


def _render_saved(row):
    try:
        names = _names([row])
    except psycopg.Error:
        names = {}
    return _render(row, names)


def read(store, name: str, *, limit: int | None = None, search: str = "") -> dict:
    if limit is not None and (type(limit) is not int or not 1 <= limit <= MAX_NOTES):
        raise ValueError("invalid limit")
    directory = store.notes_dir(name)
    with _read(directory) as db:
        if db is None or db.execute("PRAGMA user_version").fetchone()[0] == 0:
            return {"total": 0, "notes": []}
        rows = db.execute("SELECT * FROM notes ORDER BY created DESC, rowid DESC").fetchall()
    names = _names(rows)
    notes = [_render(row, names) for row in rows]
    needle = search.casefold()
    if needle:
        notes = [note for note in notes if any(needle in (value or "").casefold()
                 for value in (note["text"], note["author"]["client"], note["author"]["name"]))]
    return {"total": len(notes), "notes": notes[:limit]}


def summary(store, name: str) -> dict:
    directory = store.notes_dir(name)
    try:
        with _read(directory) as db:
            if db is None:
                return {"count": 0, "change": 0}
            db.execute("BEGIN")
            change = db.execute("PRAGMA user_version").fetchone()[0]
            count = db.execute("SELECT COUNT(*) FROM notes").fetchone()[0] if change else 0
            return {"count": count, "change": change}
    except sqlite3.Error as error:
        # Summary runs on every project refresh; damage must not make the project unusable.
        _LOG.warning("Project notes unavailable for %s: %s", name, type(error).__name__)
        return {"count": 0, "change": 0}


def add(store, name: str, text: str, *, agent: bool) -> dict:
    text = _text(text)
    note_id = uuid4().hex
    with store.notes_write(name) as (directory, revision), _write(directory) as db:
        if db.execute("SELECT COUNT(*) FROM notes").fetchone()[0] >= MAX_NOTES:
            raise Refusal("notes-full", f"This project has {MAX_NOTES:,} notes, the most it can keep. Remove some first.")
        db.execute("INSERT INTO notes VALUES (?, ?, ?, 1, ?, NULL, ?, ?, ?, NULL, NULL, NULL)",
                   (note_id, text, revision, _timestamp(), *_writer(agent)))
        row = db.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
    return _render_saved(row)


def _existing(db, note_id, version, agent, operation):
    row = db.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
    if row is None:
        raise FileNotFoundError("note not found")
    if _writer(agent).kind == "agent" and row["author_kind"] == "person":
        raise PermissionError("Agents can't change notes that people wrote.")
    if row["version"] != version:
        raise Conflict("note-changed", f"The note changed. Nothing was {operation}.")
    return row


def edit(store, name: str, note_id: str, text: str, version: int, *, agent: bool) -> dict:
    text = _text(text)
    _validate_id(note_id)
    with store.notes_write(name) as (directory, _):
        if not (directory / "notes.sqlite3").exists():
            raise FileNotFoundError("note not found")
        with _write(directory) as db:
            old = _existing(db, note_id, version, agent, "saved")
            writer = _writer(agent)
            editor = (None, None, None) if writer == (old["author_kind"], old["author_client"], old["author_id"]) else writer
            db.execute("UPDATE notes SET text=?, version=version+1, edited=?, editor_kind=?, editor_client=?, editor_id=? "
                       "WHERE id=?", (text, _timestamp(), *editor, note_id))
            row = db.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
    return _render_saved(row)


def remove(store, name: str, note_id: str, version: int, *, agent: bool) -> dict:
    _validate_id(note_id)
    with store.notes_write(name, removing=note_id) as (directory, _):
        if not (directory / "notes.sqlite3").exists():
            raise FileNotFoundError("note not found")
        with _write(directory) as db:
            _existing(db, note_id, version, agent, "removed")
            db.execute("DELETE FROM notes WHERE id = ?", (note_id,))
    return {"removed": note_id}


class _Add(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: StrictStr


class _Edit(_Add):
    version: StrictInt


def install(app, store) -> None:
    base = "/api/projects/{name}/notes"

    @app.get(base)
    def list_notes(name: str):
        return read(store, name)

    @app.post(base)
    async def add_note(name: str, request: Request):
        payload = _parse_payload(await _read_body(request, _MAX_BODY_BYTES), _Add)
        return await run_in_threadpool(add, store, name, payload["text"], agent=False)

    @app.post(base + "/{note_id}")
    async def edit_note(name: str, note_id: str, request: Request):
        payload = _parse_payload(await _read_body(request, _MAX_BODY_BYTES), _Edit)
        return await run_in_threadpool(edit, store, name, note_id, payload["text"], payload["version"], agent=False)

    @app.delete(base + "/{note_id}")
    def remove_note(name: str, note_id: str, request: Request):
        version = request.query_params.get("version", "")
        if not re.fullmatch(r"[0-9]{1,18}", version):
            raise HTTPException(400, "Invalid request")
        return remove(store, name, note_id, int(version), agent=False)
