"""Evidence vocabulary and fail-closed allow-list gates."""

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from itertools import pairwise
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import (
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
    model_validator,
)

from tracecad.esp32.acceptance_profile import AcceptanceProfile, parse_profile

from .engine import Record

Method = Literal["calculation", "mock", "emulated-peripheral", "emulated-system"]
InterventionKind = Literal["environment", "guest-state", "guest-image", "acceptance-profile"]
SubjectKind = Literal["fixture", "production-image", "profile-image", "test-key-image"]
TARGET_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,63}$"
Target = Annotated[str, Field(pattern=TARGET_PATTERN)]

NETWORK_SCENARIOS_LIMIT = 16
NETWORK_CONTROLS_LIMIT = 8
SCENARIO_ID_LIMIT = 64
SCENARIO_TITLE_LIMIT = 128
SCENARIO_CHECKS_LIMIT = 64
NETWORK_SUITE_CHECKS_LIMIT = 32
INTERVENTIONS_LIMIT = 160
INTERVENTION_ID_LIMIT = 100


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


ObservationDigests = Annotated[list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]],
                               Field(min_length=1, max_length=16)]


LaunchId = Annotated[str, Field(pattern=r"^[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}$")]
LaunchIds = Annotated[list[LaunchId], Field(min_length=1, max_length=16)]
NetworkId = Annotated[str, Field(pattern=rf"^[a-z0-9][a-z0-9-]{{0,{SCENARIO_ID_LIMIT - 1}}}$")]
NetworkDigest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
NetworkTitle = Annotated[str, Field(min_length=1, max_length=SCENARIO_TITLE_LIMIT)]


