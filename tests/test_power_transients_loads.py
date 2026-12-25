"""Pulsed, scheduled and constant-power loads against closed forms and a separate integrator."""

import math
from itertools import pairwise

import pytest
from power_transients_reference import circuit, integrate, part, run, voltage
from pydantic import ValidationError

from tracecad.sim.contracts import LoadCurrent
from tracecad.sim.loads import (
    ESP32_CHIP,
    ESP32_MINI_1_PEAK,
    Phase,
    bursts,
    load_current,
)

FARAD, ESR, SOURCE_OHM = 470e-6, 0.05, 4.0


def _supply(volts: float, ohm: float, net: str = "RAIL", **lead) -> dict:
    return {"id": "cell", "net": net, "kind": "dc", "value": volts, "resistance_ohm": ohm, **lead}


def _node(current: dict, *, volts: float = 3.6, duration: float = 6e-3, step: float = 2e-6, **bench) -> dict:
    """A cell with internal resistance, a hold-up capacitor with ESR, and one current load."""
    return circuit({"C1": part("capacitor", "470uF", p="RAIL", n="GND")}, {
        "duration_s": duration, "step_s": step, "probes": [voltage("RAIL")],
        "sources": [_supply(volts, SOURCE_OHM)], "loads": [{"id": "radio", "net": "RAIL", "current": current}],
        "corners": [{"id": "c", "variations": {"C1": {"esr_ohm": ESR}}}], **bench})


def test_load_step_droops_by_esr_and_recovers_with_the_source_time_constant():
    low, high, start, width = 0.02, 0.32, 1e-3, 2e-3
    result = run(_node({"kind": "pulse", "low": low, "value": high, "delay_s": start, "rise_s": 1e-8, "fall_s": 1e-8,
                        "width_s": width, "period_s": 1.0, "knee_v": 1.0}))
    tau = FARAD * (SOURCE_OHM + ESR)
    step = (high - low) * SOURCE_OHM * ESR / (SOURCE_OHM + ESR)
    light, heavy = 3.6 - low * SOURCE_OHM, 3.6 - high * SOURCE_OHM

    def loaded(after: float) -> float:
        return heavy + (light - step - heavy) * math.exp(-after / tau)

    assert result.at("RAIL", start) == pytest.approx(light, abs=1e-4)
    for after in (2e-6, 0.5e-3, width):
        assert result.at("RAIL", start + after) == pytest.approx(loaded(after), abs=2e-4)
    # Removing the load returns the resistive step at once and the charge with the same time constant.
    recovered = loaded(width) + step
    for after in (0.5e-3, 2e-3):
        assert result.at("RAIL", start + width + after) == pytest.approx(
            light + (recovered - light) * math.exp(-after / tau), abs=4e-4)


def test_an_isolated_capacitor_droops_by_i_esr_plus_i_t_over_c():
    amps, unplugged = 0.25, 1e-3
    design = _node({"kind": "dc", "value": amps, "knee_v": 0.5}, duration=5e-3)
    design["simulation_spec"]["testbenches"][0]["sources"][0] |= {"contact": {
        "closed_s": [[0.0, unplugged]], "closed_ohm": 1e-3, "open_ohm": 1e9, "transition_s": 1e-8}}
    result = run(design)
    before = 3.6 - amps * (SOURCE_OHM + 1e-3)
    assert result.at("RAIL", unplugged) == pytest.approx(before, abs=1e-4)
    for after in (0.2e-3, 1e-3, 3.5e-3):
        expected = before - amps * ESR - amps * after / FARAD
        assert expected > 0.5
        assert result.at("RAIL", unplugged + after) == pytest.approx(expected, abs=2e-4)


def test_a_scheduled_load_follows_its_points_from_time_zero_and_ignores_its_static_value():
    """`value` describes the load outside a transient; the first point sets the demand at time zero."""
    points = [[0.0, 0.05], [1e-3, 0.05], [1.01e-3, 0.2], [3e-3, 0.2], [4e-3, 0.0]]
    design = _node({"kind": "pwl", "value": 0.4, "knee_v": 1.0, "points": points}, volts=3.0)
    design["components"][0]["value"] = "1nF"
    result = run(design)
    for moment, amps in ((0.0, 0.05), (0.9e-3, 0.05), (2e-3, 0.2), (3.5e-3, 0.1), (5e-3, 0.0)):
        assert result.at("RAIL", moment) == pytest.approx(3.0 - amps * SOURCE_OHM, abs=1e-4)


