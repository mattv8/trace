"""Execute one claimed firmware run: evidence by its fixed limits, a user's run by its allowance."""

import fcntl
import hashlib
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import ExitStack, contextmanager, suppress
from functools import cache, partial
from pathlib import Path

from tracecad import lab_runs
from tracecad.esp32.flash import ESP32_PROFILE, ESP32C6_PROFILE, efuse, validate_image
from tracecad.firmware import adapter, checking, execution, owners, work
from tracecad.firmware.allowance import RunAllowance, Storage, Turnstile, Upkeep
from tracecad.firmware.arm_image import flatten_arm_flash
from tracecad.firmware.emulator_service import remove_entry
from tracecad.firmware.execution import RunFolder, open_child, open_directory
from tracecad.firmware.inventory import (
    inventory,
    target_emulator,
    target_max_image_bytes,
    target_module,
)
from tracecad.firmware.ledger import (
    MAX_EVENTS,
    QUALIFICATION_MAX_EVENTS,
    QUALIFICATION_MAX_TRACE_BYTES,
    Capacity,
    CapacityReached,
    Ledger,
    accepts_commands,
)
from tracecad.firmware.live import LiveStore, session_check
from tracecad.firmware.models import Scenario, check_evidence
from tracecad.firmware.pins import SCRIPTED_PROFILES, VARIABLE_SIZE_PROFILES
from tracecad.firmware.qualification import digest
from tracecad.firmware.recorder import Recorder
from tracecad.firmware.service import TARGETS, ledger_for, read_image
from tracecad.sim.allowance import Ended, interruptible

