"""Trusted, nonqualifying ESP32 feedback by deterministic QEMU prefix execution."""

import hashlib
import math
import uuid
from bisect import bisect_left
from collections.abc import Callable
from pathlib import Path

from tracecad.esp32.flash import efuse
from tracecad.firmware.adapter import lab_script
from tracecad.firmware.execution import DockerBackend
from tracecad.firmware.inventory import target_module
from tracecad.firmware.models import MAX_DURATION_NS, Input, Scenario
from tracecad.firmware.runner import staging, store_label
from tracecad.firmware.stream import Stream
from tracecad.sim.firmware.protocol import FEEDBACK_CAPABILITIES, MAX_EVENTS

MAX_RUNS = 32
_NS = 1_000_000_000
_MAX_BOOT_SKEW_NS = 5000
_GPIO = set(range(20)) | {21, 22, 23, 25, 26, 27} | set(range(32, 40))


class Esp32Adapter:
    """One experiment. Pin names are decimal GPIO numbers. A reset starts a fresh flash epoch."""

    def __init__(self, target: str, image_sha256: str, *, inputs: set[int], outputs: set[int],
                 execute: Callable[[Scenario], list[dict]]):
        if (not target_module(target) or not outputs or inputs & outputs or not (inputs | outputs) <= _GPIO
                or any(type(pin) is not int for pin in inputs | outputs) or max(outputs) >= 34):
            raise ValueError("unsupported ESP32 target or GPIO direction")
        self.target = target
        self.capabilities = set(FEEDBACK_CAPABILITIES)
        self.image_sha256 = image_sha256
        self.inputs = frozenset(inputs)
        self.outputs = frozenset(outputs)
        self._execute = execute
        self._previous = -1
        self._epoch = None
        self._schedule = []
        self._prefix = []
        self._runs = 0
        self._spent_ns = 0
        self.boot_resets: list[int] = []
        self.max_boot_skew_ns = 0
        self._boundaries = []
        self._prior_times = []

    def step_until(self, time_s: float, inputs: dict) -> list[dict]:
        ns = time_s * _NS
        if (not math.isfinite(ns) or not 0 <= ns < MAX_DURATION_NS or abs(ns - round(ns)) > 1e-5
                or round(ns) <= self._previous or (self._previous == -1 and ns != 0)):
            raise ValueError("expected increasing integer nanosecond boundaries from zero")
        now = round(ns)
        pins = inputs["pins"]
        if (set(pins) != {str(pin) for pin in self.inputs | self.outputs}
                or type(inputs["power"]) is not bool or type(inputs["reset"]) is not bool):
            raise ValueError("invalid ESP32 feedback")
        active = inputs["power"] and not inputs["reset"]
        if not now or not active:
            # The initial pad state, and the state while EN is held low, is undriven.
            changed = not now or self._epoch is not None
            release = [{"pin": str(pin), "time_s": (self._previous + 1) / _NS, "level": "Z"}
                       for pin in sorted(self.outputs)] if changed else []
            self._epoch = 1 if active else None
            self._prefix = []
            self._boundaries = []
            self._prior_times = []
            self._schedule = []
            self._previous = now
            return release

        epoch = self._previous + 1 if self._epoch is None else self._epoch
        end = now - epoch + 1  # QEMU excludes its endpoint; the coupling protocol includes it.
        if self._runs >= MAX_RUNS or self._spent_ns + end > MAX_DURATION_NS:
            raise ValueError("ESP32 replay budget exhausted")
        levels = {event.gpio: event.level for event in self._schedule}
        schedule = self._schedule.copy()
        for pin in sorted(self.inputs):
            level = pins[str(pin)]
            if type(level) is not int or level not in (0, 1):
                raise ValueError("ESP32 requires binary input feedback")
            if levels.get(pin) != level:
                at = self._previous + 1 - epoch if self._prefix else 0
                schedule.append(Input(at_ns=at, gpio=pin, level=level))
        scenario = Scenario(id="coupling", end_ns=end, inputs=schedule)
        self._runs += 1
        self._spent_ns += end
        events = self._execute(scenario)
        prefix = [e for e in events if e["kind"] != "uart"]
        drives = self._validate(prefix, scenario)
        self._check_prefix(prefix, epoch)
        fresh = [{"pin": str(e["gpio"]), "time_s": (epoch + e["at_ns"]) / _NS, "level": e["level"]}
                 for e in drives if e["at_ns"] + epoch > self._previous]
        self.boot_resets.extend(epoch + e["at_ns"] for e in prefix
                                if e["kind"] == "reset" and epoch + e["at_ns"] > self._previous)
        # Preserve the original observation at each boundary, rather than
        # allowing small offsets to accumulate over successive replays.
        self._prefix.extend(prefix[len(self._prefix):])
        self._prior_times = [event["at_ns"] for event in prefix]
        self._boundaries.append(now - epoch)
        self._epoch, self._schedule, self._previous = epoch, schedule, now
        return fresh

    def _check_prefix(self, events: list[dict], epoch: int) -> None:
        """Bound CPU boot jitter without accepting changed pad order or pulse lengths."""
        past = [event for event in events if epoch + event["at_ns"] <= self._previous]
        if len(past) != len(self._prefix):
            raise ValueError("ESP32 replay crossed a synchronization boundary")
        booted = False
        skew = 0
        # Bootloader reset and application startup vary independently. Compare
        # pad timing to the previous execution, and bound against the first
        # observation of each event as well.
        pad_shift = None
        for old, new, prior_time in zip(self._prefix, past, self._prior_times, strict=True):
            if new["kind"] == "reset":
                booted = True
            delta = new["at_ns"] - old["at_ns"]
            if new != {**old, "at_ns": new["at_ns"]}:
                raise ValueError("ESP32 replay changed previously observed events")
            if delta and (not booted or new["kind"] == "input"
                          or bisect_left(self._boundaries, old["at_ns"]) != bisect_left(self._boundaries, new["at_ns"])):
                raise ValueError("ESP32 replay changed input or synchronization time")
            if booted and new["kind"] == "gpio":
                change = new["at_ns"] - prior_time
                if pad_shift is None:
                    pad_shift = change
                if change != pad_shift:
                    raise ValueError("ESP32 replay changed relative pad timing")
            skew = max(skew, abs(delta))
        if skew > _MAX_BOOT_SKEW_NS:
            raise ValueError("ESP32 replay exceeded boot timing budget")
        self.max_boot_skew_ns = max(self.max_boot_skew_ns, skew)

    def _validate(self, events: list[dict], scenario: Scenario) -> list[dict]:
        if len(events) > MAX_EVENTS:
            raise ValueError("ESP32 event budget exhausted")
        observed = [e for e in events if e["kind"] == "input"]
        if len(observed) != len(scenario.inputs):
            raise ValueError("missing or extra ESP32 input")
        for event, requested in zip(observed, scenario.inputs, strict=True):
            # icount shift=3: one virtual CPU tick spans eight nanoseconds.
            if (event["gpio"] != requested.gpio or event["level"] != requested.level
                    or not 0 <= event["at_ns"] - requested.at_ns <= 7):
                raise ValueError("ESP32 input timing or level mismatch")
        levels, drives = {}, []
        last = 0
        boot_reset = False
        for event in events:
            if not last <= event["at_ns"] < scenario.end_ns or event["kind"] not in ("gpio", "input", "reset"):
                raise ValueError("unmodelled ESP32 event, reset or time outside epoch")
            last = event["at_ns"]
            if event["kind"] == "input":
                continue
            if event["kind"] == "reset":
                if (boot_reset or event.get("detail") != "SW_CPU" or event.get("scope") != "app-cpu"
                        or levels.keys() != self.inputs | self.outputs
                        or any(drive["level"] in (0, 1) for drive in drives)):
                    raise ValueError("unexpected ESP32 reset")
                boot_reset = True
                continue
            pin, level = event["gpio"], event["level"]
            if (pin not in self.inputs | self.outputs or level not in (0, 1, "Z", "X")
                    or (pin in self.inputs and level in (0, 1))
                    or (level == "X" and levels.get(pin, "X") != "X")):
                raise ValueError("ambiguous or conflicting ESP32 drive")
            if pin not in levels and (last or level not in ("X", "Z")):
                raise ValueError("missing initial ESP32 pad")
            if pin in self.outputs and levels.get(pin, "Z") != level:
                if last == 0 and pin in levels:
                    raise ValueError("drive conflicts with initial undriven ESP32 pad")
                drives.append(event)
            levels[pin] = level
        if levels.keys() != self.inputs | self.outputs:
            raise ValueError("missing ESP32 pad")
        return drives


