"""The electro-thermal fuse against the published 0466.750 data and a separately integrated heat balance."""

import math
from functools import cache
from itertools import pairwise

import pytest
from power_transients_reference import FuseReference, circuit, part, run, voltage

from tracecad.sim.service import run as report

# Littelfuse 466 series datasheet, average time-current curve of the 0.750 A rating. The points come from the
# vector path in the PDF; its reading error is below 0.3 % in current, far below the spread of real fuses.
PUBLISHED_A = {100.0: 1.173, 50.0: 1.201, 20.0: 1.239, 10.0: 1.269, 5.0: 1.299, 2.0: 1.339, 1.0: 1.370, 0.5: 1.401,
               0.2: 1.437, 0.1: 1.509, 0.05: 1.701, 0.02: 2.065, 0.01: 2.452, 5e-3: 2.976, 2e-3: 4.039, 1.01e-3: 5.397}
RATED_A, COLD_OHM, RATED_DROP_V, MELTING_I2T = 0.75, 0.106, 98.65e-3, 0.0276
# The current band the model must stay in. The datasheet only bounds 200 % (5 s) and 300 % (0.2 s).
CURRENT_BAND = 0.025
MODEL = FuseReference(COLD_OHM, 1.9, MELTING_I2T, 1.17, ((0.53, 0.048), (0.29, 15.0)))
# The solver may be wrong by this share of the melting heat. The element opens so much above 1, and a run that ends
# closer to 1 without an opening is refused.
PEAK_ERROR = 0.005
OPENING_S = 10e-6
STATES = [{"id": name, "kind": "device_state", "ref": "F1", "observable": name}
          for name in ("melting", "temperature", "opened")]
FUSE_CURRENT = {"id": "fuse", "kind": "device_current", "ref": "F1", "observable": "fuse"}
COMPLIANCE_V = 1000.0


def _driven(amps: float, duration: float, *, steps: int = 400, model: str = "fuse0466", points: list | None = None,
            parameters: dict | None = None, **bench) -> dict:
    """A fuse fed by a current that its small resistance hardly changes."""
    source = {"id": "feed", "net": "IN", "kind": "dc", "value": COMPLIANCE_V, "resistance_ohm": COMPLIANCE_V / amps}
    source |= {"kind": "pwl", "value": 0.0, "points": points or [[0.0, 0.0], [duration * 1e-6, COMPLIANCE_V],
                                                                 [duration, COMPLIANCE_V]]}
    return circuit({"F1": part(model, p="IN", n="GND", parameters=parameters)}, {
        "duration_s": duration, "step_s": duration / steps, "probes": [FUSE_CURRENT, voltage("IN"), *STATES],
        "sources": [source], **bench})


@pytest.mark.parametrize(("seconds", "amps"), PUBLISHED_A.items())
def test_opening_time_follows_the_published_curve_over_five_decades(seconds, amps):
    faster = run(_driven(amps * (1 + CURRENT_BAND), 1.01 * seconds + 2 * OPENING_S))
    slower = run(_driven(amps * (1 - CURRENT_BAND), seconds))
    assert faster.crossing("opened", 0.5) < seconds
    assert slower.traces["opened"][-1] < 0.01
    assert slower.traces["melting"][-1] < 1.0


@pytest.mark.parametrize("amps", [20.0, 100.0])
def test_a_short_pulse_melts_the_element_at_the_published_i2t(amps):
    """Thin-film fuses hold a constant melting I2t below 1 ms (Littelfuse Fuseology)."""
    result = run(_driven(amps, 1.5 * MELTING_I2T / amps**2 + 2 * OPENING_S, steps=5000))
    melted = result.crossing("melting", 1.0)
    assert result.integral("fuse", stop=melted, of=lambda value: value**2) == pytest.approx(MELTING_I2T, rel=0.02)


def test_the_datasheet_limits_hold():
    assert run(_driven(2 * RATED_A, 5.0)).crossing("opened", 0.5) < 5.0
    assert run(_driven(3 * RATED_A, 0.2)).crossing("opened", 0.5) < 0.2
    four_hours = run(_driven(RATED_A, 4 * 3600.0))
    assert four_hours.traces["opened"][-1] < 0.01
    # The rated voltage drop includes the self-heating.
    assert four_hours.traces["IN"][-1] == pytest.approx(RATED_DROP_V, rel=5e-3)
    assert run(_driven(0.1 * RATED_A, 10.0)).traces["IN"][-1] == pytest.approx(0.1 * RATED_A * COLD_OHM, rel=5e-3)


