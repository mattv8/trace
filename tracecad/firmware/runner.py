"""Execute one claimed firmware run."""

import fcntl
import hashlib
import os
import threading
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from tracecad.esp32.flash import efuse
from tracecad.firmware import adapter, execution
from tracecad.firmware.emulator_service import remove_entry
from tracecad.firmware.execution import RunFolder, open_child, open_directory
from tracecad.firmware.inventory import inventory, target_module
from tracecad.firmware.ledger import MAX_EVENTS
from tracecad.firmware.models import Scenario, evaluate
from tracecad.firmware.qualification import digest
from tracecad.firmware.service import TARGETS, ledger_for, read_image

_GPIO = set(range(20)) | {21, 22, 23, 25, 26, 27} | set(range(32, 40))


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
                        elif run["kind"] == "experiment":
                            ledger.acknowledge(run["id"], gpio, event["level"])
                        else:
                            raise ValueError("unexpected qualification input")
                return bool(events)

            def pump():
                with pump_lock:
                    if not active:
                        return []
                    publish()
                    if run["kind"] != "experiment":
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

            try:
                phase = "execution"
                engine = backend.execute(run["id"], folder, scenario.end_ns, pump)
            finally:
                with pump_lock:
                    active = False
            phase = "stream"
            complete = stream.finish()
            with pump_lock:
                for _ in range(MAX_EVENTS + 1):
                    if not publish():
                        break
                else:
                    raise ValueError("stream did not drain")
            if not _streams_match(published, complete):
                raise ValueError("stream changed after publication")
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
