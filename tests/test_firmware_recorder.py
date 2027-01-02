"""The recorder of users' runs gives what stream.py gives for evidence, whenever somebody looks, and frees what it read."""

import bisect
import itertools
import json
import os
import random
import tracemalloc
from pathlib import Path

import pytest
from esp32_fixtures import initial_pads

from tracecad.firmware.execution import RunFolder
from tracecad.firmware.models import LONGEST_NS, Scenario, SerialCheck, evaluate
from tracecad.firmware.recorder import Recorder, SerialMatches, _Lab, _Tap
from tracecad.firmware.records import MAX_BATCH_EVENTS
from tracecad.firmware.stream import Stream

NAMES = ("tap.txt", "lab.events", "uart.log")
END_NS = 1000


def test_feedback_parser_keeps_source_internal():
    from tracecad.firmware.adapter import _lab_records, lab_events

    text = "trace-lab 1\nF 10 4 5 Z\nI 11 5 1\n"
    events = [{"at_ns": 10, "kind": "feedback", "gpio": 5, "level": "Z"},
              {"at_ns": 11, "kind": "input", "gpio": 5, "level": 1}]
    assert _lab_records(text, 100) == [(events[0], 4), (events[1], None)]
    assert lab_events(text, 100) == events


class Stage(RunFolder):
    """The files of an emulator that writes them step by step, and its clock."""

    def __init__(self, path: Path):
        super().__init__(os.open(path, os.O_RDONLY | os.O_DIRECTORY), path)
        self.now = None
        self.freed = {}

    def clock(self):
        return self.now

    def forget(self, name, offset):
        self.freed[name] = offset

    def write(self, name, data: bytes):
        with (self.path / name).open("ab") as target:
            target.write(data)


@pytest.fixture
def stage(tmp_path):
    result = Stage(tmp_path)
    yield result
    os.close(result.descriptor)


def test_lab_rejects_cr_separated_records_in_one_line(stage):
    stage.write("lab.events", b"trace-lab 1\nI 10 5 1\rI 11 5 0\n")
    with pytest.raises(ValueError):
        _Lab(stage, END_NS).read()


def test_lab_accepts_crlf_line(stage):
    stage.write("lab.events", b"trace-lab 1\nI 10 5 1\r\n")
    lab = _Lab(stage, END_NS)
    lab.read()
    assert list(lab.waiting) == [(10, ({"at_ns": 10, "kind": "input", "gpio": 5, "level": 1}, None))]


SCENARIO = {
    "id": "all", "end_ns": END_NS, "pulls": {"5": 1, "27": 0},
    "inputs": [{"at_ns": 0, "gpio": 27, "level": 1}, {"at_ns": 300, "gpio": 27, "level": 0}],
    "analog": [{"at_ns": 200, "gpio": 34, "mv": 1000}, {"at_ns": 200, "gpio": 35, "mv": 5}],
    "feedback": [{"output": 4, "input": 5, "delay_ns": 10, "inverted": True}],
    "checks": [{"kind": "pulse", "gpio": 4, "min_ns": 10}, {"kind": "level", "gpio": 18}, {"kind": "quiet", "gpio": 18},
               {"kind": "serial", "contains": "READY"}, {"kind": "serial", "excludes": "FAULT"}],
}
TAP = ("trace-tap 1\n" + initial_pads(g4="L N", g18="H N") + "R 0 f 1 1\n"
       "P 40 4 H N gpio p\nW 41 4 out\nP 60 4 L N gpio p\nP 60 4 H N gpio c\nP 100 4 Z N gpio c\nP 100 4 Z U gpio c\n"
       "U 120 rmt 0 1f\nP 130 27 L U gpio c\nP 140 27 Z U gpio c\nR 390 7 3 3\nP 390 25 Z N reset-pad c\nR 400 7 3 3\nP 400 25 Z N reset-pad c\nP 400 27 Z N reset-pad c\nP 450 4 X X gpio c\nR 500 2 3 14\n"
       "P 500 18 L N gpio p\nP 985 4 L N gpio c\n")
LAB = ("trace-lab 1\nI 0 5 1\nI 0 27 0\nI 0 27 1\nF 10 4 5 1\nF 50 4 5 0\nF 70 4 5 1\nF 71 4 5 0\nF 110 4 5 1\n"
       "A 200 34 1000\nA 201 35 5\nI 300 27 0\nF 460 4 5 X\nI 600 19 1\n")
UART = b"boot\nREADY\nmore\n"
PINS = {4, 5, 18, 27, 34}