def test_the_direction_of_the_current_does_not_matter():
    forward = _driven(4.0, 5e-3)
    reversed_supply = _driven(4.0, 5e-3)
    source = reversed_supply["simulation_spec"]["testbenches"][0]["sources"][0]
    source["points"] = [[time, -volts] for time, volts in source["points"]]
    onward, back = run(forward), run(reversed_supply)
    assert back.crossing("opened", 0.5) == pytest.approx(onward.crossing("opened", 0.5), rel=1e-3)
    assert min(back.traces["fuse"]) == pytest.approx(-max(onward.traces["fuse"]), rel=1e-3)


def test_repeated_pulses_accumulate_and_cool_like_a_separate_heat_balance():
    pulse, period, count, amps = 1e-3, 5e-3, 8, 3.6

    def current(time: float) -> float:
        return amps if time % period < pulse and time < count * period else 0.0

    points = [[0.0, 0.0]]
    for index in range(count):
        start = index * period
        points += [[start + 1e-7, COMPLIANCE_V], [start + pulse, COMPLIANCE_V], [start + pulse + 1e-7, 0.0]]
        points += [[start + period, 0.0]]
    points.append([0.2, 0.0])
    result = run(_driven(amps, 0.2, steps=8000, points=points))
    expected = MODEL.melting(current, 0.2, 2e-5)
    for time, level in expected[25::50]:
        assert result.at("melting", time) == pytest.approx(level, abs=4e-3)
    peaks = [max(level for time, level in expected if index * period <= time < (index + 1) * period)
             for index in range(count)]
    assert peaks[-1] > 1.3 * peaks[0]
    assert result.peak("melting")[1] == pytest.approx(max(peaks), rel=5e-3)
    assert result.traces["opened"][-1] < 0.01


def test_pulses_that_are_harmless_alone_open_the_fuse_together():
    """Each pulse carries 60 % of the melting I2t. The body does not cool between them."""
    amps, pulse, period = 4.07, 1e-3, 3e-3
    points = [[0.0, 0.0]]
    for index in range(8):
        points += [[index * period + 1e-7, COMPLIANCE_V], [index * period + pulse, COMPLIANCE_V],
                   [index * period + pulse + 1e-7, 0.0], [(index + 1) * period, 0.0]]
    assert amps**2 * pulse == pytest.approx(0.6 * MELTING_I2T, rel=1e-2)
    result = run(_driven(amps, 8 * period, steps=6000, points=points))
    opened = result.crossing("opened", 0.5)

    def current(time: float) -> float:
        return amps if time % period < pulse else 0.0

    expected = next(time for time, level in MODEL.melting(current, 8 * period, 5e-6) if level >= 1 + PEAK_ERROR)
    assert opened == pytest.approx(expected, abs=5e-5)
    assert opened > 2 * period


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_the_error_of_three_hundred_pulses_does_not_add_up(method):
    """10 us at 4 A every 25 us. The element forgets little between the pulses, and the solver could err at each edge."""
    amps, width, edge, period, count = 4.0, 10e-6, 1e-6, 25e-6, 300
    levels = [(0.0, 0.0), (edge, 1.0), (width, 1.0), (width + edge, 0.0)]
    points = [[index * period + time, level * COMPLIANCE_V] for index in range(count) for time, level in levels]

    def current(time: float) -> float:
        since = time % period
        return amps * max(0.0, min(since / edge, 1.0, (width + edge - since) / edge))

    expected = max(level for _, level in MODEL.melting(current, count * period, 2.5e-7))
    result = run(_driven(amps, count * period, steps=300, points=points, solver={"method": method}))
    assert 0.6 < expected < 0.95
    assert result.peak("melting")[1] == pytest.approx(expected, abs=PEAK_ERROR)


