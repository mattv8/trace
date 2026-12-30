"""Validated, bounded input contract for general simulation."""

import math
from collections.abc import Sequence
from itertools import pairwise
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, field_validator, model_validator

from .contract_base import (
    Contract,
    Identifier,
    Name,
    Nonnegative,
    Number,
    Pair,
    PinRef,
    Positive,
    increasing,
)
from .digital_contracts import DigitalSpec, FirmwareSpec
from .firmware.coupling_contracts import Coupling, check_links
from .interconnect_contracts import Interconnects, InterconnectScale
from .study_contracts import Study

MAX_SAMPLES = 100_000  # Also shapes the decks of closed loops.
MAX_DIAGNOSTIC_CASES = 32
MAX_SOLVER_STEPS = 5_000_000
QUALIFICATION_DECLARED_PLOT_BYTES = 16 * 1024 * 1024
_MAX_REPORTED_COUNT = 2**53 - 1
FINEST_RELTOL = 1e-7
LOOSEST_RELTOL, LOOSEST_VNTOL_V = 1e-2, 1e-3
CHARGE_METRICS = ("net_charge", "positive_charge", "reverse_charge", "excess_charge", "charge_above")
THRESHOLD_CHARGE_METRICS = ("excess_charge", "charge_above")


class Binding(Contract):
    """The model of a part. `operating_limits` is the range in which the design uses a packaged part: the least and the
    largest voltage from one terminal to another (`vdd-gnd`), current that the model reports (`sink`) or temperature of a
    corner (`temperature_c`). A run in which the intact part leaves it gives no result.
    """

    model: Name
    pin_map: dict[Name, Name] = Field(default_factory=dict, max_length=128)
    shared_pads: dict[Name, Annotated[list[Name], Field(min_length=1, max_length=32)]] | None = Field(default=None, min_length=1, max_length=64)
    parameters: dict[Identifier, Number] = Field(default_factory=dict, max_length=128)
    digest: Annotated[str, Field(pattern=r"^[0-9a-fA-F]{64}$")] | None = None
    manufacturer: str | None = Field(default=None, min_length=1, max_length=120)
    operating_limits: dict[Name, Pair] | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("manufacturer", mode="before")
    @classmethod
    def strip_manufacturer(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_limits(self):
        if any(not -1e100 <= low < high <= 1e100 for low, high in (self.operating_limits or {}).values()):
            raise ValueError("operating limits must increase and stay within 1e100, as model parameters do")
        return self


class Contact(Contract):
    """A series contact that opens and closes on a schedule: insertion, removal or bounce."""

    closed_s: list[Pair] = Field(min_length=1, max_length=256)
    closed_ohm: Positive
    open_ohm: Positive
    transition_s: Positive
    breakdown_v: Positive | None = None

    @model_validator(mode="after")
    def validate_schedule(self):
        if self.closed_ohm >= self.open_ohm:
            raise ValueError("a closed contact must conduct better than an open one")
        edges = [edge for interval in self.closed_s for edge in interval]
        if edges[0] < 0 or any(later - earlier < self.transition_s for earlier, later in pairwise(edges)):
            raise ValueError("contact intervals must be ordered, disjoint and longer than the transition")
        return self


class Source(Contract):
    id: Identifier
    net: Name
    return_net: Name | None = None
    kind: Literal["dc", "pulse", "sine", "pwl", "current"]
    value: Number
    low: Number | None = None
    delay_s: Nonnegative | None = None
    rise_s: Nonnegative | None = None
    fall_s: Nonnegative | None = None
    width_s: Positive | None = None
    period_s: Positive | None = None
    frequency_hz: Positive | None = None
    amplitude: Number | None = None
    points: list[Annotated[list[Number], Field(min_length=2, max_length=2)]] | None = Field(default=None, max_length=4096)
    ac: Number | None = None
    resistance_ohm: Positive | None = None
    inductance_h: Positive | None = None
    damping_ohm: Positive | None = None
    contact: Contact | None = None

    @model_validator(mode="after")
    def validate_shape(self):
        if self.kind == "current" and any(value is not None for value in (self.inductance_h, self.contact)):
            raise ValueError("a current source has no series lead")
        if self.damping_ohm is not None and self.inductance_h is None:
            raise ValueError("damping requires a lead inductance")
        if self.kind == "pwl":
            if not self.points or len(self.points) < 2:
                raise ValueError("pwl requires at least two points")
            if self.points[0][0] < 0:
                raise ValueError("pwl times must be nonnegative")
            if any(a[0] >= b[0] for a, b in zip(self.points, self.points[1:])):
                raise ValueError("pwl times must increase")
        if self.kind == "sine" and (self.frequency_hz is None or self.amplitude is None):
            raise ValueError("sine requires amplitude and frequency")
        if self.kind == "pulse":
            if self.period_s is None or self.width_s is None or self.low is None:
                raise ValueError("pulse requires low, width and period")
            if self.width_s + (self.rise_s or 0) + (self.fall_s or 0) > self.period_s:
                raise ValueError("pulse exceeds its period")
        return self


class LoadCurrent(Contract):
    """Current demand that fades to zero below knee_v, so it never drives its net negative.

    With power_v the load keeps the power it draws at that voltage, like a downstream converter.
    """

    kind: Literal["dc", "pulse", "pwl"]
    value: Nonnegative
    knee_v: Positive
    power_v: Positive | None = None
    low: Nonnegative | None = None
    delay_s: Nonnegative | None = None
    rise_s: Positive | None = None
    fall_s: Positive | None = None
    width_s: Positive | None = None
    period_s: Positive | None = None
    points: list[Pair] | None = Field(default=None, min_length=2, max_length=4096)

    @model_validator(mode="after")
    def validate_shape(self):
        pulse = (self.low, self.rise_s, self.fall_s, self.width_s, self.period_s)
        if self.kind == "pulse":
            if any(value is None for value in pulse):
                raise ValueError("a pulsed load requires low, rise, fall, width and period")
            if self.rise_s + self.width_s + self.fall_s > self.period_s:
                raise ValueError("pulse exceeds its period")
        elif any(value is not None for value in (*pulse, self.delay_s)):
            raise ValueError("pulse timing requires a pulsed load")
        if (self.points is not None) != (self.kind == "pwl"):
            raise ValueError("points belong to a pwl load")
        if self.points and (self.points[0][0] < 0 or not increasing(self.points)
                            or any(current < 0 for _, current in self.points)):
            raise ValueError("load points need increasing times and nonnegative currents")
        if self.power_v is not None and self.power_v <= self.knee_v:
            raise ValueError("a constant power needs its reference voltage above the knee")
        return self


class Load(Contract):
    net: Name
    return_net: Name | None = None
    resistance_ohm: Positive | None = None
    capacitance_f: Positive | None = None
    id: Identifier | None = None
    current: LoadCurrent | None = None
    at: PinRef | None = None
    return_at: PinRef | None = None

    @model_validator(mode="after")
    def has_element(self):
        if self.resistance_ohm is None and self.capacitance_f is None and self.current is None:
            raise ValueError("load requires resistance, capacitance or current")
        return self


class PadState(Contract):
    time_s: Nonnegative
    level: Literal["0", "1", "Z"]


class Pad(Contract):
    """A timed push-pull pin that follows its supply rail, or floats.

    With extracted copper the rail and the return of a chip differ from their nets, so they can be placed at its pads, too.
    """

    id: Identifier
    net: Name
    supply_net: Name
    return_net: Name | None = None
    high_ohm: Positive
    low_ohm: Positive
    edge_s: Annotated[FiniteFloat, Field(ge=1e-12, le=1e-3)]
    at: PinRef | None = None
    supply_at: PinRef | None = None
    return_at: PinRef | None = None
    states: list[PadState] = Field(min_length=1, max_length=4096)

    @model_validator(mode="after")
    def validate_states(self):
        if self.states[0].time_s != 0:
            raise ValueError("a pad requires its state at time zero")
        if any(later.time_s - earlier.time_s <= self.edge_s for earlier, later in pairwise(self.states)):
            raise ValueError("pad states must be further apart than the edge")
        return self


class Probe(Contract):
    id: Identifier
    kind: Literal["voltage", "current", "phase", "power", "logic", "device_current", "device_state"]
    net: Name | None = None
    source: Identifier | None = None
    return_net: Name | None = None
    ref: Name | None = None
    observable: Identifier | None = None
    at: PinRef | None = None
    return_at: PinRef | None = None

    @model_validator(mode="after")
    def has_target(self):
        if self.kind in ("voltage", "phase", "logic") and not self.net:
            raise ValueError("probe requires net")
        if self.kind in ("current", "power") and not self.source:
            raise ValueError("probe requires source")
        if self.kind in ("device_current", "device_state") and (not self.ref or not self.observable):
            raise ValueError(f"{self.kind.replace('_', ' ')} probe requires ref and observable")
        if (self.at or self.return_at) is not None and self.kind != "voltage":
            raise ValueError("only a voltage probe attaches at a pad")
        return self


class Sweep(Contract):
    source: Identifier | None = None
    start: Number
    stop: Number
    points: Annotated[int, Field(ge=2, le=100000)]

    @model_validator(mode="after")
    def ordered(self):
        if self.start >= self.stop:
            raise ValueError("sweep bounds must increase")
        return self


class Variation(Contract):
    tolerance_pct: Annotated[FiniteFloat, Field(gt=-100)] | None = None
    derating: Annotated[FiniteFloat, Field(gt=0, le=1)] | None = None
    tempco_ppm: Number | None = None
    esr_ohm: Positive | None = None
    saturation_a: Positive | None = None
    esl_h: Positive | None = None
    bias: list[Pair] | None = Field(default=None, min_length=2, max_length=64)
    temperature: list[Pair] | None = Field(default=None, min_length=2, max_length=64)

    @model_validator(mode="after")
    def validate_curves(self):
        for curve in (self.bias, self.temperature):
            if curve and (not increasing(curve) or any(ratio <= 0 for _, ratio in curve)):
                raise ValueError("curves need increasing conditions and positive ratios")
        if self.bias and self.bias[0][0] != 0:
            raise ValueError("a bias curve starts at zero volts, or at zero amperes for an inductor")
        if self.temperature and self.tempco_ppm is not None:
            raise ValueError("use a temperature curve or a linear coefficient, not both")
        return self


class Corner(Contract):
    id: Identifier
    temperature_c: Annotated[FiniteFloat, Field(gt=-273.15, le=1000)] | None = None
    sources: dict[Identifier, Number] = Field(default_factory=dict, max_length=128)
    source_resistance_ohm: dict[Identifier, Positive] = Field(default_factory=dict, max_length=128)
    parameters: dict[Name, dict[Identifier, Number]] = Field(default_factory=dict, max_length=128)
    variations: dict[Name, Variation] = Field(default_factory=dict, max_length=128)
    source_inductance_h: dict[Identifier, Positive] | None = Field(default=None, max_length=128)
    load_scale: dict[Identifier, Nonnegative] | None = Field(default=None, max_length=128)
    interconnect_scale: dict[Identifier, InterconnectScale] | None = Field(default=None, max_length=32)
    faults: dict[Name, Literal["open", "short", "led_open", "contact_short", "contact_open"]] = Field(default_factory=dict, max_length=128)


class Assertion(Contract):
    id: Identifier
    requirement: Identifier
    probe: Identifier
    metric: Literal["min", "max", "last", "mean", "rms", "at", "peak_to_peak", "rise_time",
                    "fall_time", "frequency", "energy", "duration_above", "gain", "delay",
                    "i2t", "peak_abs", "duration_below", "longest_above", "longest_below",
                    "settling_time", "pulse_count", "below_while_enabled",
                    "net_charge", "positive_charge", "reverse_charge", "excess_charge", "charge_above"]
    minimum: Number | None = None
    maximum: Number | None = None
    start: Number | None = None
    stop: Number | None = None
    at: Number | None = None
    threshold: Number | None = None
    reference: Identifier | None = None
    reference_threshold: Number | None = None
    direction: Literal["rising", "falling"] | None = None
    reference_direction: Literal["rising", "falling"] | None = None
    positive_direction: Literal["forward", "reverse"] | None = None
    effect: Identifier | None = None

    @model_validator(mode="after")
    def validate_bounds(self):
        if self.positive_direction is not None and self.metric not in CHARGE_METRICS:
            raise ValueError("positive direction applies only to charge metrics")
        if self.metric in THRESHOLD_CHARGE_METRICS and self.threshold is None:
            raise ValueError("metric requires threshold")
        if self.metric in THRESHOLD_CHARGE_METRICS and self.threshold < 0:
            raise ValueError("charge threshold must be nonnegative")
        if self.metric in CHARGE_METRICS and self.metric not in THRESHOLD_CHARGE_METRICS and self.threshold is not None:
            raise ValueError("metric does not use threshold")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("assertion bounds reversed")
        if self.start is not None and self.stop is not None and self.start >= self.stop:
            raise ValueError("assertion window reversed")
        if self.metric == "at" and self.at is None:
            raise ValueError("at metric requires position")
        if self.metric in ("duration_above", "duration_below", "longest_above", "longest_below",
                           "settling_time", "pulse_count", "below_while_enabled", "delay", "frequency") and self.threshold is None:
            raise ValueError("metric requires threshold")
        if self.metric in ("gain", "delay", "below_while_enabled") and self.reference is None:
            raise ValueError("metric requires reference")
        if self.metric == "below_while_enabled" and self.reference_threshold is None:
            raise ValueError("metric requires reference threshold")
        return self


class Solver(Contract):
    """Numerical settings; omitted values keep the ngspice defaults."""

    method: Literal["trap", "gear"] | None = None
    reltol: Annotated[FiniteFloat, Field(ge=FINEST_RELTOL, le=LOOSEST_RELTOL)] | None = None
    abstol_a: Annotated[FiniteFloat, Field(ge=1e-15, le=1e-6)] | None = None
    vntol_v: Annotated[FiniteFloat, Field(ge=1e-9, le=LOOSEST_VNTOL_V)] | None = None
    max_step_s: Positive | None = None
    record_from_s: Nonnegative | None = None


class Bench(Contract):
    """One analysis of the circuit with its stimuli, observables and checks.

    `initial_v` declares the voltages at which nets start, and these are the only history of the run. Coils and leads
    start without current, parts at ambient temperature, and fuses intact. The soft start of a powered and enabled
    part begins where its output stands, and fault timers and latches start untripped. A net without a declaration
    starts where the declared nets and the sources leave it. What cannot start like this is refused by name. Without
    `initial_v` a run starts from the settled circuit.
    """

    id: Identifier
    analysis: Literal["op", "dc", "tran", "ac", "digital"]
    sources: list[Source] = Field(default_factory=list, max_length=128)
    loads: list[Load] = Field(default_factory=list, max_length=128)
    probes: list[Probe] = Field(default_factory=list, max_length=128)
    duration_s: Positive | None = None
    step_s: Positive | None = None
    sweep: Sweep | None = None
    corners: list[Corner] = Field(default_factory=list, max_length=32)
    assertions: list[Assertion] = Field(default_factory=list, max_length=128)
    digital: DigitalSpec | None = None
    solver: Solver | None = None
    initial_v: dict[Name, Number] | None = Field(default=None, min_length=1, max_length=128)
    pads: list[Pad] | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_links(self):
        named_loads = [load for load in self.loads if load.id is not None]
        for items in (self.sources, self.probes, self.corners, self.assertions, named_loads, self.pads or []):
            ids = [item.id for item in items]
            if len(ids) != len(set(ids)):
                raise ValueError("duplicate identifier")
        self._check_load_scales({load.id: load for load in named_loads})
        timed_load = any(load.current and load.current.kind != "dc" for load in self.loads)
        solver = self.solver or Solver()
        stepped = any(item is not None for item in (solver.method, solver.max_step_s, solver.record_from_s))
        if self.analysis != "tran" and (timed_load or stepped or self.initial_v or self.pads):
            raise ValueError("solver steps, stored charge, pads and timed loads require a transient")
        if self.analysis == "digital" and self.solver:
            raise ValueError("a digital bench has no solver settings")
        held = {net for source in self.sources
                if source.kind != "current" and not (source.resistance_ohm or source.inductance_h or source.contact)
                for net in (source.net, source.return_net)}
        if held & set(self.initial_v or {}):
            raise ValueError("a net held by an ideal source cannot store a different voltage")
        sources = {source.id for source in self.sources}
        probes = {probe.id for probe in self.probes}
        if any(probe.source and probe.source not in sources for probe in self.probes):
            raise ValueError("unknown probe source")
        if any(a.probe not in probes or (a.reference and a.reference not in probes) for a in self.assertions):
            raise ValueError("unknown assertion probe")
        if any(not (set(c.sources) | set(c.source_resistance_ohm) | set(c.source_inductance_h or {})) <= sources
               for c in self.corners):
            raise ValueError("unknown corner source")
        if self.analysis == "tran":
            if self.duration_s is None or self.step_s is None or self.step_s > self.duration_s:
                raise ValueError("transient requires duration and step")
            if solver.max_step_s is not None and solver.max_step_s > self.step_s:
                raise ValueError("the largest solver step cannot exceed the bench step")
            if solver.record_from_s is not None and solver.record_from_s >= self.duration_s:
                raise ValueError("recording must start before the end of the transient")
        if self.analysis == "digital" and self.duration_s is None:
            raise ValueError("digital analysis requires duration")
        if self.analysis in ("dc", "ac"):
            if self.sweep is None:
                raise ValueError("analysis requires sweep")
            if self.analysis == "dc" and self.sweep.source not in sources:
                raise ValueError("dc sweep requires known source")
            if self.analysis == "ac" and self.sweep.start <= 0:
                raise ValueError("ac sweep requires positive frequency")
            if self.analysis == "ac" and self.sweep.points < 3:
                raise ValueError("ac sweep requires at least three points")
        return self


    def _check_load_scales(self, loads: dict[str, Load]) -> None:
        scaled = {name for corner in self.corners for name in corner.load_scale or {}}
        if not scaled <= set(loads):
            raise ValueError("unknown corner load")
        if any(loads[name].resistance_ohm is None and loads[name].current is None for name in scaled):
            raise ValueError("a purely capacitive load has nothing to scale")


def _tran_step_info(bench: dict) -> tuple[float, float]:
    solver = bench.get("solver") or {}
    return (solver.get("max_step_s") or bench["step_s"],
            bench["duration_s"] - (solver.get("record_from_s") or 0))


def _bounded_floor(value: float) -> int:
    return _MAX_REPORTED_COUNT if not math.isfinite(value) or value >= _MAX_REPORTED_COUNT else math.floor(value)


def _bounded_ceil(value: float) -> int:
    return _MAX_REPORTED_COUNT if not math.isfinite(value) or value >= _MAX_REPORTED_COUNT else math.ceil(value)


def fewest_samples(bench: dict) -> int:
    """Lower bound on recorded samples, excluding the transient initial point."""
    analysis = bench["analysis"]
    if analysis == "tran":
        largest_step, recorded = _tran_step_info(bench)
        return _bounded_floor(recorded / largest_step)
    if analysis in ("op", "dc", "ac"):
        return 1
    return 0


def unique_declared_columns(bench: dict) -> tuple[int, int]:
    """Count distinct declared vectors and the axis, without compiling a circuit."""
    analysis = bench["analysis"]
    if analysis == "digital":
        return 0, 0
    keys = set()
    for probe in bench.get("probes") or ():
        kind = probe["kind"]
        if kind in ("voltage", "phase", "logic"):
            keys.add(("net", (probe.get("net") or "").lower()))
        elif kind in ("current", "power"):
            keys.add(("source", (probe.get("source") or "").lower()))
        elif kind in ("device_current", "device_state"):
            keys.add(("device", kind, (probe.get("ref") or "").lower(), (probe.get("observable") or "").lower()))
    return len(keys) + (analysis != "op"), 16 if analysis == "ac" else 8


def excess(bench: dict) -> str | None:
    """Check the legacy budget: qualification has a bounded binary allowance; studies, gates and closed loops have none."""
    if bench["analysis"] != "tran":
        return None
    largest_step, recorded = _tran_step_info(bench)
    if bench["duration_s"] / largest_step > MAX_SOLVER_STEPS:
        return "solver step budget exceeded"
    if recorded / largest_step > MAX_SAMPLES:
        return "transient sample budget exceeded"
    return None


def qualification_budget_issue(bench: dict) -> dict | None:
    """Describe the first qualification budget exceeded by a static lower bound."""
    if bench["analysis"] != "tran":
        return None
    columns, itemsize = unique_declared_columns(bench)
    min_points = min(_MAX_REPORTED_COUNT, fewest_samples(bench) + 1)
    estimated_bytes = min(_MAX_REPORTED_COUNT, min_points * columns * itemsize)
    largest_step, recorded = _tran_step_info(bench)
    steps = bench["duration_s"] / largest_step
    if steps > MAX_SOLVER_STEPS:
        stage, metric, estimated, cap, unit, reason = (
            "preflight solver step budget", "solver_steps", _bounded_ceil(steps), MAX_SOLVER_STEPS,
            "steps", "solver step budget exceeded")
    elif recorded / largest_step > MAX_SAMPLES:
        stage, metric, estimated, cap, unit, reason = (
            "preflight transient sample budget", "samples", min_points, MAX_SAMPLES,
            "samples", "transient sample budget exceeded")
    elif estimated_bytes > QUALIFICATION_DECLARED_PLOT_BYTES:
        stage, metric, estimated, cap, unit, reason = (
            "preflight binary output estimate", "output_bytes", estimated_bytes, QUALIFICATION_DECLARED_PLOT_BYTES, "bytes", None)
    else:
        return None
    return {
        "stage": stage, "metric": metric, "estimated": estimated, "cap": cap, "unit": unit,
        "estimated_points": min_points, "columns": columns, "estimated_bytes": estimated_bytes,
        "cap_bytes": QUALIFICATION_DECLARED_PLOT_BYTES, "legacy_reason": reason,
    }


def _format_mib(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.1f} MiB"


def format_qualification_budget_issue(cases: Sequence[str], issue: dict) -> str:
    """Summarize affected cases and their estimated budget in a bounded message."""
    if issue["metric"] == "output_bytes":
        detail = (f'{_format_mib(issue["estimated"])} ({issue["estimated"]} bytes), '
                  f'{issue["estimated_points"]} points, {issue["columns"]} columns; '
                  f'cap {_format_mib(issue["cap"])} ({issue["cap"]} bytes)')
    else:
        detail = f'{issue["estimated"]} {issue["unit"]}; cap {issue["cap"]} {issue["unit"]}'
    suffix = f': {issue["stage"]}: estimated {detail}.'
    available = max(0, 449 - len(suffix))
    shown = list(cases[:3])
    remaining = len(cases) - len(shown)
    while shown:
        names = ", ".join(shown) + (f" and {remaining} more" if remaining else "")
        if len(names) <= available:
            break
        shown.pop()
        remaining += 1
    else:
        tail = f" and {len(cases) - 1} more" if len(cases) > 1 else ""
        names = (cases[0][:max(0, available - len(tail) - 3)] + "..." + tail) if cases else ""
    return (names + suffix)[:449]


class CapacitorStressLimit(Contract):
    kind: Literal["capacitor"]
    mpn: Annotated[str, Field(min_length=1, max_length=96)]
    terminals: tuple[Name, Name] = Field(strict=False)
    source: Annotated[str, Field(min_length=1, max_length=1024)]
    max_peak_v: Positive | None = None
    max_reverse_v: Nonnegative | None = None
    max_peak_to_peak_v: Positive | None = None

    @model_validator(mode="after")
    def validate_limit(self):
        _validate_stress_identity(self)
        if all(value is None for value in (self.max_peak_v, self.max_reverse_v, self.max_peak_to_peak_v)):
            raise ValueError("at least one capacitor limit is required")
        return self


class ResistorStressLimit(Contract):
    kind: Literal["resistor"]
    mpn: Annotated[str, Field(min_length=1, max_length=96)]
    footprint: Annotated[str, Field(min_length=1, max_length=192)]
    terminals: tuple[Name, Name] = Field(strict=False)
    source: Annotated[str, Field(min_length=1, max_length=1024)]
    resistance_ohm_range: Pair
    waveform: Literal["rectangular", "exponential_decay", "single_pulse"] = "single_pulse"
    max_pulses: Annotated[int, Field(ge=1, le=1000)] = 1
    temperature_c_range: Pair | None = None
    continuous_power_w: Positive | None = None
    max_pulse_voltage_v: Positive | None = None
    pulse_power_curve_w: list[Pair] | None = Field(default=None, min_length=2, max_length=64)
    pulse_energy_curve_j: list[Pair] | None = Field(default=None, min_length=2, max_length=64)

    @model_validator(mode="after")
    def validate_limit(self):
        _validate_stress_identity(self)
        if not self.footprint.strip() or not self.footprint.isprintable():
            raise ValueError("footprint must be printable and non-blank")
        low, high = self.resistance_ohm_range
        if not 0 < low <= high:
            raise ValueError("invalid resistance range")
        if self.temperature_c_range:
            low, high = self.temperature_c_range
            if not -273.15 < low <= high:
                raise ValueError("invalid temperature range")
        for curve in (self.pulse_power_curve_w, self.pulse_energy_curve_j):
            if curve and (not increasing(curve) or any(x <= 0 or y <= 0 for x, y in curve)):
                raise ValueError("curves must contain positive, increasing durations and positive limits")
        return self


def _validate_stress_identity(limit):
    if limit.terminals[0] == limit.terminals[1]:
        raise ValueError("terminals must be distinct")
    if any(not value.strip() or not value.isprintable() for value in (limit.mpn, limit.source)):
        raise ValueError("mpn and source must be printable and non-blank")


class SimulationSpec(Contract):
    version: Literal[1]
    ground: Name
    bindings: dict[Name, Binding] = Field(default_factory=dict, max_length=512)
    stress_limits: dict[Name, Annotated[CapacitorStressLimit | ResistorStressLimit, Field(discriminator="kind")]] | None = Field(default=None, min_length=1, max_length=256)
    boundary_refs: list[Name] | None = Field(default=None, min_length=1, max_length=256)
    testbenches: list[Bench] = Field(default_factory=list, max_length=32)
    requirements: dict[Identifier, Annotated[str, Field(max_length=4096)]] = Field(default_factory=dict, max_length=256)
    assumed_requirements: list[Identifier] | None = Field(default=None, min_length=1, max_length=256)
    firmware: FirmwareSpec | None = None
    interconnect: Interconnects | None = None
    studies: list[Study] | None = Field(default=None, min_length=1, max_length=16)
    couplings: list[Coupling] | None = Field(default=None, min_length=1, max_length=8)

    @field_validator("version", mode="before")
    @classmethod
    def validate_version_type(cls, value):
        if type(value) is not int:
            raise ValueError("version must be an integer")
        return value

    @model_validator(mode="after")
    def validate_budget_and_links(self):
        if any(ref not in self.bindings or self.bindings[ref].model != limit.kind
               for ref, limit in (self.stress_limits or {}).items()):
            raise ValueError("stress limits require matching bindings")
        boundaries = self.boundary_refs or []
        if len(set(boundaries)) != len(boundaries) or any(
            ref not in self.bindings or self.bindings[ref].model != "port" for ref in boundaries
        ):
            raise ValueError("boundary refs must be unique port bindings")
        assumed = self.assumed_requirements or []
        if len(set(assumed)) != len(assumed) or not set(assumed) <= set(self.requirements):
            raise ValueError("assumed requirements must be unique declared requirements")
        ids = [bench.id for bench in self.testbenches]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate bench identifier")
        if sum(max(1, len(bench.corners)) for bench in self.testbenches) > 32:
            raise ValueError("run budget exceeded")
        networks = {entry.id for entry in self.interconnect or []}
        for bench in self.testbenches:
            if self.ground in (bench.initial_v or {}):
                raise ValueError("the ground net is the reference and stores no voltage")
            if any(a.requirement not in self.requirements for a in bench.assertions):
                raise ValueError("unknown requirement")
            for corner in bench.corners:
                if not (set(corner.parameters) | set(corner.faults) | set(corner.variations)) <= set(self.bindings):
                    raise ValueError("unknown corner binding")
                if not set(corner.interconnect_scale or {}) <= networks:
                    raise ValueError("unknown corner interconnect")
            if any(probe.ref not in self.bindings for probe in bench.probes
                   if probe.kind in ("device_current", "device_state")):
                raise ValueError("unknown probe binding")
        self._check_studies()
        check_links(self.couplings or [], {bench.id: [corner.id for corner in bench.corners] for bench in self.testbenches},
                    self.bindings)
        return self

    def _check_studies(self) -> None:
        studies = self.studies or []
        if len({study.id for study in studies}) != len(studies):
            raise ValueError("duplicate study identifier")
        benches = {bench.id: bench for bench in self.testbenches}
        for study in studies:
            if study.bench not in benches:
                raise ValueError("unknown study bench")
            bench = benches[study.bench]
            study.check_circuit(corners=[corner.id for corner in bench.corners],
                                sources=[source.id for source in bench.sources],
                                loads=[load.id for load in bench.loads if load.id is not None],
                                models={ref: binding.model for ref, binding in self.bindings.items()},
                                networks={entry.id for entry in self.interconnect or []})


class DiagnosticSuiteSpec(Contract):
    testbenches: list[Bench] = Field(default_factory=list)
    requirements: dict[Identifier, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_budget_and_links(self):
        ids = [bench.id for bench in self.testbenches]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate bench identifier")
        if sum(max(1, len(bench.corners)) for bench in self.testbenches) > MAX_DIAGNOSTIC_CASES:
            raise ValueError("diagnostic run budget exceeded")
        if any(assertion.requirement not in self.requirements
               for bench in self.testbenches for assertion in bench.assertions):
            raise ValueError("unknown requirement")
        return self


def validate_diagnostic_suite(spec: DiagnosticSuiteSpec, design: dict) -> DiagnosticSuiteSpec:
    release = design.get("simulation_spec")
    if not release:
        if spec.testbenches:
            raise ValueError("simulation_spec is required")
        return spec
    if {bench.id for bench in spec.testbenches} & {bench["id"] for bench in release.get("testbenches", [])}:
        raise ValueError("diagnostic bench collides with release bench")
    if set(spec.requirements) & set(release.get("requirements", {})):
        raise ValueError("diagnostic requirement collides with release requirement")
    SimulationSpec.model_validate({
        **release, "testbenches": [bench.model_dump(mode="json", exclude_none=True) for bench in spec.testbenches],
        "requirements": spec.requirements, "assumed_requirements": None, "studies": None, "couplings": None,
    })
    if not spec.testbenches:
        return spec
    from .compiler import _device
    from .connectivity import graph, resolve_elements
    from .devices import DEVICES
    from .firmware import replay
    from .service import Case, _compile_case

    nets = graph(design)["nodes"]
    pads = {component["ref"]: component["pins"] for component in design.get("components", [])}
    for bench in spec.testbenches:
        rendered = replay(design, bench.model_dump(mode="json", exclude_none=True))
        gates = {ref for ref, binding in release.get("bindings", {}).items() if binding["model"] == "digital"}
        if gates != {gate["ref"] for gate in rendered.get("digital", {}).get("gates", [])}:
            raise ValueError("DIGITAL_BINDING: every digital part needs exactly one gate")
        for corner in bench.corners or [Corner(id="nominal")]:
            corner_data = corner.model_dump(mode="json", exclude_none=True)
            parts = resolve_elements(design, corner_data)
            for index, part in enumerate(parts):
                fault = corner_data.get("faults", {}).get(part.ref)
                if fault and part.kind in DEVICES:
                    if fault not in DEVICES[part.kind].FAULTS:
                        raise ValueError(f"FAULT: {part.ref}: unsupported device fault")
                elif fault:
                    _device(part, index, fault)
            if bench.analysis == "digital" or bench.digital is not None:
                _compile_case(Case(design, rendered, corner_data, None))
        if not set(bench.initial_v or {}) <= nets.keys():
            raise ValueError("unknown initial voltage net")
        for item in (*bench.sources, *bench.loads, *bench.probes, *(bench.pads or [])):
            for field in ("net", "return_net", "supply_net"):
                net = getattr(item, field, None)
                if net is not None and net not in nets:
                    raise ValueError("unknown bench net")
            for field, net_field in (("at", "net"), ("return_at", "return_net"), ("supply_at", "supply_net")):
                pin = getattr(item, field, None)
                if pin is not None and pads.get(pin.ref, {}).get(pin.pad) != (getattr(item, net_field, None) or release["ground"]):
                    raise ValueError("unknown bench pad")
    return spec
