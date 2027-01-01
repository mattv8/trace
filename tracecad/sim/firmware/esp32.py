"""Trusted ESP32 firmware as the guest of a closed loop, in the local, offline emulator image."""

import hashlib
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from pathlib import Path

from tracecad.esp32 import faults
from tracecad.esp32.flash import ESP32_PROFILE, assemble, efuse
from tracecad.firmware.execution import (
    OUTPUT_LIMIT,
    OUTPUTS,
    ContainerCleanupError,
    DockerBackend,
    RunFolder,
)
from tracecad.firmware.inventory import (
    EMULATOR_PARTS,
    inventory,
    target_emulator,
    target_module,
)
from tracecad.firmware.runner import staging, store_label

from .esp32_lab import (
    DETECTOR_MV,
    decode_run,
    flash_doubts,
    held_pull,
    lab_script,
    reset_tie_doubts,
)
from .history import (
    NS,
    Doubt,
    GuestRun,
    InputEvent,
    Observation,
    PadChange,
    loop_ends_s,
)
from .loop import GuestFailure

_FIRST_INPUT_ONLY_GPIO = 34
_SYNTHETIC_MAC = b"\x02\x00\x00\x00\x00\x01"
_BUILD_FILES = ("bootloader.bin", "partitions.bin", "firmware.bin")
_FLASH = "flash.bin"
# Supply and enable pads: ESP32-MINI-1 datasheet v1.8 table 3; ESP32-WROOM-32E and -32UE datasheet v2.1 table 3.
# NINA-W106 supply and reset: u-blox UBX-17065507-R17 Table 4.
_POWER_PADS = {"esp32-mini-1": ("3", "8"), "esp32-wroom-32e": ("2", "3"),
               "esp32-wroom-32ue": ("2", "3"), "nina-w106": ("10", "19")}
_NON_GROUND_PADS = {"nina-w106": ("9", "11", "15", "33")}


def require_coupling_target(target: str) -> None:
    """Only the classic ESP32 emulator models the circuit coupling signals."""
    if target_emulator(target) != ESP32_PROFILE:
        raise ValueError(f"UNSUPPORTED_TARGET: circuit coupling requires classic ESP32; {target} is unsupported")


def check_mapping(design: dict, coupling: dict) -> None:
    """Refuse a chip, target or pad that differs from the reviewed module table."""
    ref, target = coupling["ref"], coupling["target"]
    require_coupling_target(target)
    row = next((row for row in inventory(design) if row["ref"] == ref), None)
    module = next((part for part in EMULATOR_PARTS.values() if part["target"] == target), None)
    if row is None or module is None or row["target"] != target or row["issues"]:
        raise ValueError(f"UNSUPPORTED_TARGET: {ref} is not a reviewed {target} module")
    for pin in coupling["pins"]:
        gpio, pad = pin["gpio"], pin["pad"]
        if module["pads"].get(str(gpio)) != pad:
            raise ValueError(f"UNSUPPORTED_MAPPING: GPIO{gpio} is not pad {pad} of {target}")
        if "output" in pin and gpio >= _FIRST_INPUT_ONLY_GPIO:
            raise ValueError(f"UNSUPPORTED_MAPPING: GPIO{gpio} is an input-only pin")
    known = {pin["gpio"] for pin in (*coupling["pins"], *coupling.get("ignored", []))}
    for gpio, net in row["pins"].items():
        if int(gpio) not in known:
            raise ValueError(f"UNDECLARED: GPIO{gpio} of {ref} is connected to {net}. Declare it under pins, or under "
                             "ignored with the reason why the loop can leave it out")
    supply, enable = coupling["supply"], coupling.get("enable")
    family = next((family for family in _POWER_PADS if target.startswith(f"{family}-")), None)
    reviewed = _POWER_PADS.get(family)
    if reviewed and supply["pad"] != reviewed[0]:
        raise ValueError(f"UNSUPPORTED_MAPPING: pad {supply['pad']} is not the supply of {target}")
    if reviewed and enable and enable["pad"] != reviewed[1]:
        raise ValueError(f"UNSUPPORTED_MAPPING: pad {enable['pad']} is not the enable of {target}")
    if supply.get("ground_pad") in {*module["pads"].values(), *(reviewed or ()), *_NON_GROUND_PADS.get(family, ())}:
        raise ValueError(f"UNSUPPORTED_MAPPING: pad {supply['ground_pad']} is not a ground of {target}")
    if len(supply.get("detector_v", DETECTOR_MV)) != len(DETECTOR_MV):
        raise ValueError("UNSUPPORTED_MAPPING: the ESP32 brown-out detector has eight levels")


def assemble_flash(build: Path, target: str) -> bytes:
    """The raw flash image of a PlatformIO build directory, for the target's flash size."""
    module = target_module(target)
    if module is None:
        raise ValueError(f"UNSUPPORTED_TARGET: {target}")
    require_coupling_target(target)
    paths = [build / name for name in _BUILD_FILES]
    boot, table, firmware = (hashlib.sha256(path.read_bytes()).hexdigest() for path in paths)
    with tempfile.TemporaryDirectory() as directory:
        image = Path(directory) / _FLASH
        assemble(image, *paths, bootloader_sha256=boot, partitions_sha256=table, firmware_sha256=firmware,
                 size=module["flash_bytes"])
        return image.read_bytes()


def _read(folder: RunFolder, name: str) -> bytes:
    with folder.open(name) as source:
        data = source.read(OUTPUT_LIMIT + 1)
    if len(data) > OUTPUT_LIMIT:
        raise ValueError(f"oversized {name}")
    return data


