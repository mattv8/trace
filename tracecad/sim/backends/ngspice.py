"""Bounded batch execution and strict reading of ngspice ASCII raw files."""

import io
import math
import os
import re
import secrets
import selectors
import shutil
import subprocess
import sys
import tempfile
import time
from array import array
from collections.abc import Container, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from functools import partial
from itertools import pairwise
from pathlib import Path
from threading import Lock

from ..allowance import Broken, interrupt_check
from . import pipe

MAX_RAW_BYTES = 16 * 1024 * 1024
MAX_DIAGNOSTIC_BYTES = 1024 * 1024
MAX_POINTS = 100_000
MAX_PROBES = 128  # As the contract. What the range checks record comes on top.
TIMEOUT_SECONDS = 20
MAX_TIMEOUT_SECONDS = 120
VECTOR = re.compile(r"^[a-zA-Z][a-zA-Z0-9_#().,+-]*$")
_OF_A_PART = re.compile(r"@[a-z0-9_]+\[[a-z]+\]")  # Such as the current of a resistor, for a record.
RAW_VERSION = re.compile(rb"(?im)^Command:\s*ngspice[-\s]+(\d+(?:\.\d+)*)")
TIMESTEP_DIAGNOSTIC = re.compile(rb"(?i:\btimestep too small\b)")
FAILURE_DIAGNOSTIC = re.compile(
    rb"(?im)^\s*(?:fatal|error)|"
    rb"singular\s+matrix|(?:convergence|converging)[^\r\n]*fail|"
    rb"fail(?:ed|ure)?[^\r\n]*converg|no\s+convergence|"
    rb"(?:gmin|source|dynamic)[^\r\n]*stepping[^\r\n]*fail|" + TIMESTEP_DIAGNOSTIC.pattern
)
# The steppings are ways to an operating point. One that failed refuses the run, even if the next one got there, so it
# stays the reason if the run also dies later.
START_DIAGNOSTIC = re.compile(rb"(?i)operating point could not be simulated|finding the operating point|initial timepoint|"
                              rb"(?:gmin|source|dynamic)[^\r\n]*stepping[^\r\n]*fail")
PATTERNS = {"failure": FAILURE_DIAGNOSTIC.pattern.decode("ascii"), "start": START_DIAGNOSTIC.pattern.decode("ascii"),
            "timestep": TIMESTEP_DIAGNOSTIC.pattern.decode("ascii")}
UNSAFE_NATIVE_LINE = re.compile(r"(?i)^\s*(?:\+|a\S*(?:\s|$)|\.(?:control|endc|inc|include|lib)\b)")
COMPILER_TITLE = "Trace electrical analysis"
LIMITED_EXEC = (
    "import os,resource,sys;"
    # One byte more than a plot may have tells a plot that was cut here from a complete one.
    f"resource.setrlimit(resource.RLIMIT_FSIZE,({MAX_RAW_BYTES + 1},{MAX_RAW_BYTES + 1}));"
    "cpu=int(sys.argv[1]);"
    "resource.setrlimit(resource.RLIMIT_CPU,(cpu,cpu+1));"
    "os.execv(sys.argv[2],sys.argv[2:])"
)


def _timeout_bounds(timeout_s: float | None) -> tuple[float, int]:
    """Validated (wall_s, cpu_s) limits for one solver invocation."""
    limit = TIMEOUT_SECONDS if timeout_s is None else timeout_s
    if (
        isinstance(limit, bool)
        or not isinstance(limit, (int, float))
        or not math.isfinite(limit)
        or not 0 < limit <= MAX_TIMEOUT_SECONDS
    ):
        raise ValueError("Invalid simulation time limit")
    return float(limit), max(1, math.ceil(limit))


class NoSettledState(ValueError):
    """No operating point that counts. The text is ours, because the solver's own can quote a private model."""

    def __init__(self) -> None:
        super().__init__("OPERATING_POINT: the solver finds no settled state to start from, or only after other attempts failed, "
                         "which does not count. Mostly a supply cannot carry its load without falling below a threshold. In a "
                         "transient, declare the voltage of that supply's output with initial_v, for example 0 V, to see how it behaves")