def test_demand_fades_below_the_knee():
    """A quarter of the way up the knee the smooth step passes 5/32 of the demand."""
    for share, passed in ((0.25, 5 / 32), (0.5, 0.5), (1.5, 1.0)):
        amps = 0.1
        volts = share * 1.0 + passed * amps * SOURCE_OHM
        result = run(_node({"kind": "dc", "value": amps, "knee_v": 1.0}, volts=volts, duration=1e-3))
        assert result.traces["RAIL"][-1] == pytest.approx(share, abs=1e-4)


def test_startup_into_a_current_load_matches_a_separate_integrator():
    """The load takes over as the rail passes its knee, and delays the rise from there."""
    volts, amps, knee = 3.6, 0.4, 1.8
    result = run(_node({"kind": "dc", "value": amps, "knee_v": knee}, volts=volts, duration=12e-3, step=5e-6,
                       initial_v={"RAIL": 0.0}))

    def derivative(_, state):
        def flow(rail):
            share = min(max(rail / knee, 0.0), 1.0)
            return (volts - rail) / SOURCE_OHM - amps * share**2 * (3 - 2 * share)

        # The rail differs from the stored voltage by the drop of the charging current in the ESR.
        rail = state[0]
        for _ in range(40):
            rail = state[0] + ESR * flow(rail)
        return (flow(rail) / FARAD,)

    history = integrate(derivative, (0.0,), 12e-3, 5e-6)
    for moment in (1e-3, 3e-3, 6e-3, 11e-3):
        stored = history[round(moment / 5e-6)][1][0]
        slope = derivative(0.0, (stored,))[0]
        assert result.at("RAIL", moment) == pytest.approx(stored + ESR * FARAD * slope, abs=1.5e-3)
    assert result.traces["RAIL"][-1] < volts - 0.99 * amps * SOURCE_OHM + 0.3


@pytest.mark.parametrize("watts", [0.2, 0.7])
def test_constant_power_load_settles_at_the_upper_root(watts):
    """A downstream converter draws P/V, so V = Vs/2 + sqrt(Vs^2/4 - R*P)."""
    result = run(_node({"kind": "dc", "value": watts / 3.6, "power_v": 3.6, "knee_v": 0.9}, duration=60e-3, step=5e-5))
    assert result.traces["RAIL"][-1] == pytest.approx(1.8 + math.sqrt(1.8**2 - SOURCE_OHM * watts), rel=1e-4)


def test_constant_power_beyond_the_source_limit_collapses():
    """No operating point exists above Vs^2/4R, so the rail falls through the knee."""
    limit = 3.6**2 / (4 * SOURCE_OHM)
    result = run(_node({"kind": "dc", "value": 1.1 * limit / 3.6, "power_v": 3.6, "knee_v": 0.9},
                       duration=60e-3, step=5e-5, initial_v={"RAIL": 3.6}))
    assert result.traces["RAIL"][-1] < 0.9


def test_constant_power_hold_up_time_follows_the_stored_energy():
    """An isolated capacitor carries P for C(V1^2 - V2^2)/2P."""
    watts, unplugged = 0.5, 1e-3
    design = _node({"kind": "dc", "value": watts / 3.6, "power_v": 3.6, "knee_v": 0.9}, duration=8e-3)
    bench = design["simulation_spec"]["testbenches"][0]
    bench["corners"] = [{"id": "c"}]
    bench["sources"][0] |= {"contact": {"closed_s": [[0.0, unplugged]], "closed_ohm": 1e-3, "open_ohm": 1e9,
                                        "transition_s": 1e-8}}
    result = run(design)
    start = result.at("RAIL", unplugged)
    held = result.crossing("RAIL", 1.6, after=unplugged) - unplugged
    assert held == pytest.approx(FARAD * (start**2 - 1.6**2) / (2 * watts), rel=2e-3)


@pytest.mark.parametrize(("ratio", "grows"), [(0.7, False), (1.4, True)])
def test_constant_power_destabilizes_an_underdamped_feed(ratio, grows):
    """The negative input resistance undamps an L-C feed once P/(C V^2) exceeds R/L."""
    volts, ohm, henry, farad = 12.0, 0.2, 10e-6, 22e-6
    rail = 11.5
    watts = ratio * ohm / henry * farad * rail**2
    supply = rail + watts / rail * ohm
    bench = {"duration_s": 1.2e-3, "step_s": 0.2e-6, "probes": [voltage("BUS")],
             "sources": [{"id": "feed", "net": "BUS", "kind": "pwl", "value": supply, "resistance_ohm": ohm,
                          "inductance_h": henry, "points": [[0.0, supply], [50e-6, supply], [51e-6, supply + 0.1]]}],
             "loads": [{"net": "BUS", "current": {"kind": "dc", "value": watts / volts, "power_v": volts, "knee_v": 2.0}}],
             "solver": {"reltol": 1e-5}}
    result = run(circuit({"C1": part("capacitor", "22uF", p="BUS", n="GND")}, bench))
    decay = (ohm / henry - watts / (farad * rail**2)) / 2
    swings = []
    for start, stop in ((100e-6, 250e-6), (300e-6, 450e-6)):
        window = [value for time, value in zip(result.times, result.traces["BUS"], strict=True) if start <= time <= stop]
        swings.append(max(window) - min(window))
    assert (swings[1] > swings[0]) is grows
    assert swings[1] / swings[0] == pytest.approx(math.exp(-decay * 200e-6), rel=0.12)


