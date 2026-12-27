"""One text of notes for all projects of a person, with its earlier versions."""

import logging
import re
import sqlite3

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr
from starlette.concurrency import run_in_threadpool

from tracecad.firmware.refusals import Conflict, Refusal
from tracecad.firmware.routes import _parse_payload, _read_body
from tracecad.project_notes import _normalized, _read, _timestamp, _write, _writer
from tracecad.system_notes_guide import FOR_AGENTS, FOR_PEOPLE, OFFER

_LOG = logging.getLogger(__name__)
MAX_TEXT = 32_000
MAX_EDITS = 100
KEPT_VERSIONS = 50
# Characters outside the BMP take 12 bytes when JSON-escaped.
_MAX_BODY_BYTES = MAX_TEXT * 12 + 6_000
_SCHEMA = """CREATE TABLE IF NOT EXISTS versions (
    version INTEGER PRIMARY KEY, text TEXT NOT NULL, saved TEXT NOT NULL, writer_kind TEXT NOT NULL, writer_client TEXT
)"""


def _render(row, *, text=True):
    result = {"version": row["version"], "saved": row["saved"],
              "writer": {"kind": row["writer_kind"], "client": row["writer_client"]}}
    if text:
        result["text"] = row["text"]
    return result


def _state(db):
    rows = (db.execute("SELECT version, saved, writer_kind, writer_client FROM versions "
                       "ORDER BY version DESC").fetchall() if db is not None else [])
    if not rows:
        return {"version": 0, "saved": None, "writer": None, "text": "", "versions": []}
    text = db.execute("SELECT text FROM versions WHERE version=?", (rows[0]["version"],)).fetchone()["text"]
    return {**_render(rows[0], text=False), "text": text, "versions": [_render(row, text=False) for row in rows]}


def _available(db):
    return db is not None and db.execute("PRAGMA user_version").fetchone()[0] != 0


def read(store) -> dict:
    with _read(store.system_notes_dir()) as db:
        if db is not None:
            db.execute("BEGIN")
        return _state(db if _available(db) else None)


def read_version(store, version: int) -> dict:
    with _read(store.system_notes_dir()) as db:
        if _available(db):
            row = db.execute("SELECT * FROM versions WHERE version=?", (version,)).fetchone()
            if row is not None:
                return _render(row)
    raise FileNotFoundError("system notes version not found")


def _change(store, version, agent, transform):
    with _write(store.system_notes_dir(), _SCHEMA) as db:
        state = _state(db)
        if state["version"] != version:
            raise Conflict("system-notes-changed",
                           "The system notes changed since you read them. Nothing was saved. Read them again first.")
        text = _normalized(transform(state["text"]))
        if len(text) > MAX_TEXT:
            raise Refusal("system-notes-too-long", f"System notes can have at most {MAX_TEXT:,} characters.")
        if text != state["text"]:
            writer = _writer(agent)
            db.execute("INSERT INTO versions VALUES (?, ?, ?, ?, ?)",
                       (version + 1, text, _timestamp(), writer.kind, writer.client))
            db.execute("DELETE FROM versions WHERE version <= ?", (version + 1 - KEPT_VERSIONS,))
            state = _state(db)
        return state


def save(store, text: str, version: int, *, agent: bool) -> dict:
    return _change(store, version, agent, lambda _: text)


def edit(store, edits: list[dict[str, str]], version: int, *, agent: bool) -> dict:
    if len(edits) > MAX_EDITS:
        raise Refusal("system-notes-edit", f"Nothing was saved. Send at most {MAX_EDITS} edits at a time.")

    def apply(text):
        for number, item in enumerate(edits, 1):
            if set(item) != {"find", "replace"}:
                raise ValueError("each edit needs find and replace")
            find = item["find"]
            first = text.find(find) if find else -1
            if first < 0:
                raise Refusal("system-notes-edit",
                              f"Nothing was saved. The text to find in edit {number} is not in the notes.")
            if text.find(find, first + 1) >= 0:
                raise Refusal("system-notes-edit", f"Nothing was saved. The text to find in edit {number} is in the "
                              "notes more than once. Include more of the text around it.")
            text = text.replace(find, item["replace"], 1)
            if len(text) > MAX_TEXT:
                raise Refusal("system-notes-too-long", f"System notes can have at most {MAX_TEXT:,} characters.")
        return text

    return _change(store, version, agent, apply)


def for_agents(store) -> dict:
    state = read(store)
    state.pop("versions")
    state["guide"] = FOR_AGENTS
    if not state["text"]:
        state["next_step"] = OFFER
    return state


def summary(store) -> dict:
    try:
        state = read(store)
    except sqlite3.Error as error:
        # Project inspect runs on every refresh; damaged notes must not make the project unusable. No offer either:
        # the notes may well be there.
        _LOG.warning("System notes unavailable: %s", type(error).__name__)
        return {"version": 0}
    result = {"version": state["version"]}
    if not state["text"]:
        result["next_step"] = OFFER
    return result


class _Save(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: StrictStr
    version: StrictInt


def install(app, store) -> None:
    @app.get("/api/system-notes")
    def get_system_notes():
        return {**read(store), "guide": FOR_PEOPLE}

    @app.post("/api/system-notes")
    async def save_system_notes(request: Request):
        payload = _parse_payload(await _read_body(request, _MAX_BODY_BYTES), _Save)
        state = await run_in_threadpool(save, store, payload["text"], payload["version"], agent=False)
        return {**state, "guide": FOR_PEOPLE}

    @app.get("/api/system-notes/versions/{version}")
    def get_system_notes_version(version: str):
        if not re.fullmatch(r"[0-9]{1,18}", version):
            raise HTTPException(404, "Not found")
        return read_version(store, int(version))
