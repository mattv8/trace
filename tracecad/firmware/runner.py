"""Execute one claimed firmware run."""

import fcntl
import hashlib
import os
import threading
import time
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from tracecad.esp32.flash import efuse
from tracecad.esp32.tap import TapCapacity
from tracecad.firmware import adapter, execution
from tracecad.firmware.emulator_service import remove_entry
from tracecad.firmware.execution import RunFolder, open_child, open_directory
from tracecad.firmware.inventory import inventory, target_module
from tracecad.firmware.ledger import MAX_EVENTS, CapacityReached, interactive
from tracecad.firmware.live import (
    LIVE_SECONDS,
    UNATTENDED_SECONDS,
    LiveStore,
    session_check,
)
from tracecad.firmware.models import Scenario, evaluate
from tracecad.firmware.qualification import digest
from tracecad.firmware.service import TARGETS, ledger_for, read_image

_GPIO = set(range(20)) | {21, 22, 23, 25, 26, 27} | set(range(32, 40))
PUMP_SECONDS = 0.1
MAX_LIVE_TAP_BYTES = 4 * 1024 * 1024
MAX_LIVE_SERIAL_BYTES = 1024 * 1024


def store_label(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).encode()).hexdigest()


@contextmanager
def staging_guard(root: Path):
    with (root / ".staging.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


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


def _streams_match(published: list[dict], complete: list[dict]) -> bool:
    for kinds in ({"gpio", "reset", "unknown"}, {"input", "feedback", "analog"}):
        observed = sorted((event for event in published if event.get("kind") in kinds),
                          key=lambda event: event["at_ns"])
        final = [event for event in complete if event.get("kind") in kinds]
        if observed != final:
            return False
    return all(event.get("kind") in {"gpio", "reset", "unknown", "input", "feedback", "analog", "uart"}
               for event in published + complete)


class _LiveSession:
    def __init__(self, root, run_id):
        self.store = LiveStore(root)
        self.run_id = run_id
        self.store.create(run_id)
        self.serial_offset = 0
        self.began = None
        self.reason = None
        self.elapsed_ms = None
        self.stopped = False

    def decide(self, reason):
        self.reason = reason
        if self.began is not None:
            self.elapsed_ms = min(max(0, int((time.monotonic() - self.began) * 1000)), LIVE_SECONDS * 1000)

    def append_serial(self, stream):
        serial = stream.serial
        self.store.append(self.run_id, serial[self.serial_offset:])
        self.serial_offset = len(serial)

    def pump(self, stream, next_pull):
        self.append_serial(stream)
        sizes = stream.sizes()
        session = self.store.session(self.run_id)
        if self.began is None and sizes["tap.txt"] > 0 and next_pull is None:
            self.store.begin(self.run_id)
            self.began = time.monotonic()
        if self.began is None:
            return None
        if session is not None and session["stop"]:
            self.decide("stopped")
        elif time.monotonic() - self.began >= LIVE_SECONDS:
            self.decide("limit")
        elif session is None or time.time() - session["last_poll"] > UNATTENDED_SECONDS:
            self.decide("unattended")
        elif sizes["tap.txt"] > MAX_LIVE_TAP_BYTES:
            self.decide("pin-limit")
        elif sizes["uart.log"] > MAX_LIVE_SERIAL_BYTES:
            self.decide("output-limit")
        if self.reason is not None:
            self.stopped = True
            return execution.STOP
        return None

    def finish(self, ledger, engine, serial):
        reason = self.reason or "limit"
        ledger.finish(self.run_id, "unknown", [session_check(reason, self.elapsed_ms)], engine, serial=serial)
        self.store.end_best_effort(self.run_id, reason)


def run_one(store, name: str, origin: str, backend) -> bool:
    ledger = ledger_for(store, name)
    stack = ExitStack()
    run = None
    engine = ""
    phase = "staging"
    try:
        with staging_guard(ledger.root):
            run = ledger.claim(origin)
            if run is None:
                return False
            live = _LiveSession(ledger.root, run["id"]) if run["kind"] == "live" else None
            if live is not None and live.store.stop_requested(run["id"]):
                live.reason = "stopped"
                live.finish(ledger, "", None)
                return True
            marker = stack.enter_context(_locked_staging(ledger.root, run["id"]))
        phase = "validation"
        with stack:
            project = store.inspect(name, run["revision"])
            design = project["design"]
            if digest(design) != run["design_sha256"] or digest(run["scenario"]) != run["digest"]:
                raise ValueError("run identity mismatch")
            rows = [row for row in inventory(design) if row["ref"] == run["ref"]]
            if len(rows) != 1 or rows[0]["issues"] or rows[0]["target"] != run["target"]:
                raise ValueError("invalid MCU")
            mcu = rows[0]
            if run["target"] not in TARGETS:
                raise ValueError("unsupported MCU")
            scenario = Scenario.model_validate(run["scenario"])
            script = adapter.lab_script(scenario, mcu)
            flash = read_image(ledger.root, run["image"])
            part = target_module(run["target"])
            if len(flash) != part["flash_bytes"]:
                raise ValueError("invalid flash size")
            from tracecad.firmware.stream import Stream

            folder = stack.enter_context(backend.stage(run["id"], marker))
            phase = "staging"
            folder.create("flash.bin", flash)
            folder.create("efuse.bin", efuse(b"\x02\x00\x00\x00\x00\x01", part["package"]))
            folder.create("lab.script", script.encode("ascii"))
            stream = Stream(folder, scenario, {int(pin) for pin in mcu["pins"]})
            published = []
            pump_lock = threading.Lock()
            pause_lock = threading.Lock()
            last_pump = None
            active = True
            driven_nets = {mcu["pins"][str(item.gpio)] for item in scenario.inputs}
            driven_nets.update(mcu["pins"][str(item.input)] for item in scenario.feedback)
            driven_nets.update(mcu["pins"][str(item.gpio)] for item in scenario.analog or [])
            remaining_pulls = iter(sorted(map(int, scenario.pulls)))
            next_pull = next(remaining_pulls, None)
            scripted_pins = {item.gpio for item in scenario.inputs}

            def publish():
                nonlocal next_pull
                events = stream.poll()
                if events:
                    ledger.append(run["id"], events)
                    published.extend(events)
                    for event in events:
                        if event.get("kind") != "input":
                            continue
                        gpio = event["gpio"]
                        if next_pull is not None:
                            if event["at_ns"] != 0 or gpio != next_pull:
                                raise ValueError("missing initial pull observation")
                            next_pull = next(remaining_pulls, None)
                        elif gpio in scripted_pins:
                            continue
                        elif interactive(run["kind"]):
                            ledger.acknowledge(run["id"], gpio, event["level"])
                        else:
                            raise ValueError("unexpected qualification input")
                return bool(events)

            def paced_pump():
                nonlocal last_pump
                pause_lock.acquire()
                try:
                    if interactive(run["kind"]) and last_pump is not None:
                        delay = PUMP_SECONDS - (time.monotonic() - last_pump)
                        if delay > 0:
                            time.sleep(delay)
                    pump_lock.acquire()
                except BaseException:
                    pause_lock.release()
                    raise
                try:
                    if not active:
                        return []
                    try:
                        publish()
                    except CapacityReached:
                        if live is None:
                            raise
                        live.append_serial(stream)
                        live.decide("pin-limit")
                        live.stopped = True
                        return execution.STOP
                    if live is not None and stream.overflowed:
                        live.append_serial(stream)
                        live.decide("pin-limit")
                        live.stopped = True
                        return execution.STOP
                    if live is not None and live.pump(stream, next_pull) is execution.STOP:
                        return execution.STOP
                    if not interactive(run["kind"]):
                        return []
                    commands = ledger.commands(run["id"])
                    result = []
                    for command in commands:
                        gpio, level = command["gpio"], command["level"]
                        if (type(gpio) is not int or type(level) is not int or level not in (0, 1)
                                or gpio not in _GPIO or str(gpio) not in mcu["pins"]
                                or mcu["pins"][str(gpio)] in driven_nets):
                            raise ValueError("invalid interactive GPIO")
                        result.append(f"I {gpio} {level}\n".encode("ascii"))
                    return result
                finally:
                    last_pump = time.monotonic()
                    pump_lock.release()
                    pause_lock.release()

            def drain():
                with pump_lock:
                    try:
                        for _ in range(MAX_EVENTS + 1):
                            if not publish():
                                break
                        else:
                            raise ValueError("stream did not drain")
                    except CapacityReached:
                        if live is None:
                            raise
                        live.decide("pin-limit")

            try:
                phase = "execution"
                if live is None:
                    engine = backend.execute(run["id"], folder, scenario.end_ns, paced_pump)
                else:
                    engine = backend.execute(run["id"], folder, scenario.end_ns, paced_pump, realtime=True)
                    if live.reason is None:
                        live.decide("limit")
            finally:
                with pump_lock:
                    active = False
            phase = "stream"
            complete = None
            if live is None or live.reason != "pin-limit":
                try:
                    complete = stream.finish(partial=live.stopped) if live is not None else stream.finish()
                except TapCapacity:
                    if live is None:
                        raise
                    live.decide("pin-limit")
                if live is not None:
                    live.append_serial(stream)
                if live is None or live.reason != "pin-limit":
                    drain()
            if (live is None or live.reason != "pin-limit") and not _streams_match(published, complete):
                raise ValueError("stream changed after publication")
            phase = "recording"
            if live is not None:
                live.finish(ledger, engine, stream.serial)
            else:
                phase = "evaluation"
                result = evaluate(scenario, complete, serial=stream.serial,
                                  inconclusive_feedback=stream.inconclusive_feedback, restarted=stream.restarted)
                phase = "recording"
                ledger.finish(run["id"], result["status"], result["checks"], engine, serial=stream.serial)
    except (KeyboardInterrupt, SystemExit):
        if run is not None:
            with suppress(BaseException):
                ledger.abandon(run["id"])
        raise
    except Exception:
        if run is None:
            raise
        ledger.finish(run["id"], "error", [{"status": "error", "detail": f"worker {phase} failed"}], engine)
    finally:
        stack.close()
    return True