logger = logging.getLogger(__name__)
_GPIO = set(range(20)) | {21, 22, 23, 25, 26, 27} | set(range(32, 40))
PUMP_SECONDS = 0.1
READING_SECONDS = 0.5  # In one go, before the commands of the page are looked at again.
EVENT_BYTES = 100
CLAIM_SECONDS = 0.5  # For each of the two locks. Whoever waits for them holds a place and processors.
LOCK_RETRY_SECONDS = 0.01
DISK_LOOK_SECONDS = 1.0  # While there is output but nothing to record.
LAST_READING_SECONDS = 10.0  # Of a container that could not be removed and may go on writing.
_INCOMPLETE = "Incomplete emulator trace."
_INVALID_TRACE = "Invalid emulator trace."
_FILE_CHANGED = "Trace file truncated or changed."
_BAD_COMMAND = "Invalid control command."
_NOT_ENDED = "QEMU did not reach the end of the run."
_NO_SERVICE = "The emulator service did not take the run."
# The only words about a failure that anybody reads. An error that is not here may quote foreign firmware.
_REASONS = {
    "event capacity reached": "Recorded trace exceeded the qualification event limit.",
    "trace capacity reached": "Recorded trace exceeded the qualification size limit.",
    "reset capacity reached": "Recorded trace exceeded the qualification reset limit.",
    "unmodeled record capacity reached": "Recorded trace exceeded the qualification limit for unmodeled writes.",
    "serial output limit exceeded": "Serial output exceeded the 8 MiB qualification limit.",
    "invalid UART input echo": "Invalid UART input echo.",
    "unexpected UART input echo": "Unexpected UART input echo.",
    "unexpected UART trace": "Unexpected UART trace.",
    "invalid UART event": "Invalid UART trace.",
    "invalid UART event value": "Invalid UART trace.",
    "incomplete or inconsistent UART trace": "Incomplete or inconsistent UART trace.",
    "timestamp lower than previous record": "Timestamp lower than previous record.",
    "trace event outside run": "Trace event outside run.",
    "incomplete trace": _INCOMPLETE,
    "incomplete lab event stream": _INCOMPLETE,
    "missing trace file": _INCOMPLETE,
    "missing power-on reset": _INCOMPLETE,
    "the initial block must give all pads": _INCOMPLETE,
    "invalid trace line": _INVALID_TRACE,
    "invalid trace encoding": _INVALID_TRACE,
    "invalid trace header": _INVALID_TRACE,
    "invalid tap record": _INVALID_TRACE,
    "invalid register": _INVALID_TRACE,
    "invalid reset-pad provenance": _INVALID_TRACE,
    "repeated pad in the initial block": _INVALID_TRACE,
    "power-on reset outside the start of the run": _INVALID_TRACE,
    "invalid decimal number": _INVALID_TRACE,
    "invalid hex number": _INVALID_TRACE,
    "number out of range": _INVALID_TRACE,
    "invalid token": _INVALID_TRACE,
    "invalid drive": _INVALID_TRACE,
    "invalid pull": _INVALID_TRACE,
    "invalid timing": _INVALID_TRACE,
    "GPIO outside 0 to 39": _INVALID_TRACE,
    "invalid lab event": _INVALID_TRACE,
    "invalid lab event number": _INVALID_TRACE,
    "invalid lab event value": _INVALID_TRACE,
    "trace file disappeared": _FILE_CHANGED,
    "trace file replaced": _FILE_CHANGED,
    "trace file truncated": _FILE_CHANGED,
    "missing initial pull observation": "Missing initial pull observation.",
    "missing or invalid scripted input": "Missing or invalid scripted input.",
    "unexpected scripted input": "Unexpected scripted input.",
    "unexpected input": "Unexpected unscripted input.",
    "unexpected interactive input observation": "Unexpected unscripted input.",
    "missing or invalid analog input": "Missing or invalid analog input.",
    "invalid feedback application": "Invalid feedback application.",
    "missing or unexpected feedback application": "Missing or unexpected feedback application.",
    "unexpected feedback link": "Unexpected feedback link.",
    "missing feedback source": "Missing feedback source.",
    "invalid interactive GPIO": _BAD_COMMAND,
    "invalid control commands": _BAD_COMMAND,
    "invalid control command": _BAD_COMMAND,
    "control backlog exceeded": "Too many control commands were waiting.",
    "control stream disconnected": "The connection to QEMU was lost.",
    "emulator disconnected": "The connection to the emulator was lost.",
    "emulator refused the run": _NO_SERVICE,
    "C6 unavailable": "The ESP32-C6 emulator is unavailable.",
    "the emulator service stayed busy": _NO_SERVICE,
    "the emulator service did not come back": _NO_SERVICE,
    "emulator binary differs": "The emulator service runs another version of the emulator.",
    "image resolution failed": "The emulator image could not be looked up.",
    "the container did not start": "The emulator container did not start.",
    "QEMU execution failed": "QEMU could not be run.",
    "QEMU exited unsuccessfully": "QEMU exited with an error.",
    "QEMU did not complete": _NOT_ENDED,
    "missing QEMU end marker": _NOT_ENDED,
    "QEMU output limit exceeded": "An output file of QEMU exceeded its size limit.",
    "QEMU wall timeout": "QEMU exceeded the wall-clock timeout.",
    "diagnostic output limit exceeded": "QEMU printed too many messages.",
    "missing QEMU output": "An output file of QEMU is missing.",
    **{f"invalid or oversized {name}": "An output file of QEMU exceeded its size limit." for name in execution.OUTPUTS},
    "the checks could not be answered": "The checks could not be answered.",
}
_LINE_NUMBER = re.compile(r"line [0-9]+: ", re.ASCII)


class ProjectLocked(Exception):
    """Somebody else holds the project for longer than a run may wait with a place and processors. Nothing was claimed."""


def store_label(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).encode()).hexdigest()


@contextmanager
def staging_guard(root: Path, timeout: float | None = None):
    """Nobody else claims or clears away runs of this project. Raises ProjectLocked if somebody still does after `timeout` seconds."""
    with (root / ".staging.lock").open("a+b") as lock:
        if timeout is None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        else:
            _lock_within(lock, timeout)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _lock_within(lock, timeout: float) -> None:
    until = time.monotonic() + timeout
    while True:
        try:
            return fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= until:
                raise ProjectLocked from None
        time.sleep(LOCK_RETRY_SECONDS)


@contextmanager
def staging(root: Path, run_id: str):
    with staging_guard(root):
        stack = ExitStack()
        folder = stack.enter_context(_locked_staging(root, run_id))
    with stack:
        yield folder


@contextmanager
def _locked_staging(root: Path, run_id: str):
    """The run's marker folder. Its held lock is the worker's liveness; it is removed when the run ends."""
    name = "trace-firmware-" + run_id
    with open_directory(root) as root_descriptor:
        os.mkdir(name, 0o700, dir_fd=root_descriptor)
        try:
            descriptor = open_child(root_descriptor, name)
        except BaseException:
            remove_entry(root_descriptor, name)
            raise
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        except BaseException:
            os.close(descriptor)
            remove_entry(root_descriptor, name)
            raise
        try:
            yield RunFolder(descriptor, root / name)
        except execution.ContainerCleanupError:
            raise
        except BaseException:
            remove_entry(root_descriptor, name)
            raise
        else:
            remove_entry(root_descriptor, name)
        finally:
            os.close(descriptor)


