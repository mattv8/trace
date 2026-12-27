"""Real firmware in the emulator, in closed loop with real ngspice circuits.

CI runs these in the job that builds the emulator and the guests. Locally, set TRACE_EMULATOR_IMAGE to the image and
TRACE_GUEST_DIR to a directory with the three binaries of each PlatformIO environment in a folder of its name.
"""

import json
import os
import shutil
from pathlib import Path

import pytest
from coupling_fixtures import DRIVE, LEVELS, coupling, later_edges, schmitt_design

from tracecad.circuits.garage.coupling import couple_garage
from tracecad.cli import example
from tracecad.sim.firmware.circuit import BenchCircuit, select
from tracecad.sim.firmware.corner import limits
from tracecad.sim.firmware.coupling_contracts import Coupling
from tracecad.sim.firmware.esp32 import (
    Esp32Firmware,
    Esp32Guest,
    assemble_flash,
    qemu_adapter,
)
from tracecad.sim.firmware.history import InputEvent
from tracecad.sim.firmware.loop import close
from tracecad.sim.firmware.validity import problems

IMAGE, GUESTS = os.environ.get("TRACE_EMULATOR_IMAGE"), os.environ.get("TRACE_GUEST_DIR")
pytestmark = pytest.mark.skipif(not (IMAGE and GUESTS and shutil.which("ngspice")),
                                reason="requires TRACE_EMULATOR_IMAGE, TRACE_GUEST_DIR and ngspice")
EXAMPLES = Path(__file__).parents[1] / "examples" / "coupling"


def one_loop(design, corner, environment, work):
    """Close one loop of a declared coupling, without the loops that verify it."""
    chip = Coupling.model_validate(select(design)).model_dump(exclude_none=True)
    circuit = BenchCircuit(design, chip, corner)
    flash = assemble_flash(Path(GUESTS) / environment, chip["target"])
    firmware = Esp32Firmware(flash, chip["target"], image=IMAGE, work=work, prior_run_s=chip.get("prior_run_s"))
    guest = Esp32Guest(firmware, chip, circuit.horizon_s)
    closure = close(guest, circuit, limits(chip, circuit.horizon_s))
    assert closure.unfinished is None
    doubts, _ = problems(chip, closure.run, closure.observation, guest.doubts(closure.inputs, closure.observation))
    assert doubts == []
    return closure


def drives(closure, gpio):
    return [(change.at_ns / 1e9, change.drive) for change in closure.run.pads if change.gpio == gpio]


def test_oscillator_edges_match_the_closed_form(tmp_path):
    """The firmware drives the opposite of what it reads, 100 us later, so every edge causes the next one through the network."""
    design = schmitt_design(5e-5, duration_s=0.42)
    # Without this the comparator would start at its unstable balance.
    design["simulation_spec"]["testbenches"][0]["initial_v"] = {"CAP": 0.0, "PLUS": 0.0}
    # ESP-IDF enables the output a few microseconds before it states the level.
    drive = {"gpio": 18, "pad": "30", "output": DRIVE, "unknown": {"longest_s": 1e-5, "reason": "ESP-IDF gpio_config"}}
    read = {"gpio": 34, "pad": "9", "input": LEVELS}
    design["simulation_spec"]["couplings"] = [coupling(target="esp32-mini-1-n4", tolerance_s=5e-6, pins=[drive, read])]
    closure = one_loop(design, "nominal", "lab-oscillator", tmp_path)
    edges = [event.at_ns / 1e9 for event in closure.shown_inputs if event.channel == "gpio34" and event.at_ns]
    answers = [time for time, drive in drives(closure, 18) if drive in ("0", "1") and time > edges[0]][:len(edges)]
    assert len(edges) >= 8
    assert all(1e-4 < answer - edge < 1.1e-4 for edge, answer in zip(edges, answers, strict=True))
    # The capacitor's swing is a full one from the third edge on.
    # The comparator's finite gain leaves 33 uV open, 0.5 us on this ramp, and ngspice 45 and 47 leave that band at different ends.
    assert edges[3:] == pytest.approx(later_edges(edges[2], answers[2:-1]), abs=2e-6)


