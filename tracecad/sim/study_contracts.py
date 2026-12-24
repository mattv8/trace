"""Validated input contract for studies that vary several uncertain inputs of a testbench together."""

from collections import Counter
from collections.abc import Collection, Mapping
from math import isfinite
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, model_validator

from .contract_base import (
    Contract,
    Identifier,
    Name,
    Nonnegative,
    Number,
    Pair,
    Positive,
    increasing,
)

Text = Annotated[str, Field(min_length=1, max_length=2048, pattern=r"\S")]
Unit = Annotated[str, Field(max_length=32)]
Provenance = Literal["datasheet", "typical_curve", "measurement", "calculation", "assumption"]
_ADDRESS = {"temperature_c": set(), "parameter": {"ref", "name"}, "variation": {"ref", "name"},
            "interconnect_scale": {"id", "name"}}
_NAMES = {"variation": ("tolerance_pct", "derating", "tempco_ppm", "esr_ohm", "esl_h", "bias_change", "temperature_change"),
          "interconnect_scale": ("resistance", "inductance", "capacitance")}


class Target(Contract):
    """One value of the simulated corner that a study sets.

    A source or load target needs `id`, extracted copper (`interconnect_scale`) also `name`. A model
    parameter or a passive `variation` needs `ref` and `name`. `source_scale` multiplies every level
    of a source, its points and small signal included, after the corner and the study have set its
    value. The variations `bias_change` and `temperature_change` multiply how far the corner's own
    curve moves the value away from its unbiased or 25 °C state.
    """

    kind: Literal["temperature_c", "source", "source_scale", "source_resistance_ohm", "source_inductance_h",
                  "load_scale", "parameter", "variation", "interconnect_scale"]
    id: Identifier | None = None
    ref: Name | None = None
    name: Identifier | None = None

    @model_validator(mode="after")
    def validate_address(self):
        given = {field for field in ("id", "ref", "name") if getattr(self, field) is not None}
        needed = _ADDRESS.get(self.kind, {"id"})
        if given != needed:
            raise ValueError(f"a {self.kind} target needs {' and '.join(sorted(needed)) or 'no address'}")
        if self.name not in _NAMES.get(self.kind, (self.name,)):
            raise ValueError(f"unknown {self.kind} {self.name}")
        return self


class Distribution(Contract):
    """How often each value occurs, truncated to the bounds of the parameter.

    Only a justified distribution on every sampled parameter turns sample counts into probabilities.
    """

    kind: Literal["uniform", "triangular", "normal", "quantiles"]
    justification: Text
    deviation: Positive | None = None
    quantiles: list[Pair] | None = Field(default=None, min_length=2, max_length=256)

    @model_validator(mode="after")
    def validate_shape(self):
        if (self.deviation is not None) != (self.kind == "normal"):
            raise ValueError("a deviation belongs to a normal distribution")
        if (self.quantiles is not None) != (self.kind == "quantiles"):
            raise ValueError("quantiles belong to a distribution of that kind")
        if self.quantiles:
            shares, values = zip(*self.quantiles, strict=True)
            if (shares[0], shares[-1]) != (0, 1) or not increasing(self.quantiles) or list(values) != sorted(values):
                raise ValueError("quantiles need increasing shares from 0 to 1 and ordered values")
        return self


class Parameter(Contract):
    """An uncertain input: its bounds, where they come from and which corner values it sets."""

    id: Identifier
    targets: list[Target] = Field(default_factory=list, max_length=64)
    unit: Unit
    nominal: Number
    low: Number
    high: Number
    scale: Literal["linear", "log"] = "linear"
    provenance: Provenance
    source: Text
    distribution: Distribution | None = None

    @model_validator(mode="after")
    def validate_bounds(self):
        if not self.low <= self.nominal <= self.high or self.low == self.high:
            raise ValueError("a parameter needs a range that contains its nominal value")
        if self.scale == "log" and self.low <= 0:
            raise ValueError("a logarithmic scale needs positive bounds")
        if not isfinite(self.high / self.low if self.scale == "log" else self.high - self.low):
            raise ValueError(f"the range of {self.id} is too wide for floating point")
        quantiles = self.distribution.quantiles if self.distribution else None
        if quantiles and not self.low <= quantiles[0][1] <= quantiles[-1][1] <= self.high:
            raise ValueError("quantiles must lie within the bounds")
        return self


class Derived(Contract):
    """A value that follows another one, such as copper resistance from temperature.

    The curve lists [value of `of`, result] and is never extrapolated. The values named by `times`
    and `plus` then multiply the result and add to it.
    """

    id: Identifier
    targets: list[Target] = Field(default_factory=list, max_length=64)
    unit: Unit
    of: Identifier
    curve: list[Pair] = Field(min_length=2, max_length=256)
    times: Identifier | None = None
    plus: Identifier | None = None
    provenance: Provenance
    source: Text

    @property
    def inputs(self) -> tuple[str, ...]:
        return tuple(name for name in (self.of, self.times, self.plus) if name is not None)

    @model_validator(mode="after")
    def validate_curve(self):
        if not increasing(self.curve):
            raise ValueError("a derived curve needs increasing conditions")
        return self


