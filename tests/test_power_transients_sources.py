"""Insertion, inrush, ringing and removal of a supply through its lead, against independent references."""

import math

import pytest
from power_transients_reference import SeriesRlc, circuit, integrate, part, run, voltage

INSERTION_S = 2e-6
CLOSED_OHM = 1e-3
AIR_BREAKDOWN_V = 327.0
HENRY, FARAD = 1.2e-6, 47e-6
CRITICAL_OHM = 2 * math.sqrt(HENRY / FARAD)


def _contact(closed: list[list[float]], transition: float = 1e-9) -> dict:
    return {"closed_s": closed, "closed_ohm": CLOSED_OHM, "open_ohm": 1e9, "transition_s": transition}


def _supply(volts: float, ohm: float, **lead) -> dict:
    return {"id": "supply", "net": "VIN", "kind": "dc", "value": volts, "resistance_ohm": ohm, **lead}


def _hot_plug(ohm: float, step: float, *, initial_v: float = 0.0, solver: dict | None = None,
              duration: float = 150e-6) -> dict:
    """A live 12 V supply plugged into a bulk capacitor through a cable."""
    bench = {
        "duration_s": duration, "step_s": step,
        "probes": [voltage("VIN"), {"id": "lead", "kind": "current", "source": "supply"}],
        "initial_v": {"VIN": initial_v},
        "sources": [_supply(12.0, ohm - CLOSED_OHM, inductance_h=HENRY, contact=_contact([[INSERTION_S, 1.0]]))]}
    bench |= {"solver": solver} if solver else {}
    return circuit({"C1": part("capacitor", "47uF", p="VIN", n="GND")}, bench)


def _inrush(result) -> list[float]:
    """The lead current flowing towards the load."""
    result.traces["inrush"] = [-value for value in result.traces["lead"]]
    return result.traces["inrush"]


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("damping_ratio", [0.15, 1.0, 4.0])
def test_insertion_matches_the_series_rlc_closed_form(damping_ratio, method):
    ohm = damping_ratio * CRITICAL_OHM
    expected = SeriesRlc(12.0, ohm, HENRY, FARAD)
    result = run(_hot_plug(ohm, 50e-9, solver={"method": method}))
    _inrush(result)
    peak_time, peak = result.peak("inrush")
    expected_time, expected_peak = expected.peak_current()
    assert peak == pytest.approx(expected_peak, rel=1e-3)
    # A flat maximum fixes its value far better than its instant.
    assert peak_time - INSERTION_S == pytest.approx(expected_time, rel=2e-2, abs=5e-8)
    for moment in (5e-6, 20e-6, 60e-6, 120e-6):
        assert result.at("VIN", INSERTION_S + moment) == pytest.approx(expected.voltage(moment), abs=6e-3)


def test_underdamped_insertion_overshoots_and_rings_as_calculated():
    expected = SeriesRlc(12.0, 0.15 * CRITICAL_OHM, HENRY, FARAD)
    result = run(_hot_plug(expected.ohm, 50e-9))
    time, overshoot = result.peak("VIN")
    assert overshoot == pytest.approx(expected.peak_voltage()[1], rel=1e-3)
    assert overshoot > 1.6 * 12.0
    assert time - INSERTION_S == pytest.approx(expected.peak_voltage()[0], rel=1e-2)
    falling = result.crossing("VIN", 12.0, after=INSERTION_S + 20e-6)
    rising = result.crossing("VIN", 12.0, after=falling + 1e-6)
    assert math.pi / (rising - falling) == pytest.approx(math.sqrt(expected.split), rel=2e-3)


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_a_hundredth_of_the_ring_period_is_a_fine_enough_step(method):
    """The guide promises the overshoot within 0.2 %."""
    ohm, step = 0.15 * CRITICAL_OHM, 2 * math.pi * math.sqrt(HENRY * FARAD) / 100
    overshoot = run(_hot_plug(ohm, step, solver={"method": method})).peak("VIN")[1] - 12.0
    assert overshoot == pytest.approx(SeriesRlc(12.0, ohm, HENRY, FARAD).peak_voltage()[1] - 12.0, rel=2e-3)