def test_input_that_changes_while_the_chip_is_off_is_there_at_the_next_start(tmp_path):
    """The verification tries histories in which an input changes just after the chip switched off."""
    chip = coupling(target="esp32-mini-1-n4")
    flash = assemble_flash(Path(GUESTS) / "lab-oscillator", chip["target"])
    guest = Esp32Guest(Esp32Firmware(flash, chip["target"], image=IMAGE, work=tmp_path, prior_run_s=1.5), chip, 0.8)
    off_ns, on_ns = 380_000_000, 400_000_000
    run = guest.run((InputEvent(0, "enable", 1), InputEvent(0, "gpio34", 0), InputEvent(off_ns, "enable", 0),
                     InputEvent(off_ns + 1000, "gpio34", 1), InputEvent(on_ns, "enable", 1)))
    before = [change.drive for change in run.pads if change.gpio == 18 and change.at_ns < off_ns]
    after = [change.drive for change in run.pads if change.gpio == 18 and change.at_ns > on_ns]
    # It drives the opposite of what it reads, first high and after the second boot low.
    assert (before[-1], after[-1]) == ("1", "0")
    assert "1" not in after
    assert run.doubts == ()


def test_firmware_stops_a_pump_that_draws_no_current(tmp_path):
    design = json.loads((EXAMPLES / "pump.json").read_text())
    closure = one_loop(design, "unplugged", "lab-pump", tmp_path)
    (started,) = [time for time, drive in drives(closure, 26) if drive == "1"]
    stopped = drives(closure, 26)[-1]
    # Its deadline is 50 ms and it looks once per millisecond.
    assert stopped[1] == "0"
    assert 0.049 < stopped[0] - started < 0.053
    assert b"FAULT NO_CURRENT" in closure.run.serial


def test_pump_that_resets_its_own_controller_never_runs(tmp_path):
    """The weak battery sags under the pump, and the supervisor resets the chip. After each boot this starts again."""
    design = json.loads((EXAMPLES / "pump.json").read_text())
    closure = one_loop(design, "weak", "lab-pump", tmp_path)
    resets = [reset.at_ns / 1e9 for reset in closure.run.resets if reset.origin == "enable"]
    starts = [time for time, drive in drives(closure, 26) if drive == "1"]
    assert len(starts) >= 2
    for start in starts:
        assert min(reset - start for reset in resets if reset > start) < 1e-3
    assert closure.run.serial.count(b"LAB_PUMP STARTING") == len(starts)
    assert b"RUNNING" not in closure.run.serial
    checks = {check["name"]: check["status"] for check in closure.solution.checks()}
    assert checks["unbroken"] == checks["lowest"] == "fail"


def test_pinned_controller_presses_for_its_whole_pulse_on_the_garage_circuit(tmp_path):
    """The unmodified controller sources of the garage firmware, verified at one corner with every listed alternative.

    They hold every relay for two seconds after the boot, and then take the request on GPIO34. The sample of chips between
    the extremes is left out, because it would add a third to the time and has tests of its own.
    """
    flash = assemble_flash(Path(GUESTS) / "lab-controller", "esp32-mini-1-n4")
    firmware = qemu_adapter(tmp_path, IMAGE, flash, target="esp32-mini-1-n4", inputs={34}, outputs={25, 27, 32},
                            prior_run_s=1.5)
    report = couple_garage(example("garage-controller"), {"scenario": "door"}, firmware, horizon_s=3.2, corners=["nominal"],
                           inputs={34: [(0.0, 0), (1.0, 1), (1.1, 0), (2.8, 1), (2.9, 0)]}, budget={"chips": 0})
    (corner,) = report["corners"]
    assert corner["status"] == "closed", corner["reasons"]
    door, light, lock = corner["checks"]
    assert [check["status"] for check in (door, light, lock)] == ["pass", "pass", "pass"]
    ((closed, opened),) = door["closures_s"]
    assert closed == pytest.approx(2.8, abs=3e-3)
    assert opened - closed == pytest.approx(0.25, abs=1e-3)
    assert light["closures_s"] == lock["closures_s"] == []
