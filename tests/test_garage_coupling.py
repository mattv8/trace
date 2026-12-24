"""The garage deck in the general closed loop: real ngspice, deterministic stand-in firmware."""

import math
import shutil
from dataclasses import dataclass, field

import pytest

from tracecad import lab_garage
from tracecad.cli import example
from tracecad.lab_garage import GarageSettings
from tracecad.sim.firmware import garage
from tracecad.sim.firmware.couple import NOMINAL
from tracecad.sim.firmware.history import ENABLE, Doubt, GuestRun, PadChange

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
RELAYS = frozenset({25, 27, 32})
SETTINGS = {"scenario": "door"}
# Tests of the adapter need no closely located events, which would take several solutions per round.
QUICK = {"tolerance_s": 4e-3, "step_ratio": 2.0}


@dataclass
class StandIn:
    """Boots a fixed time after the chip is enabled, then lets `behave` drive the pads."""

    behave: object
    inputs: frozenset = frozenset()
    outputs: frozenset = RELAYS
    boot_ns: int = 50_000_000
    target: str = "esp32-mini-1-n4"
    image_sha256: str = "b" * 64
    histories: list = field(default_factory=list)

    def guest(self, coupling, horizon_s):
        self.horizon_ns = round(horizon_s * 1e9)
        self.idle = GuestRun(tuple(PadChange(0, gpio, "Z", "N") for gpio in sorted(self.inputs | self.outputs)))
        return self

    def run(self, inputs):
        self.histories.append(inputs)
        pads = list(self.idle.pads)
        enables = [event for event in inputs if event.channel == ENABLE]
        ends = [event.at_ns for event in enables[1:]] + [self.horizon_ns]
        for event, end_ns in zip(enables, ends, strict=True):
            if not event.value:
                if event.at_ns:
                    pads += [PadChange(event.at_ns, gpio, "Z", "N") for gpio in sorted(self.outputs)]
                continue
            boot_ns = event.at_ns + self.boot_ns
            changes = [PadChange(boot_ns, gpio, "0", "N") for gpio in sorted(self.outputs)]
            changes += self.behave([item for item in inputs if item.at_ns <= end_ns], boot_ns)
            pads += [change for change in changes if change.at_ns < end_ns]
        return GuestRun(tuple(sorted(pads, key=lambda change: change.at_ns)))


def feedback(inputs, boot_ns):
    """The diagnostic guest's logic: close on the command, open as soon as the contact reads closed."""
    level = {event.channel: event for event in inputs if event.value}
    if "gpio27" not in level:
        return []
    start = max(level["gpio27"].at_ns, boot_ns) + 1000
    contact = next((event.at_ns for event in inputs if event.channel == "gpio32" and event.value and event.at_ns > start), None)
    return [PadChange(start, 25, "1", "N")] + ([PadChange(contact + 1000, 25, "0", "N")] if contact else [])


def pulse(start_s, width_s=0.25, gpio=25):
    def behave(inputs, boot_ns):
        start = round(start_s * 1e9)
        return [PadChange(start, gpio, "1", "N"), PadChange(start + round(width_s * 1e9), gpio, "0", "N")] if start > boot_ns else []
    return behave


def jig(command_s):
    """The diagnostic fixture: a command input, and the door contact read back."""
    return {"inputs": {27: [(0.0, 0), (command_s, 1)]}, "feedback": {32: "door"}}


def fixture_firmware():
    return StandIn(feedback, inputs=frozenset({27, 32}), outputs=frozenset({25}))


def test_contact_feedback_has_no_sampling_latency():
    """The old coupling held the pad for a whole step: at its finest grid of 0.23 s, a 230 ms pulse."""
    result = garage.run_coupled(example("garage-controller"), SETTINGS, fixture_firmware(), duration_s=0.6, step_s=0.1,
                                command_s=0.4)
    assert result["status"] == "simulated", result["limitations"]
    rise, fall = (event["time_s"] for event in result["events"] if event["pin"] == "25" and event["time_s"] > 0.35)
    assert rise == pytest.approx(0.4 + 1e-6, abs=2e-9)
    # Contact current reaches half its value when the model's phase does: turn-on time · log2(1 / (1 - phase)).
    phase = 0.5 + math.atanh(2 * (0.83 / 2401.66) - 1) / 20
    assert fall - rise == pytest.approx(0.65e-3 * math.log2(1 / (1 - phase)), abs=3e-5)
    assert [sample["time_s"] for sample in result["samples"]] == pytest.approx([index / 10 for index in range(7)])
    assert result["samples"][0]["power"] is False
    assert result["samples"][-1]["pins"] == {"25": 0, "27": 1, "32": 0}