@pytest.mark.parametrize(("millimetres", "microhenry", "milliohm"), [(1.024, 0.69, 42), (0.812, 0.74, 67), (0.644, 0.80, 106)])
def test_the_starting_values_for_a_lead_follow_from_its_wire(millimetres, microhenry, milliohm):
    """AWG 18, 20 and 22, two wires side by side with 0.6 mm of insulation: Rosa's formula, and copper at 20 °C."""
    radius = millimetres / 2
    assert 0.4 * (math.log((millimetres + 2 * 0.6) / radius) + 0.25) == pytest.approx(microhenry, abs=5e-3)
    assert 2 * 1.724e-8 / (math.pi * (radius * 1e-3)**2) * 1e3 == pytest.approx(milliohm, abs=0.5)


def test_insertion_converges_with_a_finer_step_and_does_not_depend_on_the_method():
    expected = SeriesRlc(12.0, 0.15 * CRITICAL_OHM, HENRY, FARAD).peak_voltage()[1]
    errors = [abs(run(_hot_plug(0.15 * CRITICAL_OHM, step)).peak("VIN")[1] - expected) / expected
              for step in (400e-9, 100e-9, 25e-9)]
    assert max(errors) < 2e-3
    assert errors[-1] < 3e-4
    gear = run(_hot_plug(0.15 * CRITICAL_OHM, 25e-9, solver={"method": "gear", "reltol": 1e-5}))
    assert gear.peak("VIN")[1] == pytest.approx(expected, rel=1e-3)


def test_a_partly_charged_capacitor_takes_the_remaining_step():
    expected = SeriesRlc(12.0, 0.15 * CRITICAL_OHM, HENRY, FARAD, initial_v=7.0)
    result = run(_hot_plug(expected.ohm, 50e-9, initial_v=7.0))
    _inrush(result)
    assert result.at("VIN", 1e-6) == pytest.approx(7.0, abs=1e-3)
    assert result.peak("inrush")[1] == pytest.approx(expected.peak_current()[1], rel=2e-3)
    assert result.peak("VIN")[1] == pytest.approx(expected.peak_voltage()[1], rel=1e-3)


def test_charge_and_energy_of_an_insertion_balance():
    """Whatever the lead resistance, half the energy a stiff supply delivers ends in the capacitor."""
    for ratio in (0.5, 4.0):
        result = run(_hot_plug(ratio * CRITICAL_OHM, 50e-9, duration=1e-3))
        _inrush(result)
        charge = result.integral("inrush")
        final = result.traces["VIN"][-1]
        assert final == pytest.approx(12.0, abs=1e-3)
        assert charge == pytest.approx(FARAD * final, rel=2e-3)
        dissipated = result.integral("inrush", of=lambda amps, ohm=ratio * CRITICAL_OHM: amps**2 * ohm)
        assert dissipated == pytest.approx(FARAD * final**2 / 2, rel=3e-3)


def test_bounce_restarts_the_inrush_from_the_charge_already_stored():
    """Contact bounce splits one surge into several; each closure adds the step that is left.

    The lead current does not stop when the contact opens. The gap opposes it with its breakdown
    voltage, and the capacitor still takes the charge that flows until the lead flux is gone.
    """
    closures = [[2e-6, 6e-6], [40e-6, 43e-6], [90e-6, 1.0]]
    design = _hot_plug(0.15 * CRITICAL_OHM, 25e-9, duration=300e-6)
    design["simulation_spec"]["testbenches"][0]["sources"][0]["contact"] = _contact(closures, 10e-9)
    result = run(design)
    _inrush(result)
    level = 0.0
    for (start, end), hold in zip(closures[:2], (39e-6, 89e-6), strict=True):
        expected = SeriesRlc(12.0, 0.15 * CRITICAL_OHM, HENRY, FARAD, initial_v=level)
        level = expected.voltage(end - start)
        level += HENRY * expected.current(end - start)**2 / (2 * FARAD * (AIR_BREAKDOWN_V + level - 12.0))
        assert result.at("VIN", hold) == pytest.approx(level, rel=1e-2)
    last = SeriesRlc(12.0, 0.15 * CRITICAL_OHM, HENRY, FARAD, initial_v=level)
    assert result.peak("VIN")[1] == pytest.approx(last.peak_voltage()[1], rel=5e-3)


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_interrupting_a_loaded_lead_leaves_no_artefact(method):
    """The gap holds off its breakdown voltage at most, so an ideal opening cannot create gigavolts."""
    design = _hot_plug(0.15 * CRITICAL_OHM, 50e-9, duration=400e-6, solver={"method": method})
    bench = design["simulation_spec"]["testbenches"][0]
    del bench["initial_v"]
    bench["sources"][0]["contact"] = _contact([[0.0, 200e-6]])
    bench["loads"] = [{"net": "VIN", "resistance_ohm": 6.0}]
    result = run(design)
    _inrush(result)
    # The divider of lead and load, then the capacitor alone feeding the load.
    loaded = 12.0 * 6.0 / (6.0 + 0.15 * CRITICAL_OHM)
    assert result.at("VIN", 199e-6) == pytest.approx(loaded, rel=1e-4)
    assert result.at("inrush", 199e-6) == pytest.approx(loaded / 6.0, rel=1e-4)
    assert result.at("VIN", 399e-6) == pytest.approx(loaded * math.exp(-199e-6 / (6.0 * FARAD)), rel=1e-3)
    assert abs(result.at("inrush", 210e-6)) < 1e-5
    assert min(result.traces["VIN"]) > 0