@pytest.mark.parametrize("gpio", [*range(20), *range(21, 24), *range(25, 28), 32, 33])
def test_recorder_accepts_emulator_reset_pad(stage, gpio):
    reader = _Tap(stage, END_NS, {gpio}, {gpio})
    pads = initial_pads().replace(f"P 0 {gpio} Z N gpio p\n", f"P 0 {gpio} Z N reset-pad c\n")
    lines = ("trace-tap 1\n" + pads + "R 0 f 1 1\n"
             + f"R 1 7 3 3\nP 1 {gpio} Z N reset-pad c\n").splitlines()[1:]
    reader._decode(lines)
    assert reader._initial is None


@pytest.mark.parametrize("gpio", [20, 24, *range(28, 32), *range(34, 40)])
@pytest.mark.parametrize("initial", [True, False])
def test_recorder_rejects_unsupported_reset_pad(stage, gpio, initial):
    reader = _Tap(stage, END_NS, {gpio}, {gpio})
    pads = initial_pads()
    if initial:
        pads = pads.replace(f"P 0 {gpio} Z N gpio p\n", f"P 0 {gpio} Z N reset-pad c\n")
    tail = "" if initial else f"R 1 7 3 3\nP 1 {gpio} Z N reset-pad c\n"
    lines = ("trace-tap 1\n" + pads + "R 0 f 1 1\n" + tail).splitlines()[1:]
    with pytest.raises(ValueError, match="reset-pad"):
        reader._decode(lines)


@pytest.mark.parametrize(("gpio", "valid"), [(18, True), (21, True), (25, False), (33, False)])
def test_recorder_validates_hold_clear_pad(stage, gpio, valid):
    reader = _Tap(stage, END_NS, {gpio}, {gpio})
    lines = (initial_pads() + f"R 0 f 1 1\nW 1 {gpio} hold-clear\n").splitlines()
    if valid:
        reader._decode(lines)
    else:
        with pytest.raises(ValueError, match="register"):
            reader._decode(lines)


def drain(recorder):
    events, serial = [], b""
    while any(batch := recorder.poll()):
        events += batch[0]
        serial += batch[1]
    return events, serial


def finish(recorder, partial=False):
    events, serial = [], b""
    for batch in recorder.finish(partial):
        events += batch[0]
        serial += batch[1]
    return events, serial


def c6_run(stage, *, pins="", lab="B 10\nT 20 65\n", uart=b"A", terminal=True, clock=END_NS):
    scenario = Scenario.model_validate({
        "id": "c6", "end_ns": END_NS, "observe_from_ns": 100,
        "checks": [{"kind": "level", "gpio": 3, "level": 0}, {"kind": "quiet", "gpio": 3},
                   {"kind": "pulse", "gpio": 3, "min_ns": 50},
                   {"kind": "serial", "contains": "A"}, {"kind": "serial", "excludes": "X"}],
    })
    tap = ("trace-tap 1\n" + "".join(f"P 0 {gpio} Z N gpio c\n" for gpio in range(31))
           + "R 0 f 1 1\n" + pins).encode()
    end = f"E {END_NS} {len(tap)} {len(uart)}\n" if terminal else ""
    stage.write("tap.txt", tap)
    stage.write("lab.events", ("trace-lab 1\n" + lab + end).encode())
    stage.write("uart.log", uart)
    stage.now = clock
    recorder = Recorder(stage, scenario, {3}, profile="qemu-esp32c6", evidence=True)
    events, serial = finish(recorder)
    assert serial == uart
    result = evaluate(scenario, events, serial=recorder.serial_matches, restarted=recorder.restarted,
                      c6_evidence=recorder.c6_evidence)
    return [check["status"] for check in result["checks"]], events


def test_c6_rom_activity_cannot_answer_application_checks(stage):
    statuses, _ = c6_run(stage, lab="T 5 65\nT 6 88\n", uart=b"AX", pins="P 5 3 L N gpio c\n")
    assert statuses == ["unknown"] * 5


def test_c6_rom_output_and_pre_entry_gpio_do_not_count(stage):
    statuses, _ = c6_run(stage, lab="T 5 65\nB 10\n", pins="P 5 3 L N gpio c\n")
    assert statuses == ["unknown"] * 5


def test_c6_complete_valid_observations(stage):
    statuses, _ = c6_run(stage, pins="P 30 3 L N gpio c\nP 200 3 H N gpio c\nP 300 3 L N gpio c\n")
    assert statuses == ["pass", "fail", "pass", "pass", "pass"]


def test_c6_complete_quiet_drive_can_answer_absence(stage):
    statuses, _ = c6_run(stage, pins="P 30 3 L N gpio c\n", lab="B 10\nT 20 66\n", uart=b"B")
    assert statuses == ["pass", "pass", "fail", "fail", "pass"]


