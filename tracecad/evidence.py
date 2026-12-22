"""Evidence vocabulary and fail-closed allow-list gates."""

import hashlib
import json
import math
import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from .engine import Record

Method = Literal["calculation", "mock", "emulated-peripheral", "emulated-system"]
InterventionKind = Literal["environment", "guest-state", "guest-image"]
SubjectKind = Literal["fixture", "production-image", "test-key-image", "mini-profile-image"]
Target = Literal["tinypico", "esp32-mini-1-profile"]


class Intervention(Record):
    id: str
    kind: InterventionKind
    description: str
    image_sha256: str | None = None
    count: int | None = None
    confirmed_by: str | None = None


class Subject(Record):
    kind: SubjectKind
    target: Target
    silicon_variant: str
    firmware_sha256: str
    elf_sha256: str
    bootloader_sha256: str
    partitions_sha256: str
    source_commit: str
    source_commit_verified: bool
    controller_sources_sha256: dict[str, str] | None = None
    toolchain: dict[str, str]

    @model_validator(mode="after")
    def _validate_sources(self):
        if self.kind == "fixture" and not self.controller_sources_sha256:
            raise ValueError("fixture controller_sources_sha256 must be non-empty")
        if self.controller_sources_sha256 and any(
            not _valid_sha(value) for value in self.controller_sources_sha256.values()
        ):
            raise ValueError("controller_sources_sha256 must contain valid SHA-256 values")
        return self


class Emulator(Record):
    base_commit: str
    patch_series_sha256: str
    binary_sha256: str
    options: list[str]
    seed: int


class ModelRule(Record):
    id: str
    basis: Literal["documented", "observed-on-silicon", "assumed"]


class Model(Record):
    name: str
    version: str
    validation: Literal["self-authored", "silicon-correlated"]
    rules: list[ModelRule]


class Check(Record):
    name: str
    status: Literal["pass", "fail", "unknown"]
    detail: str


class Closure(Record):
    fault: str = Field(min_length=1)
    gpio: int = Field(ge=0, le=39)
    closure_ns: int | None = Field(ge=0)
    window_ns: int = Field(ge=0)

    @model_validator(mode="after")
    def _check_window(self):
        if not self.fault.strip():
            raise ValueError("fault must be non-blank")
        if self.closure_ns is not None and self.closure_ns > self.window_ns:
            raise ValueError("closure_ns exceeds window_ns")
        return self


class Scenario(Record):
    id: str
    passed: bool
    checks: list[Check]
    pin_trace_sha256: str | None = None
    runs: int
    reproducibility: Literal["shape", "outcome"]
    closures: list[Closure] = Field(default_factory=list)
    shape_sha256: str | None = None
    cpu_time_spread_ns: int | None = Field(default=None, ge=0)


class FirmwareEvidence(Record):
    schema_: Literal["trace.firmware-evidence/1"] = Field(alias="schema")
    method: Method
    subject: Subject
    emulator: Emulator
    models: list[Model]
    scenarios: list[Scenario]
    interventions: list[Intervention]
    not_evidence_for: list[str]
    created_at: str


class StimulusInput(Record):
    method: Method
    sha256: str
    interventions: list[Intervention]


class Gate(Record):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    id: str
    claim: str
    methods: tuple[Method, ...]
    scenarios: tuple[str, ...]
    subject_kinds: tuple[SubjectKind, ...] | None
    intervention_kinds: tuple[InterventionKind, ...]
    reproducibility: Literal["shape", "outcome"] | None


class GateResult(Record):
    gate: str
    passed: bool
    blockers: list[str]
    label: str
    steered: bool
    models: list[Model]
    not_evidence_for: list[str]
    closures: list[dict] = Field(default_factory=list)


PHYSICAL_ONLY = frozenset({"startup", "stuck-contact", "contacts", "supply", "slow-power-down"})
FIXED_NOT_EVIDENCE_FOR = (
    "startup", "stuck-contact", "contacts", "supply", "slow-power-down",
    "physical pin timing, drive strength and power-up glitches", "RF, range and antenna",
    "WPA2 handshake and encryption", "a real Home Assistant", "GitHub-initiated updates",
    "any board other than the subject target",
)
STEERED_LABEL = "unmodified image, steered execution"

