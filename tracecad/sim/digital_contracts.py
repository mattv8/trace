"""Bounded contracts for digital simulation and recorded firmware output."""

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    field_validator,
    model_validator,
)

Name = Annotated[str, Field(min_length=1, max_length=128)]
Positive = Annotated[FiniteFloat, Field(gt=0)]
Nonnegative = Annotated[FiniteFloat, Field(ge=0)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Gate(Contract):
    ref: Name
    kind: Literal["not", "and", "or", "xor", "dff", "open_drain", "tristate"]
    delay_s: Positive
    vil: FiniteFloat
    vih: FiniteFloat
    threshold_mode: Literal["volts", "rail_fraction"] = "volts"
    resistance_ohm: Positive
    setup_s: Nonnegative | None = None
    hold_s: Nonnegative | None = None

    @model_validator(mode="after")
    def validate_thresholds(self):
        if self.vil >= self.vih:
            raise ValueError("digital thresholds must increase")
        if self.threshold_mode == "rail_fraction" and not (0 <= self.vil < self.vih <= 1):
            raise ValueError("rail_fraction thresholds must be between 0 and 1")
        return self


class DigitalEvent(Contract):
    net: Name
    time_s: Nonnegative
    level: Literal["0", "1", "X", "Z"]


class DigitalSpec(Contract):
    gates: list[Gate] = Field(default_factory=list, max_length=512)
    events: list[DigitalEvent] = Field(default_factory=list, max_length=4096)

    @model_validator(mode="after")
    def unique_refs(self):
        refs = [gate.ref for gate in self.gates]
        if len(refs) != len(set(refs)):
            raise ValueError("duplicate digital gate")
        return self


class FirmwareEvent(Contract):
    pin: Name
    time_s: Nonnegative
    level: Literal[0, 1]

    @field_validator("level", mode="before")
    @classmethod
    def validate_level(cls, value):
        if type(value) is not int:
            raise ValueError("firmware level must be 0 or 1")
        return value


class FirmwareSpec(Contract):
    target: Name
    image_sha256: Annotated[str, Field(pattern=r"^[0-9a-fA-F]{64}$")]
    pins: dict[Name, Name] = Field(min_length=1, max_length=128)
    voltage_v: Positive
    events: list[FirmwareEvent] = Field(max_length=4096)

    @model_validator(mode="after")
    def validate_events(self):
        if len(set(self.pins.values())) != len(self.pins):
            raise ValueError("firmware pins must map to distinct nets")
        if any(event.pin not in self.pins for event in self.events):
            raise ValueError("firmware event references an unknown pin")
        return self
