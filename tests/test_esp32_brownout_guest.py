"""The runner of the brown-out guest: what it reads from a run, and that it refuses a run that shows something else.

The records here are written by hand. The guest itself runs in the emulator, with run.py.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

RUN = Path(__file__).resolve().parents[1] / "firmware" / "esp32_guest" / "lab_brownout" / "run.py"


def load_run():
    spec = importlib.util.spec_from_file_location("lab_brownout_run", RUN)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guest = load_run()


def case(name: str):
    return next(case for case in guest.CASES if name in case.name)


ALONE = case("leaves the level 2.70 V alone")
TRIPS = case("trips the level 2.80 V")
POLLS = case("reads the detector")
SET_UP = "P 390000000 17 L N gpio c"


def records(of, *, tap=(SET_UP,), events=(), uart=()) -> dict[str, bytes]:
    """The records of a case whose script the emulator applied on time, with the detector's lines after the script's."""
    echo = sorted([*of.script.splitlines(), *events], key=lambda line: int(line.split()[1]))
    initial = [f"P 0 {gpio} X N iomux0 c" for gpio in range(40)]
    return {"tap.txt": "\n".join(["trace-tap 1", *initial, "R 0 f 1 1", *tap, ""]).encode(),
            "lab.events": "\n".join(["trace-lab 1", *echo, ""]).encode(),
            "uart.log": "\r\n".join([*uart, ""]).encode()}


def without(run: dict[str, bytes], name: str, text: str) -> dict[str, bytes]:
    assert text.encode() in run[name]
    return {**run, name: run[name].replace(text.encode(), b"")}


ALONE_RUN = records(ALONE, uart=["LAB_BROWNOUT START 1 reason=POWERON", "LAB_BROWNOUT READY level=5 interrupt"])
TRIPS_RUN = records(
    TRIPS, tap=[SET_UP, "R 900018704 2 1 12", "R 900025208 1 12 12"], events=["B 900000000 1 7", "B 920000000 0 7"],
    uart=["LAB_BROWNOUT START 1 reason=POWERON", "LAB_BROWNOUT READY level=7 interrupt", "", "Brownout detector was triggered",
          "", "LAB_BROWNOUT START 2 reason=BROWNOUT", "LAB_BROWNOUT READY level=7 interrupt"])
POLLS_RUN = records(
    POLLS, events=["B 900000000 1 7", "B 1000000000 0 7"],
    uart=["LAB_BROWNOUT START 1 reason=POWERON", "LAB_BROWNOUT READY level=7 polling", "LAB_BROWNOUT DETECTED 1",
          "LAB_BROWNOUT DETECTED 0"])


@pytest.mark.parametrize("of, run", [(ALONE, ALONE_RUN), (TRIPS, TRIPS_RUN), (POLLS, POLLS_RUN)])
def test_a_whole_run_shows_what_its_case_states(of, run):
    assert guest.observe(of, run) == of.seen


@pytest.mark.parametrize("added, field, value", [
    ({"tap": [SET_UP, "U 900000000 spi_flash 20 493bb"]}, "unmodelled", ("spi_flash",)),
    ({"tap": [SET_UP, "R 906820000 f 15 15"]}, "resets", (guest.DETECTOR_RESET,)),
    ({"tap": [SET_UP, "P 906820000 17 X N iomux0 c"]}, "pad", ("low", "unknown")),
    ({"events": ["B 900000000 1 5"]}, "detector", ("1 5",)),
    ({"uart": ["LAB_BROWNOUT START 1 reason=OTHER"]}, "says", ("START 1 reason=OTHER",)),
])
def test_each_record_changes_what_is_seen(added, field, value):
    run = records(ALONE, **{"uart": ["LAB_BROWNOUT START 1 reason=POWERON", "LAB_BROWNOUT READY level=5 interrupt"], **added})
    assert guest.observe(ALONE, run) == ALONE.seen._replace(**{field: value})


@pytest.mark.parametrize("run, reason", [
    ({**ALONE_RUN, "tap.txt": ALONE_RUN["tap.txt"] + b"U 900000000 rtc_cn"}, "tap"),
    ({**ALONE_RUN, "lab.events": ALONE_RUN["lab.events"].rstrip(b"\n")}, "event stream"),
    (without(ALONE_RUN, "lab.events", "trace-lab 1\n"), "event stream"),
    (without(ALONE_RUN, "lab.events", "V 900000000 2750\n"), "script"),
    (without(ALONE_RUN, "lab.events", "I 0 18 1\n"), "script"),
    ({**ALONE_RUN, "lab.events": ALONE_RUN["lab.events"].replace(b"V 900000000 2750", b"V 900000008 2750")}, "script"),
    ({**ALONE_RUN, "lab.events": ALONE_RUN["lab.events"].replace(b"V 900000000 2750", b"V 899999999 2750")}, "script"),
    ({**ALONE_RUN, "lab.events": ALONE_RUN["lab.events"].replace(b"V 900000000 2750", b"V 900000000 2751")}, "script"),
])
def test_records_without_the_whole_run_of_the_script_show_nothing(run, reason):
    with pytest.raises(ValueError, match=reason):
        guest.observe(ALONE, run)


def test_a_line_may_be_applied_at_the_next_instruction():
    late = {**ALONE_RUN, "lab.events": ALONE_RUN["lab.events"].replace(b"V 900000000 2750", b"V 900000007 2750")}
    assert guest.observe(ALONE, late) == ALONE.seen


@pytest.mark.parametrize("code, mv", list(enumerate(guest.LEVELS_MV)))
def test_every_level_is_tried_at_its_voltage_and_just_below(code, mv):
    at, below = (case(f"{text} {mv / 1000:.2f} V") for text in ("to the level", "1 mV below"))
    selected = [f"I 0 {gpio} 1" for bit, gpio in enumerate(guest.LEVEL_GPIOS) if code >> bit & 1]
    for tried, dip_mv in ((at, mv), (below, mv - 1)):
        lines = tried.script.splitlines()
        assert lines[:len(selected)] == selected
        assert lines[len(selected):] == ["V 0 3300", f"V 900000000 {dip_mv}", "V 920000000 3300"]
        assert tried.seen.unmodelled == (("flash_supply",) if dip_mv < 2700 else ())
    assert at.seen.detector == () and below.seen.detector == (f"1 {code}", f"0 {code}")


class Firmware:
    """Gives the runs of a list, one after the other."""

    runs: list[dict[str, bytes]]

    def __init__(self, *_, **__):
        self._next = 0

    def execute(self, *_):
        self._next += 1
        return self.runs[(self._next - 1) % len(self.runs)]


def run_main(monkeypatch, of, runs, count="2"):
    monkeypatch.setattr(Firmware, "runs", runs, raising=False)
    monkeypatch.setattr(guest, "Esp32Firmware", Firmware)
    monkeypatch.setattr(guest, "assemble_flash", lambda *_: b"")
    monkeypatch.setattr(guest, "CASES", (of,))
    monkeypatch.setattr(sys, "argv", ["run.py", "--image", "trace-emulator:test", "--build", ".", "--runs", count])
    guest.main()


@pytest.mark.parametrize("of, run", [(ALONE, ALONE_RUN), (TRIPS, TRIPS_RUN), (POLLS, POLLS_RUN)])
def test_equal_runs_that_show_the_case_pass(monkeypatch, capsys, of, run):
    run_main(monkeypatch, of, [run, run])
    assert json.loads(capsys.readouterr().out)["pass"] is True


@pytest.mark.parametrize("of, runs", [
    (TRIPS, [records(TRIPS), records(TRIPS)]),
    (TRIPS, [TRIPS_RUN, {**TRIPS_RUN, "tap.txt": TRIPS_RUN["tap.txt"] + b"P 990000000 4 L N gpio c\n"}]),
    (ALONE, [ALONE_RUN, without(ALONE_RUN, "lab.events", "V 900000000 2750\n")]),
    (ALONE, [{**ALONE_RUN, "tap.txt": ALONE_RUN["tap.txt"] + b"U 900000000 rtc_cn"}] * 2),
    (POLLS, [without(POLLS_RUN, "uart.log", "LAB_BROWNOUT DETECTED 0\r\n")] * 2),
    (POLLS, [without(without(POLLS_RUN, "uart.log", "LAB_BROWNOUT DETECTED 0\r\n"), "uart.log", "LAB_BROWNOUT DETECTED 1\r\n")] * 2),
])
def test_another_result_a_differing_run_or_missing_evidence_fails(monkeypatch, capsys, of, runs):
    with pytest.raises(SystemExit, match="1"):
        run_main(monkeypatch, of, runs)
    assert json.loads(capsys.readouterr().out)["pass"] is False


@pytest.mark.parametrize("count", ["0", "-1", "x"])
def test_a_count_that_runs_nothing_is_refused(monkeypatch, capsys, count):
    with pytest.raises(SystemExit, match="2"):
        run_main(monkeypatch, ALONE, [ALONE_RUN], count)
    assert capsys.readouterr().out == ""
