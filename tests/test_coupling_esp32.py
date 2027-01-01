"""The ESP32 guest: script lines out, pad states, resets and doubts in, and nothing assumed silently."""

import hashlib
from pathlib import Path

import pytest
from coupling_fixtures import (
    DRIVE,
    LEVELS,
    SUPPLY,
    coupling,
    initial_block,
)
from firmware_fakes import FakeBackend

from tracecad.cli import example
from tracecad.sim.firmware import esp32
from tracecad.sim.firmware.chip import ChipBoundary, Waveforms
from tracecad.sim.firmware.coupling_contracts import Coupling
from tracecad.sim.firmware.esp32_lab import (
    DETECTOR_MV,
    decode_run,
    flash_doubts,
    lab_script,
)
from tracecad.sim.firmware.history import InputEvent, Observation, PadChange
from tracecad.sim.firmware.loop import GuestFailure

END_NS = 1_000_000_000
GUEST_END_NS = 1_020_000_000  # The run ends at 1 s, the loop later.
POWER_ON = "R 0 f 1 1\n"
C6_TARGET = "esp32-c6-mini-1-n4"


def tap(*records, initial=None, sources=None):
    block = initial_block(initial or {}, sources or {})
    return "trace-tap 1\n" + block + POWER_ON + "".join(f"{record}\n" for record in records)


def lab(*records):
    return "trace-lab 1\n" + "".join(f"{record}\n" for record in records)


def decode(records=(), events=(), inputs=(), pins=(18,), initial=None, sources=None):
    return decode_run(tap(*records, initial=initial, sources=sources), lab(*events), inputs, frozenset(pins), END_NS)


def states(run, gpio=18):
    return [(pad.at_ns, pad.drive, pad.pull) for pad in run.pads if pad.gpio == gpio]


# Script

def test_script_carries_enable_supply_and_levels_in_time_order():
    inputs = (InputEvent(0, "detector", 0), InputEvent(0, "enable", 0), InputEvent(0, "gpio34", 0),
              InputEvent(1000, "detector", 8), InputEvent(1000, "enable", 1), InputEvent(5000, "gpio34", 1),
              InputEvent(7000, "detector", 3))
    assert lab_script(inputs).splitlines() == [
        "E 0 0", "V 0 2330", "I 0 34 0", "V 1000 3300", "E 1000 1", "I 5000 34 1", "V 7000 2600"]


def test_chip_switches_off_before_and_on_after_its_supply_changes_in_the_same_nanosecond():
    """Otherwise the brown-out detector of a chip that is off would still, or already, see the low supply."""
    inputs = (InputEvent(500, "detector", 0), InputEvent(500, "enable", 0), InputEvent(500, "gpio34", 0),
              InputEvent(900, "detector", 8), InputEvent(900, "enable", 1))
    assert lab_script(inputs).splitlines() == ["E 500 0", "V 500 2330", "I 500 34 0", "V 900 3300", "E 900 1"]


def test_every_supply_line_lies_between_the_levels_it_stands_for():
    levels = [2430, 2480, 2580, 2620, 2670, 2700, 2770, 2800]
    for count in range(9):
        mv = int(lab_script((InputEvent(5, "detector", count),)).split()[2])
        assert sum(mv > level for level in levels) == count
        assert mv not in levels


def test_chip_cannot_switch_twice_in_one_nanosecond():
    """The lines of one nanosecond switch the chip off first, so on and off would leave it on."""
    with pytest.raises(GuestFailure, match="within one nanosecond"):
        lab_script((InputEvent(0, "enable", 0), InputEvent(500, "enable", 1), InputEvent(500, "enable", 0)))


def test_chip_that_is_on_from_the_start_needs_no_enable_line():
    assert lab_script((InputEvent(0, "enable", 1), InputEvent(0, "gpio34", 1))) == "I 0 34 1\n"


# Pad states

def test_driven_and_released_states_are_taken_from_the_tap():
    run = decode(["P 100 18 Z N gpio c", "P 200 18 L N gpio c", "P 300 18 H U sig87 p", "P 400 18 Z U gpio c"])
    assert states(run) == [(0, "Z", "N"), (200, "0", "N"), (300, "1", "U"), (400, "Z", "U")]


