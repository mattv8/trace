"""Hosted adapter for one bounded firmware/circuit coupling."""

import hashlib
import re
import sys
from collections.abc import Callable
from dataclasses import asdict, fields, is_dataclass, replace
from pathlib import Path
from threading import Lock

from tracecad.firmware.emulator_service import END_NS_LIMIT
from tracecad.firmware.execution import DockerBackend
from tracecad.sim import matrix
from tracecad.sim.campaign_manifest import _bindings
from tracecad.sim.firmware.circuit import BenchCircuit, select
from tracecad.sim.firmware.couple import corner_names, couple
from tracecad.sim.firmware.coupling_contracts import Coupling
from tracecad.sim.firmware.esp32 import (
    Esp32Firmware,
    Esp32Guest,
    check_mapping,
    require_coupling_target,
)
from tracecad.sim.firmware.history import NS, first_difference, loop_ends_s
from tracecad.sim.tools import check_private

_MAX_BUDGET = {"rounds": 128, "events": 2048, "emulated_s": 3600, "variants": 1024, "chips": 8, "solvers": 1}
_MAX_HISTORY_EVENTS = 100_000
_MAX_HISTORY_BYTES = 32 * 1024 * 1024
_CACHE_ENTRY_OVERHEAD = 1024


def _history_bytes(value):
    size = sys.getsizeof(value)
    if is_dataclass(value) and not isinstance(value, type):
        return size + sys.getsizeof(value.__dict__) + sum(_history_bytes(getattr(value, field.name)) for field in fields(value))
    if isinstance(value, dict):
        return size + sum(_history_bytes(key) + _history_bytes(item) for key, item in value.items())
    if isinstance(value, (tuple, list)):
        return size + sum(_history_bytes(item) for item in value)
    return size


def _difference_event(old, new):
    difference = first_difference(old, new, 0)
    if difference is None:
        return None
    tracks = sorted({event.track for event in (*old, *new)})
    for track in tracks:
        before = tuple(event for event in old if event.track == track)
        after = tuple(event for event in new if event.track == track)
        part = first_difference(before, after, 0)
        if part is None or part.at_ns != difference.at_ns or part.observed != difference.observed:
            continue
        same = 0
        for one, other in zip(before, after, strict=False):
            if one != other:
                break
            same += 1
        event = after[same] if part.observed else before[same]
        return {**asdict(event), "observed": part.observed}
    return None


def _positional_differences_up_to_two(old, new):
    changes = 0
    for track in {event.track for event in (*old, *new)}:
        before = [event for event in old if event.track == track]
        after = [event for event in new if event.track == track]
        changes += abs(len(before) - len(after))
        changes += sum(one != other for one, other in zip(before, after, strict=False))
        if changes > 1:
            return 2
    return changes


class _ObservedGuest:
    def __init__(self, guest, outputs):
        self.guest = guest
        self.outputs = frozenset(outputs)
        self.previous = None
        self.feedback = None
        self._events = self._bytes = 0
        self._lock = Lock()

    def __getattr__(self, name):
        return getattr(self.guest, name)

    def run(self, inputs):
        inputs = tuple(inputs)
        with self._lock:
            result = replace(self.guest.run(inputs), serial=b"")
            events = len(inputs) + len(result.pads) + len(result.resets) + len(result.doubts)
            size = _history_bytes((inputs, result)) + _CACHE_ENTRY_OVERHEAD
            if self._events + events > _MAX_HISTORY_EVENTS or self._bytes + size > _MAX_HISTORY_BYTES:
                raise RuntimeError("hosted coupling history limit exceeded")
            self._events += events
            self._bytes += size
            if self.previous is not None and self.feedback is None:
                old_inputs, old_result = self.previous
                change = _difference_event(old_inputs, inputs)
                reset = _difference_event(old_result.resets, result.resets)
                triggers = [event["at_ns"] for event in (change, reset) if event is not None]
                earliest = min(triggers, default=0)
                before = tuple(pad for pad in old_result.pads if pad.gpio in self.outputs and pad.at_ns >= earliest)
                after = tuple(pad for pad in result.pads if pad.gpio in self.outputs and pad.at_ns >= earliest)
                output = _difference_event(before, after)
                if output is not None:
                    isolated = (_positional_differences_up_to_two(old_inputs, inputs)
                                + _positional_differences_up_to_two(old_result.resets, result.resets)) == 1
                    self.feedback = {"kind": "isolated" if isolated else "comparison",
                                     "input": change if isolated else None, "reset": reset if isolated else None,
                                     "output": output}
            self.previous = (inputs, result)
            return result


