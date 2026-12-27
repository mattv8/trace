"""The packaged TPS2116 against the multiplexer of the built-in garage Lab, on identical inputs.

Both sides solve the Lab's own deck, so storage, resistances, PR1 circuit, thresholds, load and controller
are the same by construction. One side has the elements of the Lab's multiplexer replaced by version 3.
"""

import re
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from typing import NamedTuple

import pytest
from mux_circuits import Waves

from tracecad.circuits.garage import model as garage_model
from tracecad.cli import example
from tracecad.sim.connectivity import Element
from tracecad.sim.devices.power_path import TPS2116

EVENT = garage_model._DISTURBANCE_S[0]
TYPICAL_DELAY = 6.2e-6
PR1_THRESHOLD = 0.998  # Middle of the 4 mV hysteresis that both sides share.
# The worst of these cases leaves 195 mV above the 3.0 V limit of the controller.
MINIMUM_TOLERANCE_V = 1e-3
SAMPLE_TOLERANCE_V = 5e-3
LAB_MUX = re.compile(r"(?:[CBR]_sel|Esel|Rseld|Cseld|Cmss|Bvalid|Bmss|Rmss|Bm1|Bm2)\s")
CASES = list(product(("loss", "return"), (12, 20, 30), (100, 500), (1, 2)))


def lab_deck(direction: str, volts: float, load_ma: float, slowdown: float) -> tuple[str, dict, float]:
    """The Lab's handover between the accessory supply and USB, with its own nominal parameters."""
    settings = garage_model.GarageSettings(scenario="handover", voltage=volts, load_ma=load_ma).model_dump()
    parameters = garage_model._parameters(example("garage-controller"), settings, "nominal")
    parameters["mux_switchover"] *= slowdown
    stop = EVENT + (0.02 if direction == "loss" else 0.06)
    stimulus = garage_model._stimulus(settings, {}, stop)
    if direction == "return":
        stimulus["accessory"] = [(0.0, 0.0), (EVENT, 0.0), (EVENT + 1e-6, volts), (stop + 1, volts)]
    return garage_model._deck(settings, parameters, stimulus, stop), parameters, stop


def with_packaged_mux(deck: str, parameters: dict) -> str:
    lines = [line for line in deck.splitlines() if not LAB_MUX.match(line)]
    assert len(deck.splitlines()) - len(lines) == 12
    delay = parameters["mux_switchover"]
    values = {**TPS2116.DEFAULTS, "on_resistance": parameters["mux_r"], "uvlo": parameters["mux_valid"],
              "priority_reference": parameters["mux_reference"], "priority_hysteresis": parameters["mux_hysteresis"],
              "reverse_blocking": parameters["mux_blocking"], "switchover_delay": delay,
              "switchover_delay_1v8": delay, "switchover_delay_5v": delay}
    nodes = ("0", "muxo", "mux1", "MUX_PR1", "BUCK_3V3", "mux2", "muxo")
    packaged = TPS2116.emit(Element("U3", "tps2116", nodes, values, {"version": "3"}), 0, None)
    # The Lab also records its selector state.
    return "\n".join([lines[0], *packaged, "Bsel sel 0 V = v(muxhighz0)", *lines[1:]]) + "\n"


def without_smoothing(deck: str, direction: str) -> str:
    """The Lab's own multiplexer, deciding fifty times faster and with abrupt edges around the same gap."""
    # An exponential needs the same time for every fall to two thirds, so both levels move to its start.
    opens, closes = {"loss": ("v(seld) - 0.98", "0.98/1.5 - v(seld)"),
                     "return": ("v(seld) - (1 - 0.98/1.5)", "0.02 - v(seld)")}[direction]
    for shipped, abrupt in (("(v(seld) - 0.6) * 2.5", f"({opens}) * 250"), ("(0.4 - v(seld)) * 2.5", f"({closes}) * 250")):
        assert deck.count(shipped) == 1
        deck = deck.replace(shipped, abrupt)
    deck, decisions = re.subn(r"(?m)^(B_sel 0 sel I = )", r"\g<1>50*", deck)
    assert decisions == 1
    return deck


def simulate(deck: str, stop: float) -> Waves:
    data = garage_model._solve_robustly(deck, stop, time.monotonic() + 60)
    return Waves(data["time"], {
        "rail": data["v(3V3)"], "main-current": data["i(Vmux1)"], "aux-current": data["i(Vmux2)"],
        "select": data["v(MUX_PR1)"], "running": data["v(run)"]})


