"""Run the patched ESP32 emulator in a container for a bounded time and report how it ended.

Only `ended` is a complete observation: the emulator exited by itself with status 0 before the
wall-clock limit, was not cancelled, was cleaned up, and printed the exact line
`trace-end-ns reached <N>` for this launch's virtual-time bound. Every other outcome is a failed run.

An open session is not automatically cancelled at interpreter shutdown; forced termination may
prevent removal. A removal timeout means removal is unconfirmed.
"""

import hashlib
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
import unicodedata
from pathlib import Path
from typing import Literal

from pydantic import field_validator, model_validator

from tracecad.engine import Record
from tracecad.esp32 import faults as fault_schedule

_ICOUNT = "shift=3,align=off,sleep=off"
# QEMU reserves up to 1 GiB for translated code and fills it during long or busy runs, more than the emulator's
# containers may use (512 MiB in the stack, 1 GiB in networked runs). When this size is full it starts over.
ACCEL = "tcg,tb-size=128"
_RTC = "base=2026-01-01T00:00:00,clock=vm"
_OUTPUTS = ("tap.txt", "uart.log", "uart.sock", "gdb.sock")
ENVIRONMENT = ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT")
_REMOVE_TIMEOUT_S = 10.0
# The virtual-time limit of one pulse run (the Tier A acceptance). Networked runs have their own bounds in netrun.py.
PULSE_RUN_LIMIT_NS = 60_000_000_000


class Launch(Record):
    workdir: Path
    end_ns: int | None = None
    seed: int = 1
    uart: Literal["log", "socket"] = "log"
    tap: bool = True
    gdb: bool = False
    wall_timeout_s: float = 120.0
    # A fault schedule of one entry (tracecad.esp32.faults.encode), or None for a run with no scheduled action.
    faults: str | None = None

    @field_validator("end_ns", "seed", "wall_timeout_s", mode="before")
    @classmethod
    def _exact_numeric_types(cls, value, info):
        expected = float if info.field_name == "wall_timeout_s" else int
        if value is not None and type(value) is not expected:
            raise ValueError(f"{info.field_name} has invalid type")
        return value

    @field_validator("faults")
    @classmethod
    def _schedule(cls, value):
        if value is not None and not fault_schedule.parse(value):
            raise ValueError("fault schedule is empty")
        return value

    @model_validator(mode="after")
    def _bounds(self):
        if self.faults is not None and self.end_ns is None:
            raise ValueError("a fault schedule needs a virtual-time bound")
        if self.end_ns is None:
            if self.uart != "socket":
                raise ValueError("end_ns is required for log UART")
        elif not 1 <= self.end_ns <= PULSE_RUN_LIMIT_NS:
            raise ValueError("end_ns out of range")
        if not 0 <= self.seed < 2**31:
            raise ValueError("seed out of range")
        if not 1 <= self.wall_timeout_s <= 900:
            raise ValueError("wall timeout out of range")
        return self


class Runtime(Record):
    image: str
    docker: str = "docker"

    @model_validator(mode="after")
    def _validate_runtime(self):
        if not re.fullmatch(r"[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?", self.image, flags=re.ASCII):
            raise ValueError("invalid Docker image")
        if not self.docker.strip() or any(unicodedata.category(char) == "Cc" for char in self.docker):
            raise ValueError("invalid Docker executable")
        return self


class Outcome(Record):
    status: Literal["ended", "exited", "timed-out"]
    exit_code: int | None
    wall_s: float
    stderr_tail: str
    environment: dict
    cleanup_error: str | None = None


_OUTCOME_TYPE = Outcome


def _safe_path(path: str) -> None:
    if not path or any(char in ",:" or unicodedata.category(char) == "Cc" for char in path):
        raise ValueError("invalid path")


def _validated(launch: Launch) -> Path:
    root = Path(os.path.abspath(launch.workdir))
    _safe_path(str(root))
    if launch.workdir.is_symlink() or not root.is_dir():
        raise ValueError("workdir must be a directory, not a symlink")
    for name in ("flash.bin", "efuse.bin"):
        path = root / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f"invalid {name}")
    return root