_GATE_ROWS = {
    "firmware-pulses": Gate(id="firmware-pulses", claim="The controller source, through the real IDF RMT driver, programs the modelled RMT and GPIO matrix so GPIO25/27 are high 250 ms and GPIO32 2200 ms, and GPIO26 is never configured", methods=("emulated-peripheral",), scenarios=("A1", "A2", "A3", "A4", "A5"), subject_kinds=("fixture",), intervention_kinds=("environment", "guest-image"), reproducibility="shape"),
    "firmware-faults": Gate(id="firmware-faults", claim="Named faults were injected and the modelled closure durations were recorded", methods=("emulated-peripheral",), scenarios=("A6", "A7", "A8", "A9"), subject_kinds=("fixture",), intervention_kinds=("environment", "guest-state", "guest-image"), reproducibility="shape"),
    "firmware-network": Gate(id="firmware-network", claim="The production image's provisioning, admission, discovery, command and reconnect logic behaved as specified against the simulated network", methods=("emulated-system",), scenarios=("B1", "B2", "B3", "B4", "B5", "B6", "B7"), subject_kinds=("production-image", "mini-profile-image"), intervention_kinds=("environment", "guest-state"), reproducibility="outcome"),
    "firmware-ota": Gate(id="firmware-ota", claim="Signed manual OTA accepted and rejected uploads as specified", methods=("emulated-system",), scenarios=("B8",), subject_kinds=("production-image", "test-key-image"), intervention_kinds=("environment", "guest-state", "guest-image"), reproducibility="outcome"),
    "lab-stimulus": Gate(id="lab-stimulus", claim="This pin trace may drive Lab co-simulation", methods=("calculation", "emulated-peripheral", "emulated-system"), scenarios=(), subject_kinds=None, intervention_kinds=("environment", "guest-state", "guest-image"), reproducibility=None),
    "export-stimulus": Gate(id="export-stimulus", claim="This stimulus may feed PCB export qualification", methods=("calculation",), scenarios=(), subject_kinds=(), intervention_kinds=(), reproducibility=None),
}


_GATE_POLICY = MappingProxyType({key: value.model_dump_json() for key, value in _GATE_ROWS.items()})
del _GATE_ROWS


class _GateTable(Mapping[str, Gate]):
    __slots__ = ()

    def __getitem__(self, key: str) -> Gate:
        return Gate.model_validate_json(_GATE_POLICY[key])

    def __iter__(self):
        return iter(_GATE_POLICY)

    def __len__(self):
        return len(_GATE_POLICY)


GATES: Mapping[str, Gate] = _GateTable()


def _json_loads(text: str):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError(f"Non-finite JSON number: {value}")

    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid,
                      parse_float=lambda value: _finite_float(value))


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


def parse(text: str) -> FirmwareEvidence:
    return FirmwareEvidence.model_validate(_json_loads(text))


def _valid_sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def digest(record: Record | dict) -> str:
    data = record.model_dump(mode="json", by_alias=True) if isinstance(record, Record) else record
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _result(gate_id: str, blockers: list[str], methods: list[str], interventions: list[Intervention],
            models: list[Model], limitations: list[str], *, declared_steered: bool = False,
            closures: list[dict] | None = None) -> GateResult:
    interventions = list({(item.id, item.kind, item.description, item.image_sha256, item.count,
                           item.confirmed_by): item for item in interventions}.values())
    steered = declared_steered or any(item.kind == "guest-state" for item in interventions)
    label = ", ".join(methods) or "unknown method"
    if interventions:
        label += "; interventions: " + ", ".join(f"{item.id} ({item.kind})" for item in interventions)
    if steered:
        label += "; " + STEERED_LABEL
    if gate_id == "firmware-faults":
        label += "; reports closure durations and answers no safety question"
    return GateResult(gate=gate_id, passed=not blockers, blockers=blockers, label=label, steered=steered,
                      models=models, not_evidence_for=list(dict.fromkeys((*FIXED_NOT_EVIDENCE_FOR, *limitations))),
                      closures=closures or [])