def _safe_reason(error: BaseException | None) -> str | None:
    """What a failure was, in words of Trace. None if its cause is not among those that are known to be safe."""
    while error is not None:
        if isinstance(error, execution.OldImage):
            return str(error)
        if isinstance(error, ValueError) and (reason := _REASONS.get(_LINE_NUMBER.sub("", str(error), count=1))):
            return reason
        error = error.__cause__
    return None


class _Inputs:
    """Compares the inputs that the chip saw with those that were asked for."""

    def __init__(self, ledger: Ledger, run: dict, scenario: Scenario):
        self._ledger, self._run_id, self._is_interactive = ledger, run["id"], accepts_commands(run)
        self._pulls = sorted(map(int, scenario.pulls))
        self._scripted = {item.gpio for item in scenario.inputs}
        self._is_live = run["kind"] == "live"
        self._analog_seeds = {item.gpio: item.mv for item in (scenario.analog or []) if item.at_ns == 0} if self._is_live else {}

    @property
    def has_begun(self) -> bool:
        """Whether the chip has seen all levels that hold from the start."""
        return not self._pulls and not self._analog_seeds

    def check(self, events: list[dict]) -> None:
        for event in events:
            if event.get("kind") == "input":
                self._check(event)
            elif event.get("kind") == "analog" and self._is_live:
                pin, mv = event["pin"], event["mv"]
                if event["at_ns"] == 0 and self._analog_seeds.get(pin) == mv:
                    del self._analog_seeds[pin]
                else:
                    self._ledger.acknowledge(self._run_id, pin, mv=mv)

    def _check(self, event: dict) -> None:
        gpio = event["gpio"]
        if self._pulls:
            if event["at_ns"] != 0 or gpio != self._pulls.pop(0):
                raise ValueError("missing initial pull observation")
        elif gpio in self._scripted:
            return
        elif self._is_interactive:
            self._ledger.acknowledge(self._run_id, gpio, event["level"])
        else:
            raise ValueError("unexpected input")


