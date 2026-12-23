# SPDX-License-Identifier: GPL-2.0-or-later
"""Restart the ESP32 machine from its own programs, over and over, and check why and when each reset comes.

usage: reset-loop.py QEMU ROM_DIR

The qtests run no guest code, so they cannot see the clock skip ahead around a reset. Each program here writes to a pad
register to mark a moment, which the pin tap records, and is then reset:

- `hang` starts the watchdog of timer group 1 and sleeps. Its reset arms the boot watchdog of timer group 0, whose own
  reset would mean that the machine lost the boot's time before the ROM ran.
- `restart` starts the same watchdog with more time and asks for a software reset, which has to come at once.
- `app-reset` leaves the APP CPU runnable and requests its reset immediately after a marker.
"""

import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

FLASH_BYTES = 4 * 1024 * 1024
BOOTLOADER_OFFSET = 0x1000
LOAD_ADDRESS = 0x40080400

TIMG1_WDTCONFIG0 = 0x3FF60048
WATCHDOG_PRESCALER = 1 << 16
WATCHDOG_RESETS_SYSTEM = 0xE0000000  # enabled, stage 0 resets the system
TICKS_PER_MS = 40_000  # the ROM leaves the APB clock at 40 MHz
GPIO_PIN0 = 0x3FF44088
RTC_CNTL_OPTIONS0 = 0x3FF48000
SW_SYS_RST = 0x80000000
DPORT_APPCPU_CTRL_A = 0x3FF0002C
DPORT_APPCPU_CTRL_B = 0x3FF00030

DIGITAL_RESET = "7"
SOFTWARE_RESET, TIMER_GROUP_1_RESET = 3, 8
CPU_SOFTWARE_RESET = 12
RUN_NS = 4_000_000_000
MINIMUM_RESETS = 10
WALL_SECONDS = 300


class Program(NamedTuple):
    name: str
    values: tuple[int, ...]  # loaded into a2, a3, ...
    instructions: tuple[int, ...]
    cause: int
    earliest_ns: int
    latest_ns: int


class Reset(NamedTuple):
    cause: int
    delay_ns: int | None  # since the mark; None without one


MARK = 0x006632  # s32i a3, a6, 0
START_WATCHDOG = (
    0x016232,  # s32i a3, a2, 4   prescaler
    0x026242,  # s32i a4, a2, 8   ticks
    0x0020C0,  # memw
    0x006252,  # s32i a5, a2, 0   enable
)
HANG = Program(
    "hang",
    (TIMG1_WDTCONFIG0, WATCHDOG_PRESCALER, 2 * TICKS_PER_MS, WATCHDOG_RESETS_SYSTEM, GPIO_PIN0),
    (
        MARK,
        *START_WATCHDOG,
        0x007F00,  # waiti 15
        0xFFFE46,  # j     .-3
    ),
    TIMER_GROUP_1_RESET, 2_000_000, 2_100_000,
)
RESTART = Program(
    "restart",
    (TIMG1_WDTCONFIG0, WATCHDOG_PRESCALER, 100 * TICKS_PER_MS, WATCHDOG_RESETS_SYSTEM, GPIO_PIN0,
     RTC_CNTL_OPTIONS0, SW_SYS_RST),
    (
        *START_WATCHDOG,
        0x002792,  # l32i a9, a7, 0
        0x209980,  # or   a9, a9, a8
        MARK,
        0x0020C0,  # memw
        0x006792,  # s32i a9, a7, 0
        0xFFFF06,  # j    .
    ),
    SOFTWARE_RESET, 0, 100_000,
)
APP_RESET = Program(
    "app-reset",
    (DPORT_APPCPU_CTRL_B, 1, DPORT_APPCPU_CTRL_A, 0, GPIO_PIN0),
    (
        0x006232,  # s32i a3, a2, 0: unstall APP
        MARK,
        0x0020C0,  # memw
        0x006452,  # s32i a5, a4, 0: reset APP
        0x007F00,  # waiti 15
        0xFFFE46,  # j .-3
    ),
    CPU_SOFTWARE_RESET, 16, 16,
)
APP_RESET_BOOTS = 5
APP_RESET_RUN_NS = 1_000_000_000