@pytest.mark.parametrize("gpio, pull", [(18, "N"), (5, "U"), (4, "D"), (13, "D"), (27, "N"), (33, "N")])
def test_reset_state_of_any_pad_is_the_documented_one(gpio, pull):
    """The emulator says X for function 0. The datasheet disables every output at reset and lists the pulls."""
    run = decode([f"P 500 {gpio} L N gpio c"], pins=(gpio,), initial={gpio: "X X"}, sources={gpio: "iomux0"})
    assert states(run, gpio) == [(0, "Z", pull), (500, "0", "N")]


def test_pad_that_function_zero_drives_stays_unknown():
    run = decode(pins=(1,), initial={1: "X U"}, sources={1: "iomux0"})
    assert states(run, 1) == [(0, "X", "U")]


def test_output_being_configured_is_released_or_at_its_latched_level():
    """As ESP-IDF does it: latch, enable, select the output, and only then give the pad to the GPIO matrix."""
    run = decode(["W 1000 18 out", "W 1100 18 iomux", "W 1200 18 enable", "W 1300 18 out_sel", "P 9000 18 L N gpio c"],
                 initial={18: "X N"}, sources={18: "iomux0"})
    assert states(run) == [(0, "Z", "N"), (1200, "X", "N"), (1300, "Z0", "N"), (9000, "0", "N")]
    assert [change.unknown for change in run.pads] == [None, "drive", "drive", None]


@pytest.mark.parametrize("record, reason", [
    ("W 1400 18 out", "the latch changed after the output was selected"),
    ("", "a peripheral drives the pad"),
])
def test_configuration_without_a_proven_latch_stays_unknown(record, reason):
    driven = "P 9000 18 L N gpio c" if record else "P 9000 18 L N sig87 c"
    writes = ["W 1200 18 enable", "W 1300 18 out_sel", *([record] if record else []), driven]
    run = decode(writes, initial={18: "X N"}, sources={18: "iomux0"})
    assert states(run) == [(0, "Z", "N"), (1200, "X", "N"), (9000, "0", "N")], reason


def test_one_enable_write_that_leaves_the_pad_released_proves_it_never_drove():
    run = decode(["W 1200 18 enable", "W 1300 18 out_sel", "P 9000 18 Z N gpio c"], initial={18: "X N"}, sources={18: "iomux0"})
    assert states(run) == [(0, "Z", "N")]


def test_input_with_a_pull_is_never_reported_as_driven():
    """The pull changes while the pad is being set up. That says nothing new about its drive, which one write settles."""
    setup = ["W 500 18 pin", "W 520 18 enable", "W 530 18 out_sel", "W 890 18 iomux", "P 900 18 X D iomux0 c",
             "W 950 18 pin", "W 990 18 iomux", "P 1000 18 Z D gpio c"]
    run = decode(setup, initial={18: "X N"}, sources={18: "iomux0"})
    assert states(run) == [(0, "Z", "N"), (900, "Z", "D")]


def test_pull_that_changes_during_an_unknown_drive_is_kept():
    setup = ["W 520 18 enable", "W 525 18 enable", "W 530 18 out_sel", "P 900 18 X U iomux0 c", "P 1000 18 Z U gpio c"]
    run = decode(setup, initial={18: "X N"}, sources={18: "iomux0"})
    assert states(run) == [(0, "Z", "N"), (520, "X", "N"), (900, "X", "U"), (1000, "Z", "U")]


def test_a_second_enable_write_could_have_been_a_pulse():
    run = decode(["W 1200 18 enable", "W 1250 18 enable", "P 9000 18 Z N gpio c"], initial={18: "X N"}, sources={18: "iomux0"})
    assert states(run) == [(0, "Z", "N"), (1200, "X", "N"), (9000, "Z", "N")]


def test_held_or_routed_pads_stay_unknown():
    run = decode(["P 700 18 X X hold c"])
    assert states(run) == [(0, "Z", "N"), (700, "X", "X")]