class NetworkSuiteScenario(Record):
    id: NetworkId
    title: NetworkTitle
    checks: list[NetworkId] = Field(min_length=1, max_length=NETWORK_SUITE_CHECKS_LIMIT)

    @field_validator("title")
    @classmethod
    def _printable_title(cls, value):
        if not value.isprintable():
            raise ValueError("title must be printable")
        return value

    @field_validator("checks")
    @classmethod
    def _unique_checks(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("check ids must be unique")
        if set(value).intersection(COMMON_CHECKS):
            raise ValueError("suite checks must not repeat common check names")
        return value


class NetworkSuite(Record):
    id: NetworkId
    title: NetworkTitle
    sha256: NetworkDigest
    driver_sha256: NetworkDigest
    scenarios: list[NetworkSuiteScenario] = Field(min_length=1, max_length=NETWORK_SCENARIOS_LIMIT)

    @field_validator("title")
    @classmethod
    def _printable_title(cls, value):
        if not value.isprintable():
            raise ValueError("title must be printable")
        return value

    @field_validator("scenarios")
    @classmethod
    def _unique_scenarios(cls, value):
        if len({item.id for item in value}) != len(value):
            raise ValueError("scenario ids must be unique")
        return value


class Scenario(Record):
    id: str
    passed: bool
    checks: list[Check]
    pin_trace_sha256: str | None = None
    runs: int = Field(ge=0)
    reproducibility: Literal["shape", "outcome"]
    closures: list[Closure] = Field(default_factory=list)
    shape_sha256: str | None = None
    cpu_time_spread_ns: int | None = Field(default=None, ge=0)
    # One digest per run of the canonical observation file. Required for emulated-system.
    observations_sha256: ObservationDigests | None = None
    # One runner-issued launch identity per observation digest, in the same order.
    launch_ids: LaunchIds | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_observations(self, handler):
        """Leave the keys out when absent, so a record of any other method serializes and digests as before the fields."""
        data = handler(self)
        if data.get("observations_sha256") is None:
            data.pop("observations_sha256", None)
        if data.get("launch_ids") is None:
            data.pop("launch_ids", None)
        return data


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
    network_suite: NetworkSuite | None = None
    acceptance_profile: AcceptanceProfile | None = None
    acceptance_profile_sha256: str | None = None
    acceptance_kind: Literal["pulses", "faults"] | None = None

    @field_validator("acceptance_profile", mode="before")
    @classmethod
    def _parse_acceptance_profile(cls, value):
        if value is None:
            return None
        if type(value) is AcceptanceProfile:
            value = value.model_dump(mode="json")
        return parse_profile(json.dumps(value, allow_nan=False).encode())

    @model_serializer(mode="wrap")
    def _omit_absent_contract(self, handler):
        data = handler(self)
        if data.get("network_suite") is None:
            data.pop("network_suite", None)
        for name in ("acceptance_profile", "acceptance_profile_sha256", "acceptance_kind"):
            if data.get(name) is None:
                data.pop(name, None)
        return data

    @model_validator(mode="after")
    def _observation_digests_follow_the_method(self):
        """A system record lists one observation digest per run of every scenario; other methods list none."""
        if (self.network_suite is not None) != (self.method == "emulated-system"):
            raise ValueError("network_suite is required exactly for emulated-system records")
        for scenario in self.scenarios:
            if self.method != "emulated-system":
                if scenario.observations_sha256 is not None:
                    raise ValueError("observation digests are only for emulated-system records")
                if scenario.launch_ids is not None:
                    raise ValueError("launch identities are only for emulated-system records")
            elif scenario.observations_sha256 is None or len(scenario.observations_sha256) != scenario.runs:
                raise ValueError("an emulated-system scenario lists one observation digest per run")
            elif scenario.launch_ids is None or len(scenario.launch_ids) != len(scenario.observations_sha256):
                raise ValueError("launch identities follow the observation digests one for one")
        return self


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
    diagnostic_cases: list[str] = Field(default_factory=list)


FIXED_NOT_EVIDENCE_FOR = (
    "startup", "stuck-contact", "contacts", "supply", "slow-power-down",
    "physical pin timing, drive strength and power-up glitches", "RF, range and antenna",
    "WPA2 handshake and encryption", "a real Home Assistant", "GitHub-initiated updates",
    "any board other than the subject target",
)
STEERED_LABEL = "unmodified image, steered execution"

_GATE_ROWS = {
    "firmware-pulses": Gate(id="firmware-pulses", claim="", methods=("emulated-peripheral",), scenarios=(), subject_kinds=("fixture",), intervention_kinds=("environment", "guest-image"), reproducibility="shape"),
    "firmware-faults": Gate(id="firmware-faults", claim="Named faults were injected and the modelled closure durations were recorded", methods=("emulated-peripheral",), scenarios=(), subject_kinds=("fixture",), intervention_kinds=("environment", "guest-state", "guest-image"), reproducibility="shape"),
    "firmware-network": Gate(id="firmware-network", claim="The firmware image passed every scenario of the named network suite in emulation", methods=("emulated-system",), scenarios=(), subject_kinds=("production-image", "profile-image"), intervention_kinds=("environment", "guest-state"), reproducibility="outcome"),
    "lab-stimulus": Gate(id="lab-stimulus", claim="This pin trace may drive Lab co-simulation", methods=("calculation", "emulated-peripheral", "emulated-system"), scenarios=(), subject_kinds=None, intervention_kinds=("environment", "guest-state", "guest-image"), reproducibility=None),
    "export-stimulus": Gate(id="export-stimulus", claim="This stimulus may feed PCB export qualification", methods=("calculation",), scenarios=(), subject_kinds=(), intervention_kinds=(), reproducibility=None),
}


COMMON_CHECKS = ("runs", "complete", "tap", "controls", "resets", "driver-identity", "ap-handshake")
FAULT_CHECKS = (
    "runs", "complete", "modelled", "pins", "trace-digest", "shape", "fault", "fired", "trigger",
    "trigger-pad-high", "action-observed", "closures-agree", "closure-rows", "sequence",
)
FAULT_RUN_END_NS = 20_000_000_000
CLOSURE_ROWS_LIMIT = 256
FAULT_UNKNOWN_SUFFIX = " (pad state unknown)"
MIN_FAULT_RUNS = 3
MAX_FAULT_RUNS = 5
PRODUCTION_SUBJECTS = ("production-image", "profile-image")
_GATE_POLICY = MappingProxyType({key: value.model_dump_json() for key, value in _GATE_ROWS.items()})
del _GATE_ROWS


class _GateTable(Mapping[str, Gate]):
    __slots__ = ()

    def __getitem__(self, key: str) -> Gate:
        gate = Gate.model_validate_json(_GATE_POLICY[key])
        if key in ("firmware-pulses", "firmware-faults"):
            from tracecad.circuits.registry import legacy_evidence_policy

            policy = legacy_evidence_policy()
            if key == "firmware-pulses":
                gate = gate.model_copy(update={"claim": policy.PULSE_CLAIM, "scenarios": tuple(policy.PULSE_CHECKS)})
            else:
                gate = gate.model_copy(update={"scenarios": tuple(policy.FAULT_ACTIONS)})
        return gate

    def __iter__(self):
        return iter(_GATE_POLICY)

    def __len__(self):
        return len(_GATE_POLICY)


GATES: Mapping[str, Gate] = _GateTable()


class _PulseChecks(Mapping[str, tuple[str, ...]]):
    __slots__ = ()

    def __getitem__(self, key: str) -> tuple[str, ...]:
        from tracecad.circuits.registry import legacy_evidence_policy

        return legacy_evidence_policy().PULSE_CHECKS[key]

    def __iter__(self):
        from tracecad.circuits.registry import legacy_evidence_policy

        return iter(legacy_evidence_policy().PULSE_CHECKS)

    def __len__(self):
        from tracecad.circuits.registry import legacy_evidence_policy

        return len(legacy_evidence_policy().PULSE_CHECKS)


PULSE_CHECKS: Mapping[str, tuple[str, ...]] = _PulseChecks()


def __getattr__(name: str):
    if name in ("FAULT_RELAY_PINS", "FAULT_TRIGGER_PIN", "FAULT_ACTIONS"):
        from tracecad.circuits.registry import legacy_evidence_policy

        return getattr(legacy_evidence_policy(), {
            "FAULT_RELAY_PINS": "RELAY_PINS", "FAULT_TRIGGER_PIN": "TRIGGER_PIN", "FAULT_ACTIONS": "FAULT_ACTIONS",
        }[name])
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def profile_gate(profile: AcceptanceProfile, kind: Literal["pulses", "faults"]) -> Gate:
    profile = parse_profile(profile.model_dump_json().encode())
    if kind == "pulses":
        from tracecad.esp32.scenarios import pulse_checks

        ids = tuple(pulse_checks(profile))
        pulses = ", ".join(f"GPIO{pulse.gpio} channel {pulse.channel} {pulse.width_ns} ns"
                           for pulse in profile.pulses)
        unused = ", ".join(f"GPIO{pin}" for pin in profile.unused_pins) or "none"
        claim = (f"The controller programs the modelled RMT and GPIO matrix for {pulses}; "
                 f"unused pins: {unused}; minimum gap: {profile.min_gap_ns} ns; "
                 f"markers: {', '.join(profile.markers)}")
    elif kind == "faults":
        ids = tuple(fault.id for fault in profile.faults)
        claim = "Named faults were injected and the modelled closure durations were recorded"
    else:
        raise ValueError("unknown acceptance kind")
    return Gate(id=f"firmware-profile-{kind}", claim=claim, methods=("emulated-peripheral",),
                scenarios=ids, subject_kinds=("fixture",),
                intervention_kinds=("environment", "guest-image", "guest-state", "acceptance-profile")
                if kind == "faults" else ("environment", "guest-image", "acceptance-profile"),
                reproducibility="shape")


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


def merged_exclusions(limitations: Sequence[str]) -> list[str]:
    return list(dict.fromkeys((*FIXED_NOT_EVIDENCE_FOR, *limitations)))


def _result(gate_id: str, blockers: list[str], methods: list[str], interventions: list[Intervention],
            models: list[Model], limitations: list[str], *, declared_steered: bool = False,
             closures: list[dict] | None = None, subject_kind: str | None = None,
             suite: NetworkSuite | None = None) -> GateResult:
    interventions = list({(item.id, item.kind, item.description, item.image_sha256, item.count,
                           item.confirmed_by): item for item in interventions}.values())
    steered = declared_steered or any(item.kind == "guest-state" for item in interventions)
    label = ", ".join(methods) or "unknown method"
    if gate_id == "firmware-network" and subject_kind is not None:
        suite_label = f"; suite {suite.id} ({suite.sha256[:12]})" if suite else ""
        label = f"{subject_kind}{suite_label}; {label}"
    if interventions:
        label += "; interventions: " + ", ".join(f"{item.id} ({item.kind})" for item in interventions)
    if steered:
        label += "; " + STEERED_LABEL
    if gate_id in ("firmware-faults", "firmware-profile-faults"):
        label += "; reports closure durations and answers no safety question"
    return GateResult(gate=gate_id, passed=not blockers, blockers=blockers, label=label, steered=steered,
                      models=models, not_evidence_for=merged_exclusions(limitations),
                      closures=closures or [])


def _diagnostic_cases(gate: Gate, profile: AcceptanceProfile | None) -> list[str]:
    if gate.id not in ("firmware-faults", "firmware-profile-faults"):
        return []
    if gate.id == "firmware-faults":
        from tracecad.circuits.registry import legacy_acceptance_profile

        profile = legacy_acceptance_profile()
    if profile is None:
        return []
    profile = parse_profile(profile.model_dump_json().encode())
    from tracecad.esp32 import faults

    return [case.id for case in profile.faults
            if isinstance((action := faults.parse(f"{profile.trigger}:{case.action}")[0].action), faults.Reset)
            and action.reset_kind == "mwdt0-cpu"]


def _scenario_blockers(gate: Gate, scenarios: list[Scenario],
                       profile: AcceptanceProfile | None = None, *,
                       diagnostic_cases: Sequence[str] = ()) -> list[str]:
    blockers = []
    if diagnostic_cases and not set(gate.scenarios).difference(diagnostic_cases):
        blockers.append("Fault gate requires at least one defined case.")
    pulse_checks = None
    if gate.id == "firmware-profile-pulses":
        from tracecad.esp32.scenarios import pulse_checks as required_pulse_checks

        pulse_checks = required_pulse_checks(profile)
    if profile:
        relay_pins = tuple(pulse.gpio for pulse in profile.pulses)
        trigger_pin = profile.trigger_gpio
    elif gate.id == "firmware-faults":
        from tracecad.circuits.registry import legacy_evidence_policy

        policy = legacy_evidence_policy()
        relay_pins, trigger_pin = policy.RELAY_PINS, policy.TRIGGER_PIN
    else:
        relay_pins, trigger_pin = (), None
    if gate.reproducibility == "shape":
        if any(item.id not in gate.scenarios for item in scenarios):
            blockers.append("Record holds a scenario that is not one of this gate's.")
        if len({item.runs for item in scenarios if item.id in gate.scenarios}) > 1:
            blockers.append("Scenarios do not share one run count.")
    for scenario_id in gate.scenarios:
        matching = [item for item in scenarios if item.id == scenario_id]
        if len(matching) != 1:
            blockers.append(f"Scenario {scenario_id} must appear exactly once.")
            continue
        scenario = matching[0]
        if not scenario.passed and scenario_id not in diagnostic_cases:
            blockers.append(f"Scenario {scenario_id} did not pass.")
        if not scenario.checks:
            blockers.append(f"Scenario {scenario_id} has no checks.")
        if gate.id == "firmware-pulses" and tuple(check.name for check in scenario.checks) != _PulseChecks()[scenario_id]:
            blockers.append(f"Scenario {scenario_id} checks are not the pulse policy checks.")
        if pulse_checks is not None and tuple(check.name for check in scenario.checks) != pulse_checks[scenario_id]:
            blockers.append(f"Scenario {scenario_id} checks are not the profile pulse policy checks.")
        if gate.id in ("firmware-faults", "firmware-profile-faults"):
            if tuple(check.name for check in scenario.checks) != FAULT_CHECKS:
                blockers.append(f"Scenario {scenario_id} checks are not the fault policy checks.")
            if len(scenario.closures) > CLOSURE_ROWS_LIMIT:
                blockers.append(f"Scenario {scenario_id} exceeds the closure row limit.")
            if any(closure.window_ns > FAULT_RUN_END_NS for closure in scenario.closures):
                blockers.append(f"Scenario {scenario_id} closure window exceeds the fault run bound.")
            if not MIN_FAULT_RUNS <= scenario.runs <= MAX_FAULT_RUNS:
                blockers.append(f"Scenario {scenario_id} requires three to five fault runs.")
            if any(row.gpio not in relay_pins for row in scenario.closures):
                blockers.append(f"Scenario {scenario_id} closure pin is not a relay pin.")
            if scenario.closures and (scenario.closures[0].gpio != trigger_pin
                                      or scenario.closures[0].fault != scenario_id):
                blockers.append(f"Scenario {scenario_id} first closure is not the trigger closure.")
            if any(row.fault not in (scenario_id, scenario_id + FAULT_UNKNOWN_SUFFIX)
                   for row in scenario.closures[1:]):
                blockers.append(f"Scenario {scenario_id} closure name does not match the fault.")
            if any(row.window_ns <= 0 for row in scenario.closures):
                blockers.append(f"Scenario {scenario_id} closure window must be positive.")
            if any(row.closure_ns is not None and row.closure_ns >= row.window_ns
                   for row in scenario.closures):
                blockers.append(f"Scenario {scenario_id} closure ends at or beyond the fault run bound.")
            if _overlapping_fault_closures(scenario.closures, relay_pins):
                blockers.append(f"Scenario {scenario_id} has overlapping closures on one pin.")
        if gate.reproducibility == "outcome" and scenario.reproducibility != "outcome":
            blockers.append(f"Scenario {scenario_id} requires outcome reproducibility.")
        for check in scenario.checks:
            if check.status != "pass" and not (
                scenario_id in diagnostic_cases and check.name == "modelled" and check.status == "fail"
            ):
                blockers.append(f"Scenario {scenario_id} check {check.name} is {check.status}.")
        if scenario.runs < 3:
            blockers.append(f"Scenario {scenario_id} requires at least three runs.")
        if gate.id in ("firmware-faults", "firmware-profile-faults") and not scenario.closures:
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


def _network_blockers(gate: Gate, record: FirmwareEvidence) -> list[str]:
    suite = record.network_suite
    if suite is None:
        return ["Record has no network suite."]
    expected = [item.id for item in suite.scenarios]
    actual = [item.id for item in record.scenarios]
    blockers = [f"Scenario {item} is not in the network suite." for item in actual if item not in expected]
    if actual != expected and sorted(actual) == sorted(expected):
        blockers.append("Scenarios are not in network suite order.")
    for specification in suite.scenarios:
        for scenario in (item for item in record.scenarios if item.id == specification.id):
            if [check.name for check in scenario.checks] != [*COMMON_CHECKS, *specification.checks]:
                blockers.append(f"Scenario {scenario.id} checks are not the network suite checks.")
    for scenario in record.scenarios:
        if hashlib.sha256(b"").hexdigest() in (scenario.observations_sha256 or []):
            blockers.append(f"Scenario {scenario.id} has a run without observations.")
    launches = [launch for item in record.scenarios for launch in item.launch_ids or []]
    if len(launches) != len(set(launches)):
        blockers.append("Record repeats a launch identity.")
    suite_gate = gate.model_copy(update={"scenarios": tuple(expected)})
    blockers.extend(_scenario_blockers(suite_gate, record.scenarios))
    return blockers


def _overlapping_fault_closures(closures: list[Closure], pins: tuple[int, ...]) -> bool:
    for gpio in pins:
        spans = []
        for row in closures:
            if row.gpio == gpio:
                start = FAULT_RUN_END_NS - row.window_ns
                end = FAULT_RUN_END_NS if row.closure_ns is None else start + row.closure_ns
                spans.append((start, end))
        spans.sort()
        if any(current[0] < previous[1] for previous, current in pairwise(spans)):
            return True
    return False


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


def _fault_intervention_blockers(items: list[Intervention]) -> list[str]:
    from tracecad.circuits.registry import legacy_evidence_policy

    policy = legacy_evidence_policy()
    blockers = []
    for scenario_id, action in policy.FAULT_ACTIONS.items():
        pattern = re.compile(rf"{re.escape(scenario_id)}-fault-\d+-[^-]+")
        matching = [item for item in items if pattern.fullmatch(item.id)]
        expected_id = f"{scenario_id}-fault-0-{action}"
        expected_kind = "guest-state" if action == "poke" else "environment"
        if len(matching) != 1 or matching[0].id != expected_id or matching[0].kind != expected_kind:
            blockers.append(f"Scenario {scenario_id} requires exactly one {expected_id} intervention of kind {expected_kind}.")
            continue
        item = matching[0]
        if action != "poke":
            if item.image_sha256 is not None or item.count is not None or item.confirmed_by is not None:
                blockers.append(f"Scenario {scenario_id} fault intervention has unexpected fields.")
            continue
        if item.count != 1:
            blockers.append(f"Scenario {scenario_id} fault intervention count must be one.")
        confirmation = policy.gpio_confirmation(scenario_id)
        if confirmation is not None:
            valid_confirmation = item.confirmed_by == confirmation
        else:
            match = re.fullmatch(r"tap W GPIO([0-9]+) rmt", item.confirmed_by or "")
            valid_confirmation = bool(match and str(int(match[1])) == match[1] and int(match[1]) <= 39)
        if not valid_confirmation:
            blockers.append(f"Scenario {scenario_id} fault intervention confirmation is invalid.")
    return blockers


def _profile_fault_intervention_blockers(items: list[Intervention], profile: AcceptanceProfile) -> list[str]:
    from tracecad.esp32 import faults

    blockers = []
    for case in profile.faults:
        schedule = f"{profile.trigger}:{case.action}"
        fault = faults.parse(schedule)[0]
        action = fault.action.kind
        prefix = f"{case.id}-fault-"
        matching = [item for item in items if item.id.startswith(prefix)]
        expected_kind = "guest-state" if action == "poke" else "environment"
        if len(matching) != 1 or matching[0].id != f"{prefix}0-{action}" or matching[0].kind != expected_kind:
            blockers.append(f"Scenario {case.id} requires its fault intervention.")
            continue
        item = matching[0]
        if f"schedule={schedule}" not in item.description.split():
            blockers.append(f"Scenario {case.id} fault schedule does not match the profile.")
        if action == "poke":
            family, field, number = fault.action.target.split(".")
            if family == "gpio":
                confirmations = {f"tap W GPIO{number} {field}"}
            else:
                confirmations = {f"tap W GPIO{pulse.gpio} rmt" for pulse in profile.pulses
                                 if pulse.channel == int(number)}
            if item.count != 1 or item.confirmed_by not in confirmations:
                blockers.append(f"Scenario {case.id} fault confirmation is invalid.")
        elif item.image_sha256 is not None or item.count is not None or item.confirmed_by is not None:
            blockers.append(f"Scenario {case.id} fault intervention has unexpected fields.")
    return blockers


def has_profile_markers(record: FirmwareEvidence) -> bool:
    return (record.acceptance_profile is not None or record.acceptance_profile_sha256 is not None
            or record.acceptance_kind is not None or record.subject.target == "fixture-profile-rmt"
            or any(item.id == "acceptance-profile" or item.kind == "acceptance-profile"
                   or (item.id == "build-record" and "acceptance profile sha256" in item.description)
                   for item in record.interventions))


def profile_binding_blockers(record: FirmwareEvidence, gate_id: str) -> list[str]:
    profile = record.acceptance_profile
    markers = [item for item in record.interventions
               if item.id == "acceptance-profile" or item.kind == "acceptance-profile"]
    is_custom = gate_id in ("firmware-profile-pulses", "firmware-profile-faults")
    if not is_custom:
        return ["Profile evidence cannot satisfy a legacy gate."] if has_profile_markers(record) else []
    blockers = []
    if (profile is None or record.acceptance_profile_sha256 != profile.sha256
            or record.acceptance_kind != gate_id.removeprefix("firmware-profile-")
            or record.subject.target != "fixture-profile-rmt"):
        blockers.append("Acceptance profile binding is missing or inconsistent.")
    if profile is not None and set(profile.sources) != set(record.subject.controller_sources_sha256 or {}):
        blockers.append("Acceptance profile sources do not match subject controller sources.")
    if (len(markers) != 1 or markers[0].id != "acceptance-profile"
            or markers[0].kind != "acceptance-profile" or profile is None
            or markers[0].image_sha256 != profile.sha256
            or markers[0].count is not None or markers[0].confirmed_by is not None):
        blockers.append("Acceptance profile intervention is missing or inconsistent.")
    builds = [item for item in record.interventions if item.id == "build-record"]
    if (len(builds) != 1 or builds[0].kind != "environment" or profile is None
            or builds[0].description.count("acceptance profile sha256") != 1
            or f" and acceptance profile sha256 {profile.sha256};" not in builds[0].description):
        blockers.append("Profile evidence requires a matching build-record profile digest.")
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

    models = (Intervention, Subject, Emulator, ModelRule, Model, Check, Closure, Scenario, NetworkSuite, NetworkSuiteScenario,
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
        if kind is AcceptanceProfile:
            return walk(item.model_dump(mode="json"))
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
                 closures: list[dict] | None = None, subject_kind: str | None = None,
                 suite: NetworkSuite | None = None) -> GateResult:
    try:
        return _result(gate_id, blockers, methods, interventions, models, limitations,
                       declared_steered=declared_steered, closures=closures, subject_kind=subject_kind, suite=suite)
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
    subject_kind: str | None = None
    suite: NetworkSuite | None = None
    safe_gate = "<invalid>"
    diagnostic_cases: list[str] = []
    try:
        safe_gate, data, _ = _input_boundary(gate_id, evidence, stimulus=False)
        declared_steered = _declares_steering(data)
        record = FirmwareEvidence.model_validate(data)
        subject_kind = record.subject.kind
        suite = record.network_suite
        methods = [record.method]
        interventions = record.interventions
        models = record.models
        limitations = record.not_evidence_for
        blockers.extend(profile_binding_blockers(record, safe_gate))
        if safe_gate in ("firmware-profile-pulses", "firmware-profile-faults"):
            if record.acceptance_profile is None:
                raise ValueError("Acceptance profile is required.")
            gate = profile_gate(record.acceptance_profile, safe_gate.removeprefix("firmware-profile-"))
        else:
            gate = _GateTable()[safe_gate]
        diagnostic_cases = _diagnostic_cases(gate, record.acceptance_profile)
        if not gate.scenarios and gate.id != "firmware-network":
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
        if gate.id == "firmware-network":
            blockers.extend(_network_blockers(gate, record))
        else:
            blockers.extend(_scenario_blockers(gate, record.scenarios, record.acceptance_profile,
                                               diagnostic_cases=diagnostic_cases))
        blockers.extend(_intervention_blockers(gate, interventions, record.subject.firmware_sha256))
        if gate.id == "firmware-faults":
            blockers.extend(_fault_intervention_blockers(interventions))
        elif gate.id == "firmware-profile-faults":
            blockers.extend(_profile_fault_intervention_blockers(interventions, record.acceptance_profile))
        if gate.id in ("firmware-faults", "firmware-profile-faults"):
            closures = [{"scenario": item.id, **closure.model_dump()} for item in record.scenarios
                        if item.id in gate.scenarios for closure in item.closures]
    except Exception as error:  # noqa: BLE001
        blockers.append(f"Evidence error: {_error_text(error)}")
    return _safe_result(safe_gate, blockers, methods, interventions, models, limitations,
                        declared_steered=declared_steered, closures=closures, subject_kind=subject_kind,
                        suite=suite).model_copy(update={"diagnostic_cases": diagnostic_cases})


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
        if safe_gate not in ("lab-stimulus", "export-stimulus"):
            raise ValueError("Firmware gate requires evaluate.")
        gate = Gate.model_validate_json(_GATE_POLICY[safe_gate])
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