def prepare(design: dict, ref: str, image: str, coupling: str, corner: str) -> dict:
    """Validate and pin the circuit and firmware identity before queuing."""
    if not isinstance(image, str) or not re.fullmatch(r"[0-9a-f]{64}", image):
        raise ValueError("invalid image digest")
    if not isinstance(coupling, str) or not coupling or not isinstance(corner, str) or not corner:
        raise ValueError("coupling and corner are required")
    check_private(design, True)
    chip = Coupling.model_validate(select(design, coupling)).model_dump(exclude_none=True)
    if chip["ref"] != ref:
        raise ValueError("coupling ref does not match the assigned firmware")
    if chip.get("image_sha256", image) != image:
        raise ValueError("coupling image does not match the assigned firmware")
    if chip.get("fault"):
        raise ValueError("fault scripts are unavailable for hosted coupling")
    if any(chip["budget"][name] > limit for name, limit in _MAX_BUDGET.items()):
        raise ValueError("coupling budget exceeds hosted limits, including one solver")
    check_mapping(design, chip)
    if corner not in corner_names(design, chip):
        raise ValueError("unknown coupling corner")
    circuit = BenchCircuit(design, chip, corner)
    end_ns = round(loop_ends_s(chip["tolerance_s"], circuit.horizon_s) * NS)
    if end_ns < 1 or max(end_ns, chip.get("prior_run_s", 0) * NS) > END_NS_LIMIT:
        raise ValueError("coupling horizon exceeds emulator limit")
    return {"id": coupling, "end_ns": end_ns, "coupled": {
        "coupling": coupling, "corner": corner, "ref": ref, "target": chip["target"], "image": image,
        "solver_build": matrix.solver_build(), "bindings": _bindings(design, design["simulation_spec"])}}


def execute(design: dict, run: dict, flash: bytes, backend, marker, look: Callable[[], None]) -> tuple[str, dict]:
    """Run the pinned coupling on an already-owned hosted emulator."""
    require_coupling_target(run["target"])
    if isinstance(backend, DockerBackend):
        raise ValueError("hosted coupling requires the emulator service")  # noqa: TRY004 - public error contract
    scenario = run["scenario"]
    identity = scenario["coupled"]
    expected = prepare(design, run["ref"], run["image"], identity["coupling"], identity["corner"])
    if expected != scenario or run["target"] != identity["target"]:
        raise ValueError("coupling identity mismatch")
    if type(flash) is not bytes or hashlib.sha256(flash).hexdigest() != run["image"]:
        raise ValueError("flash identity mismatch")
    chip = Coupling.model_validate(select(design, identity["coupling"])).model_dump(exclude_none=True)
    circuit = BenchCircuit(design, chip, identity["corner"])
    firmware = Esp32Firmware(flash, chip["target"], image="", work=Path("."), prior_run_s=chip.get("prior_run_s"),
                             backend=backend, marker=marker, look=look)
    outputs = {pin["gpio"] for pin in chip["pins"] if pin.get("output") is not None}
    guest = _ObservedGuest(Esp32Guest(firmware, chip, circuit.horizon_s), outputs)
    report = couple(design, guest, coupling_id=chip["id"], corners=[identity["corner"]])
    if firmware.engine is None:
        raise ValueError("coupling did not launch the emulator")
    report["guest"] = firmware.evidence
    report["mode"] = "closed-loop"
    report["feedback"] = guest.feedback
    report["solver_build"] = identity["solver_build"]
    report["bindings"] = identity["bindings"]
    return firmware.engine, report
