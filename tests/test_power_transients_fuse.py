"""The electro-thermal fuse against the published 0466.750 data and a separately integrated heat balance."""

import math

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
    faster = run(_driven(amps * (1 + CURRENT_BAND), seconds))
    slower = run(_driven(amps * (1 - CURRENT_BAND), seconds))
    assert faster.traces["opened"][-1] > 0.5
    assert slower.traces["opened"][-1] < 0.01
    assert slower.traces["melting"][-1] < 1.0


@pytest.mark.parametrize("amps", [20.0, 100.0])
def test_a_short_pulse_melts_the_element_at_the_published_i2t(amps):
    """Thin-film fuses hold a constant melting I2t below 1 ms (Littelfuse Fuseology)."""
    result = run(_driven(amps, 1.5 * MELTING_I2T / amps**2, steps=2000))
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

    expected = next(time for time, level in MODEL.melting(current, 8 * period, 5e-6) if level >= 1)
    assert opened == pytest.approx(expected, abs=5e-5)
    assert opened > 2 * period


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


def test_a_generic_fuse_takes_its_own_parameters():
    """The 3 A rating of the same series through the generic model, with 3.5 % of current either way."""
    parameters = {"cold_resistance": 0.019, "hot_ratio": 3.483, "melting_i2t": 0.576, "fusing_current": 5.067,
                  "melting_rise": 640.0, "body_share": 0.3943, "body_time": 0.0765, "board_share": 0.3931,
                  "board_time": 15.4, "open_resistance": 1e4, "opening_time": 1e-5}
    for seconds, amps in ((20.0, 5.552), (5.0, 5.979), (0.2, 7.168), (0.05, 8.424), (0.01, 11.517)):
        faster = run(_driven(amps * 1.035, seconds, model="thermal_fuse", parameters=parameters))
        slower = run(_driven(amps * 0.965, seconds, model="thermal_fuse", parameters=parameters))
        assert faster.traces["opened"][-1] > 0.99, seconds
        assert slower.traces["opened"][-1] < 0.01, seconds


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


def test_the_opening_time_converges_with_the_step():
    amps, duration = PUBLISHED_A[0.01] * 1.05, 0.012
    expected = next(time for time, level in MODEL.melting(lambda _: amps, duration, 2e-6) if level >= 1)
    for steps in (20, 100, 1600):
        opened = run(_driven(amps, duration, steps=steps)).crossing("opened", 0.5)
        # The feed is stiff to 0.05 % of the current, which moves the instant by 0.2 %.
        assert opened == pytest.approx(expected, abs=duration / steps + 2e-3 * expected)


def _capacitor_surge(volts: float, farad: float, ohm: float) -> float:
    """The melting fraction after charging a capacitor through a source resistance, from its lost energy.

    The surge is too short to cool. Its I2t is q, the element then has the resistance R0 r^(q/q_melt), and
    source and element together dissipate C V^2 / 2.
    """
    ratio, low, high = MODEL.hot_ratio, 0.0, 10 * MELTING_I2T
    for _ in range(80):
        charge = (low + high) / 2
        element = COLD_OHM * MELTING_I2T / math.log(ratio) * (ratio**(charge / MELTING_I2T) - 1)
        low, high = (charge, high) if ohm * charge + element < farad * volts**2 / 2 else (low, charge)
    return (ratio**(low / MELTING_I2T) - 1) / (ratio - 1)


def test_an_overload_that_is_present_from_the_start_opens_the_fuse_at_once():
    """The operating point heats the element; the transient then finds it melted."""
    design = _driven(4.0, 1e-3, points=[[0.0, COMPLIANCE_V], [1e-3, COMPLIANCE_V]])
    result = run(design)
    assert result.traces["melting"][0] == pytest.approx((4.0 / 1.17)**2, rel=1e-2)
    assert result.crossing("opened", 0.5) < 10e-6


@pytest.mark.parametrize("step", [0.5e-6, 50e-6, 1e-3])
def test_a_surge_below_the_melting_energy_never_opens_the_fuse_whatever_the_step(step):
    """A coarse step must not turn a large but harmless surge into an opening."""
    volts, ohm = 24.0, 0.05
    bench = {"duration_s": 20e-3, "step_s": step, "probes": [FUSE_CURRENT, voltage("OUT"), *STATES],
             "sources": [{"id": "supply", "net": "IN", "kind": "pwl", "value": 0.0, "resistance_ohm": ohm,
                          "points": [[0.0, 0.0], [5e-3, 0.0], [5.0001e-3, volts], [20e-3, volts]]}]}
    result = run(circuit({"F1": part("fuse0466", p="IN", n="OUT"), "C1": part("capacitor", "10uF", p="OUT", n="GND"),
                          "R1": part("resistor", "1k", p="OUT", n="GND")}, bench))
    assert result.peak("fuse")[1] > 100
    assert result.peak("melting")[1] == pytest.approx(_capacitor_surge(volts, 10e-6, ohm), rel=0.03)
    assert result.traces["opened"][-1] < 0.01
    assert result.traces["OUT"][-1] == pytest.approx(volts, rel=1e-3)
