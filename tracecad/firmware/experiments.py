"""Hosted, non-qualifying experiments share the firmware queue and assigned flash."""

import json
import shutil

from tracecad.esp32.flash import ESP32_PROFILE

from . import presence
from .emulator_service import END_NS_LIMIT
from .inventory import target_emulator
from .ledger import MAX_JSON_BYTES
from .models import Scenario
from .network_link import make_peer
from .service import Lab
from .stream import Stream
from .tools import _followed


def capabilities(store, hosted: bool) -> dict[str, bool]:
    ready = hosted and presence.available(store.root, "experiments")
    return {"firmware_couple": ready and bool(shutil.which("ngspice")), "firmware_network": ready}


def _require_network_target(target: str) -> None:
    if target_emulator(target) != ESP32_PROFILE:
        raise ValueError(f"Network experiments require classic ESP32; {target} is unsupported")


def register_tools(expose, store, *, hosted: bool):
    lab = Lab(store, "hosted" if hosted else "local", "agent")

    @expose
    def firmware_couple(name: str, expected: str, ref: str, coupling: str, corner: str = "nominal") -> dict:
        """Run the assigned classic ESP32 image against a saved circuit coupling, not a recording.

        One corner, one solver, no fault scripts. Follow lab_run_status for the closed-loop report.
        This experiment cannot qualify firmware or hardware.
        """
        from tracecad.sim.firmware.esp32 import require_coupling_target

        from . import coupled

        if not capabilities(store, hosted)["firmware_couple"]:
            raise ValueError("Hosted closed-loop emulator and ngspice required")

        def prepare(design, mcu, image):
            require_coupling_target(mcu["target"])
            return coupled.prepare(design, ref, image, coupling, corner)

        return _followed(lab._session(name, expected, ref, "experiment", prepare))

    @expose
    def firmware_network(name: str, expected: str, ref: str, hostname: str, path: str, message: str,
                         gpio: int, level: int, end_ns: int) -> dict:
        """Run a hosted classic ESP32 against a trace-netsim WebSocket peer (open AP, port 80).

        The peer answers local DNS, checks the upgrade and Host, sends one ASCII message (up to 256 bytes),
        closes and checks for reconnect and a subsequent GPIO change. No external network. Up to 60 s.
        Follow lab_run_status; this is an experiment, not qualification.
        """
        if not capabilities(store, hosted)["firmware_network"]:
            raise ValueError("Hosted network emulator required")

        def prepare(_design, mcu, _image):
            _require_network_target(mcu["target"])
            if str(gpio) not in mcu["pins"] or not 0 <= gpio < 34 or level not in (0, 1):
                raise ValueError("Select a connected output GPIO and level 0 or 1")
            if not 1 <= end_ns <= END_NS_LIMIT:
                raise ValueError("Invalid network scenario duration")
            peer = {"hostname": hostname, "path": path, "message": message}
            make_peer(peer)
            return {"id": "websocket-v1", "end_ns": end_ns, "network": {**peer, "gpio": gpio, "level": level}}

        return _followed(lab._session(name, expected, ref, "experiment", prepare))


def closed_loop(report: dict) -> dict:
    corner, = report["corners"]
    checks = [check["status"] for check in corner["checks"]]
    status = "unknown"
    if "fail" in checks:
        status = "fail"
    elif report["status"] == "closed" and checks and set(checks) == {"pass"}:
        status = "pass"
    if len(json.dumps(report, allow_nan=False).encode()) > MAX_JSON_BYTES - 1024:
        # Keep the verification verdict and provenance even when histories exceed the ledger limit.
        corner = {key: value for key, value in corner.items() if key in
                  {"status", "corner", "reasons", "checks", "effort", "events_sha256", "assumes"}}
        report = {**report, "corners": [corner], "histories_omitted": True}
    return {"status": status, "kind": "coupled", "detail": f"Closed loop: {report['status']}", "report": report}


def _reply_time(folder, observations, gpio, level):
    before, after = observations["message_tap_bytes"], observations["handoff_end_bytes"]
    if before is None or after is None:
        return None, False
    position, previous, ambiguous = 0, None, False
    with folder.open("tap.txt") as tap:
        for line in tap:
            start = position
            position += len(line)
            fields = line.split()
            if fields[:1] != [b"P"] or int(fields[2]) != gpio:
                continue
            changed = previous is not None and previous != fields[3]
            previous = fields[3]
            if not changed or previous != (b"L", b"H")[level] or position <= before:
                continue
            if start >= after:
                return int(fields[1]), False
            ambiguous = True
    return None, ambiguous


def network(run, backend, folder, pins, look):
    _require_network_target(run["target"])
    scenario = run["scenario"]
    request = scenario["network"]
    peer = {key: request[key] for key in ("hostname", "path", "message")}
    make_peer(peer)
    gpio = request["gpio"]
    if gpio not in pins:
        raise ValueError("Network GPIO is no longer connected")
    bench = Scenario(id=scenario["id"], end_ns=scenario["end_ns"])
    stream = Stream(folder, bench, pins)

    def pump():
        look()
        return []

    engine = backend.execute(run["id"], folder, bench.end_ns, pump, peer=peer)
    events = stream.finish()
    observations = peer["observations"]
    at, ambiguous = _reply_time(folder, observations, gpio, request["level"])
    observed = (observations["dns_answer_count"] > 0 and observations["upgrade_count"] >= 2
                and observations["reconnect_count"] > 0 and at is not None and at > 0)
    status = "unknown" if observed or ambiguous else "fail"
    if stream.restarted or any(event["kind"] == "unknown" for event in events):
        status = "unknown"
    report = {**observations, "fixture": bench.id, "gpio_at_ns": at, "image": run["image"], "observed_sequence": observed,
              "ordering_ambiguous": ambiguous, "qualifying": False,
              "transport": "Emulated ESP32 Wi-Fi; isolated DNS and WebSocket, no radio or TLS"}
    detail = ("Observed DNS, upgrade, a later GPIO change and reconnect. The message may not have caused the change."
              if observed else "Did not observe the complete DNS, WebSocket, GPIO and reconnect sequence.")
    if ambiguous:
        detail = "GPIO changed during message handoff. The order is unknown."
    check = {"status": status, "kind": "network", "detail": detail, "report": report}
    return engine, check, events, stream.serial
