"""The garage deck in the general closed loop: real ngspice, deterministic stand-in firmware."""

import math
import shutil
from dataclasses import dataclass, field

import pytest

from tracecad.circuits.garage import coupling as garage
from tracecad.circuits.garage import model as garage_model
from tracecad.circuits.garage.model import GarageSettings
from tracecad.cli import example
from tracecad.sim.firmware.chip import value_at
from tracecad.sim.firmware.corner import Loops
from tracecad.sim.firmware.history import ENABLE, Doubt, GuestRun, PadChange
from tracecad.sim.firmware.variants import NOMINAL, REFINED, Switching, Variant

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
RELAYS = frozenset({25, 27, 32})
SETTINGS = {"scenario": "door"}
# Tests of the adapter need no closely located events, which would take several solutions per round, and no sample of chips
# between the extremes.
QUICK = {"step_s": 5e-4, "tolerance_s": 1e-4, "step_ratio": 2.0, "shortest_pulse_s": 5e-4, "budget": {"chips": 0}}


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

    def doubts(self, inputs, observation):
        return []


ANSWER_NS = 100_000


def feedback(inputs, boot_ns):
    """The diagnostic guest's logic: close on the command, and open once the contact reads closed."""
    level = {event.channel: event for event in inputs if event.value}
    if "gpio27" not in level:
        return []
    start = max(level["gpio27"].at_ns, boot_ns) + 1000
    contact = next((event.at_ns for event in inputs if event.channel == "gpio32" and event.value and event.at_ns > start), None)
    return [PadChange(start, 25, "1", "N")] + ([PadChange(contact + ANSWER_NS, 25, "0", "N")] if contact else [])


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
    assert fall - rise - ANSWER_NS / 1e9 == pytest.approx(0.65e-3 * math.log2(1 / (1 - phase)), abs=3e-5)
    assert [sample["time_s"] for sample in result["samples"]] == pytest.approx([index / 10 for index in range(7)])
    assert result["samples"][0]["power"] is False
    assert result["samples"][-1]["pins"] == {"25": 0, "27": 1, "32": 0}


def test_report_grid_does_not_change_the_events():
    """The pads change a fixed time after the chip starts, and that depends on when its enable is seen."""
    runs = [garage.run_coupled(example("garage-controller"), SETTINGS, StandIn(pulse(9.0)), duration_s=0.3, step_s=step)["events"]
            for step in (0.3, 0.001)]
    assert runs[0] == runs[1]
    assert {event["level"] for event in runs[0]} == {"Z", 0}


def test_report_fields_mean_what_they_did_when_the_coupling_was_sampled():
    """Found in review: a live rail with the enable still low is power without a running chip."""
    result = garage.run_coupled(example("garage-controller"), SETTINGS, fixture_firmware(), duration_s=0.4, step_s=0.1, command_s=0.4)
    assert result["schema"] == "trace.garage-coupling/2"
    states = [(sample["power"], sample["reset"]) for sample in result["samples"]]
    # The rail is up within milliseconds, and the supervisor holds the enable low until about 0.23 s.
    assert states == [(False, True), (True, True), (True, True), (True, False), (True, False)]


def test_command_and_contact_are_those_of_the_fixture_while_the_chip_is_off():
    """Found in review: the report showed what the chip was told, so an asserted command read low until the first start."""
    result = garage.run_coupled(example("garage-controller"), SETTINGS, fixture_firmware(), duration_s=0.2, step_s=0.05, command_s=0.1)
    assert [(sample["reset"], sample["pins"]) for sample in result["samples"]] == [
        (True, {"25": "Z", "27": command, "32": 0}) for command in (0, 0, 1, 1, 1)]


def test_adapter_that_can_only_step_is_told_where_to_go():
    class Stepping:
        target, image_sha256 = "esp32-mini-1-n4", "b" * 64
        inputs, outputs = frozenset(), RELAYS

        def step_until(self, time_s, inputs):
            return []

    with pytest.raises(ValueError, match="protocol.couple"):
        garage.run_coupled(example("garage-controller"), SETTINGS, Stepping(), duration_s=0.3, step_s=0.1)


def test_report_grid_has_its_own_budget():
    with pytest.raises(ValueError, match="report budget"):
        garage.run_coupled(example("garage-controller"), SETTINGS, StandIn(pulse(0.1)), duration_s=59.0, step_s=1e-6)


