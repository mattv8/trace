"""Input contract for one emulated chip in closed loop with one transient bench.

Every chip fact comes from the declaration: pads, levels, timing and supply limits.
Nothing here is tied to a board, a net name or a GPIO number.
"""

from collections.abc import Collection, Sequence
from itertools import pairwise
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, model_validator

from ..contract_base import (
    Contract,
    Identifier,
    Name,
    Nonnegative,
    Number,
    Pair,
    Positive,
)

MAX_HORIZON_S = 60.0
Gpio = Annotated[int, Field(ge=0, le=39)]
Reason = Annotated[str, Field(min_length=1, max_length=512)]


class Level(Contract):
    """A voltage, absolute or as a share of the chip's supply."""

    volts: Nonnegative | None = None
    supply_fraction: Annotated[FiniteFloat, Field(ge=0, le=1)] | None = None

    @model_validator(mode="after")
    def validate_unit(self):
        if (self.volts is None) == (self.supply_fraction is None):
            raise ValueError("a level is either volts or a supply fraction")
        return self

    def may_exceed(self, other: "Level") -> bool:
        """Whether this level is above the other wherever the two can be compared without a supply voltage."""
        if self.volts is not None and other.volts is not None:
            return self.volts > other.volts
        if self.supply_fraction is not None and other.supply_fraction is not None:
            return self.supply_fraction > other.supply_fraction
        return False


class Thresholds(Contract):
    """The guaranteed logic levels of a pin, and where it is assumed to switch between them."""

    low: Level
    high: Level
    rising: Level
    falling: Level

    @model_validator(mode="after")
    def validate_order(self):
        if any(lower.may_exceed(upper) for lower, upper in pairwise((self.low, self.falling, self.rising, self.high))):
            raise ValueError("levels must be ordered low, falling, rising, high")
        return self


class ChipCurrent(Contract):
    """Supply current of the chip itself, by whether it is on. It fades out below knee_v."""

    on_a: Nonnegative
    off_a: Nonnegative
    knee_v: Positive


class Accepted(Contract):
    """How long nobody may be able to state what a pad does, and why. Loops with both extremes still have to agree."""

    longest_s: Positive
    reason: Reason


class ChipSupply(Contract):
    pad: Name
    # The pad every pin voltage is measured against; the bench ground when omitted.
    ground_pad: Name | None = None
    on_v: Positive
    off_v: Positive
    operating_v: Pair
    settle_s: Nonnegative
    # Supply voltage of each brown-out detector level, in the order of the chip's threshold code.
    detector_v: list[Positive] | None = Field(default=None, min_length=1, max_length=8)
    current: ChipCurrent | None = None
    # Execution below the operating range just before the chip switches off. Its pads then count as unknown.
    below_range: Accepted | None = None

    @model_validator(mode="after")
    def validate_levels(self):
        if self.off_v > self.on_v:
            raise ValueError("the chip cannot switch off above its power-on level")
        if not self.on_v <= self.operating_v[0] < self.operating_v[1]:
            raise ValueError("the operating range must lie above the power-on level")
        if self.detector_v and any(upper <= lower for lower, upper in pairwise(self.detector_v)):
            raise ValueError("detector levels must increase with their code")
        return self


class ChipEnable(Contract):
    pad: Name
    thresholds: Thresholds
    minimum_low_s: Nonnegative


class Drive(Contract):
    high_ohm: Positive
    low_ohm: Positive


class CoupledPin(Contract):
    gpio: Gpio
    pad: Name
    input: Thresholds | None = None
    output: Drive | None = None
    pull_ohm: Positive | None = None
    unknown: Accepted | None = None
    # The level this pin needs when the chip starts. The emulator always boots from flash.
    strap: Literal["0", "1"] | None = None

    @model_validator(mode="after")
    def validate_use(self):
        if self.input is None and self.output is None:
            raise ValueError("a coupled pin is an input, an output or both")
        if self.strap is not None and self.input is None:
            raise ValueError("a boot strap needs input thresholds")
        if self.unknown is not None and self.output is None:
            raise ValueError("only an output can have an unknown drive")
        return self