def test_an_inductive_load_is_clamped_by_the_breakdown_of_the_open_gap():
    """Opening the supply of a bare coil drives its net negative until the gap breaks down."""
    bench = {"duration_s": 60e-6, "step_s": 20e-9, "probes": [voltage("COIL")],
             "sources": [{"id": "supply", "net": "COIL", "kind": "dc", "value": 24.0, "resistance_ohm": 12.0,
                          "contact": _contact([[0.0, 10e-6]], 100e-9)}]}
    parts = {"L1": part("inductor", "100uH", p="COIL", n="MID"), "R1": part("resistor", "1", p="MID", n="GND")}
    # The coil keeps its current, so the source resistance still drops almost the whole supply.
    behind_the_source = 24.0 / 13.0
    result = run(circuit(parts, bench))
    assert min(result.traces["COIL"]) == pytest.approx(behind_the_source - AIR_BREAKDOWN_V, rel=1e-2)
    bench["sources"][0]["contact"]["breakdown_v"] = 60.0
    declared = run(circuit(parts, bench))
    assert min(declared.traces["COIL"]) == pytest.approx(behind_the_source - 60.0, abs=2.0)


def _gap(contact: dict, polarity: int = 1, **supply) -> dict:
    """48 V through a contact of 2 ohm, whose gap breaks down at 12 V, into a load of 1 ohm."""
    contact = {"closed_ohm": 2.0, "open_ohm": 1e9, "transition_s": 1e-6, "breakdown_v": 12.0, **contact}
    source = {"id": "supply", "net": "RAIL", "kind": "dc", "value": polarity * 48.0, "contact": contact, **supply}
    return circuit({"R1": part("resistor", "1", p="RAIL", n="GND")},
                   {"duration_s": 60e-6, "step_s": 20e-9, "probes": [voltage("RAIL")], "sources": [source]})


@pytest.mark.parametrize("polarity", [1, -1])
def test_a_closed_contact_has_only_its_own_resistance(polarity):
    """It drops 32 V, far more than its open gap would stand, and still nothing bypasses it."""
    result = run(_gap({"closed_s": [[0.0, 1.0]]}, polarity))
    assert result.traces["RAIL"] == pytest.approx([polarity * 16.0] * len(result.times), rel=1e-6)


@pytest.mark.parametrize("polarity", [1, -1])
def test_only_the_open_gap_breaks_down(polarity):
    """Open: 12 V and 1 V per ampere, so 18 V reach the load. Closed: 2 ohm and 16 V. Nothing lies outside of the two."""
    result = run(_gap({"closed_s": [[20e-6, 40e-6]]}, polarity))
    volts = [polarity * value for value in result.traces["RAIL"]]
    result.traces["RAIL"] = volts
    for moment, expected in ((10e-6, 18.0), (30e-6, 16.0), (39e-6, 16.0), (50e-6, 18.0)):
        assert result.at("RAIL", moment) == pytest.approx(expected, rel=1e-4)
    assert min(volts) > 15.999
    assert max(volts) < 18.001


