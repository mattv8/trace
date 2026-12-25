"""Revision-bound workbench for declared testbenches and legacy circuits."""

import hashlib
import json
import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field, field_validator

from . import lab_runs, pintrace
from .engine import Net, Record
from .evidence import StimulusInput
from .lab_garage import GARAGE
from .lab_models import (
    LED_FIELDS,
    LED_PART,
    PASSIVE_FIELDS,
    PASSIVE_LABEL,
    PASSIVE_PART,
    CircuitModel,
)
from .lab_spice import run_passive, validate_network
from .pintrace import PinTrace
from .store import Store

if TYPE_CHECKING:
    from .lab_runs.run import Order
    from .lab_runs.run import Run as OpenRun
    from .sim.allowance import Allowance

_LOG = logging.getLogger(__name__)

_SCHEMATIC = "Schematic model only. Layout, routing and physical operation are not verified."
_UNSUPPORTED_LABEL = "Unsupported"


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
    id: str | None = Field(default=None, pattern="^[0-9a-f]{32}$")
    max_seconds: Any = None

    @field_validator("max_seconds")
    @classmethod
    def _limit(cls, value: object) -> float | None:
        return None if value is None else lab_runs.checked_limit(value)


def _circuit(design: dict) -> dict:
    # A placement-only revision retains its model. Electrical edits require requalification.
    circuit = {}
    for component in design["components"]:
        connected = {pad: net for pad, net in component["pins"].items() if net != ""}
        circuit[component["ref"]] = (component["value"], component.get("mpn"), connected, component["footprint"])
    return circuit


def circuit_model(design: dict) -> CircuitModel | None:
    """The model of this circuit, whatever the design is called and however it is simulated."""
    from .cli import example

    circuit = _circuit(design)
    # Preserve the exact pre-supervisor circuit and its failing transfer evidence
    # for saved projects. A changed part, value, package or connection is a new circuit.
    if "U7" not in circuit and "MUX_PR1" in circuit.get("R12", (None, None, {}))[2].values():
        digest = hashlib.sha256(json.dumps(circuit, sort_keys=True).encode()).hexdigest()
        if digest == "ea815ff0847d72578fe7b1b827af24a98bf5d9cf5c34b694c6325d5956fc07a6":
            return GARAGE
    return next((model for model in CIRCUIT_MODELS if circuit == _circuit(example(model.example))), None)


def model_for(design: dict) -> CircuitModel | None:
    """The circuit model that simulates the design; a simulation_spec takes its place."""
    return None if design.get("simulation_spec") is not None else circuit_model(design)


def model_named(profile: str) -> CircuitModel | None:
    return next((model for model in CIRCUIT_MODELS if model.id == profile), None)


def _profile(design: dict) -> tuple[str, dict, str]:
    if design.get("simulation_spec") is not None:
        from .sim.service import inspect_design

        return "general", inspect_design(design)["defaults"], ""
    model = model_for(design)
    if model is not None:
        return model.id, model.settings().model_dump(), ""
    circuit = _circuit(design)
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


def _unsupported_part(ref: str) -> dict:
    return {"ref": ref, "model": "Not simulated", "fidelity": "unsupported", "source": "No model"}


def _presentation(profile: str) -> tuple[str, tuple[dict, ...], Callable[[str], dict]]:
    if profile == "passive":
        return PASSIVE_LABEL, PASSIVE_FIELDS, PASSIVE_PART
    model = model_named(profile)
    if model is not None:
        return model.label, model.fields, model.part
    return _UNSUPPORTED_LABEL, (), _unsupported_part