class Handover(NamedTuple):
    """One supply change, solved with each multiplexer in the same circuit."""

    lab: Waves
    abrupt_lab: Waves
    packaged: Waves


def solve_all(case: tuple) -> Handover:
    deck, parameters, stop = lab_deck(*case)
    return Handover(*(simulate(variant, stop) for variant in (
        deck, without_smoothing(deck, case[0]), with_packaged_mux(deck, parameters))))


@pytest.fixture(scope="module")
def handovers() -> dict[tuple, Handover]:
    with ThreadPoolExecutor(2) as pool:
        return dict(zip(CASES, pool.map(solve_all, CASES), strict=True))


def difference(first: Waves, second: Waves, name: str, window: tuple[float, float], origins=(0.0, 0.0)) -> float:
    """The largest difference over every sample of both solutions, each on its own time axis."""
    offsets = [time - origin for waves, origin in zip((first, second), origins, strict=True) for time in waves.times]
    return max(abs(first.at(name, origins[0] + offset) - second.at(name, origins[1] + offset))
               for offset in offsets if window[0] <= offset <= window[1])


every_case = pytest.mark.parametrize("case", CASES, ids=lambda case: "-".join(map(str, case)))


@every_case
def test_states_and_settled_levels_agree(handovers, case):
    lab, _, packaged = handovers[case]
    direction, _, _, slowdown = case
    assert lab.order(EVENT) == packaged.order(EVENT) == {
        "loss": ["main", "", "aux"], "return": ["aux", "", "main"]}[direction]
    assert lab["running"][-1] == pytest.approx(1.0, abs=1e-3)
    assert packaged["running"][-1] == pytest.approx(1.0, abs=1e-3)
    stop = lab.times[-1]
    for window in ((EVENT - 0.05, EVENT), (stop - 5e-3, stop)):
        assert difference(lab, packaged, "rail", window) < 1e-4
        assert difference(lab, packaged, "main-current", window) < 1e-4
        assert difference(lab, packaged, "aux-current", window) < 1e-4
    gap, = packaged.unpowered(EVENT)
    assert gap >= slowdown * TYPICAL_DELAY


@every_case
def test_lab_dips_deeper_only_because_of_its_smoothing(handovers, case):
    """The Lab decides 12 to 21 us late and then connects the new input gradually.

    Both ease its solver and cost up to 26 mV. Without them the two multiplexers agree on every sample.
    """
    lab, abrupt_lab, packaged = handovers[case]
    assert -1e-4 < packaged.lowest("rail", EVENT) - lab.lowest("rail", EVENT) < 0.03
    assert packaged.lowest("rail", EVENT) == pytest.approx(
        abrupt_lab.lowest("rail", EVENT), abs=MINIMUM_TOLERANCE_V)
    # The supervisor ahead of PR1 times its 20 ms delay a little differently in every solution.
    origins = [waves.crossing("select", PR1_THRESHOLD, EVENT) for waves in (abrupt_lab, packaged)]
    assert difference(abrupt_lab, packaged, "rail", (-1e-4, 5e-4), origins) < SAMPLE_TOLERANCE_V
    opened = [waves.supplies(EVENT)[0][2] - origin for waves, origin in zip((abrupt_lab, packaged), origins, strict=True)]
    assert opened[0] == pytest.approx(opened[1], abs=1e-6)


def test_the_lab_is_as_late_and_dips_as_much_deeper_as_the_guide_says(handovers):
    late = [lab.supplies(EVENT)[0][2] - lab.crossing("select", PR1_THRESHOLD, EVENT) for lab, _, _ in handovers.values()]
    deeper = [packaged.lowest("rail", EVENT) - lab.lowest("rail", EVENT) for lab, _, packaged in handovers.values()]
    assert (min(late), max(late)) == pytest.approx((12e-6, 21e-6), abs=5e-7)
    assert max(deeper) == pytest.approx(25.5e-3, abs=1e-3)


@pytest.mark.parametrize("volts", [12, 20, 30])
def test_gap_matches_where_the_new_input_is_higher(handovers, volts):
    """Nothing but the declared delay decides when the new input connects."""
    for load_ma, slowdown in product((100, 500), (1, 2)):
        _, abrupt_lab, packaged = handovers["return", volts, load_ma, slowdown]
        gaps = [waves.unpowered(EVENT)[0] for waves in (abrupt_lab, packaged)]
        assert gaps[0] == pytest.approx(gaps[1], rel=0.03)
