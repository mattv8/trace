"""What the page, agents and the command line read about firmware runs, in the shape of Lab runs.

The worker writes numbers and codes. Every sentence is made here when somebody reads.
"""

import re
import time
from dataclasses import dataclass
from pathlib import Path

from tracecad.firmware import presence
from tracecad.firmware.ledger import Ledger, Reader
from tracecad.firmware.models import QUALIFICATION_SECONDS
from tracecad.firmware.work import CRASHED, DONE, STATES
from tracecad.lab_runs import texts

PREFIX = "fw-"  # A client may choose the 32 digits of a circuit run, so these alone could name two runs.
_RUN_ID = re.compile(rf"{PREFIX}([0-9a-f]{{32}})")
NANOSECONDS = 1_000_000_000
PENDING = ("queued", "running")
KEPT = "What it recorded until then is kept."
STOPPED_BEFORE = "Stopped before it started."
QUALIFICATION_STOPPED = "Stopped before the run ended. It neither passed nor failed."
LIVE_STOPPED_BEFORE = "Switched off before it started."
UNATTENDED = "Switched off because nobody was watching for 2 minutes. Its record is kept."
ERROR = "The emulator stopped with an error."
RETRY = "Start it again to retry."
QUALIFICATION_TIME = (f"A qualification run may take {texts.minutes_text(QUALIFICATION_SECONDS)}: "
                      "start it again when less is running, or use less chip time.")
EMULATION_FAILED = "worker execution failed"  # The check that a run keeps whose emulator failed or took too long.
INTERRUPTED = f"The server restarted while it ran. {KEPT}"
OUTPUT = "The server's docker-compose.yml still limits a run's output to 16 MiB"
FULL = {"STORAGE": "The firmware storage of the project's owner is full",
        "DISK": "The disk of the server is nearly full",
        "MEMORY": "The emulator needed more memory than its container has",
        "OUTPUT": OUTPUT}
# Older versions said how a live view ended only in the check that they stored.
OLD_ENDINGS = {"stopped": "STOPPED", "limit": "LIMIT", "unattended": "UNATTENDED", "pin-limit": "OUTPUT", "output-limit": "OUTPUT"}
OLD_TEXTS = {"pin-limit": "Switched off: the firmware did more than the Lab can record.",
             "output-limit": "Switched off: the firmware printed more than 1 MiB."}
WAITS_FOR = {"live": "a live view is switched off", "qualification": "a qualification run ends",
             "impedance": "an impedance calculation ends"}


@dataclass(frozen=True)
class ChipTime:
    """How far a run is, as tracecad.sim.allowance.Reached says it. That module loads the solver, this one must not."""

    axis = "s"
    value: float
    end: float

    @property
    def share(self) -> float:
        return min(1.0, self.value / self.end)

    def __str__(self) -> str:
        return texts.part_text(self.value, self.end, "s")


@dataclass(frozen=True)
class End:
    """How a run ended, as the ledger has it."""

    code: str
    kind: str
    has_begun: bool
    seconds: float
    reached: ChipTime | None = None
    max_seconds: float | None = None
    more: str | None = None
    has_failed_late: bool = False  # A qualification whose emulation failed no earlier than its fixed time after the claim.


# Texts

def dropped_text(count: int) -> str:
    """For inputs that were asked for and had not arrived when the run ended."""
    return f"{'1 input' if count == 1 else f'{count} inputs'} had not arrived by then."


def ended_text(end: End) -> str:
    """Why a run did not end by itself."""
    if end.more and not end.has_begun:
        return end.more
    if end.has_failed_late:
        return f"It stopped after {texts.clock_text(end.seconds)}. {QUALIFICATION_TIME}"
    if end.code == CRASHED:
        return f"{ERROR} {end.more or RETRY}"
    text = _live_text(end) if end.kind == "live" else _recorded_text(end)
    return f"{text} {end.more}" if end.more else text


def _recorded_text(end: End) -> str:
    at = f" at {end.reached} of chip time" if end.reached else ""
    if end.code == "STOPPED":
        if not end.has_begun:
            return STOPPED_BEFORE
        if end.kind == "qualification":
            return QUALIFICATION_STOPPED
        return f"Stopped{at}{',' if at else ''} after {texts.clock_text(end.seconds)}. {KEPT} It is not a complete run."
    if end.code == "LIMIT":
        return f"{texts.limit_text(at, texts.needs_seconds(end.reached, end.seconds), end.max_seconds)} {KEPT}"
    if end.code == "OUTPUT":
        return f"{OUTPUT}. Its record until then is kept."
    if end.code in FULL:
        return f"{FULL[end.code]}, so it ended{at}. Its record until then is kept."
    return _common_text(end.code)


