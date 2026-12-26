"""The data set of docs/fields.md: a JSON header with accessors, then little-endian arrays."""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

MAGIC, VERSION = b"TRCF", 1
_WHOLE = 32767


@dataclass
class Arrays:
    """Arrays behind the header. An accessor's offset counts from the first byte after the header."""

    chunks: list[bytes] = field(default_factory=list)
    size: int = 0

    def add(self, values: np.ndarray, kind: str, scale: float | list[float] | None = None) -> dict:
        data = np.ascontiguousarray(values, dtype=f"<{kind}").tobytes()
        accessor = {"offset": self.size, "type": kind, "shape": list(np.shape(values))}
        if scale is not None:
            accessor["scale"] = scale
        padded = data + bytes(-len(data) % 4)
        self.chunks.append(padded)
        self.size += len(padded)
        return accessor

    def patterns(self, values: np.ndarray) -> dict:
        """Whole numbers of 16 bits with one scale per pattern, the first index."""
        most = np.abs(values).max(axis=tuple(range(1, values.ndim)), initial=0.0)
        # Rounded up to seven digits: a long board has thousands of these in its header.
        scale = np.array([float(f"{value * (1 + 1e-6) / _WHOLE:.7g}") if value > 0 else 1.0 for value in most.tolist()])
        return self.add(np.rint(values / scale.reshape(-1, *[1] * (values.ndim - 1))), "i2", scale.tolist())

    def places(self, points: np.ndarray) -> dict:
        """Positions in mm, to 1 / 65535 of the largest where none is negative."""
        step = _place_step(points)
        return self.add(np.rint(points / step), "u2", step) if step else self.add(points, "f4")

    def indices(self, values: np.ndarray) -> dict:
        return self.add(values, "u2" if values.max(initial=0) < 65536 else "u4")


def as_stored(points: np.ndarray) -> np.ndarray:
    """Positions as a reader of `Arrays.places` gets them."""
    step = _place_step(points)
    return np.rint(points / step) * step if step else points.astype(np.float32).astype(float)


def _place_step(points: np.ndarray) -> float | None:
    most = float(points.max(initial=0.0))
    return most / 65535 if most > 0 and points.min() >= 0 else None


@dataclass(frozen=True)
class FieldSet:
    """The calculated fields of one run. `summary` is the part for people and agents, without the pictures."""

    header: Mapping
    arrays: Sequence[bytes]
    summary: dict

    def write(self, path: Path, *, result: str = "", revision: str = "") -> None:
        header = json.dumps({**self.header, "result": result, "revision": revision}, allow_nan=False, separators=(",", ":"), ensure_ascii=False).encode()
        header += b" " * (-len(header) % 4)
        with path.open("wb") as file:
            file.write(MAGIC + VERSION.to_bytes(4, "little") + len(header).to_bytes(4, "little") + header)
            file.writelines(self.arrays)


def read(data: bytes) -> tuple[dict, Callable[[Mapping], np.ndarray]]:
    """The header, and a function that gives the scaled values of an accessor."""
    if data[:4] != MAGIC or int.from_bytes(data[4:8], "little") != VERSION:
        raise ValueError("not a field data set of version 1")
    end = 12 + int.from_bytes(data[8:12], "little")
    header, body = json.loads(data[12:end]), data[end:]

    def values(accessor: Mapping) -> np.ndarray:
        shape = accessor["shape"]
        raw = np.frombuffer(body, f"<{accessor['type']}", int(np.prod(shape)), accessor["offset"]).reshape(shape)
        scale = np.asarray(accessor.get("scale", 1.0))
        return raw * scale.reshape(-1, *[1] * (raw.ndim - 1)) if scale.ndim else raw * scale
    return header, values