class TimestepTooSmall(ValueError):
    """A sanitized explanation of an explicit transient convergence failure."""

    def __init__(self, detail: dict | None = None) -> None:
        detail = detail or {}
        self.time_s = detail.get("time_s")
        self.node = detail.get("node")
        super().__init__("CONVERGENCE: Timestep too small; the transient simulation could not converge")


def _failure(*diagnostics: bytes) -> ValueError:
    """Why a failed run failed, as far as the user can act on it."""
    if any(START_DIAGNOSTIC.search(text) for text in diagnostics):
        return NoSettledState()
    if any(TIMESTEP_DIAGNOSTIC.search(text) for text in diagnostics):
        detail = next((found for text in diagnostics if (found := pipe.timestep_detail(text))), {})
        return TimestepTooSmall(detail)
    return ValueError()


def refuse_failed(code: int, found: Container[str], text: str, detail: dict | None = None) -> None:
    """Refuse a run with an allowance by its exit code and the names of the `PATTERNS` in its messages."""
    if "failure" not in found and is_ended_by_signal(code):
        raise Broken(f"The solver was ended from outside with {code}")
    if code or "failure" in found:
        if "start" in found:
            raise NoSettledState
        raise TimestepTooSmall(detail) if "timestep" in found else ValueError(text)


def is_ended_by_signal(code: int) -> bool:
    """As Python says it, or as the shell in a container does."""
    return code < 0 or code > 128


def _parse_raw(raw: bytes, vectors: int = MAX_PROBES, *, raw_limit: int | None = None) -> dict:
    """Read one complete real or complex ASCII raw plot of at most so many vectors and an axis, without trusting its counts."""
    if len(raw) > (MAX_RAW_BYTES if raw_limit is None else raw_limit):
        raise ValueError("Simulation output exceeds the size limit")
    try:
        text = raw.decode("ascii")
        header, data = text.split("Values:\n", 1)
        fields, variables = header.split("Variables:\n", 1)
        metadata = dict(line.split(":", 1) for line in fields.splitlines() if ":" in line)
        count = int(metadata["No. Variables"])
        points = int(metadata["No. Points"])
        flags = metadata["Flags"].strip().split()
        if flags not in (["real"], ["complex"]) or not 1 <= count <= vectors + 1:
            raise ValueError
        if not 1 <= points <= MAX_POINTS:
            raise ValueError
        entries = [line.split() for line in variables.splitlines() if line.strip()]
        if len(entries) != count or any(int(row[0]) != i or len(row) < 3 for i, row in enumerate(entries)):
            raise ValueError
        names = [row[1].lower() for row in entries]
        if len(set(names)) != len(names):
            raise ValueError
        lines = [line for line in data.splitlines() if line and not line.isspace()]
        if len(lines) != count * points:
            raise ValueError
        is_complex = flags == ["complex"]
        values = []
        for point in range(points):
            start = point * count
            tokens = lines[start:start + count]
            index, tokens[0] = tokens[0].split()
            if int(index) != point:
                raise ValueError
            if is_complex:
                row = []
                for token in tokens:
                    real, _, imaginary = token.strip().partition(",")
                    # The pair must be one field; float alone would allow spaces next to the comma.
                    if real[-1].isspace() or imaginary[0].isspace():
                        raise ValueError
                    value = complex(float(real), float(imaginary))
                    if not math.isfinite(value.real) or not math.isfinite(value.imag):
                        raise ValueError
                    row.append(value)
            else:
                # Strip the same whitespace as split; float rejects extra fields on a line.
                row = [float(token.strip()) for token in tokens]
                if not all(map(math.isfinite, row)):
                    raise ValueError
            values.append(row)
        return {"variables": names, "values": values, "complex": is_complex}
    except (ValueError, KeyError, IndexError, UnicodeError, OverflowError):
        raise ValueError("Invalid or incomplete simulation output") from None