def _scenario_blockers(gate: Gate, scenarios: list[Scenario]) -> list[str]:
    blockers = []
    for scenario_id in gate.scenarios:
        matching = [item for item in scenarios if item.id == scenario_id]
        if len(matching) != 1:
            blockers.append(f"Scenario {scenario_id} must appear exactly once.")
            continue
        scenario = matching[0]
        if not scenario.passed:
            blockers.append(f"Scenario {scenario_id} did not pass.")
        if not scenario.checks:
            blockers.append(f"Scenario {scenario_id} has no checks.")
        for check in scenario.checks:
            if check.status != "pass":
                blockers.append(f"Scenario {scenario_id} check {check.name} is {check.status}.")
        if scenario.runs < 3:
            blockers.append(f"Scenario {scenario_id} requires at least three runs.")
        if gate.id == "firmware-faults" and not scenario.closures:
            blockers.append(f"Scenario {scenario_id} requires closures.")
        if gate.reproducibility == "shape":
            if scenario.reproducibility != "shape":
                blockers.append(f"Scenario {scenario_id} requires shape reproducibility.")
            if not _valid_sha(scenario.pin_trace_sha256):
                blockers.append(f"Scenario {scenario_id} requires pin_trace_sha256.")
            if not _valid_sha(scenario.shape_sha256):
                blockers.append(f"Scenario {scenario_id} requires shape_sha256.")
            if scenario.cpu_time_spread_ns is None:
                blockers.append(f"Scenario {scenario_id} requires cpu_time_spread_ns.")
    return blockers


def _intervention_blockers(gate: Gate, items: list[Intervention], image: str | None) -> list[str]:
    blockers = []
    for item in items:
        if item.kind not in gate.intervention_kinds:
            blockers.append(f"Intervention {item.id} kind {item.kind} is not allowed.")
        if item.kind == "guest-state":
            if not _valid_sha(item.image_sha256):
                blockers.append(f"Intervention {item.id} image_sha256 must be a valid SHA-256.")
            if image is not None and item.image_sha256 != image:
                blockers.append(f"Intervention {item.id} image_sha256 does not match subject firmware_sha256.")
            if item.count is None or item.count <= 0:
                blockers.append(f"Intervention {item.id} count must be positive.")
            if not item.confirmed_by or not item.confirmed_by.strip():
                blockers.append(f"Intervention {item.id} confirmed_by must be non-empty.")
    return blockers


def _declares_steering(data: object) -> bool:
    if not isinstance(data, dict) or not isinstance(data.get("interventions"), list):
        return False
    return any(isinstance(item, dict) and item.get("kind") == "guest-state" for item in data["interventions"])


def _error_text(error: Exception) -> str:
    try:
        return f"{type(error).__name__}: {error!s}"[:500]
    except Exception:  # noqa: BLE001
        return "Unexpected validation error."


def _is_exactly(value, *types):
    return any(type(value) is allowed for allowed in types)


def _input_boundary(gate_id, value, *, stimulus, capture_sha256=None):
    if type(gate_id) is not str:
        raise TypeError("gate_id must be a plain string.")
    if capture_sha256 is not None and type(capture_sha256) is not str:
        raise TypeError("capture_sha256 must be a plain string or None.")
    if stimulus:
        if not _is_exactly(value, list, tuple):
            raise TypeError("inputs must be a list or tuple.")
        if any(not _is_exactly(item, StimulusInput, dict) for item in value):
            raise TypeError("Each input must be a StimulusInput or dictionary.")
    elif not _is_exactly(value, FirmwareEvidence, dict):
        raise TypeError("evidence must be FirmwareEvidence or a dictionary.")

    models = (Intervention, Subject, Emulator, ModelRule, Model, Check, Closure, Scenario,
              FirmwareEvidence, StimulusInput, Gate, GateResult)

    def walk(item):
        kind = type(item)
        if _is_exactly(item, str, int, float, bool, type(None)):
            return item
        if _is_exactly(item, list, tuple):
            return [walk(element) for element in item]
        if kind is dict:
            if any(type(key) is not str for key in item):
                raise TypeError("Object keys must be plain strings.")
            return {key: walk(element) for key, element in item.items()}
        if _is_exactly(item, *models):
            return {(field.alias or name): walk(getattr(item, name))
                    for name, field in kind.model_fields.items()}
        raise TypeError("Input contains an unsupported value type.")

    if stimulus:
        entries = []
        for item in value:
            try:
                entries.append((walk(item), None))
            except Exception as error:  # noqa: BLE001
                entries.append((None, _error_text(error)))
        return gate_id, entries, capture_sha256
    return gate_id, walk(value), capture_sha256


def _safe_result(gate_id: str, blockers: list[str], methods: list[str], interventions: list[Intervention],
                 models: list[Model], limitations: list[str], *, declared_steered: bool = False,
                 closures: list[dict] | None = None) -> GateResult:
    try:
        return _result(gate_id, blockers, methods, interventions, models, limitations,
                       declared_steered=declared_steered, closures=closures)
    except Exception as error:  # noqa: BLE001
        return GateResult(gate=gate_id, passed=False, blockers=[f"Result error: {_error_text(error)}"],
                          label="invalid evidence", steered=declared_steered, models=[],
                          not_evidence_for=list(FIXED_NOT_EVIDENCE_FOR), closures=[])