def _live_text(end: End) -> str:
    """A live view has no end to compare its chip time with."""
    after = f"after {texts.clock_text(end.seconds)}"
    if end.code == "STOPPED":
        return f"Switched off {after}." if end.has_begun else LIVE_STOPPED_BEFORE
    if end.code == "LIMIT":
        return f"Switched off {after} by the time limit. Its record is kept."
    if end.code in FULL:
        return f"{FULL[end.code]}, so it was switched off {after}. Its record until then is kept."
    return _common_text(end.code)


def _common_text(code: str) -> str:
    return {"UNATTENDED": UNATTENDED, "INTERRUPTED": INTERRUPTED}[code]


def waiting_text(run: dict) -> str:
    """Why an open run stands still, from the point of view of the reader."""
    cause = run["waits_for"]
    if cause == "member":
        return f"Waiting until another {'of your runs' if run['mine'] else 'run of the same person'} ends"
    if cause in WAITS_FOR:
        return f"Waiting until {WAITS_FOR[cause]}"
    if cause == "turn":
        return "Paused, another run goes first" if run["started"] else "Waiting for its turn"
    if cause is None:
        return "Waiting to start"
    first = {0: "starts next", 1: "1 run goes first"}.get(run["ahead"], f"{run['ahead']} runs go first")
    return f"Waiting for a free emulator, {first}"


def progress_text(run: dict) -> str:
    """One line about an open run, as `described` gives it."""
    if run["state"] == "waiting":
        return waiting_text(run)
    parts = [f"{'Checking the result' if run['progress'] == 1 else 'Emulating'} {texts.clock_text(run['seconds'])}"]
    if run["reached"] is not None:
        reached = run["reached"]
        parts.append(f"chip time {ChipTime(reached['value'], reached['end'])}" if reached["end"] else f"chip time {reached['value']:.0f} s")
    if run["needs_seconds"] is not None:
        parts.append(f"{texts.about_text(run['needs_seconds'])} in all")
    if run["max_seconds"] is not None:
        parts.append(f"limit {texts.minutes_text(run['max_seconds'])}")
    return ", ".join(parts)


# Rows

def plain_id(run_id: str) -> str | None:
    """The id that the ledger knows, or None if this is not the id of a firmware run."""
    match = _RUN_ID.fullmatch(run_id)
    return match and match[1]


def _root(store, name: str) -> Path:
    return store.evidence_dir(name).parent / "firmware-lab"


def _old_session(followed: dict) -> dict:
    """The check that says how a live view of an older version ended, or an empty one."""
    if followed["kind"] != "live" or followed["work"] or followed["status"] in PENDING:
        return {}
    return next((check for check in followed["checks"] if check.get("kind") == "session"), {})


def _ending(followed: dict) -> str | None:
    """The code of its end. None while it is open, or if an older version let it end by itself."""
    work = followed["work"] or {}
    return (work.get("ending") or OLD_ENDINGS.get(_old_session(followed).get("detail"))
            or (CRASHED if followed["status"] == "error" else None))


def _state(followed: dict) -> str:
    work = followed["work"] or {}
    if followed["status"] == "queued":
        return "waiting"
    if followed["status"] == "running":
        return "waiting" if work.get("state") == "waiting" else "running"
    return STATES[_ending(followed) or DONE]


def _seconds(followed: dict) -> float:
    """A qualification has a clock on the wall and none in the ledger."""
    if followed["work"] and followed["kind"] != "qualification":
        return followed["work"]["seconds"] or 0.0
    if (elapsed_ms := _old_session(followed).get("elapsed_ms")) is not None:
        return elapsed_ms / 1000
    if followed["claimed"] is None:
        return 0.0
    return max(0.0, (followed["finished"] or time.time()) - followed["claimed"])


def _reached(followed: dict) -> ChipTime | None:
    """Null while nothing is known, and for a qualification."""
    nanoseconds = followed["work"] and followed["work"]["reached_ns"]
    if not nanoseconds or followed["kind"] == "qualification":
        return None
    return ChipTime(nanoseconds / NANOSECONDS, followed["scenario"]["end_ns"] / NANOSECONDS)


