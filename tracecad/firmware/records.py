"""What a run did, in the ledger: its events, its serial output, and marks to find a place in a long record.

New records are in the order of time. Every function works inside the transaction of its caller.
"""

import base64
import json
import sqlite3
from typing import NamedTuple

from tracecad.firmware import work

MAX_BATCH_EVENTS = 5000
MARK_EVENTS = 4096
MAX_PAGE_EVENTS = 512
MAX_SERIAL_PAGE = 262144
SERIAL_PART_BYTES = 64 * 1024
SHORT_PART_BYTES = 4 * 1024
ROWS_PER_PART = 50  # Removing a part of the output takes as long as removing so many events.
MAX_SERIAL_BYTES = 64 * 1024
_LANES = ("gpio", "input", "feedback", "analog")  # A pin has one for each: the page draws them apart.
TABLES = """
    CREATE TABLE IF NOT EXISTS serial_parts (
        run_id TEXT NOT NULL, start INTEGER NOT NULL, content BLOB NOT NULL, PRIMARY KEY(run_id, start));
    CREATE TABLE IF NOT EXISTS marks (
        run_id TEXT NOT NULL, seq INTEGER NOT NULL, at_ns INTEGER NOT NULL, state TEXT NOT NULL,
        PRIMARY KEY(run_id, seq));
"""


class LastSerial(NamedTuple):
    """What the chip had printed and nobody had read when a run failed."""

    start: int  # Its place in the output.
    data: bytes  # At most one piece.
    printed: int  # The bytes of the whole output.


