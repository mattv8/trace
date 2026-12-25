"""Run the brown-out guest in the emulator under scripted supplies, and compare what it does with what each case states.

usage: uv run python firmware/esp32_guest/lab_brownout/run.py --image IMAGE --build DIRECTORY
"""

import argparse
import hashlib
import json
import re
import tempfile
from pathlib import Path
from typing import NamedTuple

from tracecad.esp32 import tap
from tracecad.sim.firmware.esp32 import Esp32Firmware, assemble_flash

TARGET = "esp32-wroom-32e-n4"
MS = 1_000_000
PAD_GPIO = 17
LEVEL_GPIOS = (18, 19, 21)
OWN_RESET, POLL, SCAN, WRITE = 22, 13, 14, 23
LEVELS_MV = (2430, 2480, 2580, 2620, 2670, 2700, 2770, 2800)
HIGHEST = 7
# The dip trips the two highest levels, and the flash is still in its range.
SUPPLY_MV, DIP_MV, DEEP_DIP_MV = 3300, 2750, 2350
FLASH_MIN_MV = 2700
# The first start formats the NVS partition. A slow flash is idle again by then.
DIP_MS = 900
APP_CPU_ONLY = "R 2 "
IDF_RESTART, DETECTOR_RESET, POWER_CYCLE = "R 1 SW_CPU SW_CPU", "R f BROWNOUT BROWNOUT", "R f POWERON POWERON"
HANDLER_MESSAGE = "Brownout detector was triggered"
MESSAGE = re.compile(rf"^(?:LAB_BROWNOUT (.+?)|({HANDLER_MESSAGE}))\r?$", re.MULTILINE)
EVENTS_HEADER = "trace-lab 1\n"
SCRIPTED = ("E", "I", "V")
# A CPU that runs applies a line of the script at its next instruction.
LATEST_NS = 7


def started(count: int, reason: str, level: int, action: str = "interrupt") -> tuple[str, str]:
    return f"START {count} reason={reason}", f"READY level={level} {action}"


class Seen(NamedTuple):
    """What a run shows; the default is a run without any event, at the lowest level."""

    says: tuple[str, ...] = started(1, "POWERON", 0)  # the guest's messages, and that of ESP-IDF's handler
    resets: tuple[str, ...] = ()
    detector: tuple[str, ...] = ()  # the output and the threshold code, at each change
    unmodelled: tuple[str, ...] = ()
    pad: tuple[str, ...] = ("low",)  # GPIO17: high while the last scan heard the access point


class Case(NamedTuple):
    name: str
    script: str
    seen: Seen
    run_ms: int = 1800


class Line(NamedTuple):
    """A line of the lab script, or of the event stream that echoes it."""

    kind: str
    at_ns: int
    value: str


def inputs(level: int, *high: int) -> str:
    gpios = [gpio for bit, gpio in enumerate(LEVEL_GPIOS) if level >> bit & 1]
    return "".join(f"I 0 {gpio} 1\n" for gpio in (*gpios, *high))


def dip(mv: int, length_ms: float, at_ms: float = DIP_MS) -> str:
    return f"V 0 {SUPPLY_MV}\nV {round(at_ms * MS)} {mv}\nV {round((at_ms + length_ms) * MS)} {SUPPLY_MV}\n"


def low_enable(length_us: float) -> str:
    return f"E {DIP_MS * MS} 0\nE {DIP_MS * MS + round(length_us * 1000)} 1\n"


def flash_doubt(mv: int) -> tuple[str, ...]:
    """The guest runs from the flash, and the emulator does not know what that does below its range."""
    return ("flash_supply",) if mv < FLASH_MIN_MV else ()


def undisturbed(level: int, **changes) -> Seen:
    return Seen(started(1, "POWERON", level))._replace(**changes)


def handled(level: int, **changes) -> Seen:
    """ESP-IDF's interrupt handler restarts the chip once, with CPU resets, which leave the pads as they are."""
    return Seen((*started(1, "POWERON", level), HANDLER_MESSAGE, *started(2, "BROWNOUT", level)), (IDF_RESTART,),
                (f"1 {level}", f"0 {level}"))._replace(**changes)


