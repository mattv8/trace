"""Validated, bounded input contract for general simulation."""

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    field_validator,
    model_validator,
)

from .digital_contracts import DigitalSpec, FirmwareSpec

Identifier = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")]
Name = Annotated[str, Field(min_length=1, max_length=128)]
Number = FiniteFloat
Positive = Annotated[FiniteFloat, Field(gt=0)]
Nonnegative = Annotated[FiniteFloat, Field(ge=0)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Binding(Contract):
    model: Name
    pin_map: dict[Name, Name] = Field(default_factory=dict, max_length=128)
    parameters: dict[Identifier, Number] = Field(default_factory=dict, max_length=128)
    digest: Annotated[str, Field(pattern=r"^[0-9a-fA-F]{64}$")] | None = None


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

    @model_validator(mode="after")
    def validate_shape(self):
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


class Load(Contract):
    net: Name
    return_net: Name | None = None
    resistance_ohm: Positive | None = None
    capacitance_f: Positive | None = None

    @model_validator(mode="after")
    def has_element(self):
        if self.resistance_ohm is None and self.capacitance_f is None:
            raise ValueError("load requires resistance or capacitance")
        return self


class Probe(Contract):
    id: Identifier
    kind: Literal["voltage", "current", "phase", "power", "logic", "device_current"]
    net: Name | None = None
    source: Identifier | None = None
    return_net: Name | None = None
    ref: Name | None = None
    observable: Identifier | None = None

    @model_validator(mode="after")
    def has_target(self):
        if self.kind in ("voltage", "phase", "logic") and not self.net:
            raise ValueError("probe requires net")
        if self.kind in ("current", "power") and not self.source:
            raise ValueError("probe requires source")
        if self.kind == "device_current" and (not self.ref or not self.observable):
            raise ValueError("device current probe requires ref and observable")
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
    tempco_ppm: Nonnegative | None = None
    esr_ohm: Positive | None = None
    saturation_a: Positive | None = None


class Corner(Contract):
    id: Identifier
    temperature_c: Annotated[FiniteFloat, Field(gt=-273.15, le=1000)] | None = None
    sources: dict[Identifier, Number] = Field(default_factory=dict, max_length=128)
    source_resistance_ohm: dict[Identifier, Positive] = Field(default_factory=dict, max_length=128)
    parameters: dict[Name, dict[Identifier, Number]] = Field(default_factory=dict, max_length=128)
    variations: dict[Name, Variation] = Field(default_factory=dict, max_length=128)
    faults: dict[Name, Literal["open", "short", "led_open", "contact_short", "contact_open"]] = Field(default_factory=dict, max_length=128)


class Assertion(Contract):
    id: Identifier
    requirement: Identifier
    probe: Identifier
    metric: Literal["min", "max", "last", "mean", "rms", "at", "peak_to_peak", "rise_time",
                    "fall_time", "frequency", "energy", "duration_above", "gain", "delay",
                    "i2t", "peak_abs", "duration_below", "longest_above", "longest_below",
                    "settling_time", "pulse_count", "below_while_enabled"]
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
    effect: Identifier | None = None

    @model_validator(mode="after")
    def validate_bounds(self):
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


class Bench(Contract):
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

    @model_validator(mode="after")
    def validate_links(self):
        for items in (self.sources, self.probes, self.corners, self.assertions):
            ids = [item.id for item in items]
            if len(ids) != len(set(ids)):
                raise ValueError("duplicate identifier")
        sources = {source.id for source in self.sources}
        probes = {probe.id for probe in self.probes}
        if any(probe.source and probe.source not in sources for probe in self.probes):
            raise ValueError("unknown probe source")
        if any(a.probe not in probes or (a.reference and a.reference not in probes) for a in self.assertions):
            raise ValueError("unknown assertion probe")
        if any(not (set(c.sources) | set(c.source_resistance_ohm)) <= sources for c in self.corners):
            raise ValueError("unknown corner source")
        if self.analysis == "tran":
            if self.duration_s is None or self.step_s is None or self.step_s > self.duration_s:
                raise ValueError("transient requires duration and step")
            if self.duration_s / self.step_s > 100000:
                raise ValueError("transient sample budget exceeded")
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


class SimulationSpec(Contract):
    version: Literal[1]
    ground: Name
    bindings: dict[Name, Binding] = Field(default_factory=dict, max_length=512)
    testbenches: list[Bench] = Field(default_factory=list, max_length=32)
    requirements: dict[Identifier, Annotated[str, Field(max_length=4096)]] = Field(default_factory=dict, max_length=256)
    firmware: FirmwareSpec | None = None

    @field_validator("version", mode="before")
    @classmethod
    def validate_version_type(cls, value):
        if type(value) is not int:
            raise ValueError("version must be an integer")
        return value

    @model_validator(mode="after")
    def validate_budget_and_links(self):
        ids = [bench.id for bench in self.testbenches]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate bench identifier")
        if sum(max(1, len(bench.corners)) for bench in self.testbenches) > 32:
            raise ValueError("run budget exceeded")
        for bench in self.testbenches:
            if any(a.requirement not in self.requirements for a in bench.assertions):
                raise ValueError("unknown requirement")
            for corner in bench.corners:
                if not (set(corner.parameters) | set(corner.faults) | set(corner.variations)) <= set(self.bindings):
                    raise ValueError("unknown corner binding")
            if any(probe.ref not in self.bindings for probe in bench.probes if probe.kind == "device_current"):
                raise ValueError("unknown probe binding")
        return self