def row_of(followed: dict) -> dict:
    """What `answers` needs of every row, and the run itself."""
    work = followed["work"] or {}
    return {"id": PREFIX + followed["id"], "state": _state(followed), "private": 0,
            "member": work.get("member"), "stop_by": work.get("stop_by"), "firmware": followed}


def found(store, name: str, run_id: str) -> dict:
    """The row of a run by its id with the prefix."""
    try:
        return row_of(Reader(_root(store, name)).followed(plain_id(run_id)))
    except KeyError as error:
        if error.args != ("run not found",):
            raise
        raise FileNotFoundError(run_id) from None


def listed(store, name: str) -> list[dict]:
    """The rows of all open runs, and of the last ones that did not end by themselves."""
    root = _root(store, name)
    if not (root / "ledger.sqlite3").is_file():
        return []
    return [row_of(followed) for followed in Reader(root).open_and_recent()]


def _has_failed_late(followed: dict) -> bool:
    """Whether its fixed time may have been over. The record says that the emulation failed and when, but not why."""
    return (followed["kind"] == "qualification" and _seconds(followed) >= QUALIFICATION_SECONDS
            and any(check.get("detail") == EMULATION_FAILED for check in followed["checks"]))


def _reason(followed: dict, reached: ChipTime | None) -> dict | None:
    work = followed["work"] or {}
    code, old = _ending(followed), _old_session(followed)
    if code in (None, DONE):
        return None
    if old.get("detail") in OLD_TEXTS:
        return {"code": code, "text": OLD_TEXTS[old["detail"]]}
    has_begun = "elapsed_ms" in old if old else followed["claimed"] is not None
    end = End(code, followed["kind"], has_begun, _seconds(followed), reached,
              work.get("max_seconds"), work.get("reason"), _has_failed_late(followed))
    return {"code": code, "text": ended_text(end)}


def described(row: dict, *, mine: bool, by: str | None = None, stopped_by: str | None = None) -> dict:
    """One run as everybody reads it."""
    followed = row["firmware"]
    work = followed["work"] or {}
    seconds, reached = _seconds(followed), _reached(followed)
    is_live, is_open = followed["kind"] == "live", followed["status"] in PENDING
    place = reached and {"axis": "s", "value": reached.value, "end": None if is_live else reached.end}
    measured = None if is_live else reached
    return {"id": row["id"], "revision": followed["revision"], "source": work.get("source") or "page",
            "mine": mine, "by": by, "stopped_by": stopped_by, "state": row["state"],
            "ahead": work.get("ahead") or 0 if is_open else 0,
            "waits_for": work.get("waits_for") if row["state"] == "waiting" else None,
            **{key: texts.iso_text(followed[moment]) for key, moment in (("created", "submitted"), ("started", "claimed"), ("ended", "finished"))},
            "seconds": seconds, "max_seconds": None if followed["kind"] == "qualification" else work.get("max_seconds"),
            "own_limit": False, "progress": measured and measured.share, "reached": place,
            "needs_seconds": texts.needs_seconds(measured, seconds), "reason": _reason(followed, reached),
            "firmware": {"run": followed["id"], "ref": followed["ref"], "kind": followed["kind"],
                         "scenario": followed["scenario"]["id"], "end_ns": followed["scenario"]["end_ns"],
                         "status": followed["status"], "events": followed["events"]}}


def places(store) -> int:
    """How many emulators serve this store, 0 while no worker lives."""
    return max(presence.places(store.root, origin) for origin in ("hosted", "local"))


def answer(row: dict) -> dict | None:
    """What an agent gets of a run that is over: its outcome, and where its record is."""
    followed = row["firmware"]
    if followed["status"] in PENDING:
        return None
    return {"status": followed["status"], "checks": followed["checks"], "events": followed["events"],
            "next_step": f"Read its pins with firmware_trace(name, '{followed['id']}') and what it printed with "
                         f"firmware_serial(name, '{followed['id']}')."}


# Changes

def ask_to_stop(store, name: str, run_id: str, by: str) -> bool:
    """End a run that waits, or ask the worker to end it. Whether it still has to."""
    return Ledger(_root(store, name)).ask_to_stop(plain_id(run_id), by)


def raise_limits(store, name: str, max_seconds: float, run_id: str | None = None) -> None:
    """Give all open runs of the project at least so much, or only this one."""
    root = _root(store, name)
    if (root / "ledger.sqlite3").is_file():
        Ledger(root).raise_open(max_seconds, run_id and plain_id(run_id))
