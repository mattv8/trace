"""Read-only snapshots of a live firmware session."""

import base64
import time

from tracecad.firmware.ledger import Reader
from tracecad.firmware.live import LiveStore

PHASES = ("waiting", "starting", "on", "stopping", "off")
LONGEST_SHOWN_MS = 2**53 - 1  # The largest whole number that a page keeps exactly. A limit itself has no upper bound.
OLD_LIMIT_SECONDS = 60  # Of sessions that older versions recorded.


def _phase(run: dict, session: dict | None) -> str:
    if run["status"] not in ("queued", "running"):
        return "off"
    if run["work"] and run["work"]["stop_by"]:
        return "stopping"
    if run["status"] == "queued":
        return "waiting"
    return "on" if session and session["began"] is not None else "starting"


def _session_details(run: dict, session: dict | None) -> dict | None:
    from tracecad.firmware.service import _iso

    if session is None:
        return None
    work = run["work"]
    began, ended = session["began"], session["ended"] or run["finished"]
    check = next((check for check in run["checks"] if check.get("kind") == "session"), {})
    if run["status"] not in ("queued", "running"):
        elapsed = check.get("elapsed_ms")
    elif began is None:
        elapsed = None
    elif work:
        elapsed = int(work["seconds"] * 1000)
    else:
        elapsed = max(0, int(((ended if ended is not None else time.time()) - began) * 1000))
    limit = work["max_seconds"] if work and work["max_seconds"] else OLD_LIMIT_SECONDS
    return {"began": _iso(began), "elapsed_ms": elapsed, "limit_ms": int(min(limit * 1000, LONGEST_SHOWN_MS)),
            "reached_ns": work["reached_ns"] if work else None, "stopping": _phase(run, session) == "stopping",
            "ended": _iso(ended), "reason": check.get("detail", session["reason"])}


class LiveView:
    def __init__(self, root, run_id: str, may_run: bool, pins: dict):
        self.root = root
        self.run_id = run_id
        self.may_run = may_run
        self.pins = pins

    def answer(self, events_after: int, serial_after: int) -> dict:
        from tracecad.firmware.service import _injectable, _injectable_analog

        reader = Reader(self.root)
        # First how far the run is, then its events: so everything before `reached_ns` is there, now or with `more`.
        run = reader.followed(self.run_id)
        events = reader.events(self.run_id, events_after)
        store = LiveStore.existing(self.root)
        session = store.session(self.run_id) if store else None
        phase = _phase(run, session)
        serial = self._serial(reader, store, session, serial_after) if session is not None and self.may_run else None
        state = reader.input_state(self.run_id) if phase == "on" and self.may_run else None
        return {"run": {key: run[key] for key in ("id", "revision", "ref", "kind", "status", "checks")},
                "phase": phase, "session": _session_details(run, session), **events, "serial": serial,
                "serial_allowed": self.may_run,
                "injectable": _injectable(self.root, run, self.pins, state) if state is not None else [],
                "injectable_analog": _injectable_analog(self.root, run, self.pins, state) if state is not None else []}

    def _serial(self, reader: Reader, store: LiveStore, session: dict, after: int) -> dict:
        if session["bytes"]:  # Of an older version, which kept the output beside the ledger.
            kept = store.read(self.run_id, after)
            return {**kept, "data": base64.b64encode(kept["data"]).decode(), "more": False}
        return {**reader.serial(self.run_id, after), "truncated": False}

    def changed(self, events_after: int, serial_after: int, phase: str) -> bool:
        reader = Reader(self.root)
        run = reader.followed(self.run_id)
        store = LiveStore.existing(self.root)
        session = store.session(self.run_id) if store else None
        current = _phase(run, session)
        if current == "off" or current != phase or run["events"] > events_after:
            return True
        return self.may_run and session is not None and max(
            session["bytes"], reader.serial(self.run_id, 0, 1)["bytes"]) > serial_after