def inspect_lab(store: Store, name: str, revision: str | None = None) -> dict:
    from .lab_firmware import backends

    project = store.inspect(name, revision)
    if project["design"].get("simulation_spec") is not None:
        from .sim.service import inspect_design

        return {**inspect_design(project["design"]), "revision": project["revision"],
                "label": "General", "fields": []}
    profile, defaults, reason = _profile(project["design"])
    label, fields, part = _presentation(profile)
    models = [part(c["ref"]) for c in project["design"]["components"]]
    if reason:
        affected = next((m for m in models if reason.startswith(m["ref"] + ":")), models[0])
        affected["model"] = reason
    return {"revision": project["revision"], "profile": profile, "label": label, "fields": list(fields),
            "defaults": defaults, "models": models, "backends": backends()}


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


def _run_led(design: dict, settings: dict) -> dict:
    return _led(settings["voltage"])


LED = CircuitModel(
    id="led", label="LED", example="led-circuit", settings=LedSettings, fields=LED_FIELDS, part=LED_PART,
    run=_run_led, qualification=({},),
)
CIRCUIT_MODELS = (GARAGE, LED)


def _analyze(design: dict, settings: dict, stimulus: tuple[PinTrace, StimulusInput] | None = None,
             allowance: "Allowance | None" = None, record: bool = False) -> dict:
    if design.get("simulation_spec") is not None and stimulus is None:
        from .sim.service import run

        return run(design, settings, allowance, record)
    profile, defaults, reason = _profile(design)
    model = model_for(design)
    if stimulus is not None:
        refused = {"kind": "pin-trace", "sha256": None}
        normalized = {}
        try:
            trace, declared = stimulus
            refused["sha256"] = pintrace.digest(trace)
            if model is None or model.replay is None:
                raise ValueError("Recorded pin traces need a circuit model that can replay them.")
            normalized = model.settings.model_validate(settings).model_dump()
            result = model.replay(design, normalized, trace, declared)
            if result["status"] == "unavailable":
                result["stimulus"] = refused
                return result
            result["limitations"].append(_SCHEMATIC)
            return {**result, "settings": normalized}
        except Exception as error:  # noqa: BLE001 - driven boundary must refuse failures
            try:
                reason = str(error)
            except Exception:  # noqa: BLE001 - the error itself may not format safely
                reason = "Recorded pin trace analysis failed."
            return {"status": "unavailable", "engine": "none", "settings": normalized, "axis": "s",
                    "x": [], "traces": [], "events": [], "checks": [],
                    "limitations": [reason], "stimulus": refused}
    if model is not None:
        normalized = model.settings.model_validate(settings).model_dump()
        result = model.run(design, normalized)
    elif profile == "passive":
        normalized = PassiveSettings.model_validate({**defaults, **settings}).model_dump()
        result = run_passive(design, normalized)
    else:
        return {"status": "unavailable", "engine": "none", "settings": {}, "axis": "s",
                "x": [], "traces": [], "events": [], "checks": [],
                "limitations": [reason]}
    result["limitations"].append(_SCHEMATIC)
    return {**result, "settings": normalized}


def _has_private_models(design: dict) -> bool:
    from .sim.tools import check_private

    try:
        check_private(design, True)
    except ValueError:
        return True
    return False


def _analyze_fault(design: dict, settings: dict, fault_stimulus: tuple) -> dict:
    from . import cosim
    from .lab_garage import CHANNEL_GPIO, DRIVE_COMMAND_S

    trace, declared, scenario = fault_stimulus
    refused = {"kind": "pin-trace", "sha256": pintrace.digest(trace)}
    normalized = {}
    try:
        if model_for(design) is not GARAGE:
            raise ValueError("Recorded fault replay requires the built-in garage circuit model.")
        if settings.get("scenario", "door") != "door" or settings.get("fault", "none") != "none":
            raise ValueError("Recorded fault replay requires scenario door and fault none.")
        normalized = GARAGE.settings.model_validate({**settings, "scenario": "door", "fault": "none"}).model_dump()
        timeline = cosim.fault_timeline(trace, declared, scenario, command_s=DRIVE_COMMAND_S,
                                        channels=CHANNEL_GPIO)
        from .garage_fault_replay import run_fault

        result = run_fault(design, normalized, timeline)
        result["stimulus"] = refused if result["status"] == "unavailable" else timeline.identity
        result["fault_case"] = timeline.scenario_id
        result["limitations"].extend([
            _SCHEMATIC,
            "Experimental recorded fault replay is not physical validation or electrical qualification.",
        ])
        return {**result, "settings": normalized}
    except Exception as error:  # noqa: BLE001 - fault-driven boundary must refuse failures
        return {"status": "unavailable", "engine": "none", "settings": normalized, "axis": "s",
                "x": [], "traces": [], "events": [], "checks": [], "limitations": [str(error)],
                "fault_case": scenario.id, "stimulus": refused, "qualifying": False}