@pytest.mark.parametrize("amps", [0.5, 5.0, 50.0])
def test_the_breakdown_voltage_is_where_the_gap_starts_to_conduct_and_not_a_ceiling(amps):
    """The gap that interrupts a coil takes its onset voltage and 1 V for every ampere that still flows."""
    parts = {"L1": part("inductor", "1mH", p="COIL", n="GND")}
    contact = {"closed_s": [[0.0, 5e-6]], "closed_ohm": 1e-3, "open_ohm": 1e9, "transition_s": 10e-9}
    result = run(circuit(parts, {"duration_s": 8e-6, "step_s": 5e-9, "probes": [voltage("COIL")], "sources": [
        {"id": "supply", "net": "COIL", "kind": "dc", "value": 10.0, "resistance_ohm": 10.0 / amps, "contact": contact}]}))
    # The coil keeps its current, so the resistance of the supply still drops the whole 10 V.
    assert -min(result.traces["COIL"]) == pytest.approx(AIR_BREAKDOWN_V + amps, rel=2e-3)


def test_lead_damping_limits_the_ring_without_changing_the_settled_voltage():
    """A resistor across the inductance shortens the ring; the direct current still sees only the resistance."""
    quiet = _hot_plug(0.05 * CRITICAL_OHM, 25e-9, duration=600e-6)
    ringing = run(quiet)
    quiet["simulation_spec"]["testbenches"][0]["sources"][0]["damping_ohm"] = 0.25
    damped = run(quiet)
    ohm, loss = 0.05 * CRITICAL_OHM, 0.25

    def derivative(_, state):
        inductor, capacitor = state
        drop = (12.0 - capacitor - ohm * inductor) / (1 + ohm / loss)
        return drop / HENRY, (inductor + drop / loss) / FARAD

    expected = max(state[1] for _, state in integrate(derivative, (0.0, 0.0), 100e-6, 20e-9))
    assert damped.peak("VIN")[1] == pytest.approx(expected, rel=2e-3)
    assert damped.peak("VIN")[1] < ringing.peak("VIN")[1] - 1.0
    assert damped.traces["VIN"][-1] == pytest.approx(12.0, abs=2e-3)


def test_corners_change_the_lead_without_a_new_bench():
    design = _hot_plug(0.15 * CRITICAL_OHM, 50e-9)
    design["simulation_spec"]["testbenches"][0]["corners"] = [
        {"id": "long-cable", "source_inductance_h": {"supply": 4 * HENRY}},
        {"id": "weak", "source_resistance_ohm": {"supply": 1.0}}]
    long_cable, weak = run(design, "long-cable"), run(design, "weak")
    expected = SeriesRlc(12.0, 0.15 * CRITICAL_OHM, 4 * HENRY, FARAD)
    assert long_cable.peak("VIN")[1] == pytest.approx(expected.peak_voltage()[1], rel=1e-3)
    assert max(_inrush(weak)) == pytest.approx(SeriesRlc(12.0, 1.001, HENRY, FARAD).peak_current()[1], rel=2e-3)


def test_stated_assumptions_reach_the_report():
    contact = run(_hot_plug(0.15 * CRITICAL_OHM, 100e-9)).solution.compiled["limitations"]
    assert any("327 V" in note and "arc" in note for note in contact)


# Linear Technology AN88 (G. Perica, 2001), tables 2 and 3: measured peaks after plugging a 24 V adapter into a
# 22 µF, 35 V ceramic through 1 µH, with and without a damping branch. Its cable of 3 to 10 feet and adapter with
# 10 to 30 mohm leave the loop resistance open between about 0.08 and 0.2 ohm.
AN88_REFERENCE_V = 40.8
AN88_DAMPED_V = {"22uF": (0.5, 30.0), "47uF": (0.44, 25.0)}