def evaluate(gate_id: str, evidence: FirmwareEvidence | dict) -> GateResult:
    blockers: list[str] = []
    methods: list[str] = []
    interventions: list[Intervention] = []
    models: list[Model] = []
    limitations: list[str] = []
    closures: list[dict] = []
    declared_steered = False
    safe_gate = "<invalid>"
    try:
        safe_gate, data, _ = _input_boundary(gate_id, evidence, stimulus=False)
        declared_steered = _declares_steering(data)
        record = FirmwareEvidence.model_validate(data)
        methods = [record.method]
        interventions = record.interventions
        models = record.models
        limitations = record.not_evidence_for
        gate = Gate.model_validate_json(_GATE_POLICY[safe_gate])
        if not gate.scenarios:
            raise ValueError("Stimulus gate requires evaluate_stimulus.")
        if record.method not in gate.methods:
            blockers.append(f"Method {record.method} is not allowed.")
        if gate.subject_kinds is not None and record.subject.kind not in gate.subject_kinds:
            blockers.append(f"Subject kind {record.subject.kind} is not allowed.")
        for name in ("firmware_sha256", "elf_sha256", "bootloader_sha256", "partitions_sha256"):
            if not _valid_sha(getattr(record.subject, name)):
                blockers.append(f"Subject {name} must be a valid SHA-256.")
        for name in ("patch_series_sha256", "binary_sha256"):
            if not _valid_sha(getattr(record.emulator, name)):
                blockers.append(f"Emulator {name} must be a valid SHA-256.")
        blockers.extend(_scenario_blockers(gate, record.scenarios))
        blockers.extend(_intervention_blockers(gate, interventions, record.subject.firmware_sha256))
        if gate.id == "firmware-faults":
            closures = [{"scenario": item.id, **closure.model_dump()} for item in record.scenarios
                        if item.id in gate.scenarios for closure in item.closures]
    except Exception as error:  # noqa: BLE001
        blockers.append(f"Evidence error: {_error_text(error)}")
    return _safe_result(safe_gate, blockers, methods, interventions, models, limitations,
                        declared_steered=declared_steered, closures=closures)


def evaluate_stimulus(gate_id: str, inputs: list[StimulusInput | dict] | tuple[StimulusInput | dict, ...], *,
                      capture_sha256: str | None = None) -> GateResult:
    blockers: list[str] = []
    methods: list[str] = []
    interventions: list[Intervention] = []
    declared_steered = False
    safe_gate = "<invalid>"
    try:
        safe_gate, values, capture_sha256 = _input_boundary(gate_id, inputs, stimulus=True, capture_sha256=capture_sha256)
        parsed = []
        for index, (value, error) in enumerate(values):
            if error is not None:
                blockers.append(f"Input {index} error: {error}")
                continue
            try:
                declared_steered = declared_steered or _declares_steering(value)
                item = StimulusInput.model_validate(value)
                parsed.append((index, item))
                methods.append(item.method)
                interventions.extend(item.interventions)
            except Exception as error:  # noqa: BLE001
                blockers.append(f"Input {index} error: {_error_text(error)}")
        gate = Gate.model_validate_json(_GATE_POLICY[safe_gate])
        if gate.scenarios:
            raise ValueError("Firmware gate requires evaluate.")
        if not values:
            blockers.append("At least one stimulus input is required.")
        if safe_gate == "export-stimulus" and len(values) != 1:
            blockers.append("Export requires exactly one stimulus input.")
        for index, item in parsed:
            if item.method not in gate.methods:
                blockers.append(f"Input {index} method {item.method} is not allowed.")
            if not _valid_sha(item.sha256):
                blockers.append(f"Input {index} sha256 must be a valid SHA-256.")
            blockers.extend(_intervention_blockers(gate, item.interventions, None))
            if safe_gate == "export-stimulus":
                if item.interventions:
                    blockers.append(f"Input {index} interventions are not allowed.")
                if not _valid_sha(capture_sha256) or item.sha256 != capture_sha256:
                    blockers.append(f"Input {index} sha256 does not match capture_sha256.")
    except Exception as error:  # noqa: BLE001
        blockers.append(f"Stimulus error: {_error_text(error)}")
    return _safe_result(safe_gate, blockers, methods, interventions, [], [], declared_steered=declared_steered)