def test_report_grid_does_not_change_the_events():
    runs = [garage.run_coupled(example("garage-controller"), SETTINGS, fixture_firmware(), duration_s=0.5, step_s=step,
                               command_s=0.4)["events"] for step in (0.5, 0.001)]
    assert runs[0] == runs[1]


def test_command_at_every_corner_follows_the_pad_for_its_whole_length():
    report = garage.couple_garage(example("garage-controller"), SETTINGS, StandIn(pulse(0.45)), horizon_s=0.8, **QUICK)
    assert [corner["corner"] for corner in report["corners"]] == ["nominal", "low", "high"]
    for corner in report["corners"]:
        assert corner["status"] == "closed", corner["reasons"]
        door, light, lock = corner["checks"]
        ((closed, opened),) = door["closures_s"]
        assert opened - closed == pytest.approx(0.25, abs=1.5e-3)
        assert light["closures_s"] == lock["closures_s"] == []
        assert corner["bounds"]["residual_s"] < 2e-9
    starts = [corner["chip_on"][0]["start_s"] for corner in report["corners"]]
    assert len(set(starts)) == 3


def test_supply_loss_during_a_command_releases_the_pad_and_boots_again():
    accessory = [(0.0, 0.0), (1e-6, 20.0), (0.5, 20.0), (0.500001, 0.0), (0.6, 0.0), (0.600001, 20.0), (0.9, 20.0)]
    report = garage.couple_garage(example("garage-controller"), SETTINGS, StandIn(pulse(0.45)), horizon_s=0.9,
                                  corners=["nominal"], sources={"accessory": accessory})
    (corner,) = report["corners"]
    assert corner["status"] == "closed", corner["reasons"]
    # The deck's own 0.5 ms step alone would move the end of the supervisor's delay by 0.3 to 0.5 ms.
    assert max(corner["bounds"]["refined_shift_s"], corner["bounds"]["loop_shift_s"]) < 2e-5
    first, second = corner["chip_on"]
    assert 0.5 < first["end_s"] < 0.52
    assert second["start_s"] > 0.6 + 0.2
    ((closed, opened),) = corner["checks"][0]["closures_s"]
    assert closed == pytest.approx(0.4503, abs=1e-3)
    assert first["end_s"] < opened < first["end_s"] + 1e-3
    drives = [(row["drive"], row["at_ns"]) for row in corner["outputs"] if row["gpio"] == 25]
    assert [drive for drive, _ in drives] == ["Z", "0", "1", "Z", "0"]


def test_unknown_pad_is_bounded_by_both_levels():
    def behave(inputs, boot_ns):
        return [PadChange(boot_ns - 100_000, 25, "X", "N")]

    report = garage.couple_garage(example("garage-controller"), SETTINGS, StandIn(behave), horizon_s=0.4, corners=["nominal"],
                                  **QUICK)
    (corner,) = report["corners"]
    assert corner["status"] == "closed", corner["reasons"]
    assert corner["unknown_states"][0]["verified"] is True


def test_jig_input_on_a_free_gpio_reaches_the_firmware_at_its_exact_time():
    requested = StandIn(pulse(0.45), inputs=frozenset({34}))
    report = garage.couple_garage(example("garage-controller"), SETTINGS, requested, horizon_s=0.4, corners=["nominal"],
                                  inputs={34: [(0.0, 0), (0.3, 1), (0.35, 0)]}, **QUICK)
    (corner,) = report["corners"]
    steps = [(row["at_ns"], row["value"]) for row in corner["inputs"] if row["channel"] == "gpio34"]
    assert steps == [(0, 0), (300_000_001, 1), (350_000_001, 0)]