class _Run:
    """What evidence and users' runs have in common: the request is checked and laid out in the same way."""

    def __init__(self, store, name: str, ledger: Ledger, run: dict):
        self.store, self.name, self.ledger, self.run = store, name, ledger, run
        self.id = run["id"]
        self.profile = target_emulator(run["target"])
        self.profile_options = {"profile": self.profile} if self.profile in SCRIPTED_PROFILES else {}
        self.engine = ""
        self.phase = "validation"
        self.upkeep: Upkeep | None = None
        self._reading = threading.Lock()
        self._has_ended = False
        self._failure: Exception | None = None  # The first one of the reading. Nothing may follow it in the record.
        self._last_disk_look = float("-inf")
        self.cleanup_error: execution.ContainerCleanupError | None = None  # Its container may still be there.

    def prepare(self, backend) -> None:
        run = self.run
        design = self.store.inspect(self.name, run["revision"])["design"]
        if digest(design) != run["design_sha256"] or digest(run["scenario"]) != run["digest"]:
            raise ValueError("run identity mismatch")
        rows = [row for row in inventory(design) if row["ref"] == run["ref"]]
        if len(rows) != 1 or rows[0]["issues"] or rows[0]["target"] != run["target"]:
            raise ValueError("invalid MCU")
        self.mcu = rows[0]
        if run["target"] not in TARGETS:
            raise ValueError("unsupported MCU")
        self.scenario = Scenario.model_validate(run["scenario"])
        self.script = adapter.lab_script(self.scenario, self.mcu)
        self.flash = read_image(self.ledger.root, run["image"])
        self.part = target_module(run["target"])
        if self.profile in VARIABLE_SIZE_PROFILES:
            if not 1 <= len(self.flash) <= target_max_image_bytes(run["target"]):
                raise ValueError("invalid flash size")
            self.flash, _ = flatten_arm_flash(self.flash, target=run["target"])
            if backend.ready(profile=self.profile) is not True:
                raise ValueError("STM32F4 unavailable")
        else:
            if len(self.flash) != self.part["flash_bytes"]:
                raise ValueError("invalid flash size")
            validate_image(self.flash, profile=self.profile)
            if self.profile == ESP32C6_PROFILE and backend.ready(profile=self.profile) is not True:
                raise ValueError("C6 unavailable")
        self.pins = {int(pin) for pin in self.mcu["pins"]}
        self.inputs = _Inputs(self.ledger, run, self.scenario)

    def fill(self, folder: RunFolder) -> None:
        self.phase = "staging"
        folder.create("flash.bin", self.flash)
        del self.flash  # A run may wait long for its checks.
        folder.create("efuse.bin", b"" if self.profile in SCRIPTED_PROFILES else
                      efuse(b"\x02\x00\x00\x00\x00\x01", self.part["package"]))
        folder.create("lab.script", self.script.encode("ascii"))

    def _watched_storage(self) -> Storage:
        return Storage(self.upkeep, partial(owners.projects_with, self.store.root, self.name),
                       partial(_retained_usage, cache(partial(_ledger_of, self.store))))

    def _look(self) -> None:
        """Raise Ended once the end of the run is decided."""
        if self.upkeep.ending is not None:
            raise Ended(self.upkeep.ending)

    @contextmanager
    def _noting_failure(self):
        """The emulator may end before its back end hears of a failure of the reading."""
        try:
            yield
        except Exception as error:
            self._failure = error
            raise

    def _read_on(self) -> None:
        until = time.monotonic() + READING_SECONDS
        while time.monotonic() < until:
            events, serial = self.recorder.poll()
            self._write(events, serial)
            if not events and not serial:
                return

    def _write(self, events: list[dict], serial: bytes) -> None:
        self._record(events, serial)
        if events:
            self.inputs.check(events)

    def _record(self, events: list[dict], serial: bytes) -> None:
        size = len(events) * EVENT_BYTES + len(serial)
        self._look_at_disk(size)
        if size:
            self._store(events, serial)
            self.storage.add(size)

    def _store(self, events: list[dict], serial: bytes) -> None:
        self.ledger.record(self.id, events, serial)

    def _look_at_disk(self, size: int) -> None:
        now = time.monotonic()
        if size or now - self._last_disk_look >= DISK_LOOK_SECONDS:
            self._last_disk_look = now
            outputs = [self.folder.stat(name) for name in execution.OUTPUTS]
            self.storage.check_disk(size, sum(output.st_size for output in outputs if output is not None))

    def _read_rest(self, *, partial: bool, seconds: float = float("inf")) -> None:
        until = time.monotonic() + seconds
        self.phase = "stream"
        if self._failure is not None:
            raise self._failure
        rest = self.recorder.finish(partial=partial)
        has_more = True
        while has_more and time.monotonic() < until:
            with self._noting_failure():
                has_more = (batch := next(rest, None)) is not None
                if has_more:
                    self._write(*batch)
            if not partial:
                self._look()
        self.upkeep.reached_ns = self.recorder.reached_ns

    @contextmanager
    def _keeping_last_serial(self):
        """What the chip printed just before a failure often says more than the failure. Its files are still there."""
        try:
            yield
        except Ended:
            raise
        except Exception:
            with suppress(Exception):
                self.ledger.keep_last_serial(self.id, self.recorder.last_serial())
            raise

    def explain(self, error: Exception) -> None:
        """Store why the run fails, unless its end was decided before."""
        if self.upkeep is not None and self.upkeep.ending is not None:
            return
        if (reason := _safe_reason(self._failure) or _safe_reason(error)) is None:
            return
        try:
            self.ledger.exchange(self.id, reason=reason)
        except (sqlite3.Error, OSError, KeyError) as failure:
            logger.warning("Firmware run %s: %s", self.id, type(failure).__name__)

    def fail(self) -> None:
        self.ledger.finish(self.id, "error", [{"status": "error", "detail": f"worker {self.phase} failed"}], self.engine)