def arguments(launch: Launch, root: str, *, machine_name: str = "esp32") -> list[str]:
    Launch.model_validate(launch.model_dump())
    _safe_path(root)
    if not root.startswith("/"):
        raise ValueError("root must be absolute")
    root = root.rstrip("/")
    if machine_name not in ("esp32", "esp32c6"):
        raise ValueError("unknown ESP32 machine")
    c6 = machine_name == "esp32c6"
    if c6 and (launch.faults is not None or launch.gdb or launch.uart != "log"):
        raise ValueError("unsupported ESP32-C6 launch options")
    machine = machine_name + (f",trace-end-ns={launch.end_ns}" if launch.end_ns is not None else "")
    if launch.faults is not None:
        machine += f",trace-faults={launch.faults}"
    uart = (f"file:{root}/uart.log" if launch.uart == "log"
            else f"unix:{root}/uart.sock,server=on,wait=off")
    result = [
        "-machine", machine, "-smp", "1" if c6 else "2", "-display", "none", "-monitor", "none",
        "-accel", ACCEL, "-icount", _ICOUNT, "-seed", str(launch.seed), "-rtc", _RTC,
        "-drive", f"file={root}/flash.bin,if=mtd,format=raw",
    ]
    if not c6:
        result.extend(["-drive", f"file={root}/efuse.bin,if=none,format=raw,id=efuse",
                       "-global", "driver=nvram.esp32.efuse,property=drive,value=efuse"])
    result.extend(["-serial", uart])
    if launch.tap:
        result.extend(["-chardev", f"file,id=tap,path={root}/tap.txt",
                       "-global", f"driver={machine_name}.gpio,property=tap,value=tap"])
    result.extend(["-nic", "none"])
    if launch.gdb:
        result.extend(["-gdb", f"unix:{root}/gdb.sock,server=on,wait=off"])
    return result


def container_command(launch: Launch, runtime: Runtime, name: str) -> list[str]:
    launch = Launch.model_validate(launch.model_dump())
    runtime = Runtime.model_validate(runtime.model_dump())
    root = Path(os.path.abspath(launch.workdir))
    _safe_path(str(root))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise ValueError("invalid container name")
    return [runtime.docker, "run", "--pull", "never", "--network", "none",
            "--name", name, "-v", f"{root}:/work", runtime.image,
            "qemu-system-xtensa", *arguments(launch, "/work")]


def _tail(file) -> tuple[bytes, bytes]:
    file.seek(0, os.SEEK_END)
    start = max(0, file.tell() - 65535)
    file.seek(max(0, start - 1))
    data = file.read(65536)
    if start:
        previous, data = data[:1], data[1:]
        if previous != b"\n":
            return data, data.partition(b"\n")[2]
    return data, data


def _remove(docker: str, name: str, environment: dict[str, str]) -> str | None:
    try:
        with tempfile.TemporaryFile() as diagnostics:
            result = subprocess.run(
                [docker, "rm", "-f", name], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=diagnostics, env=environment, timeout=_REMOVE_TIMEOUT_S, check=False,
            )
            if result.returncode:
                detail = _tail(diagnostics)[0].decode("utf-8", errors="replace").strip()
                prefix = f"Docker cleanup failed (exit {result.returncode}): "
                return prefix + detail[-(500 - len(prefix)):]
    except subprocess.TimeoutExpired:
        return "Docker cleanup timeout"
    except BaseException as error:  # noqa: BLE001 - cleanup must report every failure
        return f"Docker cleanup failed: {error}"[:500]
    return None


def _cleanup(process, docker, name, environment, stderr, *, stop):
    errors = []
    code = None
    data = lines = b""
    pending_reap = pending_remove = False
    if stop:
        try:
            process.kill()
        except BaseException as error:  # noqa: BLE001 - remaining cleanup must run
            errors.append(f"kill failed: {str(error)[-55:]}")
    try:
        code = process.wait(timeout=5)
    except BaseException as error:  # noqa: BLE001 - remaining cleanup must run
        pending_reap = True
        errors.append(f"wait failed: {str(error)[-55:]}")
    try:
        removal = _remove(docker, name, environment)
        if removal:
            pending_remove = True
            errors.append(f"Docker cleanup: {removal[-55:]}")
    except BaseException as error:  # noqa: BLE001 - the spool must still be closed
        pending_remove = True
        errors.append(f"removal failed: {str(error)[-55:]}")
    try:
        data, lines = _tail(stderr)
    except BaseException as error:  # noqa: BLE001 - the spool must still be closed
        errors.append(f"stderr read failed: {str(error)[-55:]}")
    try:
        stderr.close()
    except BaseException as error:  # noqa: BLE001 - preserve caller exceptions
        errors.append(f"stderr close failed: {str(error)[-55:]}")
    return code, data, lines, "; ".join(errors)[:500] or None, pending_reap, pending_remove