def test_doubt_of_the_guest_reaches_the_result():
    class Doubtful(StandIn):
        def run(self, inputs):
            run = super().run(inputs)
            return GuestRun(run.pads, doubts=(Doubt(0.3, "unmodelled access"),))

    result = garage.run_coupled(example("garage-controller"), SETTINGS, Doubtful(pulse(0.45)), duration_s=0.5, step_s=0.1)
    assert result["status"] == "inconclusive"
    assert any("unmodelled access" in text for text in result["limitations"])


@pytest.mark.parametrize("pull, volts", [("U", 3.3 * 10 / 55), ("D", 0.0)])
def test_internal_pull_of_a_released_pad_is_in_the_circuit(pull, volts):
    """45 kOhm against the board's own 10 kOhm cannot light the relay's LED."""
    firmware = StandIn(pulse(9.0))
    fixture = garage.Fixture(GarageSettings(**SETTINGS).model_dump(), 0.4)
    design = example("garage-controller")
    coupling = garage.declaration(firmware, lab_garage._parameters(design, fixture.settings, "nominal"))
    pads = tuple(PadChange(0, gpio, "Z", "N") for gpio in (25, 27, 32)) + (PadChange(300_000_000, 25, "Z", pull),)
    circuit = garage.GarageCircuit(design, fixture, coupling, "nominal", NOMINAL)
    observation = circuit.solve(GuestRun(pads), ())
    assert observation.solution.run.data["v(gpio_door)"][-1] == pytest.approx(volts, abs=0.02)
    assert observation.solution.checks()[0]["closures_s"] == []


def test_unknown_pull_after_a_watchdog_reset_is_bounded():
    """A watchdog resets the digital part of the chip only, so the pull of an RTC pad is unknown until the next setup."""
    def behave(inputs, boot_ns):
        return [PadChange(300_000_000, 27, "Z", "X")]

    report = garage.couple_garage(example("garage-controller"), SETTINGS, StandIn(behave), horizon_s=0.4, corners=["nominal"],
                                  **QUICK)
    (corner,) = report["corners"]
    assert corner["status"] == "closed", corner["reasons"]
    (pull,) = corner["unknown_states"]
    assert (pull["gpio"], pull["what"], pull["verified"]) == (27, "pull", True)


def test_wrong_circuit_direction_scenario_and_budget_are_refused():
    design = example("garage-controller")
    next(item for item in design["components"] if item["ref"] == "U1")["pins"]["13"] = "GPIO27"
    good = example("garage-controller")
    for changed, settings, firmware, options, message in (
            (design, SETTINGS, StandIn(pulse(0.1)), {}, "does not match the model"),
            (good, SETTINGS, fixture_firmware(), {}, "directions"),
            (good, SETTINGS, StandIn(pulse(0.1)), jig(0.1), "directions"),
            (good, SETTINGS, fixture_firmware(), {**jig(0.1), "feedback": {32: "window"}}, "feedback"),
            (good, SETTINGS, fixture_firmware(), {"inputs": {27: [(0.1, 1)]}, "feedback": {32: "door"}}, "GPIO27"),
            (good, {"scenario": "sweep"}, StandIn(pulse(0.1)), {}, "Unsupported"),
            (good, SETTINGS, StandIn(pulse(0.1)), {"horizon_s": 61.0}, "at most"),
            (good, SETTINGS, StandIn(pulse(0.1)), {"corners": ["other"]}, "UNKNOWN_CORNER"),
            (good, SETTINGS, StandIn(pulse(0.1)), {"sources": {"accessory": [(0.0, 20.0), (0.1, 0.0)]}}, "accessory"),
            (good, SETTINGS, StandIn(pulse(0.1), target="tinypico"), {}, "UNSUPPORTED_TARGET")):
        with pytest.raises(ValueError, match=message):
            garage.couple_garage(changed, settings, firmware, **{"horizon_s": 0.3, **options})
    with pytest.raises(ValueError, match="step"):
        garage.run_coupled(good, SETTINGS, StandIn(pulse(0.1)), duration_s=0.3, step_s=0.0)