class IgnoredPin(Contract):
    """A GPIO that the board connects but the loop leaves out."""

    gpio: Gpio
    reason: Reason


class ChipCorner(Contract):
    """Chip spread that belongs to one corner of the bench."""

    drive_scale: Positive | None = None
    pull_scale: Positive | None = None
    detector_offset_v: Number | None = None


class Budget(Contract):
    rounds: Annotated[int, Field(ge=1, le=1024)] = 128
    events: Annotated[int, Field(ge=1, le=4096)] = 2048
    emulated_s: Annotated[FiniteFloat, Field(gt=0, le=36_000)] = 3600.0
    # Loops, and circuit solutions for unknown pads, that try the other outcomes of what is not certain. Every uncertain
    # thing doubles them.
    variants: Annotated[int, Field(ge=0, le=4096)] = 1024
    # Loops with chips whose inputs switch between those outcomes. They are a sample.
    chips: Annotated[int, Field(ge=0, le=1024)] = 8
    # How many circuit solutions that do not depend on each other may run at the same time.
    solvers: Annotated[int, Field(ge=1, le=64)] = 1


class Coupling(Contract):
    id: Identifier
    bench: Identifier
    ref: Name
    target: Name
    image_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    supply: ChipSupply
    enable: ChipEnable | None = None
    pins: list[CoupledPin] = Field(min_length=1, max_length=34)
    ignored: list[IgnoredPin] | None = Field(default=None, min_length=1, max_length=34)
    # The largest accepted error of an exchanged event time.
    tolerance_s: Annotated[FiniteFloat, Field(ge=1e-9, le=1e-2)]
    # The shortest pulse on a pin, or dip of the supply, that matters. The solver has to step at least twice within it.
    shortest_pulse_s: Annotated[FiniteFloat, Field(ge=1e-9, le=1)]
    edge_s: Annotated[FiniteFloat, Field(ge=1e-12, le=1e-6)] = 1e-9
    repeats: Annotated[int, Field(ge=2, le=5)] = 2
    # The refined run divides the solver's largest step and its relative tolerance by these.
    step_ratio: Annotated[FiniteFloat, Field(ge=1.5, le=100)] = 4.0
    reltol_ratio: Annotated[FiniteFloat, Field(ge=1, le=1000)] = 10.0
    budget: Budget = Field(default_factory=Budget)
    corners: dict[Identifier, ChipCorner] | None = Field(default=None, min_length=1, max_length=32)
    # How long the device ran before, alone, so that its first boot has set up the flash. Omit it for a blank device.
    prior_run_s: Annotated[FiniteFloat, Field(gt=0, le=MAX_HORIZON_S)] | None = None
    # One scheduled event of the emulator, for example "t=2000000000:stall=pro".
    fault: Annotated[str, Field(min_length=1, max_length=128)] | None = None

    @model_validator(mode="after")
    def validate_pins(self):
        gpios = [pin.gpio for pin in (*self.pins, *(self.ignored or ()))]
        pads = [pin.pad for pin in self.pins] + [self.supply.pad] + ([self.enable.pad] if self.enable else [])
        pads += [self.supply.ground_pad] if self.supply.ground_pad else []
        twice = next((f"{what} {name}" for what, names in (("GPIO", gpios), ("pad", pads)) for name in names if names.count(name) > 1), None)
        if twice:
            raise ValueError(f"each GPIO and pad of the chip can be declared once, but {twice} has two roles")
        return self


def check_links(couplings: Sequence[Coupling], bench_corners: dict[str, Collection[str]], refs: Collection[str]) -> None:
    """Refuse a coupling whose bench, corners or chip the simulation specification does not have."""
    if len({item.id for item in couplings}) != len(couplings):
        raise ValueError("duplicate coupling identifier")
    for item in couplings:
        if item.bench not in bench_corners:
            raise ValueError("unknown coupling bench")
        if item.ref not in refs:
            raise ValueError("unknown coupled component")
        if not set(item.corners or ()) <= set(bench_corners[item.bench]):
            raise ValueError("unknown corner of a coupling")