class Esp32Firmware:
    """One flash image of a supported module, and the trusted emulator image that runs it.

    With prior_run_s the device has run alone for that time before, so its first boot has set up the flash.
    """

    def __init__(self, flash: bytes, target: str, *, image: str, work: Path, fault: str | None = None,
                 prior_run_s: float | None = None, backend=None, marker=None, look: Callable[[], None] | None = None):
        module = target_module(target)
        if not module or type(flash) is not bytes or len(flash) != module["flash_bytes"]:
            raise ValueError("FLASH: the image does not fit the flash of a supported target")
        require_coupling_target(target)
        if fault is not None and not faults.parse(fault):
            raise ValueError("FAULT: the fault schedule is empty")
        self.target, self.image_sha256 = target, hashlib.sha256(flash).hexdigest()
        self.engine: str | None = None
        self._files = {_FLASH: flash, "efuse.bin": efuse(_SYNTHETIC_MAC, module["package"])}
        self._work, self._marker, self._look = work, marker, look
        self._backend = backend if backend is not None else DockerBackend(image, store_label(work))
        if backend is None and not self._backend.ready():
            raise ValueError(f"EMULATOR: there is no local image {image}")
        if prior_run_s:
            self._files[_FLASH] = self._launch("", round(prior_run_s * NS), (_FLASH,), {})[_FLASH]
        self._options = {"faults": fault} if fault else {}
        self._prior_run_s = prior_run_s

    @property
    def evidence(self) -> dict:
        """What every run starts from."""
        return {"engine": self.engine, "image_sha256": self.image_sha256, "prior_run_s": self._prior_run_s,
                "flash_sha256": hashlib.sha256(self._files[_FLASH]).hexdigest()}

    def execute(self, script: str, horizon_ns: int) -> dict[str, bytes]:
        """Power on the same flash every time, run it to the horizon and return the emulator's records."""
        return self._launch(script, horizon_ns, OUTPUTS, self._options)

    def _launch(self, script: str, horizon_ns: int, wanted: Sequence[str], options: dict) -> dict[str, bytes]:
        run_id = uuid.uuid4().hex
        if self._look:
            self._look()
            if self.engine is not None:
                # A hosted seat runs one guest and restarts before it accepts the next history.
                deadline = time.monotonic() + 30
                while not self._backend.ready():
                    self._look()
                    if time.monotonic() >= deadline:
                        raise ValueError("EMULATOR: the coupling's emulator did not return")
                    time.sleep(0.1)
        marker_context = nullcontext(self._marker) if self._marker is not None else staging(self._work, run_id)
        with marker_context as marker, self._backend.stage(run_id, marker) as folder:
            for name, data in {**self._files, "lab.script": script.encode("ascii")}.items():
                folder.create(name, data)

            def pump():
                if self._look:
                    self._look()
                return []

            engine = self._backend.execute(run_id, folder, horizon_ns, pump, **options)
            if self.engine not in (None, engine):
                raise ValueError("the emulator changed during the coupling")
            self.engine = engine
            return {name: _read(folder, name) for name in wanted}


class Esp32Guest:
    """The declared chip of one coupling. Every run powers it on with a whole input history."""

    def __init__(self, firmware: Esp32Firmware, coupling: dict, horizon_s: float):
        if firmware.target != coupling["target"]:
            raise ValueError("FLASH: the firmware is assembled for another target")
        if coupling.get("image_sha256", firmware.image_sha256) != firmware.image_sha256:
            raise ValueError("FLASH: the image is not the one whose digest the coupling pins")
        self._firmware, self._horizon_ns = firmware, round(loop_ends_s(coupling["tolerance_s"], horizon_s) * NS)
        self._pins = frozenset(pin["gpio"] for pin in coupling["pins"])
        self.idle = GuestRun(tuple(PadChange(0, gpio, "Z", held_pull(gpio)) for gpio in sorted(self._pins)))

    def run(self, inputs: Sequence[InputEvent]) -> GuestRun:
        try:
            records = self._firmware.execute(lab_script(inputs), self._horizon_ns)
            run = decode_run(records["tap.txt"].decode("ascii"), records["lab.events"].decode("ascii"), inputs,
                             self._pins, self._horizon_ns)
        except (GuestFailure, ContainerCleanupError):
            raise
        except ValueError as error:
            raise GuestFailure(f"the emulator run failed: {error}") from error
        digests = {f"{name.partition('.')[0]}_sha256": hashlib.sha256(data).hexdigest() for name, data in records.items()}
        return replace(run, serial=records["uart.log"], evidence={**self._firmware.evidence, **digests})

    def doubts(self, inputs: Sequence[InputEvent], observation: Observation) -> list[Doubt]:
        return flash_doubts(inputs, observation) + reset_tie_doubts(observation)


@dataclass(frozen=True)
class Esp32Adapter:
    """Trusted firmware and the GPIO directions of the fixture it was written for."""

    firmware: Esp32Firmware
    inputs: frozenset[int]
    outputs: frozenset[int]

    @property
    def target(self) -> str:
        return self.firmware.target

    @property
    def image_sha256(self) -> str:
        return self.firmware.image_sha256

    def guest(self, coupling: dict, horizon_s: float) -> Esp32Guest:
        return Esp32Guest(self.firmware, coupling, horizon_s)


def qemu_adapter(root: Path, image: str, flash: bytes, *, target: str, inputs: set[int], outputs: set[int],
                 fault: str | None = None, prior_run_s: float | None = None) -> Esp32Adapter:
    """Trusted assembled firmware in the local, offline emulator image."""
    if inputs & outputs or not outputs or max(outputs) >= _FIRST_INPUT_ONLY_GPIO:
        raise ValueError("unsupported ESP32 GPIO direction")
    firmware = Esp32Firmware(flash, target, image=image, work=root, fault=fault, prior_run_s=prior_run_s)
    return Esp32Adapter(firmware, frozenset(inputs), frozenset(outputs))
