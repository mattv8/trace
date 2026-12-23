"""Shared strict types for the simulation input contracts."""

from itertools import pairwise
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

Identifier = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")]
Name = Annotated[str, Field(min_length=1, max_length=128)]
Number = FiniteFloat
Positive = Annotated[FiniteFloat, Field(gt=0)]
Nonnegative = Annotated[FiniteFloat, Field(ge=0)]
Pair = Annotated[list[Number], Field(min_length=2, max_length=2)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class PinRef(Contract):
    """One component pad, for attaching a bench item after the interconnect to that pad."""

    ref: Name
    pad: Name


def increasing(points: list[list[float]]) -> bool:
    """Whether the first value of each pair strictly increases."""
    return all(earlier[0] < later[0] for earlier, later in pairwise(points))