def restarted_by_enable(**changes) -> Seen:
    return Seen(started(1, "POWERON", 0) * 2, (POWER_CYCLE,), pad=("low", "hiz", "unknown", "low"))._replace(**changes)


# ESP-IDF's handler reads the flash in the dip, and so do the first two of the three starts. Each start also sends what
# does not only read: the ROM ends the flash's power-down, and the bootloader disables writing. The first bootloader
# writes the status register before that, because the emulated flash keeps its write-enable bit after a write.
START_IN_A_DIP = ("flash_supply", "spi_flash", "spi_flash")
RESTARTS_IN_A_DIP = ("flash_supply", *START_IN_A_DIP, *("spi_flash",) * 3, *START_IN_A_DIP)
WRITE_REQUEST = f"I {DIP_MS * MS} {WRITE} 1\n"
# The request is still there after the restart, and the guest writes again.
WRITTEN_TWICE = (*started(1, "POWERON", HIGHEST), "WRITE OK", HANDLER_MESSAGE, *started(2, "BROWNOUT", HIGHEST), "WRITE OK")

CASES = (
    Case("a dip to 2.75 V leaves the level 2.70 V alone", inputs(5) + dip(DIP_MV, 20), undisturbed(5)),
    Case("the same dip trips the level 2.80 V", inputs(HIGHEST) + dip(DIP_MV, 20), handled(HIGHEST)),
    *(Case(f"a dip to the level {mv / 1000:.2f} V does not trip it", inputs(code) + dip(mv, 20),
           undisturbed(code, unmodelled=flash_doubt(mv))) for code, mv in enumerate(LEVELS_MV)),
    *(Case(f"a dip to 1 mV below {mv / 1000:.2f} V does", inputs(code) + dip(mv - 1, 20),
           handled(code, unmodelled=flash_doubt(mv - 1))) for code, mv in enumerate(LEVELS_MV)),
    Case("a supply that stays low restarts the chip in a loop, before setup()", inputs(0) + dip(DEEP_DIP_MV, 1000),
         handled(0, says=(*started(1, "POWERON", 0), *(HANDLER_MESSAGE,) * 3, *started(2, "BROWNOUT", 0)),
                 resets=(IDF_RESTART,) * 3, unmodelled=RESTARTS_IN_A_DIP), run_ms=2700),
    Case("the detector resets the chip itself", inputs(HIGHEST, OWN_RESET) + dip(DIP_MV, 20),
         Seen((*started(1, "POWERON", HIGHEST, "own-reset"), *started(2, "BROWNOUT", HIGHEST, "own-reset")), (DETECTOR_RESET,),
              ("1 7", "0 2"), pad=("low", "unknown", "low"))),
    Case("the supply is back within the detector's wait", inputs(HIGHEST, OWN_RESET) + dip(DIP_MV, 2),
         Seen(started(1, "POWERON", HIGHEST, "own-reset"), detector=("1 7", "0 7"), unmodelled=("rtc_cntl",))),
    Case("the loop goes on and reads the detector", inputs(HIGHEST, POLL) + dip(DIP_MV, 100),
         Seen((*started(1, "POWERON", HIGHEST, "polling"), "DETECTED 1", "DETECTED 0"), detector=("1 7", "0 7"))),
    Case("the radio hears nothing in the dip, and is not known to work after it",
         inputs(HIGHEST, POLL, SCAN) + dip(DIP_MV, 1000, 2000),
         Seen((*started(1, "POWERON", HIGHEST, "polling"), "DETECTED 1", "DETECTED 0"), detector=("1 7", "0 7"),
              unmodelled=("wifi",), pad=("low", "high", "low")), run_ms=3600),
    Case("the radio works again after a restart", inputs(HIGHEST, SCAN) + dip(DIP_MV, 20, 2000),
         handled(HIGHEST, pad=("low", "high", "low", "high")), run_ms=3600),
    Case("a dip in a flash write", inputs(HIGHEST) + WRITE_REQUEST + dip(DIP_MV, 20, DIP_MS + 100),
         handled(HIGHEST, says=WRITTEN_TWICE, unmodelled=("spi_flash",))),
    Case("a dip after the flash is idle again", inputs(HIGHEST) + WRITE_REQUEST + dip(DIP_MV, 20, DIP_MS + 400),
         handled(HIGHEST, says=WRITTEN_TWICE), run_ms=2200),
    Case("the chip enable", low_enable(100_000), restarted_by_enable()),
    Case("the chip enable for too short a time", low_enable(49.999), restarted_by_enable(unmodelled=("chip_pu",))),
    Case("the chip enable up too soon after the start", "E 0 0\nE 1000 1\n", Seen(unmodelled=("chip_pu",), pad=("unknown", "low"))),
)


