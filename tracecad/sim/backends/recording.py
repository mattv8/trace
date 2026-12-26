"""The binary plot that a run leaves with many vectors and every sample, however long it is."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

PIECE_BYTES = 1 << 20
_HEADER_BYTES, _MOST_HEADER_BYTES = 1 << 16, 1 << 24  # Read at once, and more than any list of vectors takes.
_DATA = b"Binary:\n"


@dataclass(frozen=True)
class Plot:
    """One complete binary plot of the solver in a file, read in pieces so that its length does not matter."""

    path: Path
    header: bytes  # Up to the first number.
    names: tuple[str, ...]  # What each column was asked for as.
    rows: int
    kind: np.dtype

    @classmethod
    def open(cls, path: Path) -> "Plot":
        """ValueError if the file is no plot, or not as long as it says."""
        try:
            with path.open("rb") as handle:
                start = b""
                while _DATA not in start and len(start) < _MOST_HEADER_BYTES and (more := handle.read(_HEADER_BYTES)):
                    start += more
                start, found, _ = start.partition(_DATA)
            fields, _, listed = start.decode("ascii").partition("Variables:\n")
            metadata = dict(line.split(":", 1) for line in fields.splitlines() if ":" in line)
            names = tuple(_asked_for(line.split()[1]) for line in listed.splitlines() if line.strip())
            kind = {"real": np.dtype("<f8"), "complex": np.dtype("<c16")}[metadata["Flags"].split()[0]]
            rows = int(metadata["No. Points"])
            expected = len(start + found) + rows * len(names) * kind.itemsize
            if not found or rows < 1 or not len(set(names)) == len(names) == int(metadata["No. Variables"]) or path.stat().st_size != expected:
                raise ValueError
        except (OSError, ValueError, KeyError, IndexError):
            raise ValueError("The record of all currents is incomplete.") from None
        return cls(path, start + found, names, rows, kind)

    @property
    def row_bytes(self) -> int:
        return len(self.names) * self.kind.itemsize

    def header_for(self, rows: int) -> bytes:
        """The header of a plot with the same columns and so many rows."""
        return re.sub(rb"(No\. Points: *)\d+", rb"\g<1>%d" % rows, self.header, count=1)

    def tables(self, overlap: int = 0) -> Iterator[np.ndarray]:
        """The numbers in order, as rows by columns. Each table begins with the last rows of the one before, if some are to overlap."""
        rows = max(2, PIECE_BYTES // self.row_bytes)
        with self.path.open("rb") as handle:
            for first in range(0, max(self.rows - overlap, 1), rows - overlap):
                handle.seek(len(self.header) + first * self.row_bytes)
                count = min(rows, self.rows - first)
                numbers = np.fromfile(handle, self.kind, count * len(self.names))
                if len(numbers) != count * len(self.names):
                    raise ValueError("The record of all currents is incomplete.")
                yield numbers.reshape(count, -1)

    def pieces(self) -> Iterator[dict[str, np.ndarray]]:
        """Some rows of every column by its name, and of the axis as `axis`. An operating point has none: its first vector stands there."""
        for table in self.tables():
            columns = np.ascontiguousarray(table.T)
            refuse_no_number(columns[0], columns[1:])
            yield {**dict(zip(self.names, columns, strict=True)), "axis": columns[0]}


def refuse_no_number(axis: np.ndarray, values: np.ndarray) -> None:
    # The solver does not always set the imaginary part of a frequency.
    if not (np.all(np.isfinite(axis.real)) and np.all(np.isfinite(values))):
        raise ValueError("The record of all currents has a value that is no number.")


def _asked_for(name: str) -> str:
    """The solver writes the current `@r1[i]` as `i(@r1[i])`."""
    return re.sub(r"^i\((@.*)\)$", r"\1", name.lower())


def as_text(column: np.ndarray) -> list:
    """The numbers of a column as the report has them: the text form of a plot keeps 16 digits, one less than a number may need."""
    if np.iscomplexobj(column):
        return [complex(real, imaginary) for real, imaginary in zip(as_text(column.real), as_text(column.imag), strict=True)]
    return [float(f"{value:.15e}") for value in column.tolist()]