@pytest.mark.parametrize("kwargs", [{"terminal": False}, {"clock": None}, {"clock": 999}, {"clock": 1001}])
def test_c6_absence_needs_exact_terminal_evidence(stage, kwargs):
    statuses, _ = c6_run(stage, pins="P 30 3 L N gpio c\n", lab="B 10\nT 20 66\n", uart=b"B", **kwargs)
    assert statuses == ["unknown"] * 5


@pytest.mark.parametrize("kwargs", [{"terminal": False}, {"clock": None}, {}])
def test_c6_uncertainty_preserves_observed_failures(stage, kwargs):
    statuses, _ = c6_run(stage, pins="P 30 3 L N gpio c\nP 200 3 H N gpio c\nP 210 3 L N gpio c\nU 400 rmt 0 1\n",
                         lab="B 10\nT 20 88\n", uart=b"X", **kwargs)
    assert statuses == ["unknown", "fail", "fail", "unknown", "fail"]


def test_c6_release_and_software_reset(stage):
    statuses, events = c6_run(stage, pins="P 30 3 L N gpio c\nP 200 3 Z N gpio c\nR 300 f 3 3\n")
    assert statuses == ["unknown"] * 5
    assert {"at_ns": 200, "kind": "gpio", "gpio": 3, "level": "Z"} in events
    assert any(event["kind"] == "reset" and event["scope"] == "digital" for event in events)


@pytest.mark.parametrize("kwargs", [
    {"pins": "P 10 31 L N gpio c\n"}, {"pins": "R 300 f 3 4\n"},
    {"lab": "B 10\nB 20\nT 30 65\n"}, {"lab": "B 10\nT 20 66\n"},
    {"lab": "B 10\nT 20 65\nE 1000 0 1\n"}, {"lab": "B 10\nT 20 65\nE 99", "terminal": False},
    {"lab": "B 10\nT 20 65\nE 1000 0 1\n", "terminal": False},
])
def test_c6_corrupt_trace_is_an_error(stage, kwargs):
    with pytest.raises(ValueError):
        c6_run(stage, **kwargs)


def test_c6_gpio20_is_scriptable_only_on_c6():
    from tracecad.firmware.adapter import lab_script

    scenario = Scenario(id="c6", end_ns=100, inputs=[{"at_ns": 0, "gpio": 20, "level": 1}])
    mcu = {"pins": {"20": "signal"}, "target": "esp32-c6-mini-1-n4"}
    assert lab_script(scenario, mcu) == "I 0 20 1\n"
    with pytest.raises(ValueError):
        lab_script(scenario, {**mcu, "target": "esp32-mini-1-n4"})


def test_c6_does_not_invent_final_chip_time(stage):
    stage.write("tap.txt", ("trace-tap 1\n" + "".join(f"P 0 {gpio} Z N gpio c\n" for gpio in range(31))
                            + "R 0 f 1 1\n").encode())
    stage.write("lab.events", b"trace-lab 1\nB 10\n")
    stage.write("uart.log", b"")
    stage.now = 450
    recorder = Recorder(stage, Scenario(id="c6", end_ns=END_NS), {3}, profile="qemu-esp32c6")
    finish(recorder)
    assert recorder.reached_ns == 450
    assert recorder.c6_evidence == {"app_ns": 10, "terminal_ns": None}


@pytest.mark.parametrize("boot,reset,expected", [(True, False, "pass"), (False, False, "unknown"),
                                                (True, True, "unknown")])
def test_stm32_scripted_record(stage, boot, reset, expected):
    from tracecad.firmware.pins import STM32F411_TARGET, target_gpios

    scenario = Scenario(id="stm32", end_ns=END_NS, observe_from_ns=100,
                        inputs=[{"at_ns": 150, "gpio": 16, "level": 1}],
                        checks=[{"kind": "pulse", "gpio": 5, "min_ns": 50},
                                {"kind": "serial", "contains": "A"}])
    pulls = {13: "U", 14: "D", 15: "U", 20: "U"}
    tap = ("trace-tap 1\n" + "".join(
        f"P 0 {gpio} Z {pulls.get(gpio, 'N')} reset c\n" for gpio in sorted(target_gpios(STM32F411_TARGET))
    ) + "R 0 f 1 1\nP 20 5 L N gpio c\nP 200 5 H N gpio c\nP 300 5 L N gpio c\n"
        + ("R 400 f 3 3\n" if reset else "")).encode()
    lab = ("B 10\n" if boot else "") + "T 120 65\nI 150 16 1\n"
    stage.write("tap.txt", tap)
    stage.write("lab.events", f"trace-lab 1\n{lab}E {END_NS} {len(tap)} 1\n".encode())
    stage.write("uart.log", b"A")
    stage.now = END_NS
    recorder = Recorder(stage, scenario, {5, 16, 45, 112}, profile="renode-stm32f4")
    events, _ = finish(recorder)
    result = evaluate(scenario, events, serial=recorder.serial_matches, restarted=recorder.restarted,
                      c6_evidence=recorder.c6_evidence, target=recorder.target)
    assert [check["status"] for check in result["checks"]] == [expected, expected]
    if not boot:
        assert result["checks"][0]["detail"] == "STM32F4 application execution was not observed"


