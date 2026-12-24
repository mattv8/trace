"""Suppressor clamping and surge stress against published ratings, and hot-plug through real protection parts."""

import math

import pytest
from power_transients_reference import circuit, integrate, part, run, voltage

# Bourns SMAJ datasheet: maximum clamping voltages of the SMAJ33A, for the maximum breakdown voltage.
MAXIMUM_BREAKDOWN_V = 40.6
CLAMPS = {"8/20": (37.5, 69.3), "10/1000": (7.5, 53.3)}
# The same type in STMicroelectronics DS1251 rev. 15, table 2.
ST_CLAMP = ("8/20", 33.0, 69.7)
# Bourns pulse rating curve, read from its vector line: peak power against the half-value width of a decaying pulse.
RATED_W = {1e-6: 7890.0, 1e-5: 2880.0, 1e-4: 1055.0, 1e-3: 386.0, 1e-2: 141.0}
CLAMP_CURRENT = {"id": "clamp", "kind": "device_current", "ref": "D1", "observable": "junction"}
STRESS = {"id": "stress", "kind": "device_state", "ref": "D1", "observable": "stress"}


def _standard(name: str) -> list[tuple[float, float]]:
    """The normalized IEC 61000-4-5 (8/20) or REA (10/1000) current surge."""
    if name == "8/20":
        micro = [index * 0.4 for index in range(151)]
        return [(time * 1e-6, 0.01243 * time**3 * math.exp(-time / 3.911)) for time in micro]
    decay = [10**(index / 40 - 5) for index in range(1, 95)]
    return [(0.0, 0.0), (1e-5, 1.0), *((time + 1e-5, 0.5**(time / 0.99e-3)) for time in decay)]


def _surge(shape: list[tuple[float, float]], amps: float, *, parameters: dict | None = None,
           digest: str | None = None, stiff_ohm: float = 1000.0) -> dict:
    """A current surge into the cathode, from a source far stiffer than the clamp."""
    points = [[time, level * amps * stiff_ohm] for time, level in shape]
    suppressor = part("smaj33a", a="GND", k="IN", parameters=parameters, digest=digest)
    return circuit({"D1": suppressor}, {
        "duration_s": points[-1][0], "step_s": points[-1][0] / 2000,
        "probes": [voltage("IN"), CLAMP_CURRENT, *([] if digest else [STRESS])],
        "sources": [{"id": "surge", "net": "IN", "kind": "pwl", "value": 0.0, "points": points,
                     "resistance_ohm": stiff_ohm}]})


@pytest.mark.parametrize("name", CLAMPS)
def test_clamping_voltage_meets_both_published_surges(name):
    amps, volts = CLAMPS[name]
    result = run(_surge(_standard(name), amps, parameters={"breakdown_voltage": MAXIMUM_BREAKDOWN_V}))
    assert result.peak("IN")[1] == pytest.approx(volts, rel=0.015)
    assert result.peak("stress")[1] > 0.95


def test_clamping_voltage_agrees_with_another_manufacturer():
    name, amps, volts = ST_CLAMP
    result = run(_surge(_standard(name), amps, parameters={"breakdown_voltage": MAXIMUM_BREAKDOWN_V}))
    assert result.peak("IN")[1] == pytest.approx(volts, rel=0.08)


@pytest.mark.parametrize(("width", "watts"), RATED_W.items())
def test_rated_pulses_of_any_width_reach_full_stress(width, watts):
    """The rated power is the peak current times the highest clamping voltage, over four decades of width."""
    rise = min(1e-5, width / 100)
    shape = [(0.0, 0.0), (rise, 1.0), *((rise + (width - rise) * index / 60, 0.5**(index / 60)) for index in range(1, 180))]
    volts = 60.0
    for _ in range(4):
        result = run(_surge(shape, watts / volts, parameters={"breakdown_voltage": MAXIMUM_BREAKDOWN_V}))
        volts = math.sqrt(volts * result.peak("IN")[1])
    assert result.peak("IN")[1] == pytest.approx(volts, rel=0.02)
    assert result.peak("stress")[1] == pytest.approx(1.0, abs=0.05)