def _check_sensed_budget(raw: bytes, extra: Sequence[str]) -> None:
    """Keep the original plot budget independent of optional sense columns."""
    header, _, data = raw.partition(b"Values:\n")
    _, _, variables = header.partition(b"Variables:\n")
    requested = {name.lower().encode("ascii") for name in extra}
    sizes = {}
    count = 0
    for line in io.BytesIO(variables):
        parts = line.split()
        if parts:
            if parts[1].lower() in requested:
                sizes[count] = len(line)
            count += 1
    row = 0
    for line in io.BytesIO(data):
        if not line.strip():
            continue
        column = row % count
        if column in sizes:
            sizes[column] += len(line)
        row += 1
    if any(size > MAX_POINTS * 32 for size in sizes.values()) or len(raw) - sum(sizes.values()) > MAX_RAW_BYTES:
        raise ValueError("Simulation output exceeds the size limit")


def _solver_identity(executable: str) -> tuple[str, int, int, int, int, int]:
    try:
        info = os.stat(executable)
    except OSError:
        raise ValueError("Unable to determine ngspice version") from None
    return executable, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


_VERSION_CACHES = {}


def _version(executable: str) -> str:
    # Concurrent first callers share a lock. A fork must inherit neither answers nor a held lock.
    lock, versions = _VERSION_CACHES.setdefault(os.getpid(), (Lock(), {}))
    with lock:
        identity = _solver_identity(executable)
        if identity not in versions:
            version = _probe_version(executable)
            if _solver_identity(executable) != identity:
                raise ValueError("ngspice changed during version detection")
            versions[identity] = version
        return versions[identity]


@dataclass(frozen=True)
class Solver:
    """One installed ngspice."""

    executable: str
    version: str

    def check_stamp(self, header: bytes) -> None:
        """A symlink can be switched back before the final look at the file. Check the solver's own stamp when present."""
        stamp = RAW_VERSION.search(header)
        if stamp and stamp[1].decode("ascii") != self.version:
            raise ValueError("ngspice changed during simulation")


def _probe_version(executable: str) -> str:
    try:
        result = subprocess.run(
            [executable, "-n", "--version"], capture_output=True, timeout=30, check=True
        )
        output = result.stdout[:4096].decode("utf-8", "replace")
        match = re.search(r"ngspice[-\s]+(\d+(?:\.\d+)*)", output, re.IGNORECASE)
        if not match:
            raise ValueError
        return match.group(1)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ValueError("Unable to determine ngspice version") from None


def _run_limited(command, *, timeout, **options):
    check = interrupt_check.get()
    if check is None:
        return subprocess.run(command, check=False, timeout=timeout, **options).returncode
    deadline = time.monotonic() + timeout
    with subprocess.Popen(command, **options) as process:
        try:
            while True:
                check()
                try:
                    return process.wait(timeout=min(0.1, max(0, deadline - time.monotonic())))
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise
        finally:
            if process.poll() is None:
                process.kill()


def _execute(executable: str, deck: str, timeout_s: float | None = None, *, raw_limit: int | None = None) -> bytes:
    wall_s, cpu_s = _timeout_bounds(timeout_s)
    limited_exec = (LIMITED_EXEC if raw_limit is None else
                    LIMITED_EXEC.replace(str(MAX_RAW_BYTES + 1), str(raw_limit + 1)))
    try:
        with tempfile.TemporaryDirectory(prefix="tracecad-spice-") as directory:
            path = Path(directory)
            (path / "circuit.cir").write_text(deck, encoding="ascii")
            try:
                with (path / "diagnostic").open("wb") as diagnostic:
                    stopped = _run_limited(
                        [sys.executable, "-I", "-S", "-c", limited_exec, str(cpu_s),
                         executable, "-n", "-b", "-r", "result.raw", "circuit.cir"],
                        cwd=directory,
                        stdin=subprocess.DEVNULL,
                        stdout=diagnostic,
                        stderr=subprocess.STDOUT,
                        timeout=wall_s,
                        env={"PATH": os.defpath, "HOME": directory, "LC_ALL": "C"},
                    ) != 0
            except subprocess.TimeoutExpired:
                stopped = True
            if (path / "diagnostic").stat().st_size > MAX_DIAGNOSTIC_BYTES:
                raise ValueError
            printed = (path / "diagnostic").read_bytes()
            if stopped or FAILURE_DIAGNOSTIC.search(printed):
                raise _failure(printed)
            return (path / "result.raw").read_bytes()
    except (NoSettledState, TimestepTooSmall):
        raise
    except (OSError, UnicodeError, subprocess.SubprocessError, ValueError):
        raise ValueError("Simulation failed or exceeded its limits") from None