def order(store: Store, name: str, request: Run, stimulus: tuple[PinTrace, StimulusInput] | None = None, *,
          source: str = "agent", kind: str = "lab", fault_stimulus: tuple | None = None) -> "Order":
    """What the queue of Lab runs needs to know about a request. A bench of the design itself follows the time limit of
    the project; a built-in circuit and a replay keep their own short ones."""
    from .lab_runs.run import Order

    if fault_stimulus is not None and stimulus is not None:
        raise ValueError("Cannot combine recorded stimulus and fault replay.")
    json.dumps(request.settings, allow_nan=False)  # A report with other numbers could not be stored.
    project = store.inspect(name, request.revision)
    design, revision, settings = project["design"], project["revision"], request.settings
    shared = {"name": name, "revision": revision, "settings": settings, "design": design, "source": source, "kind": kind,
              "id": request.id, "max_seconds": request.max_seconds, "is_private": _has_private_models(design)}
    if fault_stimulus is not None:
        return Order(**shared, profile=GARAGE.id, work=lambda: _analyze_fault(design, settings, fault_stimulus))
    if stimulus is not None or design.get("simulation_spec") is None:
        return Order(**shared, profile=_profile(design)[0] if stimulus is None else GARAGE.id,
                     work=lambda: _analyze(design, settings, stimulus))
    analysis = _analysis_of(design["simulation_spec"], settings)

    def simulate(allowance: "Allowance") -> dict:
        record = analysis != "digital" and _can_have_fields(store, name, revision, settings)
        return _analyze(design, settings, None, allowance, record)

    return Order(**shared, work=simulate, is_digital=analysis == "digital")


def _analysis_of(spec: dict, settings: dict) -> str | None:
    benches = spec.get("testbenches") or []
    wanted = settings.get("bench", benches[0]["id"] if benches else None)
    return next((bench["analysis"] for bench in benches if bench["id"] == wanted), None)


def _can_have_fields(store: Store, name: str, revision: str, settings: dict) -> bool:
    """Whether the run should also leave the current of every pad, so that its fields need no second simulation."""
    from . import field_store

    finished = {"revision": revision, "status": "simulated", "waveform_sha256": "0" * 64, "settings": settings}
    try:
        return field_store.refusal(getattr(store, "_store", store), name, finished) is None
    except (OSError, ValueError, KeyError) as error:
        _LOG.warning("Lab record: %s", type(error).__name__)
        return False


class RunEnded(RuntimeError):
    """A run ended without a report. The text says why."""


def run_lab(store: Store, name: str, request: Run,
            stimulus: tuple[PinTrace, StimulusInput] | None = None, *, source: str = "agent",
            fault_stimulus: tuple | None = None) -> dict:
    """Run in the queue of this process, wait for the end, however long it takes, and return the report."""
    run = lab_runs.runs_of(store).start(order(store, name, request, stimulus, source=source, fault_stimulus=fault_stimulus))
    if run is None:
        raise RunEnded("id: this simulation has been started already")
    run.finished.result()
    return report_of(run)


def report_of(run: "OpenRun") -> dict:
    """The report of a run that has ended, or an error that says why there is none."""
    if run.state == "done":
        return run.report
    if run.error is not None:
        raise run.error
    raise RunEnded(run.reason["text"])