def test_command_at_every_corner_follows_the_pad_for_its_whole_length():
    """One closed loop per corner. How a loop is verified does not depend on the corner."""
    options = {name: value for name, value in QUICK.items() if name != "step_s"}
    fixture, starts = garage.Fixture(GarageSettings(**SETTINGS).model_dump(), 0.46, QUICK["step_s"]), set()
    for corner in garage.CORNERS:
        loops = Loops(garage._setup(example("garage-controller"), StandIn(pulse(0.37, 0.07)), fixture, corner, **options), fixture.horizon_s)
        closure = loops.nominal.closure
        assert (closure.unfinished, loops.doubts(closure)) == (None, [])
        door, light, lock = closure.solution.checks()
        ((closed, opened),) = door["closures_s"]
        assert (door["status"], opened - closed) == ("pass", pytest.approx(0.07, abs=1.5e-3))
        assert light["closures_s"] == lock["closures_s"] == []
        starts.add(closure.observation.view.on[0][0])
    assert len(starts) == 3


def test_every_corner_is_verified_unless_told_otherwise(monkeypatch):
    monkeypatch.setattr(garage, "couple_corners", lambda setups, horizon_s: [*setups])
    assert garage.couple_garage(example("garage-controller"), SETTINGS, StandIn(pulse(0.37)), horizon_s=0.46) == ["nominal", "low", "high"]


LOSS = {"accessory": [(0.0, 0.0), (1e-6, 20.0), (0.32, 20.0), (0.320001, 0.0), (0.35, 0.0), (0.350001, 20.0), (0.6, 20.0)]}


def test_supply_loss_during_a_command_is_placed_within_the_tolerance():
    """The deck's own 0.5 ms step alone would move the end of the supervisor's delay by 0.3 to 0.5 ms."""
    fixture = garage.Fixture(GarageSettings(**SETTINGS).model_dump(), 0.6, sources=LOSS)
    setup = garage._setup(example("garage-controller"), StandIn(pulse(0.29, 0.2), boot_ns=20_000_000), fixture, "nominal")
    loops = Loops(setup, fixture.horizon_s)
    closure = loops.nominal.closure
    assert closure.unfinished is None
    finer = loops.solve(loops.circuit_for(REFINED, loops.nominal.circuit), closure).observation
    moved = [one.time_s - other.time_s for one, other in zip(closure.observation.view.exchanges, finer.view.exchanges, strict=True)]
    assert max(map(abs, moved)) < setup.coupling["tolerance_s"] == 1e-5
    (_, first_end), (second_start, _) = closure.observation.view.on
    assert 0.32 < first_end < 0.34
    assert second_start > 0.35 + 0.2
    ((closed, opened),) = closure.observation.solution.checks()[0]["closures_s"]
    assert closed == pytest.approx(0.2903, abs=1e-3)
    assert first_end < opened < first_end + 1e-3
    assert [change.drive for change in closure.run.pads if change.gpio == 25] == ["Z", "0", "1", "Z", "0"]
    # The chip runs on for a moment below its range, which only the declaration vouches for.
    assert loops.doubts(closure) == []
    (assumed, *_) = loops.assumed
    assert assumed.spell.ends_off and 2.7 < assumed.spell.extreme_v < 3.0


def test_every_part_of_a_variant_reaches_the_deck():
    """An early enable, and a pad that is low for the firmware but high while the chip is out of its range."""
    design, firmware = example("garage-controller"), StandIn(pulse(9.0))
    fixture = garage.Fixture(GarageSettings(**SETTINGS).model_dump(), 0.4)
    coupling = garage.declaration(firmware, garage_model._parameters(design, fixture.settings, "nominal"), **{
        key: value for key, value in QUICK.items() if key != "step_s"})
    run = GuestRun(tuple(PadChange(0, gpio, "0", "N") for gpio in sorted(RELAYS)))
    other = Variant("other", {Switching("enable", "rising"): 0.0}, held="1", spells=((300_000_000, 310_000_000),))
    starts, drives = [], []
    for variant in (NOMINAL, other):
        observation = garage.GarageCircuit(design, fixture, coupling, "nominal", variant).solve(run, ())
        starts.append(observation.view.on[0][0])
        data = observation.solution.run.data
        drives.append({round(moment, 3): round(value_at(data["time"], data["v(gpio_door)"], moment)) for moment in (0.29, 0.305, 0.32)})
    assert drives == [{0.29: 0, 0.305: 0, 0.32: 0}, {0.29: 0, 0.305: 3, 0.32: 0}]
    # 10 kOhm and 0.7 uF take the enable from 0.6 V to 0.75 of the rail in 8.6 ms.
    assert starts[0] - starts[1] == pytest.approx(7e-3 * math.log((3.36 - 0.6) / (0.25 * 3.36)), rel=0.05)