class Correlation(Contract):
    """Parameters that always move together, such as parts of one lot or limits of one die."""

    id: Identifier
    together: list[Identifier] = Field(min_length=1, max_length=64)
    opposed: list[Identifier] = Field(default_factory=list, max_length=64)
    reason: Text

    @model_validator(mode="after")
    def validate_members(self):
        members = [*self.together, *self.opposed]
        if len(members) < 2 or len(set(members)) != len(members):
            raise ValueError("a correlation needs at least two different parameters")
        return self


class Ordering(Contract):
    """Admissible inputs keep `lower` at least `gap` below `upper`."""

    lower: Identifier
    upper: Identifier
    gap: Nonnegative = 0.0


class OneAtATime(Contract):
    """Move each independent axis alone, through evenly spaced levels on each side of nominal."""

    levels_per_side: Annotated[int, Field(ge=1, le=16)] = 1


class Extremes(Contract):
    """Combine the bounds: every vertex if that fits the budget, otherwise a two-level screening design."""

    max_runs: Annotated[int, Field(ge=4, le=4096)] = 256


class Sampling(Contract):
    kind: Literal["latin_hypercube", "monte_carlo"]
    samples: Annotated[int, Field(ge=2, le=10_000)]
    seed: Annotated[int, Field(ge=0)]


class Search(Contract):
    """Descend from the worst points found so far towards the lowest margin of each assertion.

    Steps are shares of the distance from nominal to a bound.
    """

    max_runs: Annotated[int, Field(ge=8, le=10_000)] = 400
    starts: Annotated[int, Field(ge=1, le=16)] = 3
    finest_step: Annotated[FiniteFloat, Field(ge=1e-6, le=0.5)] = 0.015625
    seed: Annotated[int, Field(ge=0)] = 0


class Plan(Contract):
    """What varies, how the inputs depend on each other and which methods explore them."""

    parameters: list[Parameter] = Field(min_length=1, max_length=64)
    derived: list[Derived] = Field(default_factory=list, max_length=64)
    correlations: list[Correlation] = Field(default_factory=list, max_length=32)
    orderings: list[Ordering] = Field(default_factory=list, max_length=16)
    one_at_a_time: OneAtATime | None = None
    extremes: Extremes | None = None
    sampling: Sampling | None = None
    search: Search | None = None

    @model_validator(mode="after")
    def validate_links(self):
        if not any((self.one_at_a_time, self.extremes, self.sampling, self.search)):
            raise ValueError("a study needs at least one method")
        parameters = [parameter.id for parameter in self.parameters]
        known = set(parameters)
        for derived in self.derived:
            if not set(derived.inputs) <= known or derived.id in known:
                raise ValueError(f"{derived.id} must be new and follow values declared before it")
            known.add(derived.id)
        if len(set(parameters)) != len(parameters):
            raise ValueError("duplicate parameter identifier")
        members = [member for group in self.correlations for member in (*group.together, *group.opposed)]
        axes = [group.id for group in self.correlations]
        if not set(members) <= set(parameters) or len(set(members)) != len(members):
            raise ValueError("a correlation joins declared parameters, each of them once")
        if len(set(axes)) != len(axes) or set(axes) & known:
            raise ValueError("a correlation needs an identifier of its own")
        units = {item.id: item.unit for item in (*self.parameters, *self.derived)}
        for ordering in self.orderings:
            if ordering.lower == ordering.upper or not {ordering.lower, ordering.upper} <= known:
                raise ValueError("an ordering compares two declared values")
            if units[ordering.lower] != units[ordering.upper]:
                raise ValueError("an ordering compares values of one unit")
        return self


class Study(Plan):
    """A plan for one testbench, starting from one of its corners."""

    id: Identifier
    bench: Identifier
    corner: Identifier | None = None

    @model_validator(mode="after")
    def validate_targets(self):
        varied = [*self.parameters, *self.derived]
        consumed = {name for item in self.derived for name in item.inputs}
        idle = [item.id for item in varied if not item.targets and item.id not in consumed]
        if idle:
            raise ValueError(f"{idle[0]} changes nothing")
        targets = Counter(target.model_dump_json() for item in varied for target in item.targets)
        if any(count > 1 for count in targets.values()):
            raise ValueError("two study values set the same target")
        return self

    def check_circuit(self, corners: Collection[str], sources: Collection[str], loads: Collection[str],
                      models: Mapping[str, str], networks: Collection[str] | None = None) -> None:
        """Refuse a study of a corner, source, load, part or extracted network that its circuit does not have."""
        if self.corner is not None and self.corner not in corners:
            raise ValueError("unknown study corner")
        for target in (target for item in (*self.parameters, *self.derived) for target in item.targets):
            if target.kind == "load_scale" and target.id not in loads:
                raise ValueError("unknown study load")
            if target.kind.startswith("source") and target.id not in sources:
                raise ValueError("unknown study source")
            if target.kind == "interconnect_scale" and networks is not None and target.id not in networks:
                raise ValueError("unknown study interconnect")
            if target.ref is not None and target.ref not in models:
                raise ValueError("unknown study binding")
            if target.kind == "variation" and models[target.ref] not in ("resistor", "capacitor", "inductor"):
                raise ValueError("physical variations require a passive model")
