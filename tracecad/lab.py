"""Revision-bound workbench for declared testbenches and legacy circuits."""

import json
import re
import threading
from typing import Literal

from pydantic import Field

from . import cosim, pintrace
from .engine import Net, Record
from .evidence import StimulusInput
from .lab_garage import DRIVE_COMMAND_S, DRIVE_LEAD_OUT_S, run_garage
from .lab_garage_parts import ASSUMPTIONS, PARTS
from .lab_rmt import CAPTURE, validate
from .lab_spice import run_passive, validate_network
from .pintrace import PinTrace
from .store import Store

_SLOTS = threading.BoundedSemaphore(2)


class GarageSettings(Record):
    scenario: Literal["startup", "door", "light", "lock", "brownout", "reset", "sweep", "usb", "both", "crash",
                      "decay", "handover"] = "startup"
    voltage: float = Field(default=20, ge=0, le=30)
    usb_voltage: float = Field(default=5, ge=0, le=5.25)
    load_ma: float = Field(default=100, ge=0, le=1000)
    tolerance_pct: float = Field(default=1, ge=0, le=20)
    temperature_c: float = Field(default=25, ge=-20, le=80)
    fault: Literal["none", "open_led", "open_fuse"] = "none"


class PassiveSettings(Record):
    mode: Literal["op", "dc", "tran"] = "dc"
    supply: Net
    output: Net
    voltage: float = Field(default=3.3, ge=0.001, le=1000)
    duration_s: float = Field(default=0.01, ge=1e-9, le=1000)


class LedSettings(Record):
    voltage: float = Field(default=3.3, ge=0, le=12)


class Run(Record):
    revision: str = Field(pattern="^[0-9a-f]{32}$")
    settings: dict


def _circuit(design: dict) -> dict:
    # A placement-only revision retains its model. Electrical edits require requalification.
    circuit = {}
    for component in design["components"]:
        connected = {pad: net for pad, net in component["pins"].items() if net != ""}
        circuit[component["ref"]] = (component["value"], component.get("mpn"), connected, component["footprint"])
    return circuit


def _profile(design: dict) -> tuple[str, dict, str]:
    from .cli import example

    if design.get("simulation_spec") is not None:
        from .sim.service import inspect_design

        return "general", inspect_design(design)["defaults"], ""
    circuit = _circuit(design)
    if circuit == _circuit(example("garage-controller")):
        return "garage", GarageSettings().model_dump(), ""
    if circuit == _circuit(example("led-circuit")):
        return "led", LedSettings().model_dump(), ""
    nets = {net for part in design["components"] for net in part["pins"].values() if net}
    if ("GND" in nets and len(nets) > 1 and len(circuit) <= 64
            and all(re.fullmatch(r"[RC]\d+", ref) for ref in circuit)):
        signals = sorted(nets - {"GND"})
        if len(nets) > len(circuit) * 2:
            return "unsupported", {}, "Passive components must each have exactly two terminals."
        reason = ""
        for supply in sorted(signals, key=lambda net: net not in ("VIN", "VCC", "3V3")):
            output = next((n for n in signals if n != supply), supply)
            defaults = PassiveSettings(supply=supply, output=output).model_dump()
            try:
                validate_network(design, defaults)
            except ValueError as error:
                if not reason:
                    reason = str(error)
                continue
            return "passive", defaults, ""
        return "unsupported", {}, reason
    return "unsupported", {}, "No matching electrical model. Inspect part values and connectivity."


def _model(profile: str, ref: str) -> dict:
    model, fidelity = "Not simulated", "unsupported"
    source = "No model"
    if profile == "passive":
        model, fidelity = "Ideal R/C network", "analytical"
    elif profile == "led":
        model, fidelity = "Fixed-drop LED circuit", "analytical"
    elif profile == "garage":
        parts = {
            "U1": ("MCU reset and RMT replay", "behavioral", "ESP32-MINI-1"),
            "U2": ("Averaged buck regulator", "behavioral", "LMR36510A"),
            "U3": ("Power mux", "behavioral", "TPS2116"),
            "U4": ("Supply current only", "behavioral", "CP2102N"),
            "U5": ("Linear regulator", "behavioral", "AP2112K-3.3"),
            "U6": ("Reset supervisor", "behavioral", "TLV803EA29"),
            "D10": ("Schottky diode", "spice", "SS110"),
            "D11": ("TVS diode", "spice", "SMAJ33A"),
            "F1": ("Fuse resistance", "spice", "0466.750NR"),
            "L1": ("Inductor", "spice", "SRP7028A-220M"),
        }
        absent = {"R20", "R21", "R24", "R25", "R26", "C11", "C12"}
        if ref in {"K1", "K2", "K3"}:
            model, fidelity, part = "PhotoMOS LED and contact", "behavioral", "AQY212S"
        elif ref in parts:
            model, fidelity, part = parts[ref]
        elif ref in absent:
            part = None
        elif re.fullmatch(r"R\d+", ref):
            model, fidelity, part = "Resistor", "spice", "RC0402"
        elif re.fullmatch(r"C\d+", ref):
            model, fidelity, part = "Capacitor at its marked value with assumed DC-bias derating", "spice", None
            source = "Marked value; " + ASSUMPTIONS["ceramic_bias_derating"].rationale
        elif ref == "SW1":
            model, fidelity, part, source = "Ideal reset switch", "behavioral", None, "Ideal switch"
        else:
            part = None
        if part:
            source = next(iter(PARTS[part].values())).source
    if profile != "garage" and fidelity != "unsupported":
        source = "Trace Lab v1"
    return {"ref": ref, "model": model, "fidelity": fidelity,
            "source": source}