def test_constant_power_reference_must_exceed_the_knee():
    with pytest.raises(ValidationError, match="knee"):
        LoadCurrent(kind="dc", value=0.1, knee_v=2.0, power_v=1.5)


def test_profile_keeps_the_charge_and_timing_of_its_phases():
    phases = [Phase(0.0, 1e-3), Phase(0.05, 4e-3), *bursts(3, Phase(0.4, 1e-3), Phase(0.1, 2e-3)), Phase(1e-5, 1e-3)]
    profile = LoadCurrent.model_validate(load_current(phases, edge_s=1e-6, knee_v=1.8))
    points = profile.points
    assert points[0] == [0.0, 0.0]
    assert points[-1][0] == pytest.approx(sum(phase.duration_s for phase in phases))
    charge = sum((b[0] - a[0]) * (a[1] + b[1]) / 2 for a, b in pairwise(points))
    # Each edge moves half its height times its duration into the earlier phase.
    late = sum((a.current_a - b.current_a) * 1e-6 / 2 for a, b in pairwise(phases))
    assert charge == pytest.approx(sum(phase.current_a * phase.duration_s for phase in phases) + late)
    assert max(current for _, current in points) == 0.4


@pytest.mark.parametrize(("phases", "message"), [
    ([], "at least one"), ([Phase(0.1, 1e-6)], "longer than an edge"), ([Phase(-0.1, 1.0)], "nonnegative")])
def test_profile_refuses_impossible_sequences(phases, message):
    with pytest.raises(ValueError, match=message):
        load_current(phases, edge_s=1e-6, knee_v=1.8)


@pytest.mark.parametrize("phase", [Phase(True, 1.0), Phase("0.1", 1.0), Phase(math.nan, 1.0), Phase(math.inf, 1.0),
                                   Phase(0.1, True), Phase(0.1, math.nan), Phase(0.1, math.inf)])
def test_profile_refuses_what_is_not_a_finite_number(phase):
    """True is not a current of 1 A, and a comparison with NaN lets everything pass."""
    with pytest.raises(ValueError, match="must be a finite"):
        load_current([Phase(0.05, 1.0), phase], edge_s=1e-6, knee_v=1.8)


@pytest.mark.parametrize("edge", [0, 0.0, -1e-6, math.nan, math.inf, True, "1e-6", None])
def test_profile_needs_a_finite_edge(edge):
    """Without an edge two points would share one time, and the bench could not be built."""
    with pytest.raises(ValueError, match="edge_s must be a finite positive number"):
        load_current([Phase(0.05, 1.0), Phase(0.1, 1.0)], edge_s=edge, knee_v=1.8)


def test_every_accepted_profile_is_a_valid_load():
    for edge in (1e-9, 1e-6, 0.9e-3):
        points = load_current([Phase(0, 1e-3), Phase(1, 1e-3), Phase(0.2, 2e-3)], edge_s=edge, knee_v=1.8)["points"]
        times = [time for time, _ in points]
        assert all(later > earlier for earlier, later in pairwise(times))
        LoadCurrent(kind="pwl", value=0.0, knee_v=1.8, points=points)


def test_documented_currents_name_their_table():
    assert ESP32_CHIP["modem_sleep_240mhz"][:2] == (0.030, 0.068)
    assert ESP32_CHIP["transmit_80211b"][:2] == (0.240, 0.240)
    assert ESP32_MINI_1_PEAK["transmit_80211b"][:2] == (0.379, 0.379)
    for current in (*ESP32_CHIP.values(), *ESP32_MINI_1_PEAK.values()):
        assert "datasheet" in current.source
        assert "table" in current.source
        assert 0 < current.minimum_a <= current.maximum_a


@pytest.mark.parametrize("state", ["transmit_80211b", "transmit_80211g", "transmit_80211n"])
def test_chip_and_module_figures_are_two_test_conditions_and_not_a_range(state):
    """The chip sends half of the time. The module's peak for that half and 0.1 A of receiving give the same average."""
    peak, listening = ESP32_MINI_1_PEAK[state].maximum_a, ESP32_CHIP["receive"].maximum_a
    assert (peak + listening) / 2 == pytest.approx(ESP32_CHIP[state].maximum_a, rel=0.011)