@pytest.mark.parametrize(("share", "melting"), [(0.48, 0.40), (0.38, 0.31), (0.29, 0.23), (0.22, 0.17)])
def test_a_short_pulse_heats_the_element_as_the_guide_calculates(share, melting):
    """Littelfuse's shares of the melting I2t for 100 to 100 000 pulses, and the guide's formula for what they heat."""
    assert (1.9**share - 1) / 0.9 == pytest.approx(melting, abs=5e-3)
    amps = 100.0
    pulse = share * MELTING_I2T / amps**2
    points = [[0.0, 0.0], [1e-8, COMPLIANCE_V], [pulse, COMPLIANCE_V], [pulse + 1e-8, 0.0]]
    result = run(_driven(amps, 2 * pulse, points=points))
    carried = result.integral("fuse", of=lambda value: value**2) / MELTING_I2T
    assert carried == pytest.approx(share, rel=0.05)  # The hot element takes a little of the driving voltage.
    assert result.peak("melting")[1] == pytest.approx((1.9**carried - 1) / 0.9, abs=5e-3)


def test_the_limit_for_continuous_loading_is_a_melting_of_14_percent():
    settled = run(_driven(0.75 * RATED_A, 300.0)).traces["melting"][-1]
    assert settled == pytest.approx(0.14, abs=5e-3)


def test_a_second_at_a_harmless_current_exceeds_the_melting_i2t():
    """0.6 A for one second. The integral says that the fuse melts 13 times over, and the element stays cool."""
    result = run(_driven(0.6, 1.0))
    assert result.integral("fuse", of=lambda amps: amps**2) / MELTING_I2T == pytest.approx(13.0, abs=0.1)
    assert result.peak("melting")[1] == pytest.approx(0.11, abs=5e-3)


def test_an_opened_fuse_stays_open_and_leaks():
    """The element cools long before the supply returns, and still does not conduct again."""
    points = [[0.0, 0.0], [1e-6, 12.0], [20e-3, 12.0], [21e-3, 0.0], [1.0, 0.0], [1.001, 12.0], [1.5, 12.0]]
    bench = {"duration_s": 1.5, "step_s": 1e-3, "probes": [FUSE_CURRENT, voltage("OUT"), *STATES],
             "sources": [{"id": "supply", "net": "IN", "kind": "pwl", "value": 0.0, "points": points,
                          "resistance_ohm": 0.5}]}
    result = run(circuit({"F1": part("fuse0466", p="IN", n="OUT"), "R1": part("resistor", "1", p="OUT", n="GND")}, bench))
    assert result.crossing("opened", 0.5) < 5e-3
    assert result.at("melting", 0.9) < 0.02
    # The datasheet guarantees at least 10 kohm after opening; the model leaks as much as that allows.
    assert result.traces["fuse"][-1] == pytest.approx(12.0 / 10_001.7, rel=1e-3)
    assert result.traces["opened"][-1] > 0.99


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_a_fault_through_an_inductive_feed_clears_without_artefacts(method):
    """The feed inductance limits the rise and drives current while the element opens."""
    volts, ohm, henry = 24.0, 0.4, 2e-6
    bench = {"duration_s": 100e-6, "step_s": 0.1e-6, "probes": [FUSE_CURRENT, voltage("IN"), *STATES],
             "solver": {"method": method},
             "sources": [{"id": "supply", "net": "IN", "kind": "pwl", "value": 0.0, "resistance_ohm": ohm,
                          "inductance_h": henry, "points": [[0.0, 0.0], [1e-6, 0.0], [1.1e-6, volts]]}]}
    result = run(circuit({"F1": part("fuse0466", p="IN", n="GND")}, bench))
    melted = result.crossing("melting", 1.0)
    assert result.integral("fuse", stop=melted, of=lambda value: value**2) == pytest.approx(MELTING_I2T, rel=0.02)
    clearing = result.integral("fuse", of=lambda value: value**2)
    assert 1.0 < clearing / MELTING_I2T < 1.8
    assert max(result.traces["fuse"]) < volts / (ohm + COLD_OHM)
    assert max(result.traces["IN"]) < 10 * volts
    assert result.traces["fuse"][-1] == pytest.approx(volts / 1e4, rel=1e-2)


