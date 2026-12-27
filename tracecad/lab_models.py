"""Circuit models the Lab can run, and the rows that describe what each one asks for."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .engine import Record
from .evidence import Scenario, StimulusInput
from .pintrace import PinTrace


@dataclass(frozen=True)
class ExportPolicy:
    """What a built-in circuit demands before its board may be exported, beyond the checks every circuit gets."""

    blockers: Callable[[dict], list[str]]
    design_reasons: Callable[[dict, object], list[str]]
    run_reasons: Callable[[object], list[str]]


@dataclass(frozen=True)
class FaultReplay:
    """How a built-in circuit replays one recorded fault case."""

    settings: Callable[[dict], dict]
    run: Callable[[dict, dict, PinTrace, StimulusInput, Scenario], dict]


@dataclass(frozen=True)
class CircuitModel:
    id: str
    label: str
    example: str
    settings: type[Record]
    fields: tuple[dict, ...]
    part: Callable[[str], dict]
    run: Callable[[dict, dict], dict]
    qualification: tuple[dict, ...]
    replay: Callable[[dict, dict, PinTrace, StimulusInput], dict] | None = None
    capture_sha256: Callable[[], str] | None = None
    assemble: Callable[[Path], dict] | None = None
    export: ExportPolicy | None = None
    fault_replay: FaultReplay | None = None
    earlier_circuits: frozenset[str] = frozenset()


def analytical(model: str) -> Callable[[str], dict]:
    def part(ref: str) -> dict:
        return {"ref": ref, "model": model, "fidelity": "analytical", "source": "Trace Lab v1"}

    return part


def number(key: str, label: str, low: float, high: float, step: float, unit: str, when: dict | None = None) -> dict:
    row = {"key": key, "label": label, "kind": "number", "min": low, "max": high, "step": step, "unit": unit}
    return {**row, "when": when} if when else row


def select(key: str, label: str, options: list[tuple[str, str]]) -> dict:
    return {"key": key, "label": label, "kind": "select", "options": [list(option) for option in options]}


PASSIVE_LABEL = "Passive"
PASSIVE_FIELDS = (
    select("mode", "Mode", [("op", "Operating point"), ("dc", "DC sweep"), ("tran", "Transient")]),
    {"key": "supply", "label": "Supply", "kind": "net"},
    {"key": "output", "label": "Output", "kind": "net"},
    number("voltage", "Supply voltage", 0.001, 1000, 0.001, "V"),
    number("duration_s", "Duration", 1e-9, 1000, 1e-9, "s", {"key": "mode", "in": ["tran"]}),
)
PASSIVE_PART = analytical("Ideal R/C network")
LED_FIELDS = (number("voltage", "Supply voltage", 0, 12, 0.1, "V"),)
LED_PART = analytical("Fixed-drop LED circuit")
