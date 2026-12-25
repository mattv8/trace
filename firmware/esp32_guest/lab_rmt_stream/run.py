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
from itertools import accumulate, pairwise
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

    @property
    def item_ends_ns(self) -> list[int]:
        """When each item has been sent, from the start of the frame."""
        return [ticks * self.tick_ns for ticks in accumulate(entry.ticks for entry in self.entries)][1::2]

    @property
    def interrupts_ns(self) -> list[int]:
        """When the driver is interrupted: after each half block, and at the end unless that is the same moment.

        The driver leaves the threshold interrupt on after its first long frame, so the shorter ramps have it too.
        """
        ends = self.item_ends_ns
        refills = ends[HALF_BLOCK_ITEMS - 1::HALF_BLOCK_ITEMS]
        return refills if len(ends) % HALF_BLOCK_ITEMS == 0 else [*refills, ends[-1]]


class Edge(NamedTuple):
    t_ns: int
    level: int


class Transmission(NamedTuple):
    """A recorded frame that agrees with the calculated one."""

    frame: Frame
    start_ns: int
    edges: int
    max_error_ns: int

    @property
    def end_ns(self) -> int:
        return self.start_ns + self.frame.item_ends_ns[-1]

    @property
    def interrupts_ns(self) -> list[int]:
        return [self.start_ns + time for time in self.frame.interrupts_ns]


class Report(NamedTuple):
    """What the guest prints after it has sent `items` items, and how many interrupts it may have counted."""

    label: str
    items: int
    interrupts: range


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


def single_frames() -> list[Frame]:
    """The frames that the guest sends one after the other."""
    return [strip_frame(), *(ramp_frame(items) for items in RAMP_LENGTHS), remote_frame()]


def overlapping_frames() -> list[Frame]:
    """The frames that the guest sends last: the other two go out during the first one."""
    return [remote_frame(), strip_frame(), ramp_frame(RAMP_LENGTHS[-1])]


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
    # Until the first frame the driver configures the channel: its idle level is an edge that nothing follows.
    while frames and len(frames[0]) == 1:
        del frames[0]
    for frame in frames:
        if len(frame) == 1:
            raise ValueError(f"GPIO{gpio} changes outside a transmission at {frame[0].t_ns} ns")
    return frames


def compare(frame: Frame, recorded: Sequence[Edge]) -> Transmission:
    """Compare every edge by its distance from the frame's first one. Any extra, missing or inverted edge refuses."""
    expected = frame_edges(frame)
    if [edge.level for edge in recorded] != [edge.level for edge in expected]:
        raise ValueError(f"{frame.name}: {len(recorded)} edges recorded, {len(expected)} expected")
    origin = recorded[0].t_ns - expected[0].t_ns
    errors = [seen.t_ns - origin - wanted.t_ns for seen, wanted in zip(recorded, expected, strict=True)]
    worst = max(errors, key=abs)
    if abs(worst) >= EDGE_LIMIT_NS:
        raise ValueError(f"{frame.name}: edge {errors.index(worst)} is {worst} ns off")
    return Transmission(frame, origin, len(expected), abs(worst))


def compare_pads(events: Sequence[PinEvent], frames: Sequence[Frame]) -> list[Transmission]:
    """The transmission of each frame. The frames of one pad go out in the order given."""
    recorded = {gpio: recorded_frames(events, gpio) for gpio in SIGNALS}
    for gpio, transmissions in recorded.items():
        wanted = sum(frame.gpio == gpio for frame in frames)
        if len(transmissions) != wanted:
            raise ValueError(f"GPIO{gpio}: {len(transmissions)} transmissions recorded, {wanted} expected")
    remaining = {gpio: iter(transmissions) for gpio, transmissions in recorded.items()}
    return [compare(frame, next(remaining[frame.gpio])) for frame in frames]


def check_sequence(sent: Sequence[Transmission]) -> None:
    for earlier, later in pairwise(sent):
        if later.start_ns <= earlier.end_ns:
            raise ValueError(f"{later.frame.name} starts before {earlier.frame.name} has ended")


