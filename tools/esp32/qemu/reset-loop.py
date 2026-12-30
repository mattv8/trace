# SPDX-License-Identifier: GPL-2.0-or-later
"""Restart the ESP32 machine from its own programs, over and over, and check why and when each reset comes.

usage: reset-loop.py QEMU ROM_DIR

The qtests run no guest code, so they cannot see the clock skip ahead around a reset. Each program here writes to a pad
register to mark a moment, which the pin tap records, and is then reset:

- `hang` starts the watchdog of timer group 1 and sleeps. Its reset arms the boot watchdog of timer group 0, whose own
  reset would mean that the machine lost the boot's time before the ROM ran.
- `restart` starts the same watchdog with more time and asks for a software reset, which has to come at once.
- `app-reset` leaves the APP CPU runnable and requests its reset immediately after a marker.

`watch` causes no reset. It stores to a word with a data watchpoint, as ESP-IDF sets one at the end of a stack. While debug
exceptions are masked the stores go on and time passes; without the mask the next store raises the exception.

Two programs mark moments without end, under a lab script (E lines: the chip enable, V lines: the supply):

- `beat` runs on the PRO CPU with the brown-out detector's reset enabled. No mark may appear while the enable is low, and
  each fall and each dip of the supply has to reset the chip once, on time.
- `duet` keeps both CPUs busy. One more event in the script, without any effect, may not move a single record: a circuit
  simulation adds events and runs the script again.

`burst` sleeps while a lab script (U lines) sends bytes to UART0, whose receive timeout is longer than the time between two
bytes. Every byte has to arrive on time, although each one arms the timeout before the next byte has a timer.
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
TIMG0_WDTCONFIG0 = 0x3FF5F048
GPIO_PIN0 = 0x3FF44088
GPIO_PIN2 = 0x3FF44090
RTC_CNTL_OPTIONS0 = 0x3FF48000
SW_SYS_RST = 0x80000000
RTC_CNTL_BROWN_OUT = 0x3FF480D4
# Enabled at level 0, 2.43 V, with its reset 15 cycles of the 150 kHz slow clock after the fall.
DETECTOR_RESETS_CHIP = 0x440F0000
DETECTOR_WAIT_NS = 100_000
DPORT_APPCPU_CTRL_A = 0x3FF0002C
DPORT_APPCPU_CTRL_B = 0x3FF00030

DIGITAL_RESET = "7"
WHOLE_CHIP = "f"
SOFTWARE_RESET, TIMER_GROUP_1_RESET = 3, 8
CPU_SOFTWARE_RESET = 12
RUN_NS = 4_000_000_000
MINIMUM_RESETS = 10
WALL_SECONDS = 300


class Program(NamedTuple):
    name: str
    values: tuple[int, ...]  # loaded into a2, a3, ...
    instructions: tuple[int, ...]
    # Of the reset that the program itself causes, after its mark
    cause: int = 0
    earliest_ns: int = 0
    latest_ns: int = 0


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

WATCHED_WORD = 0x3FFB0000
BREAK_ON_STORE_TO_WORD = 0x8000003C  # DBREAKC
WATCH_STORES = 10
NOP = 0x0020F0
WATCH = Program(
    "watch",
    (GPIO_PIN0, WATCH_STORES, WATCHED_WORD, BREAK_ON_STORE_TO_WORD, TIMG0_WDTCONFIG0, GPIO_PIN2, LOAD_ADDRESS),
    (
        0x00A092,  # movi a9, 0
        0x006692,  # s32i a9, a6, 0   the boot watchdog off
        0x13E780,  # wsr  a8, vecbase
        0x006F90,  # rsil a9, 15      debug exceptions masked
        0x139040,  # wsr  a4, dbreaka0
        0x13A050,  # wsr  a5, dbreakc0
        0x002030,  # dsync
        0x006432,  # s32i a3, a4, 0   the watched store
        0xFFC332,  # addi a3, a3, -1
        0x006232,  # s32i a3, a2, 0   mark
        0xFF3356,  # bnez a3, the store
        0x006590,  # rsil a9, 5       debug exceptions, at level 6, not masked
        0x006432,  # s32i a3, a4, 0   the watched store
        0x006232,  # s32i a3, a2, 0   mark, not reached
        0xFFFF06,  # j    .
        *(NOP,) * 182,  # up to the debug exception's vector, 0x280 after the start
        0x006732,  # s32i a3, a7, 0   the other mark
        0xFFFF06,  # j    .
    ),
)
WATCH_RUN_NS = 450_000_000

BEAT_ITERATIONS = 20_000
BEAT = Program(
    "beat",
    (GPIO_PIN0, BEAT_ITERATIONS, 0, 0, TIMG0_WDTCONFIG0, RTC_CNTL_BROWN_OUT, DETECTOR_RESETS_CHIP, 0),
    (
        0x006692,  # s32i a9, a6, 0   the boot watchdog off
        0x006782,  # s32i a8, a7, 0   the detector on
        0x006232,  # s32i a3, a2, 0   mark
        0x204330,  # or   a4, a3, a3
        0xFFC442,  # addi a4, a4, -1
        0xFF9456,  # bnez a4, .-3
        0xFFFC06,  # j    the mark
    ),
)
BEAT_SCRIPT = """\
V 0 3300
E 500000000 0
E 800000000 1
V 1300000000 2400
V 1310000000 3300
E 1800000000 0
E 1801000000 1
V 2300000000 2400
V 2310000000 3300
"""
BEAT_RUN_NS = 2_800_000_000
POWER_ON, BROWN_OUT = ["1", "1"], ["15", "15"]
BEAT_RESETS = ((500_000_000, POWER_ON), (1_300_000_000 + DETECTOR_WAIT_NS, BROWN_OUT), (1_800_000_000, POWER_ON),
               (2_300_000_000 + DETECTOR_WAIT_NS, BROWN_OUT))
BEAT_LOW = ((500_000_000, 800_000_000), (1_800_000_000, 1_801_000_000))
# A CPU that runs applies an event at its next instruction boundary, 8 ns apart at the fixed shift.
LATEST_EVENT_NS = 7

DUET_VALUES = 11
DUET = Program(
    "duet",
    (GPIO_PIN0, BEAT_ITERATIONS, GPIO_PIN2, BEAT_ITERATIONS * 3 // 4, TIMG0_WDTCONFIG0, 0, DPORT_APPCPU_CTRL_A, 0, 0,
     LOAD_ADDRESS + 4 * DUET_VALUES, 1),
    (
        0x006692,  # s32i a9, a6, 0   the boot watchdog off
        0x03EBA0,  # rsr  a10, prid
        0x04ADA0,  # extui a10, a10, 13, 1
        0x011A56,  # bnez a10, the APP CPU's registers
        0x0368B2,  # s32i a11, a8, 12 the APP CPU starts here too
        0x0168C2,  # s32i a12, a8, 4
        0x026892,  # s32i a9, a8, 8
        0x0068C2,  # s32i a12, a8, 0
        0x006892,  # s32i a9, a8, 0
        0x000146,  # j    the mark
        0x202440,  # or   a2, a4, a4
        0x203550,  # or   a3, a5, a5
        0x006232,  # s32i a3, a2, 0   mark
        0x207330,  # or   a7, a3, a3
        0xFFC772,  # addi a7, a7, -1
        0xFF9756,  # bnez a7, .-3
        0xFFFC06,  # j    the mark
    ),
)
DUET_RUN_NS = 450_000_000
DUET_SCRIPT = "V 0 3300\n"
DUET_EXTRA_EVENTS = ("V 310000001 3300\n", "V 400000003 3300\n", "V 400000003 3300\nV 430000005 3300\n")

UART0 = 0x3FF40000
BAUD_RATE = 115_200
UART_CLOCK_DIVIDER = 0x0030015B  # 40 MHz / (347 + 3/16)
# Interrupt at 112 bytes, so the burst does not wake the CPU; a timeout after 6 * 8 bit times, 4.8 bytes
UART_TIMEOUT_WITHOUT_WAKING = 0x86000070
BURST = Program(
    "burst",
    (TIMG0_WDTCONFIG0, 0, UART0, UART_CLOCK_DIVIDER, UART_TIMEOUT_WITHOUT_WAKING),
    (
        0x006232,  # s32i a3, a2, 0   the boot watchdog off
        0x036432,  # s32i a3, a4, 12  no interrupt enabled
        0x056452,  # s32i a5, a4, 20  baud rate
        0x096462,  # s32i a6, a4, 36  receive threshold and timeout
        0x0020C0,  # memw
        0x007000,  # waiti 0
        0xFFFE46,  # j     .-3
    ),
)
BURST_START_NS = 420_000_000
BURST_BYTES = bytes(range(0x41, 0x41 + 21))
BITS_PER_BYTE = 10
BURST_SCHEDULE = tuple((BURST_START_NS + index * BITS_PER_BYTE * 1_000_000_000 // BAUD_RATE, byte)
                       for index, byte in enumerate(BURST_BYTES))
BURST_SCRIPT = "".join(f"U {at} {byte}\n" for at, byte in BURST_SCHEDULE)
BURST_RUN_NS = 430_000_000


class Recording(NamedTuple):
    tap: str
    lab_events: str  # empty without a lab script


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


def lab_arguments(root: Path, script: str) -> list[str]:
    (root / "lab.script").write_text(script)
    return ["-global", f"driver=esp32.gpio,property=lab-script,value={root}/lab.script",
            "-chardev", f"file,id=lab-events,path={root}/lab.events",
            "-global", "driver=esp32.gpio,property=lab-events,value=lab-events",
            "-chardev", "null,id=lab-control", "-global", "driver=esp32.gpio,property=lab-control,value=lab-control"]


def run(qemu: str, rom_dir: str, program: Program, *, run_ns: int = RUN_NS, script: str = "") -> str:
    return record(qemu, rom_dir, program, run_ns=run_ns, script=script).tap


def record(qemu: str, rom_dir: str, program: Program, *, run_ns: int, script: str) -> Recording:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "flash.bin").write_bytes(flash_image(program))
        subprocess.run(
            [qemu, "-L", rom_dir, "-machine", f"esp32,trace-end-ns={run_ns}", "-smp", "2", "-display", "none",
             "-monitor", "none", "-nic", "none", "-icount", "shift=3,align=off,sleep=off", "-seed", "1",
             "-rtc", "base=2026-01-01T00:00:00,clock=vm", "-drive", f"file={root}/flash.bin,if=mtd,format=raw",
             "-serial", f"file:{root}/uart.log", "-chardev", f"file,id=tap,path={root}/tap.txt",
             "-global", "driver=esp32.gpio,property=tap,value=tap", *(lab_arguments(root, script) if script else [])],
            stdin=subprocess.DEVNULL, check=True, timeout=WALL_SECONDS,
        )
        lab_events = (root / "lab.events").read_text() if script else ""
        return Recording((root / "tap.txt").read_text(), lab_events)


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


def watch_passes(tap: str) -> bool:
    marks = [line.split()[2] for line in tap.splitlines() if line.endswith((" 0 pin", " 2 pin"))]
    print(f"watch: marks {marks}", flush=True)
    return marks == ["0"] * WATCH_STORES + ["2"]


def beat_passes(tap: str) -> bool:
    records = [line.split() for line in tap.splitlines()[1:]]
    marks = [int(record[1]) for record in records if record[0] == "W"]
    resets = [(int(record[1]), record[3:]) for record in records if record[0] == "R"][1:]
    on_time = len(resets) == len(BEAT_RESETS) and all(
        causes == wanted and 0 <= at - due <= LATEST_EVENT_NS
        for (at, causes), (due, wanted) in zip(resets, BEAT_RESETS, strict=True))
    whole = all(record[2] == WHOLE_CHIP for record in records if record[0] == "R")
    held = [mark for mark in marks if any(low + LATEST_EVENT_NS < mark < high for low, high in BEAT_LOW)]
    starts = [0, *(high for _, high in BEAT_LOW), *(at for at, causes in resets if causes == BROWN_OUT), BEAT_RUN_NS]
    boots = [sum(start < mark < end for mark in marks) for start, end in zip(sorted(starts), sorted(starts)[1:], strict=False)]
    print(f"beat: {resets}, marks after each start {boots}, while held {held[:3]}", flush=True)
    return on_time and whole and not held and min(boots) > 0


def duet_passes(qemu: str, rom_dir: str) -> bool:
    alone = run(qemu, rom_dir, DUET, run_ns=DUET_RUN_NS, script=DUET_SCRIPT)
    marks = [sum(line.startswith("W ") and line.endswith(f" {pad} pin") for line in alone.splitlines()) for pad in (0, 2)]
    same = [run(qemu, rom_dir, DUET, run_ns=DUET_RUN_NS, script=DUET_SCRIPT + extra) == alone for extra in DUET_EXTRA_EVENTS]
    print(f"duet: {marks} marks of the two CPUs, unmoved by later events {same}", flush=True)
    return min(marks) > 0 and all(same)


def burst_passes(lab_events: str) -> bool:
    records = [line.split() for line in lab_events.splitlines()]
    arrivals = [(int(record[1]), int(record[2])) for record in records if record[0] == "U"]
    whole = [byte for _, byte in arrivals] == list(BURST_BYTES)
    delays = [at - due for (at, _), (due, _) in zip(arrivals, BURST_SCHEDULE, strict=False)]
    print(f"burst: {len(arrivals)} bytes, late by {delays} ns", flush=True)
    return whole and all(0 <= delay <= LATEST_EVENT_NS for delay in delays)


def main() -> int:
    qemu, rom_dir = sys.argv[1:3]
    results = [passes(program, digital_resets(run(qemu, rom_dir, program))) for program in (HANG, RESTART)]
    results.extend(app_reset_passes(run(qemu, rom_dir, APP_RESET, run_ns=APP_RESET_RUN_NS))
                   for _ in range(APP_RESET_BOOTS))
    results.append(watch_passes(run(qemu, rom_dir, WATCH, run_ns=WATCH_RUN_NS)))
    results.append(beat_passes(run(qemu, rom_dir, BEAT, run_ns=BEAT_RUN_NS, script=BEAT_SCRIPT)))
    results.append(duet_passes(qemu, rom_dir))
    results.append(burst_passes(record(qemu, rom_dir, BURST, run_ns=BURST_RUN_NS, script=BURST_SCRIPT).lab_events))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