def _container_io(command: list[str], deck: bytes, name: str, timeout_s: float | None = None, *,
                  raw_limit: int | None = None) -> tuple[bytes, bytes]:
    wall_s, _ = _timeout_bounds(timeout_s)
    raw_limit = MAX_RAW_BYTES if raw_limit is None else raw_limit
    process = None
    completed = False
    stdout, stderr = bytearray(), bytearray()
    try:
        process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        position = 0
        deadline = time.monotonic() + wall_s
        with selectors.DefaultSelector() as selector:
            for stream in (process.stdin, process.stdout, process.stderr):
                os.set_blocking(stream.fileno(), False)
            selector.register(process.stdin, selectors.EVENT_WRITE)
            selector.register(process.stdout, selectors.EVENT_READ)
            selector.register(process.stderr, selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                for key, _ in selector.select(remaining):
                    stream = key.fileobj
                    if stream is process.stdin:
                        position += os.write(stream.fileno(), deck[position:position + 65536])
                        if position == len(deck):
                            selector.unregister(stream)
                            stream.close()
                    else:
                        chunk = os.read(stream.fileno(), 65536)
                        if not chunk:
                            selector.unregister(stream)
                            stream.close()
                            continue
                        target = stdout if stream is process.stdout else stderr
                        target.extend(chunk)
                        limit = raw_limit + MAX_DIAGNOSTIC_BYTES if target is stdout else MAX_DIAGNOSTIC_BYTES
                        if len(target) > limit:
                            raise ValueError
        if process.wait(timeout=max(0.01, deadline - time.monotonic())):
            raise _failure(bytes(stdout), bytes(stderr))
        completed = True
        return bytes(stdout), bytes(stderr)
    except (TimeoutError, subprocess.TimeoutExpired):
        if any(START_DIAGNOSTIC.search(text) for text in (stdout, stderr)):
            raise NoSettledState from None
        if any(TIMESTEP_DIAGNOSTIC.search(text) for text in (stdout, stderr)):
            raise _failure(bytes(stdout), bytes(stderr)) from None
        raise
    finally:
        if not completed:
            if process is not None:
                process.kill()
                process.wait()
            remove_container(command[0], name)


def remove_container(docker: str, name: str) -> None:
    with suppress(OSError, subprocess.SubprocessError):
        subprocess.run([docker, "rm", "-f", name], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5, check=False)


def _container_raw(output: bytes, stderr: bytes, vectors: int = MAX_PROBES) -> tuple[bytes, str]:
    lines = output.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if line.startswith(b"Title: ")), None)
    if start is None:
        raise ValueError
    marker = next((i for i in range(start, len(lines)) if lines[i].strip() == b"Values:"), None)
    if marker is None:
        raise ValueError
    header = b"".join(lines[start:marker])
    variables = re.search(rb"(?m)^No\. Variables:\s*(\d+)\s*$", header)
    points = re.search(rb"(?m)^No\. Points:\s*(\d+)\s*$", header)
    if not variables or not points:
        raise ValueError
    count, length = int(variables.group(1)), int(points.group(1))
    if not 1 <= count <= vectors + 1 or not 1 <= length <= MAX_POINTS:
        raise ValueError
    end = marker + 1
    remaining = count * length
    while remaining and end < len(lines):
        if lines[end].strip():
            remaining -= 1
        end += 1
    if remaining:
        raise ValueError
    diagnostic = b"".join(lines[:start] + lines[end:]) + stderr
    version = RAW_VERSION.search(header)
    if not version:
        version = re.search(rb"(?im)^ngspice[-\s]+(\d+(?:\.\d+)*) done\s*$", diagnostic)
    if not version:
        raise ValueError
    if len(diagnostic) > MAX_DIAGNOSTIC_BYTES or FAILURE_DIAGNOSTIC.search(diagnostic):
        raise ValueError
    return b"".join(lines[start:end]), version.group(1).decode("ascii")