def load_literal(register: int, literal: int, at: int) -> bytes:
    offset = (literal - ((at + 3) & ~3)) >> 2 & 0xFFFF
    return bytes([register << 4 | 1, offset & 0xFF, offset >> 8])


def flash_image(program: Program) -> bytes:
    """A flash whose bootloader image is the program in one segment."""
    count = len(program.values)
    entry = LOAD_ADDRESS + 4 * count
    segment = struct.pack(f"<{count}I", *program.values)
    segment += b"".join(load_literal(2 + index, LOAD_ADDRESS + 4 * index, entry + 3 * index) for index in range(count))
    segment += b"".join(instruction.to_bytes(3, "little") for instruction in program.instructions)
    segment += bytes(-len(segment) % 4)
    header = struct.pack("<BBBBI", 0xE9, 1, 2, 0x20, entry) + bytes([0xEE]) + bytes(15)
    image = header + struct.pack("<II", LOAD_ADDRESS, len(segment)) + segment
    checksum = 0xEF
    for byte in segment:
        checksum ^= byte
    image += bytes(15 - len(image) % 16) + bytes([checksum])
    return (b"\xff" * BOOTLOADER_OFFSET + image).ljust(FLASH_BYTES, b"\xff")


def digital_resets(tap: str) -> list[Reset]:
    resets, mark = [], None
    for record in (line.split() for line in tap.splitlines()):
        if record[0] == "W" and record[2:] == ["0", "pin"]:
            mark = int(record[1])
        elif record[0] == "R" and record[2] == DIGITAL_RESET:
            resets.append(Reset(int(record[3]), None if mark is None else int(record[1]) - mark))
            mark = None
    return resets


def run(qemu: str, rom_dir: str, program: Program, *, run_ns: int = RUN_NS) -> str:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "flash.bin").write_bytes(flash_image(program))
        subprocess.run(
            [qemu, "-L", rom_dir, "-machine", f"esp32,trace-end-ns={run_ns}", "-smp", "2", "-display", "none",
             "-monitor", "none", "-nic", "none", "-icount", "shift=3,align=off,sleep=off", "-seed", "1",
             "-rtc", "base=2026-01-01T00:00:00,clock=vm", "-drive", f"file={root}/flash.bin,if=mtd,format=raw",
             "-serial", f"file:{root}/uart.log", "-chardev", f"file,id=tap,path={root}/tap.txt",
             "-global", "driver=esp32.gpio,property=tap,value=tap"],
            stdin=subprocess.DEVNULL, check=True, timeout=WALL_SECONDS,
        )
        return (root / "tap.txt").read_text()


def app_reset_passes(tap: str) -> bool:
    mark = None
    observed = []
    marks = 0
    for record in (line.split() for line in tap.splitlines()):
        if record[0] == "W" and record[2:] == ["0", "pin"]:
            mark = int(record[1])
            marks += 1
        elif record[0] == "R" and record[1:] != ["0", "f", "1", "1"]:
            observed.append((None if mark is None else int(record[1]) - mark, record[2:]))
            mark = None
    expected = [(APP_RESET.earliest_ns, ["2", "1", str(APP_RESET.cause)])]
    print(f"app-reset: {observed}", flush=True)
    return marks == 1 and observed == expected


def passes(program: Program, resets: list[Reset]) -> bool:
    wrong = [reset for reset in resets if reset.cause != program.cause or reset.delay_ns is None
             or not program.earliest_ns <= reset.delay_ns <= program.latest_ns]
    print(f"{program.name}: {len(resets)} resets, {len(wrong)} with another cause or time {wrong[:3]}", flush=True)
    return len(resets) >= MINIMUM_RESETS and not wrong


def main() -> int:
    qemu, rom_dir = sys.argv[1:3]
    results = [passes(program, digital_resets(run(qemu, rom_dir, program))) for program in (HANG, RESTART)]
    results.extend(app_reset_passes(run(qemu, rom_dir, APP_RESET, run_ns=APP_RESET_RUN_NS))
                   for _ in range(APP_RESET_BOOTS))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