def test_c6_validates_input_time_within_icount_rounding(stage):
    scenario = Scenario(id="c6", end_ns=END_NS, inputs=[{"at_ns": 20, "gpio": 20, "level": 1}])
    stage.write("tap.txt", ("trace-tap 1\n" + "".join(f"P 0 {gpio} Z N gpio c\n" for gpio in range(31))
                            + "R 0 f 1 1\n").encode())
    stage.write("lab.events", b"trace-lab 1\nB 10\nI 900 20 1\n")
    stage.write("uart.log", b"")
    stage.now = END_NS
    recorder = Recorder(stage, scenario, {20}, profile="qemu-esp32c6")
    with pytest.raises(ValueError, match="scripted input"):
        finish(recorder)


def test_c6_unsupported_feedback_cannot_be_scripted():
    from tracecad.firmware.adapter import lab_script

    scenario = Scenario(id="c6", end_ns=100, feedback=[{"input": 2, "output": 3, "delay_ns": 1, "inverted": False}])
    with pytest.raises(ValueError, match="feedback"):
        lab_script(scenario, {"pins": {"2": "in", "3": "out"}, "target": "esp32-c6-mini-1-n4"})


def evidence(path, scenario, pins):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        stream = Stream(RunFolder(descriptor, path), scenario, pins)
        return stream, stream.finish()
    finally:
        os.close(descriptor)


def timed(events):
    return [event for event in events if event["kind"] != "uart"]


def same_as_evidence(recorder, events, serial, path, scenario, pins):
    stream, complete = evidence(path, scenario, pins)
    assert timed(events) == timed(complete)
    assert serial == stream.serial
    annotations = [event for event in events if event["kind"] == "uart"]
    assert sum(int(event["detail"].split()[0]) for event in annotations) == len(serial)
    assert all(event["detail"].endswith(" bytes (untimed)") for event in annotations)
    assert bool(annotations) == bool(serial)
    assert (recorder.restarted, recorder.inconclusive_feedback) == (stream.restarted, stream.inconclusive_feedback)
    assert [event["at_ns"] for event in events] == sorted(event["at_ns"] for event in events)
    assert evaluate(scenario, events, serial=recorder.serial_matches, restarted=recorder.restarted,
                    inconclusive_feedback=recorder.inconclusive_feedback) == evaluate(
        scenario, complete, serial=stream.serial, restarted=stream.restarted,
        inconclusive_feedback=stream.inconclusive_feedback)


def time_of(line: bytes) -> int:
    fields = line.split(b" ")
    return int(fields[1]) if fields[0] in (b"P", b"W", b"R", b"U", b"I", b"F", b"A") else 0


def replay(stage, contents, scenario, pins, cuts):
    """Write the files as an emulator does: all of them up to a time, some bytes beyond it, then the clock."""
    recorder, events, serial = Recorder(stage, scenario, pins), [], b""
    written = dict.fromkeys(NAMES, 0)
    times, offsets = {}, {}
    for name in NAMES[:2]:
        lines = contents[name].splitlines(keepends=True)
        times[name] = [time_of(line) for line in lines]
        offsets[name] = [0, *itertools.accumulate(map(len, lines))]
    for clock_ns, beyond in cuts:
        for name in NAMES[:2]:
            before = offsets[name][bisect.bisect_left(times[name], clock_ns)]
            until = max(written[name], min(len(contents[name]), before + beyond))
            stage.write(name, contents[name][written[name]:until])
            written[name] = until
        until = len(contents["uart.log"]) * clock_ns // scenario.end_ns
        stage.write("uart.log", contents["uart.log"][written["uart.log"]:until])
        written["uart.log"] = until
        stage.now = clock_ns
        more, text = drain(recorder)
        assert all(event["at_ns"] < clock_ns for event in more)
        assert sum(int(event["detail"].split()[0]) for event in more if event["kind"] == "uart") == len(text)
        assert recorder.reached_ns == clock_ns
        events += more
        serial += text
        assert stage.freed.get("uart.log", 0) == written["uart.log"]
        for name in NAMES[:2]:
            assert stage.freed.get(name, 0) >= offsets[name][bisect.bisect_left(times[name], clock_ns)]
    for name in NAMES:
        stage.write(name, contents[name][written[name]:])
    stage.now = scenario.end_ns
    more, text = finish(recorder)
    assert recorder.reached_ns == scenario.end_ns
    return recorder, events + more, serial + text


