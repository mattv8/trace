"""Explicit local-only, bounded ESP32 firmware smoke runner."""

from __future__ import annotations

import argparse
import json
import os
import selectors
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path

from tracecad.esp32.flash import _write_image

FLASH_SIZE = 4 * 1024 * 1024
FLASH_PROFILES = {"esp32-default-4m": FLASH_SIZE, "esp32-issi-16m": 16 * 1024 * 1024}
BOOTLOADER_OFFSET = 0x1000
ESP_IMAGE_MAGIC = 0xE9
OUTPUT_LIMIT = 65536
MAX_SECONDS = 30.0


def controller_report(output: bytes, expected_target: str) -> dict[str, object]:
    """Interpret only the controller fixture protocol, rejecting malformed events."""
    expected_checks = Counter({name: 1 for name in (
        "setup", "initialized", "boot_inhibited", "ready", "unknown", "door", "light", "lock",
        "maintenance", "released", "done",
    )})
    expected_checks.update({"busy": 3, "active": 3, "idle": 3})
    checks: Counter[str] = Counter()
    waits: dict[str, list[int]] = {}
    pulses: dict[int, list[int]] = {}
    targets: list[str] = []
    valid = True
    for line in output.splitlines():
        if b"TRACE_" not in line:
            continue
        try:
            parts = line.decode("ascii").split()
            if (len(parts) == 2 and parts[0] == "TRACE_TARGET"
                    and parts[1] in {"native-rmt", "timed-fake-rmt"}):
                targets.append(parts[1])
            elif (len(parts) == 3 and parts[0] == "TRACE_CHECK"
                    and parts[1] in expected_checks and parts[2] in ("0", "1")):
                checks[parts[1]] += 1
                valid &= parts[2] == "1"
            elif (len(parts) == 4 and parts[0] == "TRACE_WAIT"
                  and parts[1] in {"door", "light", "lock"}
                  and all(len(value) <= 10 for value in parts[2:])):
                valid &= parts[1] not in waits
                waits[parts[1]] = [int(value) for value in parts[2:]]
            elif (len(parts) == 8 and parts[0] == "TRACE_PULSE"
                  and parts[1] in {"25", "27", "32"}
                  and all(len(value) <= 10 for value in parts[2:])):
                pin = int(parts[1])
                valid &= pin not in pulses
                pulses[pin] = [int(value) for value in parts[2:]]
            else:
                valid = False
        except (ValueError, UnicodeDecodeError):
            valid = False
    valid &= checks == expected_checks
    valid &= set(waits) == {"door", "light", "lock"} and all(
        code == 0 and elapsed >= 0 for code, elapsed in waits.values()
    )
    expected = {25: (0, 80000, 1, 250000), 27: (1, 80000, 1, 250000),
                32: (2, 704000, 0, 2200000)}
    valid &= set(pulses) == set(expected)
    for pin, values in pulses.items():
        if pin not in expected or len(values) != 6:
            valid = False
            continue
        channel, ticks, low, planned = expected[pin]
        valid &= values[:5] == [channel, 250, ticks, low, planned]
        valid &= planned <= values[5] <= planned + 40000
    target = targets[0] if len(targets) == 1 else None
    valid &= target == expected_target and target == "timed-fake-rmt"
    model = {"native-rmt": "native-rmt/guest-driver",
             "timed-fake-rmt": "mock-rmt/guest-clock"}.get(target, "unknown")
    return {"pass": bool(valid), "checks": dict(checks), "waits": waits, "pulses": pulses,
            "target": target, "model": model,
            "measurement": "unsupported" if target == "native-rmt" else "mock" if target else "unknown"}


def backends() -> list[dict[str, object]]:
    """Report executable presence, not hardware support or fidelity."""
    names = (
        ("ngspice", "ngspice"),
        ("Espressif QEMU", "qemu-system-xtensa"),
        ("Renode", "renode"),
        ("PICSimLab", "picsimlab"),
    )
    return [
        {
            "name": name,
            "available": shutil.which(executable) is not None,
            "detail": f"Executable {executable} on PATH; presence does not establish compatibility.",
        }
        for name, executable in names
    ]