def qemu_adapter(root: Path, image: str, flash: bytes, *, target: str, inputs: set[int],
                 outputs: set[int]) -> Esp32Adapter:
    """Run a trusted assembled flash in the existing isolated, local-only Firmware Lab backend."""
    part = target_module(target)
    if not part or type(flash) is not bytes or len(flash) != part["flash_bytes"]:
        raise ValueError("invalid ESP32 image or target")
    backend = DockerBackend(image, store_label(root))
    pins = inputs | outputs
    mcu = {"pins": {str(pin): f"GPIO{pin}" for pin in pins}}
    fuse = efuse(b"\x02\x00\x00\x00\x00\x01", part["package"])
    engine = None

    def execute(scenario: Scenario) -> list[dict]:
        nonlocal engine
        run_id = uuid.uuid4().hex
        with staging(root, run_id) as marker, backend.stage(run_id, marker) as folder:
            folder.create("flash.bin", flash)
            folder.create("efuse.bin", fuse)
            folder.create("lab.script", lab_script(scenario, mcu).encode("ascii"))
            identity = backend.execute(run_id, folder, scenario.end_ns, list)
            if engine is not None and engine != identity:
                raise ValueError("ESP32 emulator changed during coupling")
            engine = identity
            return Stream(folder, scenario, pins, output_pins=outputs).finish()

    return Esp32Adapter(target, hashlib.sha256(flash).hexdigest(), inputs=inputs, outputs=outputs, execute=execute)