@pytest.mark.parametrize(("ambient", "published"), [(-60.0, 1.175), (-17.0, 1.115), (4.2, 1.065), (38.4, 0.951)])
def test_ambient_shifts_the_fusing_current_like_the_published_rerating(ambient, published):
    """Heat balance and rerating curve agree from -60 to 40 °C within 3.5 %."""
    design = _driven(1.17 * published * 1.035, 300.0, corners=[{"id": "c", "temperature_c": ambient}])
    assert run(design).traces["opened"][-1] > 0.99
    design = _driven(1.17 * published * 0.965, 300.0, corners=[{"id": "c", "temperature_c": ambient}])
    assert run(design).traces["opened"][-1] < 0.01


def test_a_hot_ambient_derates_less_than_the_datasheet_recommends():
    """The published curve is a loading recommendation; the melting point alone does not explain it."""
    design = _driven(1.17 * 0.691 * 1.1, 300.0, corners=[{"id": "c", "temperature_c": 89.8}])
    result = run(design)
    assert result.traces["opened"][-1] < 0.01
    assert result.at("temperature", 0.0) == pytest.approx(89.8, abs=0.1)
    note = report(design, {})["limitations"]
    assert any("rerating" in text for text in note)


# Four other ratings of the Littelfuse 466 series, with the values of `thermal_fuse` that fit the first eight points of
# their average curves best (seconds and amperes), and the largest error at those and at the other eight points.
RATINGS = {
    "0.5 A": ({"cold_resistance": 0.248, "melting_i2t": 0.006, "fusing_current": 0.6945, "hot_ratio": 1.7232, "body_share": 0.6132,
               "body_time": 0.03119, "board_share": 0.2867, "board_time": 18.09}, 0.022, 0.044,
              {100: 0.6951, 20: 0.7398, 5: 0.7771, 1: 0.8084, 0.2: 0.8299, 0.05: 0.9684, 0.01: 1.396, 2e-3: 2.227},
              {50: 0.7144, 10: 0.7587, 2: 0.7989, 0.5: 0.8166, 0.1: 0.8644, 0.02: 1.189, 5e-3: 1.697, 1.02e-3: 2.897}),
    "1 A": ({"cold_resistance": 0.075, "melting_i2t": 0.0423, "fusing_current": 1.4131, "hot_ratio": 1.1417, "body_share": 0.5564,
             "body_time": 0.06687, "board_share": 0.3127, "board_time": 15.74}, 0.018, 0.053,
            {100: 1.414, 20: 1.5, 5: 1.581, 1: 1.679, 0.2: 1.768, 0.05: 2.188, 0.01: 3.179, 2e-3: 5.216},
            {50: 1.45, 10: 1.54, 2: 1.64, 0.5: 1.716, 0.1: 1.912, 0.02: 2.725, 5e-3: 3.84, 1.02e-3: 6.52}),
    "2 A": ({"cold_resistance": 0.030, "melting_i2t": 0.2326, "fusing_current": 3.1447, "hot_ratio": 2.4281, "body_share": 0.5255,
             "body_time": 0.04646, "board_share": 0.2204, "board_time": 23.49}, 0.069, 0.127,
            {100: 3.156, 20: 3.322, 5: 3.461, 1: 3.565, 0.2: 3.627, 0.05: 4.339, 0.01: 6.42, 2e-3: 10.75},
            {50: 3.227, 10: 3.393, 2: 3.536, 0.5: 3.587, 0.1: 3.821, 0.02: 5.391, 5e-3: 7.924, 1.02e-3: 13.85}),
    "3 A": ({"cold_resistance": 0.019, "melting_i2t": 0.576, "fusing_current": 5.0669, "hot_ratio": 3.4829, "body_share": 0.3943,
             "body_time": 0.07645, "board_share": 0.3931, "board_time": 15.35}, 0.023, 0.048,
            {100: 5.069, 20: 5.552, 5: 5.979, 1: 6.385, 0.2: 7.168, 0.05: 8.424, 0.01: 11.52, 2e-3: 18.51},
            {50: 5.273, 10: 5.766, 2: 6.246, 0.5: 6.62, 0.1: 7.83, 0.02: 9.545, 5e-3: 14.22, 1.02e-3: 24.04})}


NUMERICAL = 0.005  # The element opens at 1.005 of its melting heat, and that is within the error of the solver.


