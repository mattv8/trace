"""Read-only snapshots of a live firmware session."""

import base64
import time

from tracecad.firmware.ledger import Reader
from tracecad.firmware.live import LIVE_SECONDS, LiveStore

PHASES = ("waiting", "starting", "on", "stopping", "off")


def _phase(run: dict, session: dict | None) -> str:
    if run["status"] not in ("queued", "running"):
        return "off"
    if session and session["stop"]:
        return "stopping"
    if run["status"] == "queued":
        return "waiting"
    return "on" if session and session["began"] is not None else "starting"


def _session_details(run: dict, session: dict | None) -> dict | None:
    from tracecad.firmware.service import _iso

    if session is None:
        return None
    began, ended = session["began"], session["ended"]
    reason = next((check["detail"] for check in run["checks"]
                   if check.get("kind") == "session" and "detail" in check), session["reason"])
    elapsed = max(0, int(((ended if ended is not None else time.time()) - began) * 1000)) \
        if began is not None else None
    if run["status"] not in ("queued", "running"):
        elapsed = next((check.get("elapsed_ms") for check in run["checks"]
                        if check.get("kind") == "session"), None)
    return {"began": _iso(began), "elapsed_ms": elapsed, "limit_ms": LIVE_SECONDS * 1000,
            "stopping": session["stop"], "ended": _iso(ended), "reason": reason}


class LiveView:
    def __init__(self, root, run_id: str, may_run: bool, pins: dict):
        self.root = root
        self.run_id = run_id
        self.may_run = may_run
        self.pins = pins

    def answer(self, events_after: int, serial_after: int) -> dict:
        from tracecad.firmware.service import _injectable

        reader = Reader(self.root)
        run = reader.run(self.run_id)
        events = reader.events(self.run_id, events_after, 512)
        store = LiveStore.existing(self.root)
        session = store.session(self.run_id) if store else None
        phase = _phase(run, session)
        details = _session_details(run, session)
        serial = None
        if session is not None and self.may_run:
            serial = store.read(self.run_id, serial_after)
            serial["data"] = base64.b64encode(serial["data"]).decode()
        return {"run": {key: run[key] for key in ("id", "revision", "ref", "kind", "status", "checks")},
                "phase": phase, "session": details, **events, "serial": serial,
                "serial_allowed": self.may_run,
                "injectable": _injectable(self.root, run, self.pins) if phase == "on" and self.may_run else []}

    def changed(self, events_after: int, serial_after: int, phase: str) -> bool:
        reader = Reader(self.root)
        run = reader.run(self.run_id)
        events = reader.events(self.run_id, events_after, 1)
        store = LiveStore.existing(self.root)
        session = store.session(self.run_id) if store else None
        current = _phase(run, session)
        return (current == "off" or current != phase or bool(events["events"])
                or bool(self.may_run and session and session["bytes"] > serial_after))
