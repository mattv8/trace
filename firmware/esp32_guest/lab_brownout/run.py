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
SUPPLY_MV, DIP_MV, DEEP_DIP_MV = 3300, 2600, 2350
# The first start formats the NVS partition. A slow flash is idle again by then.
DIP_MS = 900
APP_CPU_ONLY = "R 2 "
IDF_RESTART, DETECTOR_RESET, POWER_CYCLE = "R 1 SW_CPU SW_CPU", "R f BROWNOUT BROWNOUT", "R f POWERON POWERON"


class Seen(NamedTuple):
    """What a run shows; the default is a run without any event."""

    starts: tuple[str, ...] = ("POWERON",)
    resets: tuple[str, ...] = ()
    detector: tuple[str, ...] = ()  # the output and the threshold code, at each change
    unmodelled: tuple[str, ...] = ()
    pad: tuple[str, ...] = ("low",)  # GPIO17: high while the last scan heard the access point


class Case(NamedTuple):
    name: str
    script: str
    seen: Seen
    run_ms: int = 1800


def inputs(level: int, *high: int) -> str:
    gpios = [gpio for bit, gpio in enumerate(LEVEL_GPIOS) if level >> bit & 1]
    return "".join(f"I 0 {gpio} 1\n" for gpio in (*gpios, *high))


def dip(mv: int, length_ms: float, at_ms: float = DIP_MS) -> str:
    return f"V 0 {SUPPLY_MV}\nV {round(at_ms * MS)} {mv}\nV {round((at_ms + length_ms) * MS)} {SUPPLY_MV}\n"


def handled(level: int, **changes) -> Seen:
    """ESP-IDF's interrupt handler restarts the chip once, with CPU resets, which leave the pads as they are."""
    return Seen(("POWERON", "BROWNOUT"), (IDF_RESTART,), (f"1 {level}", f"0 {level}"))._replace(**changes)


CASES = (
    Case("a dip to 2.60 V leaves the level 2.43 V alone", inputs(0) + dip(DIP_MV, 20), Seen()),
    Case("the same dip trips the level 2.80 V", inputs(7) + dip(DIP_MV, 20), handled(7)),
    *(Case(f"a dip to the level {mv / 1000:.2f} V does not trip it", inputs(code) + dip(mv, 20), Seen())
      for code, mv in enumerate(LEVELS_MV)),
    *(Case(f"a dip to 1 mV below {mv / 1000:.2f} V does", inputs(code) + dip(mv - 1, 20), handled(code))
      for code, mv in enumerate(LEVELS_MV)),
    Case("a supply that stays low restarts the chip in a loop, before setup()", inputs(0) + dip(DEEP_DIP_MV, 1000),
         handled(0, resets=(IDF_RESTART,) * 3), run_ms=2700),
    Case("the detector resets the chip itself", inputs(7, OWN_RESET) + dip(DIP_MV, 20),
         Seen(("POWERON", "BROWNOUT"), (DETECTOR_RESET,), ("1 7", "0 2"), pad=("low", "unknown", "low"))),
    Case("the supply is back within the detector's wait", inputs(7, OWN_RESET) + dip(DIP_MV, 2),
         Seen(detector=("1 7", "0 7"), unmodelled=("rtc_cntl",))),
    Case("the loop goes on and reads the detector", inputs(7, POLL) + dip(DIP_MV, 100), Seen(detector=("1 7", "0 7"))),
    Case("the radio hears nothing in the dip, and is not known to work after it",
         inputs(0, POLL, SCAN) + dip(DEEP_DIP_MV, 1000, 2000),
         Seen(detector=("1 0", "0 0"), unmodelled=("wifi",), pad=("low", "high", "low")), run_ms=3600),
    Case("the radio works again after a restart", inputs(0, SCAN) + dip(DEEP_DIP_MV, 20, 2000),
         handled(0, pad=("low", "high", "low", "high")), run_ms=3600),
    Case("a dip in a flash write", inputs(0) + f"I {DIP_MS * MS} {WRITE} 1\n" + dip(DEEP_DIP_MV, 20, DIP_MS + 100),
         handled(0, unmodelled=("spi_flash",))),
    Case("a dip after the flash is idle again", inputs(0) + f"I {DIP_MS * MS} {WRITE} 1\n" + dip(DEEP_DIP_MV, 20, DIP_MS + 400),
         handled(0), run_ms=2200),
    Case("the chip enable", inputs(0) + f"E {DIP_MS * MS} 0\nE {(DIP_MS + 100) * MS} 1\n",
         Seen(("POWERON", "POWERON"), (POWER_CYCLE,), pad=("low", "hiz", "unknown", "low"))),
)


def observe(records: dict[str, bytes], run_ms: int) -> Seen:
    decoded = tap.decode(records["tap.txt"].decode("ascii"), pins=[PAD_GPIO], duration_ns=run_ms * MS,
                         method="emulated-peripheral")
    uart = records["uart.log"].decode("ascii", errors="replace")
    events = (line.split(maxsplit=2) for line in records["lab.events"].decode("ascii").splitlines())
    return Seen(
        starts=tuple(re.findall(r"LAB_BROWNOUT START \d+ reason=(\w+)", uart)),
        resets=tuple(entry for entry in decoded.sequence if entry.startswith("R ") and not entry.startswith(APP_CPU_ONLY)),
        detector=tuple(event[2] for event in events if event[0] == "B"),
        unmodelled=tuple(record.block for record in decoded.unmodelled),
        pad=tuple(event.drive for event in decoded.trace.events),
    )


def run_case(case: Case, firmware: Esp32Firmware) -> tuple[Seen, str]:
    records = firmware.execute(case.script, case.run_ms * MS)
    return observe(records, case.run_ms), hashlib.sha256(records["tap.txt"]).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="the emulator image, for example trace-emulator:local")
    parser.add_argument("--build", required=True, type=Path, help="directory with the three .bin files of the guest")
    parser.add_argument("--runs", type=int, default=1, help="runs of each case, which must give the same tap")
    args = parser.parse_args()
    flash = assemble_flash(args.build, TARGET)
    failed = False
    with tempfile.TemporaryDirectory(prefix="trace-brownout-") as directory:
        firmware = Esp32Firmware(flash, TARGET, image=args.image, work=Path(directory))
        for case in CASES:
            runs = [run_case(case, firmware) for _ in range(args.runs)]
            seen, digest = runs[0]
            passed = seen == case.seen and all(run == runs[0] for run in runs)
            failed |= not passed
            print(json.dumps({"case": case.name, "pass": passed, "tap_sha256": digest,
                              **({} if passed else {"seen": seen._asdict(), "expected": case.seen._asdict()})}), flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
