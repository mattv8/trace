"""The rows that a solver left in a file, one binary number after the other."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Plot:
    path: str
    names: list[str]
    is_complex: bool
    rows: int