def check_overlap(longest: Transmission, others: Sequence[Transmission]) -> None:
    """The other frames go out during the longest one, and one of its refills falls among theirs."""
    names = " and ".join(item.frame.name for item in others)
    if others[0].start_ns <= longest.start_ns or longest.end_ns <= others[-1].end_ns:
        raise ValueError(f"{names} are not sent during {longest.frame.name}")
    refills = [time for item in others for time in item.interrupts_ns]
    if not any(refills[0] < time < refills[-1] for time in longest.interrupts_ns):
        raise ValueError(f"no refill of {longest.frame.name} falls among those of {names}")


def overlapping_interrupts(longest: Transmission, others: Sequence[Transmission]) -> range:
    """How many interrupts the overlapping frames can take.

    Two channels can share one when their events are close together. The strip shows how long an event waits at
    most: each of its refills came before the next half block was sent, or the pad would differ. Events at least
    that far apart need an interrupt each.
    """
    theirs = [time for item in others for time in item.interrupts_ns]
    half_block_ns = min(later - earlier for earlier, later in pairwise(strip_frame().interrupts_ns))
    shared = sum(any(abs(time - other) < half_block_ns for other in theirs) for time in longest.interrupts_ns)
    events = len(theirs) + len(longest.interrupts_ns)
    return range(events - shared, events + 1)


def check_guest_report(uart: str, expected: Sequence[Report]) -> dict[str, int]:
    """The interrupts that the guest counted for each report, checked against the driver's refill scheme."""
    lines = [line.split() for line in uart.splitlines() if line.startswith(MARKER)]
    if not lines or lines[-1] != [MARKER, "DONE"]:
        raise ValueError("the guest did not finish")
    counts = {}
    for report, (_, name, items, result, count) in zip(expected, lines[:-1], strict=True):
        if report.label.partition("-")[0] != name or int(items) != report.items or result != "0":
            raise ValueError(f"unexpected guest report for {report.label}")
        if int(count) not in report.interrupts:
            wanted = " or ".join(str(number) for number in report.interrupts)
            raise ValueError(f"{report.label}: {count} interrupts, {wanted} expected")
        counts[report.label] = int(count)
    return counts


def check_run(tap_text: str, uart: str) -> dict:
    decoded = tap.decode(tap_text, pins=[STRIP_GPIO, REMOTE_GPIO], duration_ns=RUN_NS, method="emulated-peripheral")
    if decoded.truncated:
        raise ValueError("incomplete tap: its last record is cut off")
    if decoded.unmodelled:
        raise ValueError(f"unmodelled records: {[tuple(record.model_dump().values()) for record in decoded.unmodelled]}")
    singles, overlapping = single_frames(), overlapping_frames()
    sent = compare_pads(decoded.trace.events, [*singles, *overlapping])
    check_sequence(sent[:len(singles)])
    longest, *others = sent[len(singles):]
    check_overlap(longest, others)
    reports = [Report(frame.name, frame.items, range(len(frame.interrupts_ns), len(frame.interrupts_ns) + 1))
               for frame in singles]
    reports.append(Report("both", sum(frame.items for frame in overlapping), overlapping_interrupts(longest, others)))
    return {"interrupts": check_guest_report(uart, reports), "edges": sum(item.edges for item in sent),
            "max_error_ns": max(item.max_error_ns for item in sent),
            "frames": [{"frame": item.frame.name, "items": item.frame.items, "start_ns": item.start_ns,
                        "edges": item.edges, "max_error_ns": item.max_error_ns} for item in sent]}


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


def positive(text: str) -> int:
    count = int(text)
    if count < 1:
        raise argparse.ArgumentTypeError("at least one run is needed")
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="the emulator image, for example trace-emulator:local")
    parser.add_argument("--build", required=True, type=Path, help="directory with the three .bin files of the guest")
    parser.add_argument("--runs", type=positive, default=3)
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