class _Evidence(_Run):
    """A qualification: the clocks and sizes of released evidence, without an allowance. It is stopped, but never paused."""

    def serve(self, backend, marker: RunFolder, turnstile: Turnstile) -> None:
        check_evidence(self.run["scenario"])
        self.prepare(backend)
        self.upkeep = Upkeep(self.ledger, self.run, turnstile)
        self.storage = self._watched_storage()
        with self.upkeep:
            result = self._work(backend, marker, turnstile)
        self.phase = "recording"
        if self.upkeep.ending == work.DONE:
            self.ledger.finish(self.id, result["status"], result["checks"], self.engine)
        elif self.upkeep.ending == work.INTERRUPTED:
            self.ledger.abandon(self.id)
        else:
            self.ledger.finish(self.id, "error", [{"status": "error", "detail": "stopped before the run ended"}], self.engine)

    def _work(self, backend, marker: RunFolder, turnstile: Turnstile) -> dict | None:
        try:
            with self.storage, backend.stage(self.id, marker) as folder:
                self.fill(folder)
                folder.end_ns = self.scenario.end_ns
                self.folder = folder
                self.recorder = Recorder(folder, self.scenario, self.pins, evidence=True, **self.profile_options)
                with self._keeping_last_serial():
                    self._emulate(backend, folder)
                    self._look()
                    self._read_rest(partial=False)
            turnstile.give_back()
            self.phase = "evaluation"
            result = checking.check(self.ledger.root, self.id, self.scenario, self.recorder, self._look)
        except Ended as end:
            self.upkeep.settle(end.code)
            return None
        self.upkeep.settle(work.DONE)
        return result

    def _emulate(self, backend, folder: RunFolder) -> None:
        self.phase = "execution"
        try:
            self.engine = backend.execute(self.id, folder, self.scenario.end_ns, self._pump, **self.profile_options)
        finally:
            with self._reading:
                self._has_ended = True

    def _pump(self) -> list[bytes] | object:
        with self._reading:
            if self._has_ended:
                return []
            if self.upkeep.ending is not None:
                return execution.STOP
            with self._noting_failure():
                self._read_on()
            return []

    def _store(self, events: list[dict], serial: bytes) -> None:
        capacity = Capacity(QUALIFICATION_MAX_EVENTS, QUALIFICATION_MAX_TRACE_BYTES)
        try:
            self.ledger.record(self.id, events, serial, capacity=capacity)
        except CapacityReached:
            self.ledger.record(self.id, [], serial, capacity=capacity)
            raise


