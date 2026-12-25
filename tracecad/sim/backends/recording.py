"""A second run of a circuit that keeps every sample of many vectors, in binary and within limits of its own."""

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

from . import ngspice

MAX_BYTES = 256 * 1024 * 1024
MAX_VECTORS = 4096
MAX_SECONDS = 60
_VECTOR = re.compile(r"[iv]\([a-z0-9_]+\)|@[a-z0-9_]+\[[a-z]+\]")
_LIMITED_EXEC = (
    "import os,resource,sys;"
    "size,seconds=map(int,sys.argv[1:3]);"
    # One byte more than allowed tells a file that was cut here from a complete one.
    "resource.setrlimit(resource.RLIMIT_FSIZE,(size+1,size+1));"
    "resource.setrlimit(resource.RLIMIT_CPU,(seconds,seconds+1));"
    "os.execv(sys.argv[3],sys.argv[3:])"
)


def record(compiled: dict, bench: dict, extra: list[str]) -> tuple[dict, dict[str, np.ndarray]]:
    """The wave of `ngspice.run` once more, and every sample of these further vectors by their names.

    The circuit is the same, only the list of saved vectors is longer. That does not change what the solver does.
    `ngspice.run` has to accept the circuit first, because the checks of the deck and of the ranges are not repeated.
    ValueError names the limit that ended the run.
    """
    if compiled["private"]:
        raise ValueError("Imported models run in an isolated solver, which records no currents of parts.")
    watched = [] if bench["analysis"] == "ac" else [guard["vector"] for guard in compiled.get("guards", [])]
    probed = [vector.lower() for vector in dict.fromkeys(compiled["vectors"])]
    saved = list(dict.fromkeys([*probed, *watched, *extra]))
    if len(saved) > MAX_VECTORS or any(not _VECTOR.fullmatch(vector) for vector in extra):
        raise ValueError(f"A record holds at most {MAX_VECTORS} plain vectors.")
    executable = shutil.which("ngspice")
    if not executable:
        raise ValueError("ngspice is unavailable")
    raw = _execute(executable, f"{compiled['deck']}\n.save {' '.join(saved)}\n.end\n")
    try:
        columns = _parse_binary(raw, saved)
    except (ValueError, KeyError, IndexError):
        raise ValueError("The solver left no complete record of all currents.") from None
    rows = [list(row) for row in zip(*(_as_text(columns[name]) for name in ("axis", *probed)), strict=True)]
    parsed = {"variables": ["axis", *probed], "values": rows, "complex": np.iscomplexobj(columns["axis"])}
    return ngspice._wave(parsed, compiled, bench, ngspice._version(executable)), columns


def _execute(executable: str, deck: str) -> bytes:
    with tempfile.TemporaryDirectory(prefix="tracecad-record-") as directory:
        circuit, diagnostic, result = (Path(directory) / name for name in ("circuit.cir", "diagnostic", "result.raw"))
        circuit.write_text(deck, encoding="ascii")
        # The clock ends the run. The kernel's limit is for a solver that nobody is left to end.
        limits = [str(MAX_BYTES), str(MAX_SECONDS + 1)]
        command = [sys.executable, "-I", "-S", "-c", _LIMITED_EXEC, *limits, executable, "-n", "-b", "-r", result.name, circuit.name]
        try:
            with diagnostic.open("wb") as printed:
                code = subprocess.run(command, cwd=directory, stdin=subprocess.DEVNULL, stdout=printed, stderr=subprocess.STDOUT, check=False,
                                      timeout=MAX_SECONDS, env={"PATH": os.defpath, "HOME": directory, "LC_ALL": "C"}).returncode
        except subprocess.TimeoutExpired:
            code = -signal.SIGXCPU
        if result.exists() and result.stat().st_size > MAX_BYTES:
            raise ValueError(f"The record of all currents is larger than its limit of {MAX_BYTES >> 20} MiB.")
        if code == -signal.SIGXCPU:
            raise ValueError(f"The record of all currents took longer than its limit of {MAX_SECONDS} s.")
        if code or ngspice.FAILURE_DIAGNOSTIC.search(diagnostic.read_bytes()) or not result.exists():
            raise ValueError("The solver failed while it recorded all currents.")
        return result.read_bytes()


def _as_text(column: np.ndarray) -> list:
    """The numbers of a column as `run` reads them: the text form of a plot keeps 16 digits, one less than a number may need."""
    if np.iscomplexobj(column):
        return [complex(real, imaginary) for real, imaginary in zip(_as_text(column.real), _as_text(column.imag), strict=True)]
    return [float(f"{value:.15e}") for value in column.tolist()]


def _parse_binary(raw: bytes, saved: list[str]) -> dict[str, np.ndarray]:
    """Every column of one complete binary plot by the name it was asked for, and its axis as `axis`."""
    header, found, data = raw.partition(b"Binary:\n")
    if not found:
        raise ValueError
    fields, _, listed = header.decode("ascii").partition("Variables:\n")
    metadata = dict(line.split(":", 1) for line in fields.splitlines() if ":" in line)
    count, points = int(metadata["No. Variables"]), int(metadata["No. Points"])
    names = [line.split()[1].lower() for line in listed.splitlines() if line.strip()]
    kind = {"real": np.dtype("<f8"), "complex": np.dtype("<c16")}[metadata["Flags"].split()[0]]
    if len(names) != count or not 1 <= points <= ngspice.MAX_POINTS or len(data) != count * points * kind.itemsize:
        raise ValueError
    table = np.frombuffer(data, kind).reshape(points, count)
    if not np.all(np.isfinite(table)):
        raise ValueError
    # An operating point has no axis, so its first vector stands there, as in the text form.
    columns = {re.sub(r"^i\((@.*)\)$", r"\1", name): table[:, index] for index, name in enumerate(names)}
    if not columns.keys() >= set(saved):
        raise ValueError
    return {**columns, "axis": table[:, 0]}