def test_digital_reset_returns_the_pad_to_its_reset_state():
    run = decode(["P 100 18 H N gpio c", "R 5000 7 7 7", "P 5000 18 X N iomux0 c", "P 9000 18 L N gpio c"])
    assert states(run) == [(0, "Z", "N"), (100, "1", "N"), (5000, "Z", "N"), (9000, "0", "N")]


def test_pull_set_by_firmware_survives_a_digital_reset_as_unknown():
    """RTC pulls keep their value over a digital reset, so the reset table no longer applies to them."""
    run = decode(["W 50 27 rtcio", "P 60 27 L X gpio c", "R 5000 7 7 7", "P 5000 27 Z X reset-oe c"], pins=(27,))
    assert states(run, 27)[-1] == (5000, "Z", "X")


# Resets and doubts

def test_every_reset_names_its_origin():
    inputs = (InputEvent(0, "enable", 1), InputEvent(6000, "enable", 0), InputEvent(90_000, "enable", 1))
    run = decode(["R 1000 2 1 12", "R 2000 7 7 7", "R 3000 2 7 12", "R 4000 2 7 12", "R 4500 7 15 15", "R 5000 7 3 3",
                  "F 5500 0 begin", "R 5500 1 11 3", "F 5500 0 end", "R 6000 f 1 1"],
                 ["E 6000 0", "E 90000 1"], inputs)
    assert [reset.origin for reset in run.resets] == [
        "second core start", "watchdog", "second core start", "software", "brown-out detector", "software",
        "scheduled fault", "enable"]


@pytest.mark.parametrize("record, words", [
    ("R 5000 7 99 99", "UNKNOWN_99, digital"), ("R 5000 5 7 7", "TG0WDT_SYS, mask-5"), ("R 5000 7 5 5", "DEEPSLEEP, digital"),
    ("R 5000 7 7 99", "TG0WDT_SYS, digital"),  # Only the cause of the second CPU is unknown.
    ("R 5000 7 7 7", None), ("R 5000 1 12 99", None)])  # A reset of the first CPU alone has no cause for the second.
def test_reset_that_nobody_can_explain_is_a_doubt(record, words):
    """Found in review: its origin was called unknown, but the result still counted."""
    run = decode([record])
    assert [(doubt.start_s, words in doubt.text) for doubt in run.doubts if words] == ([(5e-6, True)] if words else [])
    assert bool(run.doubts) is bool(words)


def test_software_reset_during_a_brown_out_says_so():
    inputs = (InputEvent(0, "detector", 8), InputEvent(1000, "detector", 0), InputEvent(9000, "detector", 8))
    run = decode(["R 5000 7 3 3", "R 20000 7 3 3"], ["V 0 3300", "V 1000 2330", "B 1000 1 0", "V 9000 3300", "B 9000 0 0"],
                 inputs)
    assert [reset.origin for reset in run.resets] == ["software during brown-out", "software"]


def test_every_record_of_an_unmodelled_access_is_a_doubt_from_its_time_on():
    run = decode(["U 700 rtc_cntl 30 1", "U 900 rtc_cntl 30 1", "U 950 sens 54 0"])
    assert [doubt.start_s for doubt in run.doubts] == [7e-7, 9e-7, 9.5e-7]
    assert "rtc_cntl" in run.doubts[0].text


@pytest.mark.parametrize("record, words", [
    ("U 700 spi_flash 75 9c40", "a real flash may hold something else"),
    ("U 700 spi_flash 1 ffffffff", "a real flash may hold something else"),
    ("U 700 spi_flash 6 0", "a real flash may hold something else"),  # A command that starts no change.
    ("U 700 rtc_cntl d4 1", "brown-out detector's own reset"),
    ("U 700 wifi 88 80", "radio"),
    ("U 700 chip_pu 0 4e20", "enable pulse may be too short"),
    ("U 700 flash_supply 0 2600", "read code or data from its flash while this had no valid supply"),
    ("U 700 flash_supply 1 2600", "sent its flash a command while this had no valid supply"),
    ("U 700 sens 54 0", "does not model an access of sens"),
])
def test_doubt_says_what_is_not_known(record, words):
    (doubt,) = decode([record]).doubts
    assert words in doubt.text
    assert doubt.execution is ("read code" in words)