class _UsersRun(_Run):
    """A recording, an experiment or a live view. It ends by its allowance, and its record is kept however it ends."""

    def __init__(self, store, name: str, ledger: Ledger, run: dict):
        super().__init__(store, name, ledger, run)
        self._live = LiveStore(ledger.root) if run["kind"] == "live" else None
        self._has_begun = False
        self._takes_inputs = True
        self._last_pump = float("-inf")

    def serve(self, backend, marker: RunFolder, turnstile: Turnstile) -> None:
        if self.profile != ESP32_PROFILE and (self._live or {"coupled", "network"} & self.run["scenario"].keys()):
            raise ValueError("unsupported emulator mode")
        if self._live is not None:
            self._live.create(self.id)
        self.upkeep = RunAllowance(self.ledger, self.run, turnstile, partial(lab_runs.limit, self.store, self.name),
                                    self._end_inputs)
        self.storage = self._watched_storage()
        result = None
        with self.upkeep, self.storage:
            try:
                result = self._work(backend, marker, turnstile)
            except Exception:
                if self.upkeep.ending is None:
                    raise
                # Its end was decided before, so a clean-up that failed after it is not what ended it.
        self.phase = "recording"
        self.upkeep.write_progress()
        if self.upkeep.ending == work.DONE:
            self.ledger.finish(self.id, result["status"], result["checks"], self.engine)
        elif self.upkeep.ending == work.INTERRUPTED:
            self.ledger.abandon(self.id)
        elif self.upkeep.ending == work.CRASHED:
            self.phase = "execution"
            self.fail()
        else:
            self._end_early(self.upkeep.ending.lower())

    def _work(self, backend, marker: RunFolder, turnstile: Turnstile) -> dict | None:
        if self.run["kind"] == "experiment" and {"coupled", "network"} & self.run["scenario"].keys():
            return self._experiment(backend, marker, turnstile)
        self.prepare(backend)
        with backend.stage(self.id, marker) as folder:
            self.fill(folder)
            self.folder = folder
            self.recorder = Recorder(folder, self.scenario, self.pins, live=self._live is not None, **self.profile_options)
            with self._keeping_last_serial():
                try:
                    self._emulate(backend, folder)
                    self._read_rest(partial=False)
                except Ended as end:
                    self.upkeep.settle(end.code)
                    self._read_rest(partial=True)
                    return None
                except execution.ContainerCleanupError as error:
                    self.cleanup_error = error
                    if self.upkeep.ending is None:
                        raise
                    self._read_rest(partial=True, seconds=LAST_READING_SECONDS)
                    return None
        turnstile.give_back()
        self._end_inputs()
        self.phase = "evaluation"
        try:
            result = checking.check(self.ledger.root, self.id, self.scenario, self.recorder, self.upkeep.look)
            self.upkeep.settle(work.DONE)
            return result
        except Ended as end:
            self.upkeep.settle(end.code)
            return None

    def _experiment(self, backend, marker, turnstile):
        from . import coupled, experiments
        from .records import MAX_BATCH_EVENTS, MAX_SERIAL_BYTES

        run = self.run
        design = self.store.inspect(self.name, run["revision"])["design"]
        if self.run["origin"] != "hosted" or digest(design) != run["design_sha256"] or digest(run["scenario"]) != run["digest"]:
            raise ValueError("experiment identity mismatch")
        flash = read_image(self.ledger.root, run["image"])
        self.phase = "execution"
        self.upkeep.accepted()
        self._end_inputs()
        try:
            if "coupled" in run["scenario"]:
                with interruptible(self.upkeep.look):
                    self.engine, report = coupled.execute(design, run, flash, backend, marker, self.upkeep.look)
                check = experiments.closed_loop(report)
            else:
                self.mcu = next(row for row in inventory(design) if row["ref"] == run["ref"])
                self.part = target_module(run["target"])
                self.flash, self.script = flash, ""
                with backend.stage(self.id, marker) as folder:
                    self.fill(folder)
                    self.engine, check, events, serial = experiments.network(
                        run, backend, folder, set(map(int, self.mcu["pins"])), self.upkeep.look)
                    if len(events) > MAX_EVENTS or len(serial) > MAX_SERIAL_BYTES:
                        raise Ended("OUTPUT")
                    self.folder = folder
                    for offset in range(0, max(len(events), 1), MAX_BATCH_EVENTS):
                        self.upkeep.look()
                        self._record(events[offset:offset + MAX_BATCH_EVENTS], serial if not offset else b"")
            self.upkeep.look()
            self.upkeep.settle(work.DONE)
            return {"status": check["status"], "checks": [check]}
        except Ended as end:
            self.upkeep.settle(end.code)
            return None
        finally:
            turnstile.give_back()

    def _emulate(self, backend, folder: RunFolder) -> None:
        self.phase = "execution"
        options = {"realtime": True} if self._live is not None else self.profile_options
        try:
            self.engine = backend.execute(self.id, folder, self.scenario.end_ns, self._pump, allowance=self.upkeep, **options)
        finally:
            self._end_inputs()

    def _end_inputs(self) -> None:
        """Nobody can apply an input any more, while the emulator is cleared away and the checks wait for others. Called
        again, it does what failed before."""
        self._has_ended = True  # First, so that the pump takes no command that nobody can apply.
        if self._takes_inputs:
            try:
                self.ledger.end_inputs(self.id)
                self._takes_inputs = False
            except (sqlite3.Error, OSError, KeyError) as error:
                logger.warning("Firmware run %s: %s", self.id, type(error).__name__)
        with self._reading:
            pass  # What the pump is still reading belongs to the record.

    def _pump(self) -> list[bytes]:
        time.sleep(max(0.0, self._last_pump + PUMP_SECONDS - time.monotonic()))
        with self._reading:
            if self._has_ended:
                return []
            with self._noting_failure():
                self._read_on()
            self._last_pump = time.monotonic()
            # While it stands still, its commands wait in the ledger.
            return self._commands() if accepts_commands(self.run) and self.upkeep.works else []

    def _look(self) -> None:
        self.upkeep.look()

    def _write(self, events: list[dict], serial: bytes) -> None:
        super()._write(events, serial)
        self.upkeep.reached_ns = self.recorder.reached_ns
        if self._live is not None and not self._has_begun and self.recorder.reached_ns and self.inputs.has_begun:
            self._live.begin(self.id)
            self._has_begun = True

    def _commands(self) -> list[bytes]:
        lines = []
        for command in self.ledger.commands(self.id):
            gpio = command["gpio"]
            pins = self.mcu["pins"]
            if type(gpio) is not int or str(gpio) not in pins:
                raise ValueError("invalid interactive GPIO")
            if "level" in command and "mv" not in command:
                level = command["level"]
                if (type(level) is not int or level not in (0, 1) or gpio not in _GPIO
                        or pins[str(gpio)] in self._driven_nets()):
                    raise ValueError("invalid interactive GPIO")
                lines.append(f"I {gpio} {level}\n".encode("ascii"))
            elif "mv" in command and "level" not in command:
                mv = command["mv"]
                digital = [*map(int, self.scenario.pulls), *(item.gpio for item in self.scenario.inputs),
                           *(item.input for item in self.scenario.feedback)]
                nets = {pins[str(pin)] for pin in digital}
                if (self._live is None or not 32 <= gpio <= 39 or type(mv) is not int or not 0 <= mv <= 3300
                        or pins[str(gpio)] in nets):
                    raise ValueError("invalid interactive GPIO")
                lines.append(f"A {gpio} {mv}\n".encode("ascii"))
            else:
                raise ValueError("invalid interactive GPIO")
        return lines

    def _driven_nets(self) -> set[str]:
        scenario, pins = self.scenario, self.mcu["pins"]
        driven = [*(item.gpio for item in scenario.inputs), *(item.input for item in scenario.feedback),
                  *(item.gpio for item in scenario.analog or [])]
        return {pins[str(gpio)] for gpio in driven}

    def _end_early(self, detail: str) -> None:
        check = session_check(detail, int(self.upkeep.seconds() * 1000))
        self.ledger.finish(self.id, "unknown", [check], self.engine or self.upkeep.engine)
        if self._live is not None:
            self._live.end_best_effort(self.id, detail)