@pytest.mark.parametrize("rating", RATINGS)
def test_a_generic_fuse_takes_its_own_parameters(rating):
    """Every point twice in one run: with a current above it that has to open the fuse in time, and with one below.

    At 1 A and 3 A a slow overload used to stop the solver: a guess far outside the range of the gap overflowed.
    """
    values, fitted_band, other_band, fitted, other = RATINGS[rating]
    parameters = {**values, "melting_rise": (values["hot_ratio"] - 1) / 0.0039, "open_resistance": 1e4, "opening_time": 1e-5}
    parts, sources, cases = {}, [], []
    for points, band in ((fitted, fitted_band), (other, other_band)):
        for seconds, amps in points.items():
            for opens in (True, False):
                name, current = f"F{len(parts) + 1}", amps * (1 + band + NUMERICAL if opens else 1 - band - NUMERICAL)
                parts[name] = part("thermal_fuse", p=f"IN{name}", n="GND", parameters=parameters)
                sources.append({"id": name.lower(), "net": f"IN{name}", "kind": "pwl", "value": 0.0, "resistance_ohm": COMPLIANCE_V / current,
                                "points": [[0.0, 0.0], [1e-6, COMPLIANCE_V], [100.0, COMPLIANCE_V]]})
                cases.append((name, seconds, opens))
    result = run(circuit(parts, {"duration_s": 100.0, "step_s": 0.5, "sources": sources, "probes": [
        {"id": name, "kind": "device_state", "ref": name, "observable": "opened"} for name in parts]}))
    assert [(name, seconds, result.at(name, seconds) > 0.5) for name, seconds, _ in cases] == cases


def test_the_hot_resistance_follows_from_the_published_voltage_drop():
    """The guide's formula for the resistance ratio, from the drop at rated current and the fusing current."""
    for rated, cold, drop, fusing, ratio in ((0.75, 0.106, 0.09865, 1.17, 1.9), (3.0, 0.019, 0.07599, 5.067, 3.483)):
        warm = drop / rated / cold
        assert 1 / (1 - (warm - 1) / (warm * (rated / fusing)**2)) == pytest.approx(ratio, rel=5e-3)


@pytest.mark.parametrize(("fault", "amps", "opened"), [("open", 0.0, 1.0), ("short", 12.0, 0.0)])
def test_forced_faults_keep_every_observable(fault, amps, opened):
    bench = {"duration_s": 1e-3, "step_s": 1e-5, "probes": [FUSE_CURRENT, *STATES],
             "corners": [{"id": "c", "faults": {"F1": fault}}],
             "sources": [{"id": "supply", "net": "IN", "kind": "dc", "value": 12.0, "resistance_ohm": 1.0}],
             "loads": [{"net": "IN", "resistance_ohm": 1e6}]}
    result = run(circuit({"F1": part("fuse0466", p="IN", n="GND")}, bench))
    assert result.traces["fuse"][-1] == pytest.approx(amps, abs=1e-3)
    assert result.traces["opened"][-1] == pytest.approx(opened)


def test_an_assertion_can_use_the_melting_margin():
    """A bench checks how close a surge comes to melting the fuse, and that it survives."""
    design = _driven(3.0, 2e-3, assertions=[
        {"id": "margin", "requirement": "r", "probe": "melting", "metric": "max", "maximum": 0.5},
        {"id": "intact", "requirement": "r", "probe": "opened", "metric": "max", "maximum": 0.5}])
    checks = {check["name"]: check for check in report(design, {})["checks"]}
    peak = MODEL.melting(lambda _: 3.0, 2e-3, 1e-5)[-1][1]
    assert checks["margin"]["value"] == pytest.approx(peak, abs=5e-3)
    assert [checks["margin"]["status"], checks["intact"]["status"]] == ["fail" if peak > 0.5 else "pass", "pass"]


@pytest.mark.parametrize("solver", [{}, {"method": "gear"}, {"reltol": 1e-2}], ids=["trap", "gear", "loose"])
@pytest.mark.parametrize("steps", [3, 20, 100, 1600])
def test_the_opening_does_not_inherit_the_step_of_the_solver(steps, solver):
    """An overload that melts the element after 8 ms, with steps of up to 4 ms.

    A gap that heated the element would justify itself within one long step, and open the fuse before it melts.
    """
    amps, duration = PUBLISHED_A[0.01] * 1.05, 0.012
    expected = next(time for time, level in MODEL.melting(lambda _: amps, duration, 2e-6) if level >= 1 + PEAK_ERROR)
    result = run(_driven(amps, duration, steps=steps, **({"solver": solver} if solver else {})))
    # The feed is stiff to 0.05 % of the current, which moves the instant by 0.2 %.
    assert result.crossing("opened", 0.5) == pytest.approx(expected, abs=2e-3 * expected + OPENING_S)
    assert result.crossing("opened", 0.9) - result.crossing("opened", 0.1) < OPENING_S