def test_every_change_of_the_flash_without_a_valid_supply_is_a_doubt_that_no_reset_ends():
    """One dip can have several records of each kind: one for every restart in it, and one for every write."""
    run = decode(["U 1000 flash_supply 0 2600", "U 2000 spi_flash 2 af0", "U 3000 spi_flash 20 9c40", "R 5000 7 15 15", "U 9000 flash_supply 0 2600"])
    assert [(doubt.start_s, doubt.execution) for doubt in run.doubts] == [(1e-6, True), (2e-6, False), (3e-6, False), (9e-6, True)]


def test_each_dip_in_which_code_ran_from_the_flash_is_a_doubt_of_its_own():
    """Found in review: only the first one was kept, and an accepted reset can excuse that. A command counts for good."""
    run = decode(["U 1000 flash_supply 0 2330", "U 50000 flash_supply 0 2550", "U 60000 flash_supply 1 2550", "U 70000 flash_supply 1 2550"])
    assert [(doubt.start_s, doubt.execution) for doubt in run.doubts] == [(1e-6, True), (5e-5, True), (6e-5, False), (7e-5, False)]


def test_restart_by_the_idf_handler_and_reset_by_the_detector_name_the_supply():
    """The handler of ESP-IDF restarts the CPUs by software, and then the second core starts again like at power-on."""
    inputs = (InputEvent(1000, "detector", 0), InputEvent(20_000, "detector", 8))
    events = ["V 1000 2330", "B 1000 1 0", "V 20000 3300", "B 20000 0 0"]
    handler = decode(["R 500 2 1 12", "R 9000 2 1 12", "R 9100 2 1 12", "R 9200 1 12 12", "R 90000 2 12 12"], events, inputs)
    assert [reset.origin for reset in handler.resets] == [
        "second core start", "software during brown-out", "software during brown-out", "software during brown-out",
        "second core start"]
    own = decode(["R 500 2 1 12", "R 9000 f 15 15", "R 90000 2 15 12"], events, inputs)
    assert [reset.origin for reset in own.resets] == ["second core start", "brown-out detector", "second core start"]


def test_switched_off_chip_must_have_been_reset():
    """Found in review: a tap without that reset was taken as it was."""
    inputs = (InputEvent(0, "enable", 1), InputEvent(6000, "enable", 0))
    assert [reset.origin for reset in decode(["R 6000 f 1 1"], ["E 6000 0"], inputs).resets] == ["enable"]
    for records in ([], ["R 5000 f 1 1"], ["R 6000 7 1 1"], ["R 6000 f 15 15"]):
        with pytest.raises(GuestFailure, match="no power-on reset at 6000 ns"):
            decode(records, ["E 6000 0"], inputs)


@pytest.mark.parametrize("causes, doubtful", [("1 1", False), ("1 3", True), ("1 99", True)])
def test_reset_of_a_switched_off_chip_names_power_on_for_both_cpus(causes, doubtful):
    """Found in review: only the cause of the PRO CPU was read."""
    run = decode([f"R 6000 f {causes}"], ["E 6000 0"], (InputEvent(0, "enable", 1), InputEvent(6000, "enable", 0)))
    assert [(doubt.start_s, "nobody can say what caused a reset" in doubt.text) for doubt in run.doubts] == [(6e-6, True)] * doubtful


@pytest.mark.parametrize("first", ["R 0 f 99 99\n", "R 0 7 1 1\n", ""])
def test_run_must_begin_with_a_power_on_reset(first):
    with pytest.raises(GuestFailure, match="no power-on reset at 0 ns|invalid pin tap"):
        decode_run("trace-tap 1\n" + initial_block({}, {}) + first, lab(), (), frozenset({18}), END_NS)


# The supply of the flash

DETECTOR = {"detector_v": [mv / 1000 for mv in DETECTOR_MV]}


@pytest.mark.parametrize("turns_v, detector, offset_v, found", [
    (2.71, DETECTOR, 0.0, []), (2.68, DETECTOR, 0.0, [True]), (2.68, DETECTOR, 0.05, [True]),
    (3.59, DETECTOR, 0.0, []), (3.61, DETECTOR, 0.0, [False]),  # The script has no words for too much supply.
    # Found in review: 2.68 V reached the emulator as 2.735 V, or not at all, and nobody said anything.
    (2.68, DETECTOR, -0.05, [False]), (2.68, {}, 0.0, [False])])