CONTENTS = {"tap.txt": TAP.encode(), "lab.events": LAB.encode(), "uart.log": UART}


def times_of(contents):
    return sorted({time_of(line) for name in NAMES[:2] for line in contents[name].splitlines()})


@pytest.mark.parametrize("beyond", [0, 1, 30, 10_000])
def test_a_look_at_any_moment_gives_the_same_record(tmp_path, beyond):
    scenario = Scenario.model_validate(SCENARIO)
    for number, at_ns in enumerate(moment + step for moment in times_of(CONTENTS) for step in (0, 1)):
        (folder := tmp_path / str(number)).mkdir()
        stage = Stage(folder)
        recorder, events, serial = replay(stage, CONTENTS, scenario, PINS, [(at_ns, beyond)])
        same_as_evidence(recorder, events, serial, folder, scenario, PINS)
        os.close(stage.descriptor)


def test_looking_all_the_time_gives_the_same_record(stage, tmp_path):
    scenario = Scenario.model_validate(SCENARIO)
    cuts = [(at_ns, at_ns % 7) for at_ns in range(END_NS)]
    recorder, events, serial = replay(stage, CONTENTS, scenario, PINS, cuts)
    same_as_evidence(recorder, events, serial, tmp_path, scenario, PINS)
    assert recorder.restarted and recorder.inconclusive_feedback


def peak_of(work):
    """What this work needs at most, beside what was there."""
    tracemalloc.start()
    try:
        work()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("tied", [True, False])
