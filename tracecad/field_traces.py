"""Full-resolution traces of one Lab run in one file, each readable without the others."""

import json
import struct
import zlib
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .sim.record import Record

MAGIC = b"TRCT"
PREFIX = struct.Struct("<4sII")  # magic, version, header length
VERSION = 2
FASTEST = 1


def write(path: Path, key: str, record: "Record", entries: list[dict], moments: list[dict]) -> None:
    """Store the values of every entry: the voltage (v:) of a pad or its current from the board into the part (i:).

    Only a reader that names the same key gets them back."""
    import numpy as np

    complex_values = record.analysis == "ac"
    blocks, places, shared, position = [], {}, {}, 0

    def add(values, kind: str) -> list[int]:
        nonlocal position
        block = zlib.compress(np.asarray(values, dtype=kind).tobytes(), FASTEST)
        blocks.append(block)
        position += len(block)
        return [position - len(block), len(block)]

    axis = add(record.x, "<f8")
    kind = "<c8" if complex_values else "<f4"
    for entry in entries:
        values = record.trace(entry)
        if entry["unit"] != "V":
            places[entry["id"]] = add(values, kind)
            continue
        # Most pads share the voltage of their net. Keeping the array keeps its id from being given to another one.
        if id(values) not in shared:
            shared[id(values)] = values, add(values, kind)
        places[entry["id"]] = shared[id(values)][1]
    shape = {"points": len(record.x), "complex": complex_values}
    listed = {"traces": [{**entry, **shape} for entry in entries], "moments": moments}
    header = json.dumps({"key": key, "axis": axis, "places": places, "listing": listed}, allow_nan=False).encode()
    with path.open("wb") as handle:
        handle.write(PREFIX.pack(MAGIC, VERSION, len(header)))
        handle.write(header)
        handle.writelines(blocks)


def _header(handle, key: str) -> tuple[dict, int]:
    magic, version, length = PREFIX.unpack(handle.read(PREFIX.size))
    if magic != MAGIC or version != VERSION:
        raise FileNotFoundError("traces of another version")
    header = json.loads(handle.read(length))
    if header["key"] != key:
        raise FileNotFoundError("traces of another request or method")
    return header, PREFIX.size + length


def listing(path: Path, key: str) -> dict:
    with path.open("rb") as handle:
        return _header(handle, key)[0]["listing"]


def read(path: Path, key: str, trace: str) -> bytes:
    """The axis as f8, then the values as f4; real and imaginary parts alternate in an ac trace."""
    with path.open("rb") as handle:
        header, start = _header(handle, key)
        if trace not in header["places"]:
            raise FileNotFoundError(trace)
        parts = []
        for offset, size in (header["axis"], header["places"][trace]):
            handle.seek(start + offset)
            parts.append(zlib.decompress(handle.read(size)))
    return b"".join(parts)