def test_flash_outside_its_range_is_a_doubt_whatever_the_detector_sees(turns_v, detector, offset_v, found):
    """If the emulator does not hear of it, it cannot report a command to the flash either, and the doubt names that."""
    chip = coupling(supply={**SUPPLY, "operating_v": [2.4, 3.8], **detector})
    times = [0.0, 1e-4, 1.1e-4, 1.5e-4, 1.6e-4, 5e-4]
    waves = Waveforms(times, [3.3, 3.3, turns_v, turns_v, 3.3, 3.3], None, {34: [0.0] * len(times)})
    view = ChipBoundary(chip, 5e-4, corner={"detector_offset_v": offset_v}).observe(waves)
    doubts = flash_doubts(view.events, Observation(view.events, view))
    assert ["would go unnoticed" not in doubt.text for doubt in doubts] == found
    assert all(doubt.execution for doubt in doubts)
    assert all("outside the 2.7 to 3.6 V of its flash" in doubt.text for doubt in doubts)
    assert all(doubt.start_s == pytest.approx(1e-4 + 1e-5 * (0.6 if turns_v < 3 else 0.3) / abs(3.3 - turns_v)) for doubt in doubts)


# Refusals

@pytest.mark.parametrize("events, message", [
    ([], "did not apply"),
    (["I 5000 34 0"], "instead of the I line of 5000 ns"),
    (["I 5020 34 1"], "late"),
    (["I 5000 34 1", "I 6000 34 0"], "unexpected"),
    (["Q 5000 34 1"], "invalid"),
    (["I 5000 34 1 9"], "invalid"),
    (["I 6000 34 1", "V 5000 3300"], "invalid"),
])
def test_every_scripted_line_must_be_applied_once_and_on_time(events, message):
    with pytest.raises(GuestFailure, match=message):
        decode(events=events, inputs=(InputEvent(5000, "gpio34", 1),))


def test_lines_of_one_nanosecond_must_be_applied_in_the_order_of_the_script():
    """Found in review: the supply returns and then the chip starts. The other way round it starts on a low supply."""
    inputs = (InputEvent(0, "enable", 0), InputEvent(1000, "detector", 8), InputEvent(1000, "enable", 1))
    assert decode(events=["E 0 0", "V 1000 3300", "E 1000 1"], inputs=inputs).doubts == ()
    with pytest.raises(GuestFailure, match="before or instead of the V line of 1000 ns"):
        decode(events=["E 0 0", "E 1000 1", "V 1000 3300"], inputs=inputs)


@pytest.mark.parametrize("text", ["trace-tap 1\n", "", "trace-tap 1\nP 0 18 Z N gpio c"])
def test_incomplete_tap_is_refused(text):
    with pytest.raises(GuestFailure):
        decode_run(text, lab(), (), frozenset({18}), END_NS)


# The guest

def garage_coupling(**changes):
    raw = {"id": "c", "bench": "b", "ref": "U1", "target": "esp32-mini-1-n4", "tolerance_s": 1e-6, "shortest_pulse_s": 1e-3,
           "supply": SUPPLY, "enable": {"pad": "8", "minimum_low_s": 5e-5, "thresholds": LEVELS},
           "pins": [{"gpio": 25, "pad": "13", "output": DRIVE}],
           "ignored": [{"gpio": gpio, "reason": "not part of this test"} for gpio in (0, 1, 3, 27, 32)], **changes}
    return Coupling.model_validate(raw).model_dump(exclude_none=True)