def test_events_that_have_to_wait_stay_in_the_file(stage, tied):
    """The clock stands still while megabytes arrive, or everything happens at one instant."""
    size, at_ns = 220_000, 5
    stage.write("lab.events", b"trace-lab 1\nI %d 19 1\nI %d 19 0\n" % (at_ns, at_ns))
    stage.write("tap.txt", b"trace-tap 1\n" + initial_pads(g4="L N").encode() + b"R 0 f 1 1\n")
    stage.now = at_ns
    recorder = Recorder(stage, Scenario(id="s", end_ns=LONGEST_NS), {4, 19})
    assert [event["at_ns"] for event in drain(recorder)[0]] == [0, 0]
    burst = b"".join(b"P %d 4 %b N gpio p\n" % (at_ns + (0 if tied else number // 7), b"HL"[number % 2:number % 2 + 1])
                     for number in range(size))
    assert len(burst) > 3 * 1024 * 1024
    stage.write("tap.txt", burst)
    assert peak_of(lambda: [recorder.poll() for _ in range(5)]) < 4 * 1024 * 1024
    assert recorder.reached_ns == at_ns and recorder.poll() == ([], b"")
    stage.now = LONGEST_NS
    chip = ((at_ns + (0 if tied else number // 7), "gpio", 1 - number % 2) for number in range(size))
    expected = itertools.chain(itertools.islice(chip, size if tied else 7), [(at_ns, "input", 1), (at_ns, "input", 0)], chip)

    def read_on():
        while batch := recorder.poll()[0]:
            assert len(batch) <= MAX_BATCH_EVENTS
            for event in batch:
                assert (event["at_ns"], event["kind"], event["level"]) == next(expected)

    assert peak_of(read_on) < 8 * 1024 * 1024
    assert next(expected, None) is None
    assert stage.freed["tap.txt"] == (stage.path / "tap.txt").stat().st_size


def test_batches_are_bounded_also_when_everything_happens_at_once(stage):
    scenario = Scenario(id="s", end_ns=LONGEST_NS)
    size = 3 * MAX_BATCH_EVENTS
    stage.write("lab.events", b"trace-lab 1\n")
    stage.write("tap.txt", b"trace-tap 1\n" + initial_pads(g4="L N").encode() + b"R 0 f 1 1\n" + b"P 9 4 H N gpio p\nP 9 4 L N gpio p\n" * (size // 2))
    stage.write("uart.log", b"x" * 10)
    stage.now = 10
    recorder, seen = Recorder(stage, scenario, {4}), []
    while any(batch := recorder.poll()):
        assert len(batch[0]) <= MAX_BATCH_EVENTS
        seen += timed(batch[0])
        assert recorder.reached_ns == (9 if len(seen) <= size else 10)
    assert len(seen) == size + 1


def test_many_events_need_little_memory(stage):
    scenario = Scenario(id="s", end_ns=LONGEST_NS, feedback=[{"output": 4, "input": 5, "delay_ns": 1, "inverted": False}])
    stage.write("tap.txt", b"trace-tap 1\n" + initial_pads(g4="L N").encode() + b"R 0 f 1 1\n")
    stage.write("lab.events", b"trace-lab 1\nF 1 4 5 0\n")
    levels = [(b"L", b"0"), (b"H", b"1")]
    pieces = 4
    for piece in range(pieces):
        times = range(10 + piece * 250_000, 10 + (piece + 1) * 250_000, 10)
        stage.write("tap.txt", b"".join(b"P %d 4 %b N gpio p\n" % (at_ns, levels[at_ns // 10 % 2][0]) for at_ns in times))
        stage.write("lab.events", b"".join(b"F %d 4 5 %b\n" % (at_ns + 1, levels[at_ns // 10 % 2][1]) for at_ns in times))
    stage.now = 10 + pieces * 250_000
    recorder, count = Recorder(stage, scenario, {4, 5}), 0
    tracemalloc.start()
    try:
        while events := recorder.poll()[0]:
            count += len(events)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert count == 200_003
    assert peak < 16 * 1024 * 1024


@pytest.mark.parametrize(("name", "old", "new"), [
    ("lab.events", "I 0 5 1\nI 0 27 0\n", "I 0 27 0\nI 0 5 1\n"),  # pulls in another order
    ("lab.events", "I 0 5 1\n", ""),  # a pull is missing
    ("lab.events", "I 300 27 0\n", ""),  # an input is missing
    ("lab.events", "I 300 27 0\n", "I 299 27 0\n"),  # too early
    ("lab.events", "I 300 27 0\n", "I 300 27 1\n"),  # another level
    ("lab.events", "I 600 19 1\n", "I 600 27 1\n"),  # one more than the script has
    ("lab.events", "A 200 34 1000\nA 201 35 5\n", "A 200 35 5\nA 201 34 1000\n"),
    ("lab.events", "A 201 35 5\n", ""),
    ("lab.events", "A 201 35 5\n", "A 201 35 5\nA 201 35 5\n"),
    ("lab.events", "F 50 4 5 0\n", ""),  # a feedback is missing
    ("lab.events", "F 50 4 5 0\n", "F 49 4 5 0\n"),
    ("lab.events", "F 50 4 5 0\n", "F 50 4 5 1\n"),
    ("lab.events", "F 50 4 5 0\n", "F 50 4 18 0\n"),  # a link that nobody asked for
    ("lab.events", "F 460 4 5 X\n", "F 460 4 5 X\nF 461 4 5 X\n"),
    ("lab.events", "F 460 4 5 X\n", ""),
    ("lab.events", "I 600 19 1\n", "I 1000 19 1\n"),  # after the end
    ("lab.events", "I 600 19 1\n", "I 600 19"),
    ("lab.events", "trace-lab 1\n", "trace-lab 2\n"),
    ("tap.txt", "trace-tap 1\n", ""),
    ("tap.txt", "R 0 f 1 1\n", ""),
    ("tap.txt", "R 0 f 1 1\n", "R 0 f 1 1\nR 0 f 1 1\n"),
    ("tap.txt", "P 0 39 Z N gpio p\n", ""),
    ("tap.txt", "P 0 39 Z N gpio p\n", "P 0 38 Z N gpio p\n"),
    ("tap.txt", "P 60 4 L N gpio p\n", "P 39 4 L N gpio p\n"),
    ("tap.txt", "P 60 4 L N gpio p\n", "P 60 40 L N gpio p\n"),
    ("tap.txt", "P 60 4 L N gpio p\n", "P 60 4 Q N gpio p\n"),
    ("tap.txt", "P 60 4 L N gpio p\n", "P 60 4 L N gpio q\n"),
    ("tap.txt", "P 60 4 L N gpio p\n", "P 60 4 L N gpio\n"),
    ("tap.txt", "W 41 4 out\n", "W 41 4 tuo\n"),
    ("tap.txt", "U 120 rmt 0 1f\n", "U 120 rmt 0 zz\n"),
    ("tap.txt", "P 400 27 Z N reset-pad c\n", "P 401 27 Z N reset-pad c\n"),
    ("tap.txt", "P 400 27 Z N reset-pad c\n", "P 400 25 Z N reset-pad c\n"),
    ("tap.txt", "P 985 4 L N gpio c\n", "P 1000 4 L N gpio c\n"),
    ("tap.txt", "P 985 4 L N gpio c\n", "P 980 4 L N gpio c\n"),  # its feedback had time to arrive
    ("tap.txt", "P 985 4 L N gpio c\n", "P 985 4 L"),
])
@pytest.mark.parametrize("cut_ns", [None, 1, 500])
def test_what_evidence_refuses_is_refused(tmp_path, name, old, new, cut_ns):
    scenario = Scenario.model_validate(SCENARIO)
    text = CONTENTS[name].decode()
    assert text.count(old) == 1
    contents = {**CONTENTS, name: text.replace(old, new).encode()}
    whole, looked = tmp_path / "whole", tmp_path / "looked"
    whole.mkdir()
    looked.mkdir()
    for part in NAMES:
        (whole / part).write_bytes(contents[part])
    with pytest.raises(ValueError):
        evidence(whole, scenario, PINS)
    stage = Stage(looked)
    with pytest.raises(ValueError):
        replay(stage, contents, scenario, PINS, [] if cut_ns is None else [(cut_ns, 0)])
    os.close(stage.descriptor)


def test_live_analog_script_is_validated_in_order_then_accepts_live_values():
    from tracecad.firmware.recorder import _Expected

    scenario = Scenario.model_validate({"id": "s", "end_ns": 100, "pulls": {"4": 1}, "analog": [
        {"at_ns": 0, "gpio": 32, "mv": 100}, {"at_ns": 0, "gpio": 33, "mv": 200},
    ]})
    events = [{"kind": "analog", "at_ns": 0, "pin": 32, "mv": 100},
              {"kind": "analog", "at_ns": 0, "pin": 33, "mv": 200},
              {"kind": "analog", "at_ns": 1, "pin": 32, "mv": 3300}]
    with pytest.raises(ValueError, match="analog"):
        _Expected(scenario, live=True).apply(events[1], None)
    pending = _Expected(scenario, live=True)
    pending.apply(events[0], None)
    with pytest.raises(ValueError, match="analog"):
        pending.apply(events[2], None)
    expected = _Expected(scenario, live=True)
    expected.apply(events[0], None)
    expected.apply({"kind": "input", "at_ns": 0, "gpio": 4, "level": 1}, None)
    for event in events[1:]:
        expected.apply(event, None)
    expected.finish()
    with pytest.raises(ValueError, match="initial pull"):
        _Expected(scenario).apply(events[0], None)
    strict = _Expected(scenario)
    strict.apply({"kind": "input", "at_ns": 0, "gpio": 4, "level": 1}, None)
    for event in events[:2]:
        strict.apply(event, None)
    with pytest.raises(ValueError, match="analog"):
        strict.apply(events[2], None)


def test_missing_files_and_changed_files_are_refused(stage, tmp_path):
    scenario = Scenario(id="s", end_ns=END_NS)
    recorder = Recorder(stage, scenario, {4})
    assert recorder.poll() == ([], b"") and recorder.reached_ns == 0
    with pytest.raises(ValueError, match="missing"):
        finish(recorder)
    stage.write("uart.log", b"abcdef")
    assert recorder.poll()[1] == b"abcdef"
    (tmp_path / "uart.log").write_bytes(b"abc")
    with pytest.raises(ValueError, match="truncated"):
        recorder.poll()
    (tmp_path / "other").write_bytes(b"abcdefgh")
    (tmp_path / "other").replace(tmp_path / "uart.log")
    with pytest.raises(ValueError, match="replaced"):
        recorder.poll()
    (tmp_path / "uart.log").unlink()
    with pytest.raises(ValueError, match="disappeared"):
        recorder.poll()
    stage.write("tap.txt", b"x" * 1000)
    with pytest.raises(ValueError, match="line"):
        Recorder(stage, scenario, {4}).poll()


def test_a_run_that_was_ended_keeps_its_record_up_to_the_last_clock(stage):
    scenario = Scenario.model_validate(SCENARIO)
    for name in NAMES:
        stage.write(name, CONTENTS[name][:-4])
    stage.now = 200
    recorder = Recorder(stage, scenario, PINS)
    events, serial = finish(recorder, partial=True)
    assert max(event["at_ns"] for event in events) == 140 and recorder.reached_ns == 200
    assert serial == UART[:-4]
    assert [event["detail"] for event in events if event["kind"] == "uart"] == [f"{len(serial)} bytes (untimed)"]


def test_a_run_that_was_ended_still_shows_a_wrong_echo(stage):
    scenario = Scenario.model_validate(SCENARIO)
    stage.write("tap.txt", TAP.encode())
    stage.write("lab.events", LAB.replace("I 300 27 0", "I 300 27 1").encode())
    stage.now = 400
    with pytest.raises(ValueError, match="scripted input"):
        finish(Recorder(stage, scenario, PINS), partial=True)


def test_a_floating_output_applies_the_pull_of_its_input(tmp_path):
    for pulls, applied in (({}, "Z"), ({"5": 1}, "1")):
        scenario = Scenario.model_validate({"id": "s", "end_ns": END_NS, "pulls": pulls,
                                            "feedback": [{"output": 4, "input": 5, "delay_ns": 0, "inverted": False}]})
        (folder := tmp_path / applied).mkdir()
        contents = {"tap.txt": ("trace-tap 1\n" + initial_pads() + "R 0 f 1 1\n").encode(), "uart.log": b"",
                    "lab.events": f"trace-lab 1\n{'I 0 5 1' + chr(10) if pulls else ''}F 0 4 5 {applied}\n".encode()}
        stage = Stage(folder)
        recorder, events, serial = replay(stage, contents, scenario, {4, 5}, [(1, 0)])
        same_as_evidence(recorder, events, serial, folder, scenario, {4, 5})
        os.close(stage.descriptor)


@pytest.mark.parametrize("pull", ["U", "D", "X"])
def test_scoped_undriven_pull_matches_stream_including_raw_level(tmp_path, stage, pull):
    scenario = Scenario(id="s", end_ns=END_NS, checks=[{"kind": "level", "gpio": 4}])
    contents = {
        "tap.txt": ("trace-tap 1\n" + initial_pads(g4="L N") + "R 0 f 1 1\n"
                    + f"P 100 4 Z {pull} gpio c\nP 100 4 Z {pull} gpio c\n").encode(),
        "lab.events": b"trace-lab 1\n",
        "uart.log": b"",
    }
    recorder, events, serial = replay(stage, contents, scenario, {4}, [(101, 0)])
    same_as_evidence(recorder, events, serial, tmp_path, scenario, {4})
    selected = [{key: value for key, value in event.items() if key != "detail"}
                for event in events if event["at_ns"] == 100]
    assert selected == [
        {"at_ns": 100, "kind": "gpio", "gpio": 4, "level": "Z"},
        {"at_ns": 100, "kind": "unknown", "gpio": 4, "reason": "undriven_pull", "pull": pull},
    ] * 2


def ended(tmp_path, tap, lab="", **changes):
    """The recorder after a whole run, compared with evidence."""
    scenario = Scenario.model_validate({"id": "s", "end_ns": END_NS, **changes})
    contents = {"tap.txt": f"trace-tap 1\n{initial_pads(g4='L N')}R 0 f 1 1\n{tap}".encode(),
                "lab.events": f"trace-lab 1\n{lab}".encode(), "uart.log": b""}
    stage = Stage(tmp_path)
    recorder, events, serial = replay(stage, contents, scenario, {4, 5}, [(500, 0)])
    same_as_evidence(recorder, events, serial, tmp_path, scenario, {4, 5})
    os.close(stage.descriptor)
    return recorder


def test_a_feedback_due_after_the_end_is_not_missing(tmp_path):
    link = {"output": 4, "input": 5, "delay_ns": 10, "inverted": False}
    assert ended(tmp_path, "P 995 4 H N gpio p\n", "F 10 4 5 0\n", feedback=[link]).inconclusive_feedback is False


def test_only_a_reset_of_the_first_processor_is_a_restart(tmp_path):
    assert ended(tmp_path, "R 20 2 3 14\n").restarted is False


def test_serial_checks_need_no_output_in_memory():
    draw = random.Random(3)
    for _ in range(3000):
        texts = ["".join(draw.choice("ab") for _ in range(draw.randrange(1, 6))) for _ in range(3)]
        checks = [SerialCheck(kind="serial", **{draw.choice(("contains", "excludes")): text}) for text in texts]
        scenario = Scenario(id="s", end_ns=9, checks=checks)
        data = bytes(draw.choice(b"abc") for _ in range(draw.randrange(14)))
        matches, start = SerialMatches(scenario.checks), 0
        while start < len(data):
            size = draw.randrange(1, 5)
            matches.feed(data[start:start + size])
            start += size
        for restarted in (False, True):
            assert evaluate(scenario, [], serial=matches, restarted=restarted) == evaluate(
                scenario, [], serial=data, restarted=restarted), json.dumps([texts, data.decode()])