def _adapter(ohm: float, loss: float, damping: str | None = None, suppressor: dict | None = None,
             ceramic: str = "22uF", henry: float = 1e-6) -> float:
    """The peak input voltage when the ceramic has lost this share of its capacitance at its rated 35 V.

    The shape of the loss is an assumption: AN88 does not name the part, and manufacturers publish no
    data above the rated voltage.
    """
    bias = [[volts, 1 / (1 + loss / (1 - loss) * (volts / 35.0)**2)] for volts in range(0, 125, 5)]
    parts = {"C1": part("capacitor", ceramic, p="VIN", n="GND")}
    variations = {"C1": {"bias": bias}} if loss else {}
    if damping:
        series, _ = AN88_DAMPED_V[damping]
        parts |= {"C2": part("capacitor", damping, p="VIN", n="DAMP"), "R2": part("resistor", str(series), p="DAMP", n="GND")}
        variations |= {"C2": {"bias": bias}} if loss and damping == "22uF" else {}
    if suppressor:
        parts |= {"D1": part("tvs", a="GND", k="VIN", parameters=suppressor)}
    bench = {"duration_s": 40e-6 * math.sqrt(henry / 1e-6), "step_s": 20e-9, "probes": [voltage("VIN")], "initial_v": {"VIN": 0.0},
             "corners": [{"id": "c", "variations": variations}],
             "sources": [{"id": "adapter", "net": "VIN", "kind": "dc", "value": 24.0, "resistance_ohm": ohm,
                          "inductance_h": henry, "contact": _contact([[0.5e-6, 1.0]])}]}
    return run(circuit(parts, bench)).peak("VIN")[1]


@pytest.mark.parametrize(("loss", "ohm", "model"), [(0.5, 0.103, {"22uF": 29.8, "47uF": 26.9}), (0.65, 0.137, {"22uF": 27.7, "47uF": 24.7})])
def test_measured_hot_plug_peaks_are_met_once_the_ceramic_loses_capacitance(loss, ohm, model):
    """The resistance that meets the undamped trace also predicts both damped ones, for a typical class-II loss."""
    assert _adapter(ohm, loss) == pytest.approx(AN88_REFERENCE_V, rel=0.01)
    peaks = {damping: _adapter(ohm, loss, damping) for damping in AN88_DAMPED_V}
    assert peaks == pytest.approx(model, abs=0.3)
    assert all(peaks[damping] == pytest.approx(measured, rel=0.08) for damping, (_, measured) in AN88_DAMPED_V.items())


@pytest.mark.parametrize(("loss", "ohm"), [(0.5, 0.103), (0.65, 0.137)])
def test_a_suppressor_described_by_its_datasheet_meets_the_measured_clamp(loss, ohm):
    """AN88 measured 32 V and 35 V across the same P6KE30A: 28.5 to 31.5 V breakdown, 41.4 V at 14.5 A, 600 W."""
    span = 41.4 - 31.5
    typical = {"breakdown_voltage": 30.0, "heating_rise": 0.84 * span, "dynamic_resistance": 0.25 * span / 14.5,
               "surge_power": 600.0, "breakdown_tempco": 1e-3}
    assert _adapter(ohm, loss, suppressor=typical) == pytest.approx(35.0, abs=0.5)


@pytest.mark.parametrize(("ceramic", "henry", "measured", "model"), [("10uF", 1e-6, 57.2, (46.1, 48.3)), ("22uF", 10e-6, 41.0, (54.1, 61.0))])
def test_the_guide_names_the_two_measured_peaks_that_the_model_misses(ceramic, henry, measured, model):
    """AN88 names neither the capacitors nor the losses of its 10 uH inductor. A better model has to change the guide."""
    peaks = [_adapter(ohm, loss, ceramic=ceramic, henry=henry) for loss, ohm in ((0.5, 0.103), (0.65, 0.137))]
    assert peaks == pytest.approx(model, abs=0.3)
    assert all(abs(peak - measured) > 0.15 * measured for peak in peaks)


def test_constant_capacitance_overestimates_the_measured_damped_peaks():
    """A linear capacitor meets the undamped trace only with less loss than the setup has, and misses the others."""
    ohm = 0.048
    assert _adapter(ohm, 0.0) == pytest.approx(AN88_REFERENCE_V, rel=0.01)
    assert _adapter(ohm, 0.0, "22uF") == pytest.approx(1.12 * 30.0, rel=0.01)
    assert _adapter(ohm, 0.0, "47uF") == pytest.approx(1.25 * 25.0, rel=0.01)
