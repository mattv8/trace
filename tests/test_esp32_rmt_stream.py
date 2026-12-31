"""The host comparison of the RMT streaming guest: a recorded run passes, and an altered one is refused.

The recording is one run of firmware/esp32_guest/lab_rmt_stream on the emulator with patches 0001 to 0019.
"""

import gzip
import importlib.util
import re
import sys
from pathlib import Path

import pytest

from tracecad.pintrace import PinEvent

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "tests" / "data" / "esp32_rmt_stream"


def load_run():
    spec = importlib.util.spec_from_file_location(
        "lab_rmt_stream_run", ROOT / "firmware" / "esp32_guest" / "lab_rmt_stream" / "run.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


stream = load_run()
TAP = gzip.decompress((DATA / "tap.txt.gz").read_bytes()).decode()
UART = (DATA / "uart.log").read_text()
LAST_NS = int(TAP.splitlines()[-1].split()[1])


# Two changes for each item. The guest sends strip and ramp-200 last on GPIO18, during the last remote frame.
STRIP_AND_RAMP = slice(-2 * (480 + 200), None)
FIRST_REMOTE = slice(-2 * 2 * 102, -2 * 102)
LAST_REMOTE = slice(-2 * 102, None)


def pad_times(gpio: int) -> list[int]:
    """The times of the changes that the pulse generator makes on a pad."""
    return [int(line.split()[1]) for line in TAP.splitlines() if re.match(rf"P \d+ {gpio} [HL] N sig", line)]


def tap_with_changes_moved(gpio: int, changes: slice, by_ns: int) -> str:
    """The recorded tap with some changes of one pad earlier or later."""
    moved = set(pad_times(gpio)[changes])
    header, *records = TAP.splitlines(keepends=True)
    timed = []
    for record in records:
        kind, time, rest = record.split(" ", 2)
        concerned = kind == "P" and rest.startswith(f"{gpio} ") and int(time) in moved
        timed.append((int(time) + (by_ns if concerned else 0), kind, rest))
    return header + "".join(f"{kind} {time} {rest}" for time, kind, rest in sorted(timed, key=lambda item: item[0]))


def edge(offset_ns: int, level: int):
    return stream.Edge(offset_ns, level)


def shifted(edges, index: int, by_ns: int):
    return [edge(item.t_ns + (by_ns if position == index else 0), item.level) for position, item in enumerate(edges)]


def test_recorded_run_matches_the_calculated_frames():
    result = stream.check_run(TAP, UART)
    assert [frame["items"] for frame in result["frames"]] == [480, 63, 64, 65, 96, 128, 200, 102, 102, 480, 200]
    # Every item has two edges on the pad, because both of its levels differ from their neighbours.
    assert result["edges"] == 2 * sum(frame["items"] for frame in result["frames"])
    assert result["max_error_ns"] <= 7


def test_strip_edges_start_with_the_first_byte():
    # The first byte is 11, 0b00001011: four zeros of 400 and 850 ns, then a one of 800 and 450 ns.
    assert stream.frame_edges(stream.strip_frame())[:11] == [
        edge(0, 1), edge(400, 0), edge(1250, 1), edge(1650, 0), edge(2500, 1), edge(2900, 0), edge(3750, 1),
        edge(4150, 0), edge(5000, 1), edge(5800, 0), edge(6250, 1)]


def test_remote_edges_are_low_marks_on_an_idle_high_line():
    # The first code is 0x10EF8877: its lowest bits are 1, 1, 1, 0.
    edges = stream.frame_edges(stream.remote_frame())
    starts = [0, 13_500, 15_750, 18_000, 20_250]
    assert edges[:10] == [item for start, mark in zip(starts, [9000, 560, 560, 560, 560], strict=True)
                          for item in (edge(start * 1000, 0), edge((start + mark) * 1000, 1))]
    assert edges[-1].level == 1


@pytest.mark.parametrize(("items", "count"), [(63, 2), (64, 2), (65, 3), (96, 3), (128, 4), (200, 7), (480, 15)])
def test_interrupts_follow_the_drivers_refills(items, count):
    entries = [stream.Entry(1, 1), stream.Entry(0, 1)] * items
    assert len(stream.Frame("any", stream.STRIP_GPIO, 0, 25, entries).interrupts_ns) == count


def test_comparison_measures_from_the_first_edge():
    frame = stream.ramp_frame(65)
    late = [edge(item.t_ns + 123_456 + position % 8, item.level)
            for position, item in enumerate(stream.frame_edges(frame))]
    assert stream.compare(frame, late).max_error_ns == 7


@pytest.mark.parametrize("offset", [-24, 24])
def test_comparison_accepts_tolerance_boundary(offset):
    frame = stream.ramp_frame(65)
    assert stream.compare(frame, shifted(stream.frame_edges(frame), 7, offset)).max_error_ns == 24


def test_comparison_refuses_a_block_that_was_sent_again():
    # A refill that comes too late leaves the first items in the block, and they go out a second time.
    frame = stream.ramp_frame(200)
    stale = frame._replace(entries=frame.entries[:128] + frame.entries[:64] + frame.entries[192:])
    with pytest.raises(ValueError, match="ramp-200: edge"):
        stream.compare(frame, stream.frame_edges(stale))


@pytest.mark.parametrize("alter", [
    lambda edges: shifted(edges, 7, 25),
    lambda edges: shifted(edges, 7, -25),
    lambda edges: edges[:7] + edges[9:],
    lambda edges: edges[:-1],
    lambda edges: [*edges, edge(edges[-1].t_ns + 1000, 1)],
    lambda edges: [edge(item.t_ns, 1 - item.level) for item in edges],
])
def test_comparison_refuses_an_altered_frame(alter):
    frame = stream.ramp_frame(65)
    with pytest.raises(ValueError, match="ramp-65"):
        stream.compare(frame, alter(stream.frame_edges(frame)))


@pytest.mark.parametrize(("record", "reason"), [
    (f"U {LAST_NS} rmt 1003 20\n", "unmodelled"),
    (f"P {LAST_NS} 19 X N sig91 p\n", "GPIO19 is unknown from sig91"),
    (f"P {LAST_NS} 18 H N gpio c\n", "GPIO18 is high from gpio"),
])
def test_recorded_run_with_a_foreign_record_is_refused(record, reason):
    with pytest.raises(ValueError, match=reason):
        stream.check_run(TAP + record, UART)


def test_tap_that_ends_in_the_middle_of_a_record_is_refused():
    # The recording ends after the last frame, so that only its last line tells.
    with pytest.raises(ValueError, match="incomplete tap"):
        stream.check_run(TAP[:-1], UART)


def test_run_without_one_frame_is_refused():
    lines = TAP.splitlines(keepends=True)
    first = next(index for index, line in enumerate(lines) if re.fullmatch(r"P \d+ 19 L N sig91 p\n", line))
    remote_only_configured = [line for index, line in enumerate(lines) if index < first or " 19 " not in line]
    with pytest.raises(ValueError, match="GPIO19: .* transmissions recorded, 2 expected"):
        stream.check_run("".join(remote_only_configured), UART)


@pytest.mark.parametrize(("old", "new", "reason"), [
    ("strip 480 0 15", "strip 480 0 14", "14 interrupts, 15 expected"),
    ("ramp 96 0 3", "ramp 96 263 3", "unexpected guest report for ramp-96"),
    ("both 782 0 26", "both 782 0 27", "both: 27 interrupts, 25 or 26 expected"),
    ("both 782 0 26", "both 782 0 24", "both: 24 interrupts, 25 or 26 expected"),
    ("both 782 0 26", "both 782 0 0", "both: 0 interrupts, 25 or 26 expected"),
    ("LAB_RMT_STREAM DONE", "", "did not finish"),
])
def test_guest_report_that_does_not_fit_is_refused(old, new, reason):
    assert UART.count(old) == 1
    with pytest.raises(ValueError, match=reason):
        stream.check_run(TAP, UART.replace(old, new))


def test_moving_nothing_leaves_a_run_that_passes():
    assert stream.check_run(tap_with_changes_moved(18, STRIP_AND_RAMP, 0), UART)["edges"] == 3960


def test_frames_sent_one_after_the_other_are_refused():
    # The last item of the remote frame ends without a change of the pad.
    remote_end = pad_times(19)[LAST_REMOTE][0] + stream.remote_frame().item_ends_ns[-1]
    after_remote = remote_end - pad_times(18)[STRIP_AND_RAMP][0] + 1000
    with pytest.raises(ValueError, match="strip and ramp-200 are not sent during remote"):
        stream.check_run(tap_with_changes_moved(18, STRIP_AND_RAMP, after_remote), UART)


def test_frames_that_start_before_the_remote_frame_are_refused():
    before_remote = pad_times(19)[LAST_REMOTE][0] - pad_times(18)[STRIP_AND_RAMP][0] - 1000
    with pytest.raises(ValueError, match="strip and ramp-200 are not sent during remote"):
        stream.check_run(tap_with_changes_moved(18, STRIP_AND_RAMP, before_remote), UART)


def test_overlap_without_a_common_refill_is_refused():
    # 20 ms earlier both frames still go out during the remote frame, but long before its first refill.
    with pytest.raises(ValueError, match="no refill of remote falls among those of strip and ramp-200"):
        stream.check_run(tap_with_changes_moved(18, STRIP_AND_RAMP, -20_000_000), UART)


def test_single_frames_that_overlap_are_refused():
    before_ramp_ends = pad_times(18)[STRIP_AND_RAMP.start - 1] - pad_times(19)[FIRST_REMOTE][0] - 1000
    with pytest.raises(ValueError, match="remote starts before ramp-200 has ended"):
        stream.check_run(tap_with_changes_moved(19, FIRST_REMOTE, before_ramp_ends), UART)


@pytest.mark.parametrize(("apart_ns", "fewest"), [(0, 25), (39_999, 25), (-39_999, 25), (40_000, 26), (-40_000, 26)])
def test_events_closer_than_a_half_block_may_share_an_interrupt(apart_ns, fewest):
    remote, strip, ramp = stream.overlapping_frames()
    ramp_refill = ramp.interrupts_ns[2]
    sent = [stream.Transmission(remote, 0, 0, 0),
            stream.Transmission(strip, 0, 0, 0),
            stream.Transmission(ramp, remote.interrupts_ns[0] - ramp_refill + apart_ns, 0, 0)]
    assert stream.overlapping_interrupts(sent[0], sent[1:]) == range(fewest, 27)


def test_pulse_between_two_frames_is_refused():
    # The processor drives the pad high and low again while the channel is idle.
    after = pad_times(18)[2 * 480 - 1] + 100_000
    lines = TAP.splitlines(keepends=True)
    index = next(i for i, line in enumerate(lines[1:], 1) if int(line.split()[1]) > after + 1000)
    pulse = [f"P {after} 18 H N sig90 c\n", f"P {after + 1000} 18 L N sig90 c\n"]
    with pytest.raises(ValueError, match="GPIO18 changes outside a transmission"):
        stream.check_run("".join([*lines[:index], *pulse, *lines[index:]]), UART)


@pytest.mark.parametrize("runs", ["0", "-1"])
def test_command_without_a_run_is_refused(runs, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["run.py", "--image", "none", "--build", "none", "--runs", runs])
    with pytest.raises(SystemExit) as stopped:
        stream.main()
    assert stopped.value.code == 2
    assert "--runs" in capsys.readouterr().err


def test_edges_before_the_first_frame_are_configuration():
    def event(t_ns, drive, source, timed_by):
        return PinEvent(t_ns=t_ns, gpio=19, drive=drive, pull="none", source=source, timed_by=timed_by)

    events = [event(1, "unknown", "unset", "cpu"), event(2, "low", "sig91", "cpu"), event(3, "high", "sig91", "cpu"),
              event(10, "low", "sig91", "cpu"), event(20, "high", "sig91", "peripheral")]
    assert stream.recorded_frames(events, 19) == [[edge(10, 0), edge(20, 1)]]