def _image_without_volumes(docker: str, image: str) -> bool:
    try:
        result = subprocess.run(
            [docker, "image", "inspect", "--format", "{{if .Config.Volumes}}yes{{else}}no{{end}}", image],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=True,
        )
        return result.stdout.strip() == b"no"
    except (OSError, subprocess.SubprocessError):
        return False


def isolated_command(name: str, limits: list[str], program: tuple[str, ...] = ("ngspice", "-n", "-b")) -> list[str]:
    """How to start a solver that shares nothing with this machine. ValueError without an image for it."""
    image = os.environ.get("TRACE_NGSPICE_IMAGE", "")
    docker = shutil.which("docker")
    if (
        not re.fullmatch(r"sha256:[0-9a-f]{64}", image)
        or not docker
        or not _image_without_volumes(docker, image)
    ):
        raise ValueError("Imported models require an isolated solver")
    return [
        docker, "run", "--pull=never", "--rm", "--network=none", "--read-only",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", "65534:65534", "--pids-limit", "16", "--cpus", "1",
        *limits, "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m",
        "--name", name, "--log-driver=none", "-i", "--entrypoint", program[0], image, *program[1:],
    ]


def _execute_private(deck: str, vectors: int, timeout_s: float | None = None, *, raw_limit: int | None = None) -> tuple[bytes, str]:
    wall_s, cpu_s = _timeout_bounds(timeout_s)
    name = "tracecad-ngspice-" + secrets.token_hex(16)
    # The kernel ends the solver at the first limit even if nobody is left to remove the container.
    command = isolated_command(name, ["--ulimit", f"cpu={cpu_s}:{cpu_s + 1}", "--memory", "256m"])
    try:
        data = deck.encode("ascii")
        if not data or len(data) > MAX_RAW_BYTES:
            raise ValueError
        if raw_limit is not None:
            output, stderr = _container_io(command, data, name, timeout_s, raw_limit=raw_limit)
        else:
            output, stderr = (_container_io(command, data, name) if timeout_s is None
                              else _container_io(command, data, name, wall_s))
        try:
            return _container_raw(output, stderr, vectors)
        except ValueError:
            raise _failure(output, stderr) from None
    except (NoSettledState, TimestepTooSmall):
        raise
    except (OSError, UnicodeError, subprocess.SubprocessError, ValueError, TimeoutError):
        raise ValueError("Isolated simulation failed or exceeded its limits") from None


def axis_unit(bench: dict) -> str:
    """The unit of what a bench runs along."""
    analysis = bench["analysis"]
    if analysis == "dc" and any(source.get("id") == bench["sweep"].get("source") and source.get("kind") == "current"
                                for source in bench.get("sources", [])):
        return "A"
    return {"op": "V", "dc": "V", "tran": "s", "ac": "Hz"}[analysis]


def _column(parsed: dict, index: int) -> Sequence:
    """The values of one vector. The plot of a run with an allowance has compact columns instead of rows."""
    if "columns" not in parsed:
        return [row[index] for row in parsed["values"]]
    return parsed["columns"][index].tolist() if parsed["complex"] else parsed["columns"][index]


