"""Run the stream guest in the emulator and compare every edge with the frames it is specified to send.

The expected edges are calculated here, from the frame specification in README.md. Nothing is shared with the
guest or with the emulator's pulse generator model.
"""

import argparse
import hashlib
import json
import shutil
import tempfile
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

from tracecad.esp32 import emulator, flash, tap
from tracecad.pintrace import PinEvent

STRIP_GPIO = 18
REMOTE_GPIO = 19
# The GPIO matrix signals of RMT channels 3 and 4, as the tap names the source of a level.
SIGNALS = {STRIP_GPIO: "sig90", REMOTE_GPIO: "sig91"}
STRIP_TICK_NS = 25  # 80 MHz / 2
REMOTE_TICK_NS = 1000  # 80 MHz / 80
# The emulator's instruction clock makes an edge up to 7 ns late. A tick of the faster channel is an error.
EDGE_LIMIT_NS = STRIP_TICK_NS
RAMP_LENGTHS = (63, 64, 65, 96, 128, 200)
# ESP-IDF refills half of a 64-item block at a time, one threshold interrupt for each half.
HALF_BLOCK_ITEMS = 32
RUN_NS = 2_000_000_000
PARTS = ("bootloader", "partitions", "firmware")
MARKER = "LAB_RMT_STREAM"


class Entry(NamedTuple):
    level: int
    ticks: int


class Frame(NamedTuple):
    name: str
    gpio: int
    idle: int
    tick_ns: int
    entries: list[Entry]

    @property
    def items(self) -> int:
        return len(self.entries) // 2


class Edge(NamedTuple):
    t_ns: int
    level: int


class Comparison(NamedTuple):
    frame: str
    items: int
    edges: int
    max_error_ns: int


def strip_frame() -> Frame:
    """60 bytes, most significant bit first: 400/850 ns for a 0 and 800/450 ns for a 1."""
    data = [(37 * i + 11) % 256 for i in range(60)]
    entries = []
    for byte in data:
        for bit in f"{byte:08b}":
            high, low = (32, 18) if bit == "1" else (16, 34)
            entries += [Entry(1, high), Entry(0, low)]
    return Frame("strip", STRIP_GPIO, 0, STRIP_TICK_NS, entries)


def ramp_frame(items: int) -> Frame:
    """Item i is high for 40 + i ticks and low for 240 - i, so that no two items look alike."""
    entries = [entry for i in range(items) for entry in (Entry(1, 40 + i), Entry(0, 240 - i))]
    return Frame(f"ramp-{items}", STRIP_GPIO, 0, STRIP_TICK_NS, entries)


def remote_frame() -> Frame:
    """Three NEC messages as an infrared receiver gives them: idle high, least significant bit first."""
    entries = []
    for message in range(3):
        code = 0x10EF8877 ^ (message * 0x01010101)
        entries += [Entry(0, 9000), Entry(1, 4500)]
        for bit in range(32):
            entries += [Entry(0, 560), Entry(1, 1690 if code >> bit & 1 else 560)]
        entries += [Entry(0, 560), Entry(1, 20000)]
    return Frame("remote", REMOTE_GPIO, 1, REMOTE_TICK_NS, entries)


def expected_frames() -> list[Frame]:
    """Every frame in the order the guest starts it. The last three overlap: remote, strip and the longest ramp."""
    return [strip_frame(), *(ramp_frame(items) for items in RAMP_LENGTHS), remote_frame(),
            remote_frame(), strip_frame(), ramp_frame(RAMP_LENGTHS[-1])]


def frame_edges(frame: Frame) -> list[Edge]:
    """The level changes of a frame, timed from its start. The line rests at the idle level around it."""
    edges = []
    level, ticks = frame.idle, 0
    for entry in [*frame.entries, Entry(frame.idle, 0)]:
        if entry.level != level:
            edges.append(Edge(ticks * frame.tick_ns, entry.level))
            level = entry.level
        ticks += entry.ticks
    return edges


def interrupts(frame: Frame) -> int:
    """One threshold interrupt for each half block sent, and one for the end unless it falls on the last of them.

    The driver leaves the threshold interrupt on after its first long frame, so the shorter ramps have it too.
    """
    halves, rest = divmod(frame.items, HALF_BLOCK_ITEMS)
    return halves + (rest != 0)


def recorded_frames(events: Sequence[PinEvent], gpio: int) -> list[list[Edge]]:
    """Split a pad's changes into transmissions: the driver's start makes the first edge, the peripheral the rest."""
    frames: list[list[Edge]] = []
    for event in events:
        routed = event.source == SIGNALS[gpio]
        if event.gpio != gpio or not (routed or frames):
            continue
        if not routed or event.drive not in ("high", "low"):
            raise ValueError(f"GPIO{gpio} is {event.drive} from {event.source} at {event.t_ns} ns")
        if event.timed_by == "cpu" or not frames:
            frames.append([])
        frames[-1].append(Edge(event.t_ns, int(event.drive == "high")))
    # The idle level set while the driver configures the channel is an edge that nothing follows.
    return [frame for frame in frames if len(frame) > 1]