def _compact(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class _Levels:
    """The last events of every pin and the last reset, each with its number in the record."""

    def __init__(self, last: dict[str, list]):
        self._last = last

    def add(self, seq: int, event: dict) -> None:
        kind = event.get("kind")
        if kind == "reset":
            self._last["reset"] = [seq, event]
        elif kind in _LANES:
            self._last[f"{kind}:{event.get('gpio', event.get('pin'))}"] = [seq, event]

    def events(self) -> list[dict]:
        return [event for _, event in sorted(self._last.values(), key=lambda known: known[0])]

    def text(self) -> str:
        return _compact(self._last)


def add_events(db: sqlite3.Connection, run_id: str, texts: list[str], events: list[dict]) -> None:
    """Add a batch behind the last event, with its marks."""
    row = work.row_of(db, run_id)
    levels, seq = _Levels(work.levels_of(row)), row["last_seq"]
    rows, marks = [], []
    for text, event in zip(texts, events, strict=True):
        seq += 1
        rows.append((run_id, seq, text))
        levels.add(seq, event)
        if seq % MARK_EVENTS == 0:
            marks.append((run_id, seq, event["at_ns"], levels.text()))
    db.executemany("INSERT INTO events VALUES (?,?,?)", rows)
    db.executemany("INSERT INTO marks VALUES (?,?,?,?)", marks)
    db.execute("UPDATE work SET last_seq=?, levels=? WHERE run_id=?", (seq, levels.text(), run_id))


def page(db: sqlite3.Connection, run_id: str, after: int, limit: int) -> dict:
    rows = db.execute("SELECT seq,event FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
                      (run_id, after, limit + 1)).fetchall()
    shown = rows[:limit]
    return {"events": [json.loads(row["event"]) for row in shown],
            "next": shown[-1]["seq"] if shown else after, "more": len(rows) > limit}


def _before(db: sqlite3.Connection, run_id: str, at_ns: int) -> tuple[int, _Levels]:
    """The number of the last event before this time, and the levels it left."""
    mark = None
    if work.is_kept(db):
        mark = db.execute("SELECT seq,state FROM marks WHERE run_id=? AND at_ns<? ORDER BY seq DESC LIMIT 1",
                          (run_id, at_ns)).fetchone()
    seq, levels = (mark["seq"], _Levels(json.loads(mark["state"]))) if mark else (0, _Levels({}))
    for row in db.execute("SELECT seq,event FROM events WHERE run_id=? AND seq>? ORDER BY seq", (run_id, seq)):
        event = json.loads(row["event"])
        if event["at_ns"] >= at_ns:
            break
        seq = row["seq"]
        levels.add(seq, event)
    return seq, levels


def seek(db: sqlite3.Connection, run_id: str, from_ns: int, limit: int) -> dict:
    """The page that starts with the first event at or after this time, and `state`: what held just before it."""
    seq, levels = _before(db, run_id, from_ns)
    return {"state": levels.events(), **page(db, run_id, seq, limit)}


def _spread(items: list, most: int) -> list:
    """At most so many of them, evenly spread, with the first and the last one."""
    if len(items) <= most:
        return items
    if most == 1:
        return items[:1]
    return [items[round(index * (len(items) - 1) / (most - 1))] for index in range(most)]


def marks(db: sqlite3.Connection, run_id: str, from_ns: int, to_ns: int, most: int) -> dict:
    """The marks from the last one at or before `from_ns` up to `to_ns`, and how many events lie between the two times."""
    events = _before(db, run_id, to_ns + 1)[0] - _before(db, run_id, from_ns)[0]
    if not work.is_kept(db):
        return {"marks": [], "events": events}
    first = db.execute("SELECT coalesce(max(seq),0) FROM marks WHERE run_id=? AND at_ns<=?", (run_id, from_ns)).fetchone()[0]
    found = [row["seq"] for row in db.execute(
        "SELECT seq FROM marks WHERE run_id=? AND seq>=? AND at_ns<=? ORDER BY seq", (run_id, first, to_ns))]
    chosen = []
    for seq in _spread(found, most):
        row = db.execute("SELECT * FROM marks WHERE run_id=? AND seq=?", (run_id, seq)).fetchone()
        chosen.append({"seq": seq, "at_ns": row["at_ns"], "state": _Levels(json.loads(row["state"])).events()})
    return {"marks": chosen, "events": events}


def levels(db: sqlite3.Connection, run_id: str) -> dict[int, object]:
    """The last level the chip gave every pin."""
    row = work.row_of(db, run_id) if work.is_kept(db) else None
    if row is not None and row["levels"] != "{}":
        events = [event for _, event in work.levels_of(row).values()]
    else:
        events = (json.loads(known["event"]) for known in
                  db.execute("SELECT event FROM events WHERE run_id=? ORDER BY seq", (run_id,)))
    return {event["gpio"]: event["level"] for event in events if event.get("kind") == "gpio"}


def add_serial(db: sqlite3.Connection, run_id: str, data: bytes) -> None:
    """Add output behind the last part. A short last part grows, so that a talkative chip does not leave a row per word."""
    start = 0
    last = db.execute("SELECT start,length(content) AS bytes FROM serial_parts WHERE run_id=? ORDER BY start DESC LIMIT 1",
                      (run_id,)).fetchone()
    if last is not None and last["bytes"] >= SHORT_PART_BYTES:
        start = last["start"] + last["bytes"]
    elif last is not None:
        start = last["start"]
        data = _serial(db, run_id, start, start + last["bytes"]) + data
        db.execute("DELETE FROM serial_parts WHERE run_id=? AND start=?", (run_id, start))
    db.executemany("INSERT INTO serial_parts VALUES (?,?,?)",
                   [(run_id, start + offset, data[offset:offset + SERIAL_PART_BYTES])
                    for offset in range(0, len(data), SERIAL_PART_BYTES)])


def add_beginning(db: sqlite3.Connection, run_id: str, data: bytes, printed: int) -> None:
    """As `add_serial`, but only up to MAX_SERIAL_BYTES in all. `printed` is how much output there was so far."""
    room = MAX_SERIAL_BYTES - serial_bytes(db, run_id)
    if room > 0 and data:
        add_serial(db, run_id, data[:room])
    if printed > printed_bytes(db, run_id):
        db.execute("INSERT OR REPLACE INTO serial VALUES (?,?,?)", (run_id, b"", printed))


def printed_bytes(db: sqlite3.Connection, run_id: str) -> int:
    """How much output there was, which is more than the parts hold if only its beginning was kept."""
    row = db.execute("SELECT bytes FROM serial WHERE run_id=?", (run_id,)).fetchone()
    return max(serial_bytes(db, run_id), row["bytes"] if row is not None else 0)


def serial_bytes(db: sqlite3.Connection, run_id: str) -> int:
    """How much output the parts hold. Runs of older versions have none."""
    if not work.is_kept(db):
        return 0
    row = db.execute("SELECT start+length(content) AS bytes FROM serial_parts WHERE run_id=? ORDER BY start DESC LIMIT 1",
                     (run_id,)).fetchone()
    return row["bytes"] if row is not None else 0


def _serial(db: sqlite3.Connection, run_id: str, start: int, end: int) -> bytes:
    rows = db.execute("""SELECT start,content FROM serial_parts WHERE run_id=? AND start<? AND start>=
                         (SELECT max(start) FROM serial_parts WHERE run_id=? AND start<=?) ORDER BY start""",
                      (run_id, end, run_id, start)).fetchall()
    if not rows:
        return b""
    first = rows[0]["start"]
    return b"".join(row["content"] for row in rows)[start - first:end - first]


def serial_text(db: sqlite3.Connection, run_id: str) -> dict:
    """The beginning of the output as text."""
    content, total = _beginning(db, run_id)
    return {"text": content.decode("utf-8", errors="replace"), "bytes": total, "truncated": total > len(content)}


def _beginning(db: sqlite3.Connection, run_id: str) -> tuple[bytes, int]:
    if serial_bytes(db, run_id):
        return _serial(db, run_id, 0, MAX_SERIAL_BYTES), printed_bytes(db, run_id)
    row = db.execute("SELECT content,bytes FROM serial WHERE run_id=?", (run_id,)).fetchone()
    return (row["content"], row["bytes"]) if row is not None else (b"", 0)


def serial_page(db: sqlite3.Connection, run_id: str, after: int, limit: int) -> dict:
    """A piece of the output. Of a run whose end was not kept, `more` is false where the kept part ends."""
    kept = serial_bytes(db, run_id)
    if kept:
        data, total = _serial(db, run_id, after, after + limit), printed_bytes(db, run_id)
    else:
        content, total = _beginning(db, run_id)
        kept, data = len(content), content[after:after + limit]
    if after > kept:
        raise ValueError("invalid serial cursor or limit")
    end = after + len(data)
    return {"data": base64.b64encode(data).decode(), "next": end, "more": end < kept, "bytes": total}


def keep_beginning(db: sqlite3.Connection, run_id: str) -> None:
    """Older versions of Trace find the beginning of the output where they look for it."""
    if serial_bytes(db, run_id):
        db.execute("INSERT OR REPLACE INTO serial VALUES (?,?,?)", (run_id, *_beginning(db, run_id)))


def remove_some(db: sqlite3.Connection, run_id: str, rows: int) -> bool:
    """Remove a piece of a record. True when nothing is left of it."""
    pieces = {"events": rows, "serial_parts": max(1, rows // ROWS_PER_PART), "marks": rows}
    for table, most in pieces.items():
        removed = db.execute(f"DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM {table} WHERE run_id=? LIMIT ?)",
                             (run_id, most)).rowcount
        if removed == most:
            return False
    return True
