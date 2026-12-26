"""Currents, voltages and fields of a simulated run on the real copper of its board. See docs/fields.md."""

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from .options import Options, Room

if TYPE_CHECKING:
    from tracecad.sim.placement import Placed
    from tracecad.sim.record import Record

    from .dataset import FieldSet

METHOD = "fields-8"  # Changes whenever the same run would give other values.

__all__ = ["METHOD", "Options", "Room", "calculate"]


def calculate(design: dict, board: Path, record: "Record", placed: "tuple[Placed, ...]", options: Options,
              progress: Callable[[str, float], None], room: Room) -> "FieldSet":
    """Everything the field view shows for one recorded run on a filled board. ValueError is a refusal with its reason.

    The matrix library must run on one thread, which only the environment of the process can tell it."""
    from .engine import (
        calculate as run,  # Loads scipy and shapely, which the web process does without.
    )

    return run(design, board, record, placed, options, progress, room)