def compare(frame: Frame, recorded: Sequence[Edge]) -> Comparison:
    """Compare every edge by its distance from the frame's first one. Any extra, missing or inverted edge refuses."""
    expected = frame_edges(frame)
    if [edge.level for edge in recorded] != [edge.level for edge in expected]:
        raise ValueError(f"{frame.name}: {len(recorded)} edges recorded, {len(expected)} expected")
    origin = recorded[0].t_ns - expected[0].t_ns
    errors = [seen.t_ns - origin - wanted.t_ns for seen, wanted in zip(recorded, expected, strict=True)]
    worst = max(errors, key=abs)
    if abs(worst) >= EDGE_LIMIT_NS:
        raise ValueError(f"{frame.name}: edge {errors.index(worst)} is {worst} ns off")
    return Comparison(frame.name, frame.items, len(expected), abs(worst))


def compare_pads(events: Sequence[PinEvent]) -> list[Comparison]:
    results = []
    for gpio in (STRIP_GPIO, REMOTE_GPIO):
        frames = [frame for frame in expected_frames() if frame.gpio == gpio]
        recorded = recorded_frames(events, gpio)
        if len(recorded) != len(frames):
            raise ValueError(f"GPIO{gpio}: {len(recorded)} transmissions recorded, {len(frames)} expected")
        results += [compare(frame, edges) for frame, edges in zip(frames, recorded, strict=True)]
    return results


def check_guest_report(uart: str) -> dict[str, int]:
    """The interrupts the guest counted per frame, checked against the driver's refill scheme."""
    lines = [line.split() for line in uart.splitlines() if line.startswith(MARKER)]
    if not lines or lines[-1] != [MARKER, "DONE"]:
        raise ValueError("the guest did not finish")
    alone, overlapping = expected_frames()[:-3], expected_frames()[-3:]
    counts = {}
    for frame, (_, name, items, result, count) in zip([*alone, None], lines[:-1], strict=True):
        label = "both" if frame is None else frame.name
        wanted = sum(part.items for part in overlapping) if frame is None else frame.items
        if label.partition("-")[0] != name or int(items) != wanted or result != "0":
            raise ValueError(f"unexpected guest report for {label}")
        if frame is not None and int(count) != interrupts(frame):
            raise ValueError(f"{label}: {count} interrupts, {interrupts(frame)} expected")
        counts[label] = int(count)
    if counts["both"] > sum(interrupts(frame) for frame in overlapping):
        raise ValueError("both: more interrupts than events")
    return counts


def check_run(tap_text: str, uart: str) -> dict:
    decoded = tap.decode(tap_text, pins=[STRIP_GPIO, REMOTE_GPIO], duration_ns=RUN_NS, method="emulated-peripheral")
    if decoded.truncated or decoded.unmodelled:
        raise ValueError(f"unmodelled records: {[tuple(record.model_dump().values()) for record in decoded.unmodelled]}")
    comparisons = compare_pads(decoded.trace.events)
    return {"interrupts": check_guest_report(uart), "edges": sum(item.edges for item in comparisons),
            "max_error_ns": max(item.max_error_ns for item in comparisons),
            "frames": [item._asdict() for item in comparisons]}


def assemble(build: Path, workdir: Path) -> None:
    paths = {part: build / f"{part}.bin" for part in PARTS}
    digests = {f"{part}_sha256": hashlib.sha256(path.read_bytes()).hexdigest() for part, path in paths.items()}
    flash.assemble(workdir / "flash.bin", *paths.values(), **digests)
    (workdir / "efuse.bin").write_bytes(flash.efuse(b"\x02\x00\x00\x00\x00\x01", "pico-d4"))


def launch(build: Path, image: str, workdir: Path) -> tuple[str, str]:
    """One emulated run: its pin tap and its UART log."""
    assemble(build, workdir)
    outcome = emulator.run(emulator.Launch(workdir=workdir, end_ns=RUN_NS), emulator.Runtime(image=image))
    if outcome.status != "ended":
        raise ValueError(f"the emulator {outcome.status}: {outcome.stderr_tail[-500:]}")
    return (workdir / "tap.txt").read_text(), (workdir / "uart.log").read_text(errors="replace")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="the emulator image, for example trace-emulator:local")
    parser.add_argument("--build", required=True, type=Path, help="directory with the three .bin files of the guest")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--save", type=Path, help="directory that receives each run's tap and UART log")
    args = parser.parse_args()
    digests = []
    with tempfile.TemporaryDirectory(prefix="trace-rmt-stream-") as directory:
        for run in range(args.runs):
            workdir = Path(directory) / str(run)
            workdir.mkdir()
            tap_text, uart = launch(args.build, args.image, workdir)
            digests.append(hashlib.sha256(tap_text.encode()).hexdigest())
            if args.save:
                args.save.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(workdir / "tap.txt", args.save / f"tap-{run}.txt")
                shutil.copyfile(workdir / "uart.log", args.save / f"uart-{run}.log")
            try:
                result = check_run(tap_text, uart)
            except ValueError as error:
                print(json.dumps({"run": run, "tap_sha256": digests[-1], "pass": False, "reason": str(error)}))
                raise SystemExit(1) from None
            print(json.dumps({"run": run, "tap_sha256": digests[-1], "pass": True, **result}))
    if any(first != second for first, second in pairwise(digests)):
        print(json.dumps({"pass": False, "reason": "the runs differ"}))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