def _rollback(process, docker, name, environment, stderr):
    try:
        return _cleanup(process, docker, name, environment, stderr, stop=True)[3]
    except BaseException as error:  # noqa: BLE001 - preserve the original startup failure
        return f"cleanup supervisor failure: {type(error).__name__}"


def _build_outcome(**fields):
    return Outcome(**fields)


class Session:
    def __init__(self, launch, root, runtime, process, stderr, name, started, child_env, facts, fallback):
        self._launch, self._runtime, self._process = launch, runtime, process
        self._stderr, self._name, self._started = stderr, name, started
        self._child_env, self._facts = child_env, facts
        self._lock = threading.Lock()
        self._claimed = False
        self._cancel = threading.Event()
        self._done = threading.Event()
        self._outcome = None
        self._fallback = fallback
        self._delivered = False
        self._pending_reap = False
        self._pending_remove = False
        self.uart_socket = root / "uart.sock" if launch.uart == "socket" else None
        self.uart_log = root / "uart.log" if launch.uart == "log" else None
        self.gdb_socket = root / "gdb.sock" if launch.gdb else None
        self.tap = root / "tap.txt" if launch.tap else None
        self._thread = threading.Thread(target=self._supervise, daemon=False)

    def _supervise(self):
        with self._lock:
            if self._claimed:
                return
            self._claimed = True
        stop = True
        code = None
        data = lines = b""
        pending_reap = pending_remove = True
        cleanup_error = None
        candidate = None
        try:
            try:
                deadline = self._started + self._launch.wall_timeout_s
                stop = cancelled = expired = late = False
                observed = None
                while True:
                    cancelled = self._cancel.is_set()
                    observed = self._process.poll()
                    now = time.monotonic()
                    if cancelled:
                        stop = observed is None
                        break
                    if observed is not None:
                        late = now >= deadline
                        break
                    if now >= deadline:
                        observed = self._process.poll()
                        if observed is None:
                            stop = expired = True
                        else:
                            late = True
                        break
                    self._cancel.wait(min(0.02, deadline - now))
            except BaseException:
                stop = True
                raise
            finally:
                code, data, lines, cleanup_error, pending_reap, pending_remove = _cleanup(
                    self._process, self._runtime.docker, self._name, self._child_env, self._stderr, stop=stop,
                )
            marker = f"trace-end-ns reached {self._launch.end_ns}".encode()
            complete = marker in lines.split(b"\n")[:-1]
            status = ("ended" if observed == 0 and code == 0 and not cancelled and not late and not cleanup_error
                      and self._launch.end_ns is not None and complete
                      else "timed-out" if expired and not cleanup_error else "exited")
            candidate = _build_outcome(
                status=status, exit_code=code, wall_s=max(0.0, time.monotonic() - self._started),
                stderr_tail=data.decode("utf-8", errors="replace")[-4000:],
                environment=self._facts, cleanup_error=cleanup_error,
            )
        except BaseException:  # noqa: BLE001, S110 - publish the pre-built failure result
            pass
        finally:
            with self._lock:
                self._pending_reap = pending_reap
                self._pending_remove = pending_remove
                try:
                    if not isinstance(candidate, _OUTCOME_TYPE):
                        candidate = self._fallback
                    if self._cancel.is_set() and candidate.status == "ended":
                        candidate.status = "exited"
                except BaseException:  # noqa: BLE001 - publication must still complete
                    candidate = self._fallback
                self._outcome = candidate
                self._done.set()

    def _request_cancel(self):
        with self._lock:
            if self._outcome is None:
                self._cancel.set()

    def _teardown(self):
        interrupted = None
        while True:
            try:
                self._request_cancel()
                self._done.wait()
                return interrupted
            except BaseException as error:  # noqa: BLE001 - completion is required before returning
                if interrupted is None:
                    interrupted = error

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        interrupted = self._teardown()
        with self._lock:
            outcome = self._outcome
            delivered = self._delivered
        if outcome.cleanup_error:
            if exc is not None:
                exc.add_note(outcome.cleanup_error)
            elif interrupted is not None:
                interrupted.add_note(outcome.cleanup_error)
            elif not delivered:
                raise RuntimeError(outcome.cleanup_error)
        if interrupted is not None:
            if exc is not None:
                exc.add_note(f"Interrupted while waiting: {type(interrupted).__name__}")
            else:
                raise interrupted
        return False

    def wait(self) -> Outcome:
        self._done.wait()
        with self._lock:
            self._delivered = True
            return self._outcome

    def kill(self) -> None:
        interrupted = self._teardown()
        if interrupted is not None:
            raise interrupted

    def cleanup(self) -> str | None:
        self._done.wait()
        with self._lock:
            errors = []
            if self._pending_reap:
                try:
                    self._process.wait(timeout=5)
                    self._pending_reap = False
                except BaseException as error:  # noqa: BLE001 - retry reports failures
                    errors.append(f"wait failed: {str(error)[-55:]}")
            if self._pending_remove:
                removal = _remove(self._runtime.docker, self._name, self._child_env)
                if removal:
                    errors.append(removal)
                else:
                    self._pending_remove = False
            return "; ".join(errors)[:500] or None