def read_lines(text: str) -> list[Line]:
    fields = (line.split(maxsplit=2) for line in text.splitlines())
    return [Line(kind, int(at_ns), value) for kind, at_ns, value in fields]


def read_events(text: str) -> list[Line]:
    if not text.startswith(EVENTS_HEADER) or not text.endswith("\n"):
        raise ValueError("the event stream is not whole")
    return read_lines(text.removeprefix(EVENTS_HEADER))


def was_applied(script: str, events: list[Line]) -> bool:
    """Whether the emulator applied every line of the script, in order and on time, and no other."""
    wanted = sorted(read_lines(script), key=lambda line: line.at_ns)
    applied = [event for event in events if event.kind in SCRIPTED]
    return len(applied) == len(wanted) and all(
        (event.kind, event.value) == (line.kind, line.value) and 0 <= event.at_ns - line.at_ns <= LATEST_NS
        for event, line in zip(applied, wanted, strict=True))


def observe(case: Case, records: dict[str, bytes]) -> Seen:
    """What the records show. A ValueError says that they are not those of a whole run of the case's script."""
    decoded = tap.decode(records["tap.txt"].decode("ascii"), pins=[PAD_GPIO], duration_ns=case.run_ms * MS,
                         method="emulated-peripheral")
    if decoded.truncated:
        raise ValueError("the pin tap is not whole")
    events = read_events(records["lab.events"].decode("ascii"))
    if not was_applied(case.script, events):
        raise ValueError("the event stream does not echo the script")
    uart = records["uart.log"].decode("ascii", errors="replace")
    return Seen(
        says=tuple(own or handler for own, handler in MESSAGE.findall(uart)),
        resets=tuple(entry for entry in decoded.sequence if entry.startswith("R ") and not entry.startswith(APP_CPU_ONLY)),
        detector=tuple(event.value for event in events if event.kind == "B"),
        unmodelled=tuple(record.block for record in decoded.unmodelled),
        pad=tuple(event.drive for event in decoded.trace.events),
    )


def run_case(case: Case, firmware: Esp32Firmware) -> tuple[Seen, str]:
    records = firmware.execute(case.script, case.run_ms * MS)
    return observe(case, records), hashlib.sha256(records["tap.txt"]).hexdigest()


def judge(case: Case, firmware: Esp32Firmware, count: int) -> dict:
    """The result of a case, which passes if every run is whole, equals the first and shows what the case states."""
    try:
        runs = [run_case(case, firmware) for _ in range(count)]
    except ValueError as error:
        return {"case": case.name, "pass": False, "error": str(error)}
    seen, digest = runs[0]
    result = {"case": case.name, "pass": seen == case.seen and all(run == runs[0] for run in runs), "tap_sha256": digest}
    return result if result["pass"] else {**result, "seen": seen._asdict(), "expected": case.seen._asdict()}


def at_least_one(text: str) -> int:
    count = int(text)
    if count < 1:
        raise argparse.ArgumentTypeError("a case needs at least one run")
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="the emulator image, for example trace-emulator:local")
    parser.add_argument("--build", required=True, type=Path, help="directory with the three .bin files of the guest")
    parser.add_argument("--runs", type=at_least_one, default=1, help="runs of each case, which must give the same tap")
    args = parser.parse_args()
    flash = assemble_flash(args.build, TARGET)
    failed = False
    with tempfile.TemporaryDirectory(prefix="trace-brownout-") as directory:
        firmware = Esp32Firmware(flash, TARGET, image=args.image, work=Path(directory))
        for case in CASES:
            result = judge(case, firmware, args.runs)
            failed |= not result["pass"]
            print(json.dumps(result), flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
