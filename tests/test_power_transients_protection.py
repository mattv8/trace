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


def _surge(shape: list[tuple[float, float]], amps: float, *, model: str = "smaj33a", parameters: dict | None = None,
           digest: str | None = None, stiff_ohm: float = 1000.0) -> dict:
    """A current surge into the cathode, from a source far stiffer than the clamp."""
    points = [[time, level * amps * stiff_ohm] for time, level in shape]
    suppressor = part(model, a="GND", k="IN", parameters=parameters, digest=digest)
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
    assert result.peak("IN")[1] == pytest.approx(0.94 * volts, rel=0.01)


# Every unidirectional part of the Bourns SMAJ table: maximum breakdown voltage, then the highest clamping voltage and its
# current for 10/1000 µs and for 8/20 µs. The rules of the guide were fitted to the 15 V and the 33 V part.
SMAJ_PARTS = {
    "5.0": (7.0, 9.2, 43.5, 12.0, 217.5), "6.0": (7.37, 10.3, 38.8, 13.4, 194.0), "6.5": (7.98, 11.2, 35.7, 14.6, 178.5),
    "7.0": (8.6, 12.0, 33.3, 15.6, 166.5), "7.5": (9.21, 12.9, 31.0, 16.8, 155.0), "8.0": (9.83, 13.6, 29.4, 17.7, 147.0),
    "8.5": (10.4, 14.4, 27.8, 18.7, 139.0), "9.0": (11.1, 15.4, 26.0, 20.0, 130.0), "10": (12.3, 17.0, 23.5, 22.1, 117.5),
    "11": (13.5, 18.2, 22.0, 23.7, 110.0), "12": (14.7, 19.9, 20.1, 25.9, 100.5), "13": (15.9, 21.5, 18.6, 28.0, 93.0),
    "14": (17.2, 23.2, 17.2, 30.2, 86.0), "15": (18.5, 24.4, 16.4, 31.7, 82.0), "16": (19.7, 26.0, 15.4, 33.8, 77.0),
    "17": (20.9, 27.6, 14.5, 35.9, 72.5), "18": (22.1, 29.2, 13.7, 38.0, 68.5), "20": (24.5, 32.4, 12.3, 42.1, 61.5),
    "22": (26.9, 35.5, 11.3, 46.2, 56.5), "24": (29.5, 38.9, 10.3, 50.6, 51.5), "26": (31.9, 42.1, 9.5, 54.7, 47.5),
    "28": (34.4, 45.4, 8.8, 59.0, 44.0), "30": (36.8, 48.4, 8.3, 62.9, 41.5), "33": (40.6, 53.3, 7.5, 69.3, 37.5),
    "36": (44.2, 58.1, 6.9, 75.5, 34.5), "40": (49.1, 64.5, 6.2, 83.9, 31.0), "43": (52.8, 69.4, 5.8, 90.2, 29.0),
    "45": (55.3, 72.7, 5.5, 94.5, 27.5), "48": (58.9, 77.4, 5.2, 100.6, 26.0), "51": (62.7, 82.4, 4.9, 107.1, 24.5),
    "54": (66.3, 87.1, 4.6, 113.2, 23.0), "58": (71.2, 93.6, 4.3, 121.7, 21.5), "60": (73.7, 96.8, 4.1, 125.8, 20.5),
    "64": (78.6, 103.0, 3.9, 133.9, 19.5), "70": (86.0, 113.0, 3.5, 146.9, 17.5), "75": (92.1, 121.0, 3.3, 157.3, 16.5),
    "78": (95.8, 126.0, 3.2, 163.8, 16.0), "85": (104.0, 137.0, 2.9, 178.1, 14.5), "90": (111.0, 146.0, 2.7, 189.8, 13.5),
    "100": (123.0, 162.0, 2.5, 210.6, 12.5), "110": (135.0, 177.0, 2.3, 230.1, 11.5), "120": (147.0, 193.0, 2.1, 250.9, 10.5),
    "130": (159.0, 209.0, 1.9, 271.7, 9.5), "150": (185.0, 243.0, 1.6, 315.9, 8.0), "160": (197.0, 259.0, 1.5, 336.7, 7.5),
    "170": (209.0, 275.0, 1.5, 357.5, 7.5), "180": (222.0, 292.0, 1.4, 379.6, 7.0), "200": (247.0, 324.0, 1.2, 421.2, 6.0),
    "220": (272.0, 356.0, 1.1, 462.8, 5.5), "250": (309.0, 405.0, 1.0, 526.5, 5.0), "300": (371.0, 486.0, 0.8, 631.8, 4.0),
    "350": (432.0, 567.0, 0.7, 737.1, 3.5), "400": (494.0, 648.0, 0.6, 842.4, 3.0), "434": (535.0, 698.0, 0.6, 907.4, 2.9),
    "440": (543.0, 713.0, 0.6, 926.9, 3.0), "495": (578.0, 760.0, 0.5, 988.0, 2.6),
}