@pytest.mark.parametrize("steps", [3, 20, 200])
def test_an_overload_just_below_melting_never_opens_the_fuse_at_a_coarse_step(steps):
    """The current rises slowly to a level that settles at 98.5 % of melting, and stays there."""
    amps = MODEL.fusing_a * math.sqrt(0.985 * MODEL.hot_ratio / (1 + (MODEL.hot_ratio - 1) * 0.985))
    result = run(_driven(amps, 600.0, steps=steps, points=[[0.0, 0.0], [100.0, COMPLIANCE_V], [600.0, COMPLIANCE_V]]))
    assert result.peak("melting")[1] == pytest.approx(0.985, abs=2e-3)
    assert result.traces["opened"][-1] < 1e-6


def test_an_overload_that_is_present_from_the_start_opens_the_fuse_at_once():
    """The operating point heats the element; the transient then finds it melted."""
    design = _driven(4.0, 1e-3, points=[[0.0, COMPLIANCE_V], [1e-3, COMPLIANCE_V]])
    result = run(design)
    assert result.traces["melting"][0] == pytest.approx((4.0 / 1.17)**2, rel=1e-2)
    assert result.crossing("opened", 0.5) < 10e-6


SURGE_OHM, SURGE_FARAD, SURGE_EDGE_S = 0.05, 10e-6, 100e-9
# Every kind of setting that a bench may ask for, from coarse to fine.
SETTINGS = [(1e-3, {}), (1e-3, {"reltol": 1e-2}), (1e-3, {"method": "gear"}), (1e-3, {"method": "gear", "reltol": 1e-2}),
            (100e-6, {}), (100e-6, {"reltol": 1e-6}), (100e-6, {"method": "gear", "reltol": 1e-6}), (1e-6, {}),
            (1e-6, {"method": "gear"}), (20e-3, {"max_step_s": 5e-3})]
SETTING_NAMES = ["_".join([f"{step:g}", *(f"{value}" for value in solver.values())]) for step, solver in SETTINGS]


def _surge(volts: float, step: float, solver: dict) -> dict:
    """A supply that jumps after 5 ms and charges 10 uF through the fuse. The run always ends at 20 ms."""
    points = [[0.0, 0.0], [5e-3, 0.0], [5e-3 + SURGE_EDGE_S, volts], [20e-3, volts]]
    bench = {"duration_s": 20e-3, "step_s": step, "probes": [FUSE_CURRENT, voltage("OUT"), *STATES],
             "sources": [{"id": "supply", "net": "IN", "kind": "pwl", "value": 0.0, "resistance_ohm": SURGE_OHM, "points": points}]}
    parts = {"F1": part("fuse0466", p="IN", n="OUT"), "C1": part("capacitor", "10uF", p="OUT", n="GND"),
             "R1": part("resistor", "1k", p="OUT", n="GND")}
    return circuit(parts, bench | ({"solver": solver} if solver else {}))


@cache
def _surge_heat(volts: float) -> float:
    return MODEL.surge(volts, SURGE_OHM, SURGE_FARAD, SURGE_EDGE_S)


@cache
def _surge_voltage(melting: float) -> float:
    """The supply whose surge heats the element up to this melting fraction, which grows nearly with its square."""
    volts = 33.0
    for _ in range(6):
        volts *= math.sqrt(melting / _surge_heat(volts))
    return volts