def test_mapping_is_checked_against_the_reviewed_module():
    design = example("garage-controller")
    esp32.check_mapping(design, garage_coupling())
    for change, message in (
            ({"target": "tinypico"}, "UNSUPPORTED_TARGET"),
            ({"ref": "R1"}, "UNSUPPORTED_TARGET"),
            ({"pins": [{"gpio": 25, "pad": "15", "output": DRIVE}]}, "UNSUPPORTED_MAPPING"),
            ({"pins": [{"gpio": 34, "pad": "9", "output": DRIVE}]}, "input-only"),
            ({"supply": {**SUPPLY, "pad": "4"}}, "supply"),
            ({"supply": {**SUPPLY, "ground_pad": "14"}}, "pad 14 is not a ground"),
            ({"enable": {"pad": "7", "minimum_low_s": 5e-5, "thresholds": LEVELS}}, "enable"),
            ({"supply": {**SUPPLY, "detector_v": [2.43, 2.8]}}, "eight")):
        with pytest.raises(ValueError, match=message):
            esp32.check_mapping(design, garage_coupling(**change))


def test_connected_pin_that_the_coupling_leaves_out_needs_a_reason():
    """The loop would neither show the firmware what is there nor the circuit what the firmware does."""
    ignored = [{"gpio": gpio, "reason": "not part of this test"} for gpio in (0, 1, 3, 32)]
    with pytest.raises(ValueError, match="UNDECLARED: GPIO27 of U1 is connected to GPIO27"):
        esp32.check_mapping(example("garage-controller"), garage_coupling(ignored=ignored))


def test_c6_mapping_cannot_use_the_classic_coupling_model():
    design = {"components": [{
        "ref": "U1", "mpn": "ESP32-C6-MINI-1-N4", "footprint": "RF_Module:ESP32-C6-MINI-1",
        "pins": {"6": "OUT"},
    }]}
    chip = garage_coupling(target=C6_TARGET, enable=None, ignored=None,
                           pins=[{"gpio": 3, "pad": "6", "output": DRIVE}])
    with pytest.raises(ValueError, match=rf"UNSUPPORTED_TARGET:.*{C6_TARGET}"):
        esp32.check_mapping(design, chip)


def test_c6_flash_cannot_be_assembled_by_the_classic_coupling_adapter(tmp_path):
    with pytest.raises(ValueError, match=rf"UNSUPPORTED_TARGET:.*{C6_TARGET}"):
        esp32.assemble_flash(tmp_path, C6_TARGET)


def test_c6_flash_cannot_create_a_classic_coupling_guest(tmp_path):
    with pytest.raises(ValueError, match=rf"UNSUPPORTED_TARGET:.*{C6_TARGET}"):
        esp32.Esp32Firmware(bytes(4 * 1024**2), C6_TARGET, image="", work=tmp_path, backend=FakeBackend())


def fake_firmware(monkeypatch, work, execute, flash=bytes(4 * 1024 * 1024), **options):
    monkeypatch.setattr(esp32, "DockerBackend", lambda *_: FakeBackend(execute))
    return esp32.Esp32Firmware(flash, "esp32-mini-1-n4", image="trace-emulator:test", work=work, **options)


def records(folder, *, pads="", events="", serial=b""):
    folder.create("tap.txt", tap(*([pads] if pads else [])).encode())
    folder.create("lab.events", lab(*events).encode())
    folder.create("uart.log", serial)


def test_guest_runs_the_whole_history_and_keeps_the_evidence(tmp_path, monkeypatch):
    scripts = []

    def execute(folder, _image, end_ns, *_):
        scripts.append(Path(folder.path, "lab.script").read_text())
        records(folder, pads="P 800000000 25 L N gpio c", events=("E 0 0", "E 300000000 1"), serial=b"hello\n")
        assert end_ns == GUEST_END_NS
        return "engine-1"

    guest = esp32.Esp32Guest(fake_firmware(monkeypatch, tmp_path, execute), garage_coupling(), 1.0)
    assert guest.idle.pads == (PadChange(0, 25, "Z", "N"),)
    run = guest.run((InputEvent(0, "enable", 0), InputEvent(300_000_000, "enable", 1)))
    assert scripts == ["E 0 0\nE 300000000 1\n"]
    assert states(run, 25) == [(0, "Z", "N"), (800_000_000, "0", "N")]
    assert run.serial == b"hello\n"
    assert run.evidence["engine"] == "engine-1"
    assert run.evidence["tap_sha256"] == hashlib.sha256(tap("P 800000000 25 L N gpio c").encode()).hexdigest()