def _wave(parsed: dict, compiled: dict, bench: dict, version: str) -> dict:
    analysis = bench["analysis"]
    names = parsed["variables"]
    vectors = compiled["vectors"]
    probes = bench.get("probes", [])
    if len(vectors) != len(probes) or not vectors:
        raise ValueError("Simulation vectors do not match probes")
    expected_complex = analysis == "ac"
    if parsed["complex"] != expected_complex:
        raise ValueError("Simulation returned an unexpected data type")
    kept = partial(array, "d") if "columns" in parsed else list
    x = _column(parsed, 0)
    if analysis == "op":
        if len(x) != 1:
            raise ValueError("Incomplete operating point")
        x = [0.0]
    else:
        if expected_complex:
            x = kept(value.real for value in x)
        descending = analysis == "dc" and bench["sweep"]["stop"] < bench["sweep"]["start"]
        if any((b >= a if descending else b <= a) for a, b in pairwise(x)):
            raise ValueError("Invalid simulation axis")
        if analysis == "tran":
            stop = float(bench["duration_s"])
            solver = bench.get("solver") or {}
            step = float(solver.get("max_step_s", bench["step_s"]))
            start = float(solver.get("record_from_s", 0))
            late = x[0] - start
            if late < -max(1e-15, stop * 1e-6) or late > max(1e-15, stop * 1e-6) + (step if start else 0):
                raise ValueError("Incomplete transient")
            if len(x) < 2 or x[-1] < stop * (1 - 1e-6):
                raise ValueError("Incomplete transient")
            if any(b - a > step * (1 + 1e-5) for a, b in pairwise(x)):
                raise ValueError("Incomplete transient")
        elif analysis in ("dc", "ac"):
            sweep = bench["sweep"]
            start, stop = float(sweep["start"]), float(sweep["stop"])
            if len(x) != int(sweep["points"]):
                raise ValueError("Incomplete sweep")
            if not math.isclose(x[0], start, rel_tol=1e-6, abs_tol=1e-12) or not math.isclose(
                x[-1], stop, rel_tol=1e-6, abs_tol=1e-12
            ):
                raise ValueError("Incomplete sweep")
    traces = []
    for vector, probe in zip(vectors, probes, strict=True):
        try:
            index = names.index(vector.lower())
        except ValueError:
            raise ValueError("Simulation omitted a requested vector") from None
        values = _column(parsed, index)
        kind = probe["kind"]
        if analysis == "ac":
            values = kept(math.degrees(math.atan2(value.imag, value.real)) if kind == "phase" else abs(value) for value in values)
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Non-finite simulation output")
        unit = {"voltage": "V", "current": "A", "device_current": "A", "phase": "deg", "power": "W", "logic": ""}.get(kind, "")
        if kind == "device_state":
            unit = compiled["models"][probe["ref"]]["states"][probe["observable"]]
        traces.append({"name": probe["id"], "unit": unit, "values": values})
    return {"axis": axis_unit(bench), "x": x, "traces": traces, "engine": "ngspice", "version": version, "limitations": [], "events": []}


def _check_guards(parsed: dict, checks: list[dict]) -> None:
    """Refuse a solution in which a part left the data that its model was given, with the first such check.

    Each check owns one bit of a recorded sum. A final one counts only at the end of the run.
    """
    ends, sums = {}, {}
    for vector in {check["vector"] for check in checks}:
        values = _column(parsed, parsed["variables"].index(vector))
        ends[vector], sums[vector] = {round(values[-1])}, set(map(round, values))
    for check in checks:
        recorded = (ends if check["final"] else sums)[check["vector"]]
        if any(value >> check["bit"] & 1 for value in recorded):
            raise ValueError(check["message"])


def check_deck(deck: str, saved: list[str], private: bool) -> None:
    """Refuse what did not come from the compiler, before a solver reads it."""
    lines = deck.splitlines()
    if not lines or lines[0] != COMPILER_TITLE:
        raise ValueError("Invalid simulation deck title")
    if not private and any(UNSAFE_NATIVE_LINE.match(line) for line in lines[1:]):
        raise ValueError("Invalid simulation deck")
    if any(not isinstance(v, str) or not (VECTOR.fullmatch(v) or _OF_A_PART.fullmatch(v)) for v in saved):
        raise ValueError("Invalid simulation vectors")


@contextmanager
def native_solver() -> Iterator[Solver]:
    """The installed ngspice, which has to stay the same while the context is open."""
    executable = shutil.which("ngspice")
    if not executable:
        raise ValueError("ngspice is unavailable")
    identity = _solver_identity(executable)
    solver = Solver(executable, _version(executable))
    yield solver
    if _solver_identity(executable) != identity:
        raise ValueError("ngspice changed during simulation")