@pytest.mark.parametrize(("step", "solver"), SETTINGS, ids=SETTING_NAMES)
def test_the_heat_of_a_surge_does_not_depend_on_the_solver_settings(step, solver):
    """24 V heats the element to 44 % of melting, 33.2 V to 98 %. Both are harmless with every setting."""
    for volts in (24.0, 33.2):
        result = run(_surge(volts, step, solver))
        assert result.peak("fuse")[1] > 100
        assert result.peak("melting")[1] == pytest.approx(_surge_heat(volts), abs=PEAK_ERROR)
        assert result.traces["opened"][-1] < 1e-6
        assert result.traces["OUT"][-1] == pytest.approx(volts, rel=1e-3)


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_a_short_stiff_surge_keeps_its_heat_even_if_one_step_may_cover_it(method):
    """96 V behind 12 mohm into 1.7 uF heat the element to 96 % of melting. With a tolerance of 3e-6 gear lost 0.7 % of that."""
    volts, ohm, farad, edge, start = 96.0, 0.012, 1.69e-6, 0.49e-6, 5e-3
    parts = {"F1": part("fuse0466", p="IN", n="OUT"), "C1": part("capacitor", "1.69uF", p="OUT", n="GND"),
             "R1": part("resistor", "1k", p="OUT", n="GND")}
    points = [[0.0, 0.0], [start, 0.0], [start + edge, volts], [4 * start, volts]]
    source = {"id": "supply", "net": "IN", "kind": "pwl", "value": 0.0, "resistance_ohm": ohm, "points": points}
    result = run(circuit(parts, {"duration_s": 4 * start, "step_s": 4 * start, "probes": STATES, "sources": [source], "solver": {"method": method}}))
    assert result.peak("melting")[1] == pytest.approx(MODEL.surge(volts, ohm, farad, edge), abs=PEAK_ERROR)


@pytest.mark.parametrize(("step", "solver"), SETTINGS, ids=SETTING_NAMES)
def test_the_solver_settings_never_turn_a_verdict_around(step, solver):
    """Surges on both sides of the edge, each seen for the same 15 ms. Within the error no run gives an answer.

    A surge is harmless for every setting when it stays twice the error below melting: once for the surge itself,
    and once for the setting that would have opened the fuse.
    """
    for melting in (0.985, 1 - 2 * PEAK_ERROR):
        assert run(_surge(_surge_voltage(melting), step, solver)).traces["opened"][-1] < 1e-6
    for melting in (0.998, 1.001):
        with pytest.raises(ValueError, match=r"FUSE: F1 has reached 99.5 % of its melting heat .* decides whether the fuse holds"):
            run(_surge(_surge_voltage(melting), step, solver))
    for melting in (1.0075, 1.03, 3.0):
        assert run(_surge(_surge_voltage(melting), step, solver)).traces["opened"][-1] > 0.99


def test_the_report_says_when_the_heat_needs_a_finer_tolerance():
    def notes(solver):
        return [note for note in report(_surge(12.0, 1e-4, solver), {})["limitations"] if note.startswith("Solver tolerance")]

    assert notes({}) == ["Solver tolerance: 1e-05 instead of 0.001, which the heat of F1 needs."]
    assert notes({"method": "gear", "reltol": 1e-4}) == ["Solver tolerance: 1e-06 instead of 0.0001, which the heat of F1 needs."]
    assert notes({"reltol": 1e-6}) == []


@pytest.mark.parametrize("seen_s", [1.5e-6, 2.9e-6, 5e-6, 10e-6])
def test_a_run_that_ends_while_the_fuse_opens_is_not_reported_as_intact(seen_s):
    """The element has melted, but its opening takes longer than what is left of the run. The first cases end before
    the memory of the highest heat has caught up."""
    def ending(stop: float) -> dict:
        design = _surge(60.0, 100e-9, {})
        bench = design["simulation_spec"]["testbenches"][0]
        start = 20e-6
        bench["sources"][0]["points"] = [[0.0, 0.0], [start, 0.0], [start + SURGE_EDGE_S, 60.0], [start + 1e-3, 60.0]]
        bench["duration_s"] = start + stop
        return design

    with pytest.raises(ValueError, match=r"FUSE: F1 has reached 99.5 % of its melting heat or more and has not opened completely"):
        run(ending(seen_s))
    assert run(ending(40e-6)).traces["opened"][-1] > 0.99