def _ledger_of(store, name: str) -> Ledger:
    return Ledger(store.evidence_dir(name).parent / "firmware-lab")


def _retained_usage(ledger_of, name: str) -> tuple[int, dict[tuple[int, int], int]]:
    return ledger_of(name).retained_usage()


def _claim(ledger: Ledger, origin: str, run_id: str | None) -> dict | None:
    try:
        return ledger.claim(origin, run_id, timeout=CLAIM_SECONDS)
    except sqlite3.OperationalError as error:
        raise ProjectLocked from error


def _serve(run: _Run, backend, marker: RunFolder, turnstile: Turnstile) -> None:
    """Bring a claimed run to its end. Raises ContainerCleanupError last if its container may still be there, whatever else
    failed: whoever removes it also ends a run whose end the ledger did not take."""
    try:
        run.serve(backend, marker, turnstile)
    except Exception as error:  # noqa: BLE001 - whatever happens, a claimed run has to end
        if isinstance(error, execution.ContainerCleanupError):
            run.cleanup_error = error
        try:
            run.explain(error)
            run.fail()  # Diagnostics of foreign firmware stay out of the record.
        except Exception as failure:
            if run.cleanup_error is None:
                raise
            logger.warning("Firmware run %s: %s", run.id, type(failure).__name__)
    if run.cleanup_error is not None:
        raise run.cleanup_error


def run_one(store, name: str, origin: str, backend, turnstile: Turnstile, run_id: str | None = None,
            ledger: Ledger | None = None) -> bool:
    """Execute the oldest queued run of a project, or this one. False if it is not there any more.

    Raises ProjectLocked, with the run still queued. To open a ledger also waits for its lock, so the worker gives the one
    that it has."""
    ledger = ledger or ledger_for(store, name)
    stack = ExitStack()
    with staging_guard(ledger.root, CLAIM_SECONDS):
        claimed = _claim(ledger, origin, run_id)
        if claimed is None:
            return False
        run = (_Evidence if claimed["kind"] == "qualification" else _UsersRun)(store, name, ledger, claimed)
        try:
            marker = stack.enter_context(_locked_staging(ledger.root, claimed["id"]))
        except Exception:  # noqa: BLE001 - whatever happens, a claimed run has to end
            run.phase = "staging"
            run.fail()
            return True
    with suppress(execution.ContainerCleanupError), stack:  # It keeps the marker, for whoever cleans up later.
        _serve(run, backend, marker, turnstile)
    return True