@pytest.fixture(scope="module")
def verified_corner():
    """A jig drives the free GPIO34. Nobody can state the drive of GPIO25 just before the boot ends, nor the pull of GPIO27 from
    0.3 s on: a watchdog resets the digital part of the chip only, so an RTC pad keeps its pull until the next setup."""
    def behave(inputs, boot_ns):
        return [PadChange(boot_ns - 100_000, 25, "X", "N"), PadChange(300_000_000, 27, "Z", "X")]

    report = garage.couple_garage(example("garage-controller"), SETTINGS, StandIn(behave, inputs=frozenset({34})), horizon_s=0.4,
                                  corners=["nominal"], inputs={34: [(0.0, 0), (0.3, 1), (0.35, 0)]}, **QUICK)
    (corner,) = report["corners"]
    return corner


@pytest.mark.parametrize("gpio, what", [(25, "drive"), (27, "pull")])
def test_unknown_pad_is_bounded_by_both_levels(verified_corner, gpio, what):
    assert verified_corner["status"] == "closed", verified_corner["reasons"]
    (state,) = [state for state in verified_corner["unknown_states"] if state["gpio"] == gpio]
    assert (state["what"], state["verified"]) == (what, True)


def test_jig_input_on_a_free_gpio_reaches_the_firmware_at_its_exact_time(verified_corner):
    steps = [(row["at_ns"], row["value"]) for row in verified_corner["inputs"] if row["channel"] == "gpio34"]
    assert steps == [(0, 0), (300_000_001, 1), (350_000_001, 0)]


@pytest.mark.parametrize("missing", [None, "first", "last", "jig", "early"])
def test_garage_refinement_needs_the_original_uic_and_jig_samples(monkeypatch, missing):
    solve, with_inputs = garage._solved, garage._with_inputs

    def incomplete(deck, end_s):
        raw = solve(deck, end_s)
        keep = slice(1, None) if missing == "first" else slice(None, -1)
        return {name: values[keep] for name, values in raw.items()}

    def omit_jig_edge(waves, inputs):
        return with_inputs(waves, {34: inputs[34][:1]})

    if missing in ("first", "last"):
        monkeypatch.setattr(garage, "_solved", incomplete)
    elif missing == "jig":
        monkeypatch.setattr(garage, "_with_inputs", omit_jig_edge)
    at_s = 1e-9 if missing == "early" else 0.021234567
    report = garage.couple_garage(example("garage-controller"), SETTINGS, StandIn(pulse(9.0), inputs=frozenset({34})),
                                  horizon_s=0.04, corners=["nominal"], inputs={34: [(0.0, 0), (at_s, 1)]}, **QUICK)
    (corner,) = report["corners"]
    if missing is None:
        assert corner["status"] == "closed", corner["reasons"]
    else:
        assert corner["status"] == "inconclusive"
        assert any("refinement" in reason["text"].lower() for reason in corner["reasons"])
        assert "refinement" not in corner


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
    coupling = garage.declaration(firmware, garage_model._parameters(design, fixture.settings, "nominal"))
    pads = tuple(PadChange(0, gpio, "Z", "N") for gpio in (25, 27, 32)) + (PadChange(300_000_000, 25, "Z", pull),)
    circuit = garage.GarageCircuit(design, fixture, coupling, "nominal", NOMINAL)
    observation = circuit.solve(GuestRun(pads), ())
    assert observation.solution.run.data["v(gpio_door)"][-1] == pytest.approx(volts, abs=0.02)
    assert observation.solution.checks()[0]["closures_s"] == []


def test_wrong_circuit_direction_scenario_and_budget_are_refused():
    def miswired(ref, pad, net):
        design = example("garage-controller")
        next(item for item in design["components"] if item["ref"] == ref)["pins"][pad] = net
        return design

    good = example("garage-controller")
    for changed, settings, firmware, options, message in (
            (miswired("U1", "13", "GPIO27"), SETTINGS, StandIn(pulse(0.1)), {}, "does not match the model"),
            (miswired("K1", "1", "GND"), SETTINGS, StandIn(pulse(0.1)), {}, "does not match the model"),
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