def test_an_opening_counts_from_99_percent_on_and_not_a_little_earlier():
    """The same 100 A, stopped when the gap has opened to 98.5, 98.97 and 99.1 %."""
    duration = 60e-6
    whole = run(_driven(100.0, duration, steps=4000))
    for share, complete in ((0.985, False), (0.9897, False), (0.991, True)):
        stop = whole.crossing("opened", share)
        points = [[0.0, 0.0], [duration * 1e-6, COMPLIANCE_V], [duration, COMPLIANCE_V]]
        design = _driven(100.0, stop, steps=4000, points=points)
        if complete:
            assert run(design).traces["opened"][-1] == pytest.approx(share, abs=5e-4)
        else:
            with pytest.raises(ValueError, match="FUSE: F1 .* has not opened completely"):
                run(design)


def test_no_two_settings_say_held_and_opened_for_the_same_surge():
    """Across the edge, some settings may decide where others refuse. Two may never decide against each other."""
    settings = [(1e-3, {}), (1e-3, {"method": "gear", "reltol": 1e-2}), (100e-6, {"reltol": 1e-6}), (1e-6, {"method": "gear"})]
    seen = []
    for volts in [33.0 + 0.05 * number for number in range(21)]:
        verdicts = set()
        for step, solver in settings:
            try:
                verdicts.add("opened" if run(_surge(volts, step, solver)).traces["opened"][-1] > 0.5 else "held")
            except ValueError as error:
                assert str(error).startswith("FUSE: F1")
                verdicts.add("undecided")
        assert not {"held", "opened"} <= verdicts, f"{volts:.2f} V"
        seen.append(verdicts)
    assert seen[0] == {"held"}
    assert seen[-1] == {"opened"}
    assert {"undecided"} in seen


@pytest.mark.parametrize("volts", [40.0, 120.0, 400.0])
@pytest.mark.parametrize("solver", [{}, {"reltol": 1e-7}, {"method": "gear", "reltol": 1e-6}])
def test_a_violent_surge_opens_the_fuse_within_the_steps_of_the_solver(volts, solver):
    """The element passes its melting point within nanoseconds. A state that started without charge could not follow."""
    result = run(_surge(volts, 20e-3, solver | {"max_step_s": 20e-3}))
    assert result.traces["opened"][-1] > 0.99
    assert result.peak("melting")[1] > 1.005
    assert len(result.times) < 5000


# --- One heat balance ---

def _balances(volts: float, ohm: float, ambient: float) -> list[float]:
    """Every melting fraction at which a supply with this resistance just replaces the heat that the element loses."""
    base, full_power = (ambient - 25.0) / 230.0, 1.17**2 * MODEL.resistance(1)

    def surplus(level: float) -> float:
        element = MODEL.resistance(min(max(level, base), 1.0))
        return volts**2 * element / (ohm + element)**2 / full_power + base - level

    top = base + volts**2 / (4 * ohm) / full_power + 1
    levels = [base - 1 + (top - base + 1) * (index / 4000)**3 for index in range(4001)]
    found = []
    for (low, high) in pairwise(levels):
        if (surplus(low) > 0) != (surplus(high) > 0):
            for _ in range(60):
                middle = (low + high) / 2
                low, high = (middle, high) if (surplus(middle) > 0) == (surplus(low) > 0) else (low, middle)
            found.append(low)
    return found


@pytest.mark.parametrize("ambient", [-60.0, 25.0, 90.0])
@pytest.mark.parametrize(("volts", "ohm"), [(0.05, 0.02), (0.5, 0.2), (1.0, 1.0), (3.0, 4.0), (12.0, 10.0), (12.0, 0.5), (750.0, 1000.0), (30.0, 0.05)])
def test_the_operating_point_is_the_only_heat_balance(volts, ohm, ambient):
    """A hotter element takes more power from a stiff supply. That feedback must not offer a second start."""
    balances = _balances(volts, ohm, ambient)
    assert len(balances) == 1
    bench = {"analysis": "op", "probes": STATES, "corners": [{"id": "c", "temperature_c": ambient}],
             "sources": [{"id": "supply", "net": "IN", "kind": "dc", "value": volts, "resistance_ohm": ohm}]}
    start = {name: values[0] for name, values in run(circuit({"F1": part("fuse0466", p="IN", n="GND")}, bench)).traces.items()}
    assert start["melting"] == pytest.approx(balances[0], rel=2e-3, abs=1e-6)
    assert start["melting"] >= (ambient - 25.0) / 230.0
    assert start["opened"] == pytest.approx(0.0, abs=1e-6)
