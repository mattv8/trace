"""One run of a bench that leaves its plot with all currents, and the record read from it."""

import json
import math
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from tracecad.sim import record as records
from tracecad.sim import service
from tracecad.sim.allowance import Reached
from tracecad.sim.backends import recording


@dataclass(frozen=True)
class _Unlimited:
    directory: Path
    memory_bytes: int = 1 << 32
    max_seconds: float = math.inf

    def tick(self, _reached: Reached | None, _can_pause: bool) -> bool:
        return True


def plot(design: dict, settings: dict, folder: Path) -> tuple[Path, dict]:
    """The plot that one Lab run leaves, and the proof that belongs to it. ValueError if there is none."""
    report = service.run(design, settings, _Unlimited(folder), record=True)
    if report["status"] != "simulated":
        raise ValueError(report["limitations"][0])
    proof = json.loads((folder / "record.json").read_text())
    if "missing" in proof:
        raise ValueError(proof["missing"])
    return folder / "record.raw", proof


def record(design: dict, settings: dict) -> records.Record:
    with tempfile.TemporaryDirectory(prefix="trace-recorded-") as folder:
        return records.read(design, settings, *plot(design, settings, Path(folder)))


def table_of(path: Path) -> np.ndarray:
    """All numbers of a plot, a row for each sample."""
    return np.vstack(list(recording.Plot.open(path).tables()))


def repeated(path: Path, proof: dict, times: int) -> tuple[Path, dict]:
    """A long run made of a short one: the same samples again and again, on an axis that goes on."""
    plot, table = recording.Plot.open(path), table_of(path)
    longer = np.tile(table, (times, 1))
    length = table[-1, 0] - table[0, 0] + table[1, 0] - table[0, 0]
    longer[:, 0] += np.repeat(np.arange(times), plot.rows) * length
    rows = len(longer)
    path.write_bytes(plot.header_for(rows) + longer.tobytes())
    return path, {**proof, "rows": rows}