def start(launch: Launch, runtime: Runtime) -> Session:
    launch = Launch.model_validate(launch.model_dump())
    runtime = Runtime.model_validate(runtime.model_dump())
    root = _validated(launch)
    name = f"trace-esp32-{secrets.token_hex(8)}"
    command = container_command(launch, runtime, name)
    for output in _OUTPUTS:
        path = root / output
        if path.is_dir() and not path.is_symlink():
            raise ValueError(f"invalid stale output: {output}")
    for output in _OUTPUTS:
        (root / output).unlink(missing_ok=True)
    facts = {
        "seed": launch.seed, "icount": _ICOUNT, "rtc": _RTC, "end_ns": launch.end_ns,
        "runtime": "docker", "image": runtime.image,
        "flash_bytes": (root / "flash.bin").stat().st_size,
        "efuse_sha256": hashlib.sha256((root / "efuse.bin").read_bytes()).hexdigest(),
    }
    if launch.faults is not None:
        facts["faults"] = launch.faults
    child_env = {name: os.environ[name] for name in ENVIRONMENT if name in os.environ}
    fallback = Outcome(status="exited", exit_code=None, wall_s=0.0, stderr_tail="",
                       environment=facts, cleanup_error="supervisor failure")
    stderr = tempfile.TemporaryFile()  # noqa: SIM115 - owned by supervisor
    started = time.monotonic()
    process = None
    session = None
    try:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=stderr, env=child_env, shell=False)
        session = Session(launch, root, runtime, process, stderr, name, started, child_env, facts, fallback)
        session._thread.start()
    except BaseException as error:
        if session is not None:
            with session._lock:
                rollback = not session._claimed
                if rollback:
                    session._claimed = True
                elif session._outcome is None:
                    session._cancel.set()
            if rollback:
                try:
                    cleanup_error = _rollback(process, runtime.docker, name, child_env, stderr)
                finally:
                    session._done.set()
            else:
                session._teardown()
                cleanup_error = session._outcome.cleanup_error
        elif process is not None:
            cleanup_error = _rollback(process, runtime.docker, name, child_env, stderr)
        else:
            cleanup_error = None
            try:
                stderr.close()
            except BaseException as close_error:  # noqa: BLE001 - preserve original failure
                cleanup_error = f"stderr close failed: {close_error}"
        if cleanup_error:
            error.add_note(f"cleanup: {cleanup_error}")
        raise
    return session


def run(launch: Launch, runtime: Runtime) -> Outcome:
    with start(launch, runtime) as session:
        return session.wait()