def _solve(deck: str, saved: list[str], private: bool, timeout_s: float | None = None, *,
           raw_limit: int | None = None, extra: Sequence[str] = ()) -> tuple[dict, str]:
    """The saved vectors of one compiler-generated deck, and the version of the solver."""
    check_deck(deck, saved, private)
    deck += "\n.option filetype=ascii\n.save " + " ".join(saved) + "\n"
    if private:
        private_deck = deck + ".control\nset filetype=ascii\nrun\nwrite /dev/stdout\nquit\n.endc\n.end\n"
        output, version = (_execute_private(private_deck, len(saved), timeout_s) if raw_limit is None
                           else _execute_private(private_deck, len(saved), timeout_s, raw_limit=raw_limit))
    else:
        with native_solver() as solver:
            version = solver.version
            if raw_limit is not None:
                output = _execute(solver.executable, deck + ".end\n", timeout_s, raw_limit=raw_limit)
            else:
                output = (_execute(solver.executable, deck + ".end\n") if timeout_s is None
                          else _execute(solver.executable, deck + ".end\n", timeout_s))
            solver.check_stamp(output[:4096])
    parsed = _parse_raw(output, len(saved), raw_limit=raw_limit)
    if extra:
        _check_sensed_budget(output, extra)
    return parsed, version


def check_request(compiled: dict, bench: dict) -> bool:
    """Whether the circuit needs the isolated solver. Imported models are never run natively."""
    private = compiled.get("private") or any(
        model.get("private") or model.get("kind") == "subckt"
        for model in compiled.get("models", {}).values()
    )
    if private and not re.fullmatch(r"sha256:[0-9a-f]{64}", os.environ.get("TRACE_NGSPICE_IMAGE", "")):
        raise ValueError("Imported models require an isolated solver")
    analysis = bench.get("analysis")
    vectors = compiled.get("vectors", [])
    deck = compiled.get("deck")
    if analysis not in {"op", "dc", "ac", "tran"} or not isinstance(deck, str):
        raise ValueError("Invalid simulation request")
    if not 1 <= len(vectors) <= MAX_PROBES:
        raise ValueError("Invalid simulation vectors")
    return bool(private)


def run(compiled: dict, bench: dict, *, timeout_s: float | None = None) -> dict:
    """Run compiler-generated decks only, within the limits of released evidence."""
    return run_sensed(compiled, bench, timeout_s=timeout_s)[0]


def run_sensed(compiled: dict, bench: dict, *, sensed: Sequence[str] = (),
               timeout_s: float | None = None) -> tuple[dict, dict]:
    """Run a deck and return extra sensed columns separately from its wave."""
    _timeout_bounds(timeout_s)
    private = check_request(compiled, bench)
    analysis, vectors, deck = bench["analysis"], compiled["vectors"], compiled["deck"]
    guards = compiled.get("guards", [])
    watched = list(dict.fromkeys(guard["vector"] for guard in guards))
    try:
        if analysis == "ac" and guards:
            point, _ = (
                _solve(compiled["operating_point"], watched, private)
                if timeout_s is None
                else _solve(compiled["operating_point"], watched, private, timeout_s)
            )
            _check_guards(point, guards)
            guards, watched = [], []
        saved = list(dict.fromkeys([*vectors, *watched, *sensed]))
        original = {v.lower() for v in [*vectors, *watched]}
        extra = list(dict.fromkeys(v.lower() for v in sensed if v.lower() not in original))
        if extra:
            raw_limit = min(4 * MAX_RAW_BYTES, MAX_RAW_BYTES + len(extra) * (MAX_RAW_BYTES // 4))
            parsed, version = _solve(deck, saved, private, timeout_s, raw_limit=raw_limit, extra=extra)
        else:
            parsed, version = _solve(deck, saved, private) if timeout_s is None else _solve(deck, saved, private, timeout_s)
        _check_guards(parsed, guards)
        names = parsed["variables"]
        columns = {v.lower(): _column(parsed, names.index(v.lower())) for v in sensed if v.lower() in names}
        return _wave(parsed, compiled, bench, version), columns
    except (KeyError, TypeError, OverflowError):
        raise ValueError("Invalid simulation request or output") from None
