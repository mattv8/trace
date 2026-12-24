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
HANDLED = {
    "tap": ["P 390000000 17 L N gpio c", "R 900018704 2 1 12", "R 900025208 1 12 12"],
    "events": ["V 0 3300", "V 900000000 2600", "B 900000000 1 7", "V 920000000 3300", "B 920000000 0 7"],
    "uart": ["LAB_BROWNOUT START 1 reason=POWERON", "Brownout detector was triggered",
             "LAB_BROWNOUT START 2 reason=BROWNOUT", "LAB_BROWNOUT READY level=7 interrupt"],
}
QUIET = {"tap": HANDLED["tap"][:1], "events": ["V 0 3300"], "uart": HANDLED["uart"][:1]}


def records(tap=(), events=(), uart=()) -> dict[str, bytes]:
    initial = [f"P 0 {gpio} X N iomux0 c" for gpio in range(40)]
    return {"tap.txt": "\n".join(["trace-tap 1", *initial, "R 0 f 1 1", *tap, ""]).encode(),
            "lab.events": "\n".join(["trace-lab 1", *events, ""]).encode(),
            "uart.log": "\r\n".join([*uart, ""]).encode()}


def case(name: str):
    return next(case for case in guest.CASES if name in case.name)


def test_a_handled_brownout_is_read_from_the_records():
    assert guest.observe(records(**HANDLED), 1800) == case("trips the level 2.80 V").seen


def test_a_run_without_an_event_is_the_default():
    assert guest.observe(records(**QUIET), 1800) == guest.Seen()


@pytest.mark.parametrize("part, line, field, value", [
    ("tap", "U 900000000 spi_flash 20 493bb", "unmodelled", ("spi_flash",)),
    ("tap", "R 906820000 f 15 15", "resets", (guest.DETECTOR_RESET,)),
    ("tap", "P 906820000 17 X N iomux0 c", "pad", ("low", "unknown")),
    ("events", "B 900000000 1 7", "detector", ("1 7",)),
    ("uart", "LAB_BROWNOUT START 2 reason=OTHER", "starts", ("POWERON", "OTHER")),
])
def test_each_record_changes_what_is_seen(part, line, field, value):
    run = {**QUIET, part: [*QUIET[part], line]}
    assert guest.observe(records(**run), 1800) == guest.Seen()._replace(**{field: value})


@pytest.mark.parametrize("code, mv", list(enumerate(guest.LEVELS_MV)))
def test_every_level_is_tried_at_its_voltage_and_just_below(code, mv):
    at, below = (case(f"{text} {mv / 1000:.2f} V") for text in ("to the level", "1 mV below"))
    selected = [f"I 0 {gpio} 1" for bit, gpio in enumerate(guest.LEVEL_GPIOS) if code >> bit & 1]
    for tried, dip_mv in ((at, mv), (below, mv - 1)):
        lines = tried.script.splitlines()
        assert lines[:len(selected)] == selected
        assert lines[len(selected):] == ["V 0 3300", f"V 900000000 {dip_mv}", "V 920000000 3300"]
    assert at.seen == guest.Seen() and below.seen.detector == (f"1 {code}", f"0 {code}")


class Firmware:
    """Gives the same records for every case, or the next ones of a list."""

    runs: list[dict[str, bytes]]

    def __init__(self, *_, **__):
        self._next = 0

    def execute(self, *_):
        self._next += 1
        return self.runs[(self._next - 1) % len(self.runs)]


@pytest.mark.parametrize("runs, passes", [
    ([HANDLED, HANDLED], True),
    ([QUIET, QUIET], False),
    ([HANDLED, {**HANDLED, "tap": [*HANDLED["tap"], "P 990000000 4 L N gpio c"]}], False),
])
def test_another_result_or_a_differing_run_fails(monkeypatch, capsys, runs, passes):
    monkeypatch.setattr(Firmware, "runs", [records(**run) for run in runs], raising=False)
    monkeypatch.setattr(guest, "Esp32Firmware", Firmware)
    monkeypatch.setattr(guest, "assemble_flash", lambda *_: b"")
    monkeypatch.setattr(guest, "CASES", (case("trips the level 2.80 V"),))
    monkeypatch.setattr(sys, "argv", ["run.py", "--image", "trace-emulator:test", "--build", ".", "--runs", "2"])
    if passes:
        guest.main()
    else:
        with pytest.raises(SystemExit, match="1"):
            guest.main()
    assert json.loads(capsys.readouterr().out)["pass"] is passes