def inspect_lab(store: Store, name: str, revision: str | None = None) -> dict:
    from .lab_firmware import backends

    project = store.inspect(name, revision)
    if project["design"].get("simulation_spec") is not None:
        from .sim.service import inspect_design

        return {**inspect_design(project["design"]), "revision": project["revision"]}
    profile, defaults, reason = _profile(project["design"])
    models = [_model(profile, c["ref"]) for c in project["design"]["components"]]
    if reason:
        affected = next((m for m in models if reason.startswith(m["ref"] + ":")), models[0])
        affected["model"] = reason
    return {"revision": project["revision"], "profile": profile, "defaults": defaults,
            "models": models, "backends": backends()}


def _led(voltage: float) -> dict:
    x = [voltage * index / 100 for index in range(101)] if voltage else [0.0]
    current = [max(0, v - 2) * 1000 / 330 for v in x]
    return {
        "status": "partial", "engine": "Fixed-drop LED sweep", "axis": "V", "x": x,
        "traces": [
            {"name": "LED_A", "unit": "V", "values": [min(v, 2) for v in x]},
            {"name": "D1 current", "unit": "mA", "values": current},
            {"name": "R1 power", "unit": "mW", "values": [i * i * 0.33 for i in current]},
        ],
        "events": [], "checks": [{"name": "Part ratings", "status": "unknown",
                                  "detail": "No exact LED or resistor power rating specified."}],
        "limitations": ["Assumes an ideal 2 V LED and 330 Ω resistor. No temperature or breakdown model."],
    }


def _analyze(design: dict, settings: dict, stimulus: tuple[PinTrace, StimulusInput] | None = None) -> dict:
    if design.get("simulation_spec") is not None and stimulus is None:
        from .sim.service import run

        return run(design, settings)
    profile, defaults, reason = _profile(design)
    if stimulus is not None:
        refused = {"kind": "pin-trace", "sha256": None}
        normalized = {}
        try:
            trace, declared = stimulus
            refused["sha256"] = pintrace.digest(trace)
            if profile != "garage":
                raise ValueError("Recorded pin traces require the garage profile.")
            normalized = GarageSettings.model_validate(settings).model_dump()
            identity = cosim.trace_identity(trace, declared)
            drive = cosim.drive_from_trace(trace, normalized["scenario"], DRIVE_COMMAND_S, DRIVE_LEAD_OUT_S)
            result = run_garage(design, normalized, {}, drive=drive)
            if result["status"] == "unavailable":
                result["stimulus"] = refused
                return result
            result["stimulus"] = identity
            result["limitations"].append("GPIO timing replays a recorded pin trace; the emulator did not respond to this circuit.")
            result["limitations"].append("Schematic model only. Layout, routing and physical operation are not verified.")
            return {**result, "settings": normalized}
        except Exception as error:  # noqa: BLE001 - driven boundary must refuse failures
            try:
                reason = str(error)
            except Exception:  # noqa: BLE001 - the error itself may not format safely
                reason = "Recorded pin trace analysis failed."
            return {"status": "unavailable", "engine": "none", "settings": normalized, "axis": "s",
                    "x": [], "traces": [], "events": [], "checks": [],
                    "limitations": [reason], "stimulus": refused}
    if profile == "garage":
        normalized = GarageSettings.model_validate(settings).model_dump()
        capture_bytes = CAPTURE.read_bytes()
        capture = json.loads(capture_bytes)
        result = run_garage(design, normalized, validate(capture))
        result["capture"] = capture
        result["stimulus"] = cosim.capture_identity(capture_bytes)
        result["limitations"].append("GPIO timing replays the pinned host RMT capture, not live firmware.")
    elif profile == "passive":
        normalized = PassiveSettings.model_validate({**defaults, **settings}).model_dump()
        result = run_passive(design, normalized)
    elif profile == "led":
        normalized = LedSettings.model_validate(settings).model_dump()
        result = _led(normalized["voltage"])
    else:
        return {"status": "unavailable", "engine": "none", "settings": {}, "axis": "s",
                "x": [], "traces": [], "events": [], "checks": [],
                "limitations": [reason]}
    result["limitations"].append("Schematic model only. Layout, routing and physical operation are not verified.")
    return {**result, "settings": normalized}


def run_lab(store: Store, name: str, request: Run,
            stimulus: tuple[PinTrace, StimulusInput] | None = None) -> dict:
    if not _SLOTS.acquire(blocking=False):
        raise RuntimeError("Lab busy")
    try:
        project = store.inspect(name, request.revision)
        report = _analyze(project["design"], request.settings, stimulus)
        json.dumps(report, allow_nan=False)
        return {**report, "revision": project["revision"]}
    finally:
        _SLOTS.release()