def test_a_repeated_surge_adds_to_the_heat_that_is_left():
    single = _standard("8/20")
    gap = 100e-6
    twice = [*single, *((time + gap, level) for time, level in single)]
    first, both = run(_surge(single, 20.0)), run(_surge(twice, 20.0))
    assert both.peak("stress")[1] > first.peak("stress")[1] + 0.05
    assert both.peak("IN")[1] > first.peak("IN")[1] + 0.3


def test_version_one_keeps_its_steeper_clamp():
    """The released model carries the 10/1000 µs slope into every surge and overstates short ones."""
    digest = "8a0bd1769ad660a9f8527e2db7d99febde39f466d5dabcc4fa61474e90b7a382"
    result = run(_surge(_standard("8/20"), 37.5, digest=digest))
    assert result.peak("IN")[1] == pytest.approx(38.65 + 1.95 * 37.5, rel=5e-3)


def test_breakdown_rises_with_temperature():
    """A cold and a hot part differ by the published temperature coefficient of the breakdown voltage."""
    design = _surge([(0.0, 0.0), (1e-6, 1.0), (2e-6, 1.0)], 0.01, stiff_ohm=1e5)
    design["simulation_spec"]["testbenches"][0]["corners"] = [
        {"id": "cold", "temperature_c": -40.0}, {"id": "hot", "temperature_c": 85.0}]
    cold, hot = (run(design, corner).traces["IN"][-1] for corner in ("cold", "hot"))
    assert hot - cold == pytest.approx(38.65 * 1e-3 * 125, rel=2e-2)


def _protected_input(volts: float, *, henry: float = 1.5e-6, ohm: float = 0.08, farad: str = "10uF",
                     step: float = 20e-9) -> dict:
    """A cable, a series Schottky and a suppressor in front of a ceramic capacitor."""
    bench = {"duration_s": 60e-6, "step_s": step, "initial_v": {"BULK": 0.0},
             "probes": [voltage("BULK"), CLAMP_CURRENT, STRESS,
                        {"id": "diode", "kind": "device_current", "ref": "D2", "observable": "junction"}],
             "sources": [{"id": "adapter", "net": "IN", "kind": "dc", "value": volts, "resistance_ohm": ohm,
                          "inductance_h": henry, "contact": {"closed_s": [[1e-6, 1.0]], "closed_ohm": 1e-3,
                                                             "open_ohm": 1e9, "transition_s": 1e-9}}]}
    return circuit({"D1": part("smaj33a", a="GND", k="BULK"), "D2": part("ss110", a="IN", k="BULK"),
                    "C1": part("capacitor", farad, p="BULK", n="GND"),
                    "R1": part("resistor", "1k", p="BULK", n="GND")}, bench)


def _reference_peak(volts: float, *, henry: float = 1.5e-6, ohm: float = 0.081, farad: float = 10e-6) -> float:
    """The same circuit as three ordinary differential equations with the data-sheet diode and clamp laws."""
    thermal = 0.025865  # 27 °C, the solver's nominal temperature

    def junction(amps: float) -> float:
        return 2.0865 * thermal * math.log1p(max(amps, 0.0) / 17.007e-6) + 0.088792 * amps

    def derivative(_, state):
        amps, bulk = state
        amps = max(amps, 0.0)
        shunt = max(0.0, (bulk - 38.65) / 0.43) + bulk / 1e3
        slope = (volts - ohm * amps - junction(amps) - bulk) / henry
        return (slope if amps > 0 or slope > 0 else 0.0), (amps - shunt) / farad

    return max(state[1] for _, state in integrate(derivative, (0.0, 0.0), 40e-6, 4e-9))


@pytest.mark.parametrize("volts", [12.0, 24.0, 30.0])
def test_hot_plug_through_schottky_and_suppressor_matches_a_separate_solver(volts):
    result = run(_protected_input(volts))
    expected = _reference_peak(volts)
    # Heating raises the clamp by its share of the stress, which the reference leaves out.
    heating = 10.7 * result.peak("stress")[1]
    assert expected - 0.02 <= result.peak("BULK")[1] <= expected + heating + 0.05
    assert (max(result.traces["clamp"], key=abs) < -0.1) == (expected > 38.8)
    assert result.traces["BULK"][-1] > volts - 1.0


def test_hot_plug_peak_converges_with_the_step():
    peaks = [run(_protected_input(30.0, step=step)).peak("BULK")[1] for step in (100e-9, 20e-9, 5e-9)]
    assert max(peaks) - min(peaks) < 0.05