@pytest.mark.parametrize(("surge", "band"), [("10/1000", 0.02), ("8/20", 0.06)])
def test_the_two_rules_of_the_guide_give_the_clamp_of_every_part_of_the_series(surge, band):
    """The rules split the published clamp into heating and slope. Every part gets its own surge."""
    assert len(SMAJ_PARTS) == 56
    rows, together = list(SMAJ_PARTS.items()), 14
    for first in range(0, len(rows), together):
        _check_the_two_rules(dict(rows[first:first + together]), surge, band)


def _check_the_two_rules(chosen: dict[str, tuple[float, ...]], surge: str, band: float) -> None:
    parts, sources, published, stiff_ohm, shape = {}, [], {}, 1e5, _standard(surge)
    for name, (breakdown, long_v, long_a, short_v, short_a) in chosen.items():
        net, amps = f"SMAJ{name.replace('.', '_')}A", long_a if surge == "10/1000" else short_a
        published[net] = long_v if surge == "10/1000" else short_v
        parts[f"D{len(parts)}"] = part("tvs", a="GND", k=net, parameters={
            "breakdown_voltage": breakdown, "heating_rise": 0.84 * (long_v - breakdown), "dynamic_resistance": 0.25 * (long_v - breakdown) / long_a,
            "surge_power": 400.0, "breakdown_tempco": 1e-3})
        sources.append({"id": f"s{len(sources)}", "net": net, "kind": "pwl", "value": 0.0, "resistance_ohm": stiff_ohm,
                        "points": [[time, level * amps * stiff_ohm] for time, level in shape]})
    stress = [{"id": f"stress-{net}", "kind": "device_state", "ref": ref, "observable": "stress"} for ref, net in zip(parts, published, strict=True)]
    result = run(circuit(parts, {"duration_s": shape[-1][0], "step_s": shape[-1][0] / 500, "sources": sources, "probes": [*map(voltage, published), *stress]}))
    assert {net: result.peak(net)[1] for net in published} == pytest.approx(published, rel=band)
    if surge == "10/1000":
        # The table gives small currents with one digit, so a surge may stay below the 400 W that the series is rated for.
        rated = {net: row[1] * row[2] / 400.0 for net, row in zip(published, chosen.values(), strict=True)}
        assert {net: result.peak(f"stress-{net}")[1] for net in published} == pytest.approx(rated, rel=0.04)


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


def test_continuous_dissipation_warms_the_junction_like_the_published_rating():
    """Bourns rates 1 W with the lead at 75 °C and the junction at 150 °C. The breakdown voltage rises 0.1 %/K."""
    held = [(0.0, 0.0), (1e-3, 1.0), (100.0, 1.0)]
    amps = 1.0 / 43.6
    result = run(_surge(held, amps, parameters={"breakdown_voltage": MAXIMUM_BREAKDOWN_V}, stiff_ohm=1e5))
    settled = result.traces["IN"][-1]
    assert settled * amps == pytest.approx(1.0, rel=0.01)
    assert settled - MAXIMUM_BREAKDOWN_V == pytest.approx(75.0 * 1e-3 * MAXIMUM_BREAKDOWN_V, rel=0.05)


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
    assert min(peaks) > 20.0
    assert max(peaks) - min(peaks) < 0.05