def test_a_changed_emulator_or_failed_run_is_a_guest_failure(tmp_path, monkeypatch):
    engines = iter(["one", "two"])

    def execute(folder, *_):
        records(folder)
        return next(engines)

    guest = esp32.Esp32Guest(fake_firmware(monkeypatch, tmp_path, execute), garage_coupling(), 1.0)
    guest.run(())
    with pytest.raises(GuestFailure, match="emulator changed"):
        guest.run(())

    def broken(*_):
        raise ValueError("QEMU exited unsuccessfully")

    guest = esp32.Esp32Guest(fake_firmware(monkeypatch, tmp_path, broken), garage_coupling(), 1.0)
    with pytest.raises(GuestFailure, match="exited"):
        guest.run(())


def test_wrong_flash_target_digest_and_missing_image_are_refused(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="FLASH"):
        fake_firmware(monkeypatch, tmp_path, None, flash=b"short")
    firmware = fake_firmware(monkeypatch, tmp_path, None)
    with pytest.raises(ValueError, match="digest"):
        esp32.Esp32Guest(firmware, garage_coupling(image_sha256="0" * 64), 1.0)
    with pytest.raises(ValueError, match="another target"):
        esp32.Esp32Guest(firmware, garage_coupling(target="tinypico"), 1.0)
    monkeypatch.setattr(esp32, "DockerBackend", lambda *_: FakeBackend(None, ready=False))
    with pytest.raises(ValueError, match="EMULATOR"):
        esp32.Esp32Firmware(bytes(4 * 1024 * 1024), "esp32-mini-1-n4", image="missing", work=tmp_path)


@pytest.mark.parametrize("fault", ["", "t=5:explode", "t=5:stall=pro;t=6:stall=app"])
def test_malformed_fault_schedule_is_refused(tmp_path, monkeypatch, fault):
    with pytest.raises(ValueError, match="fault|FAULT"):
        fake_firmware(monkeypatch, tmp_path, None, fault=fault)


def test_fault_schedule_reaches_the_emulator(tmp_path, monkeypatch):
    def execute(folder, *_):
        records(folder)
        return "engine"

    backend = FakeBackend(execute)
    monkeypatch.setattr(esp32, "DockerBackend", lambda *_: backend)
    firmware = esp32.Esp32Firmware(bytes(4 * 1024 * 1024), "esp32-mini-1-n4", image="trace-emulator:test", work=tmp_path,
                                   fault="t=5000:stall=pro")
    esp32.Esp32Guest(firmware, garage_coupling(), 1.0).run(())
    assert backend.options == [{"faults": "t=5000:stall=pro"}]


def test_device_that_ran_before_starts_every_run_from_the_flash_it_left(tmp_path, monkeypatch):
    """The first boot formats storage in the flash. A device in use has done that long ago."""
    starts = []

    def execute(folder, _image, end_ns, *_):
        flash = Path(folder.path, "flash.bin")
        starts.append((end_ns, flash.read_bytes()[:4], Path(folder.path, "lab.script").read_text()))
        with flash.open("r+b") as content:
            content.write(b"%04d" % len(starts))
        records(folder)
        return "engine"

    backend = FakeBackend(execute)
    monkeypatch.setattr(esp32, "DockerBackend", lambda *_: backend)
    firmware = esp32.Esp32Firmware(bytes(4 * 1024 * 1024), "esp32-mini-1-n4", image="trace-emulator:test", work=tmp_path,
                                   fault="t=5000:stall=pro", prior_run_s=2.0)
    guest = esp32.Esp32Guest(firmware, garage_coupling(), 1.0)
    first, second = guest.run(()), guest.run(())
    assert starts == [(2 * END_NS, bytes(4), ""), (GUEST_END_NS, b"0001", ""), (GUEST_END_NS, b"0001", "")]
    assert backend.options == [{}, {"faults": "t=5000:stall=pro"}, {"faults": "t=5000:stall=pro"}]
    assert first.evidence["flash_sha256"] == second.evidence["flash_sha256"] != first.evidence["image_sha256"]
    assert first.evidence["prior_run_s"] == 2.0
