"""Record types for sourced limits and explicit assumptions."""

from typing import NamedTuple


class Limit(NamedTuple):
    min: float | None
    typ: float | None
    max: float | None
    unit: str
    source: str


class Assumption(NamedTuple):
    low: float
    nominal: float
    high: float
    unit: str
    rationale: str