def make_flash(
    destination: Path, bootloader: Path, partitions: Path, firmware: Path,
    *, flash_profile: str = "esp32-default-4m",
) -> None:
    if flash_profile not in FLASH_PROFILES:
        raise ValueError("Unknown flash profile")
    images = ((BOOTLOADER_OFFSET, 0x8000, bootloader), (0x8000, 0x10000, partitions),
              (0x10000, FLASH_SIZE, firmware))
    regions = []
    for start, end, path in images:
        with path.open("rb") as source:
            content = source.read(end - start + 1)
        if not content or len(content) > end - start:
            raise ValueError(f"Invalid image size: {path.name}")
        regions.append((start, end, content))
    _write_image(destination, regions, FLASH_PROFILES[flash_profile])


def _bootloader_entry_line(flash: Path) -> bytes | None:
    with flash.open("rb") as source:
        source.seek(BOOTLOADER_OFFSET)
        header = source.read(8)
    if len(header) != 8 or header[0] != ESP_IMAGE_MAGIC:
        return None
    entry = int.from_bytes(header[4:8], "little")
    return f"entry 0x{entry:08x}".encode("ascii")


def _collect_output(qemu: Path, flash: Path, seconds: float) -> tuple[bytes, str, int]:
    command = [
        str(qemu.resolve()), "-machine", "esp32", "-drive",
        f"file={flash},if=mtd,format=raw", "-display", "none",
        "-monitor", "none", "-serial", "stdio", "-nic", "none",
    ]
    output = bytearray()
    deadline = time.monotonic() + seconds
    reason = "exited"
    # An open, unwritten pipe avoids ESP32 QEMU losing UART output on stdin EOF.
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, env={"PATH": "/usr/bin:/bin", "HOME": str(flash.parent)},
        start_new_session=True,
    ) as process:
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        reason = "timeout"
                        break
                    if not selector.select(remaining):
                        reason = "timeout"
                        break
                    chunk = os.read(process.stdout.fileno(), min(4096, OUTPUT_LIMIT + 1 - len(output)))
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > OUTPUT_LIMIT:
                        reason = "output_limit"
                        break
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
    return bytes(output), reason, process.returncode


def run_emulator(qemu: Path, flash: Path, seconds: float) -> dict[str, object]:
    bootloader_entry = _bootloader_entry_line(flash)
    output, reason, exit_code = _collect_output(qemu, flash, seconds)
    return {
        "termination": reason,
        "exit_code": exit_code,
        "output_bytes": min(len(output), OUTPUT_LIMIT),
        "bootloader_marker": bootloader_entry in output.splitlines(),
        "application_marker": b"app_main" in output.lower(),
        "limitations": [
            "Serial output is discarded; markers do not prove application correctness.",
            "QEMU does not reproduce the physical board, peripherals, Wi-Fi or timing.",
            "Trusted local binaries only; this is not an OS security sandbox.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--bootloader", required=True, type=Path)
    parser.add_argument("--partitions", required=True, type=Path)
    parser.add_argument("--firmware", required=True, type=Path)
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--flash-profile", choices=FLASH_PROFILES, default="esp32-default-4m")
    args = parser.parse_args()
    if not 0 < args.seconds <= MAX_SECONDS:
        parser.error(f"--seconds must be between 0 and {MAX_SECONDS}")
    try:
        with tempfile.TemporaryDirectory(prefix="trace-firmware-") as directory:
            flash = Path(directory) / "flash.bin"
            make_flash(flash, args.bootloader, args.partitions, args.firmware,
                       flash_profile=args.flash_profile)
            result = run_emulator(args.qemu, flash, args.seconds)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Firmware smoke could not start: {error}\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
