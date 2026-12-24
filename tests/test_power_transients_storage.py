"""Stored charge: declared leakage, back-feeding, regulator discharge and unloaded retention.

Every case closes its charge balance on native solver samples. The zero-volt sources act as ammeters; their
1 mohm lets the nets beside them start with a declared charge.
"""

import math

import pytest
from power_transients_reference import circuit, integrate, part, run, voltage

# Released versions, so that these references do not move with later converter and multiplexer models.
BUCK_V2 = "d412cf755438f6ffcadc7e2c03f1558c207eac08426e8911d33ce815ac2d59a0"
MUX_V2 = "6cce08bc9ca4fad9a754f6ac75f6fcaa29a6e27d610fdd9a96fdee29625799ec"


def _ammeter(name: str, first: str, second: str) -> dict:
    """Measures the current from the first net to the second, as the probe `name`."""
    return {"id": name, "net": first, "return_net": second, "kind": "dc", "value": 0.0,
            "resistance_ohm": 1e-3}


def _amps(*names: str) -> list[dict]:
    return [{"id": name, "kind": "current", "source": name} for name in names]


def test_hold_up_decays_through_every_declared_path():
    """Bleeder, capacitor leakage and supervisor current add up to one time constant and one final charge."""
    farad, bleeder, leakage, supervisor = 220e-6, 47e3, 180e3, 2e-6
    bench = {"duration_s": 8.0, "step_s": 5e-3, "initial_v": {"STORE": 5.0},
             "probes": [voltage("STORE"), *_amps("out")], "sources": [_ammeter("out", "STORE", "PATHS")],
             "loads": [{"net": "PATHS", "resistance_ohm": leakage},
                       {"net": "PATHS", "current": {"kind": "dc", "value": supervisor, "knee_v": 0.05}}]}
    result = run(circuit({"C1": part("capacitor", "220uF", p="STORE", n="GND"),
                          "R1": part("resistor", "47k", p="PATHS", n="GND")}, bench))
    ohm = 1 / (1 / bleeder + 1 / leakage)
    for time in (0.5, 2.0, 7.5):
        expected = (5.0 + supervisor * ohm) * math.exp(-time / (ohm * farad)) - supervisor * ohm
        assert result.at("STORE", time) == pytest.approx(expected, rel=1e-3)
    lost = farad * (5.0 - result.traces["STORE"][-1])
    assert result.integral("out") == pytest.approx(lost, rel=1e-3)


def test_regulator_shutdown_discharges_its_output():
    """The AP2112 pulls a disabled output down through its 60 ohm switch (DS39724, typical)."""
    farad, off = 10e-6, 1e-3
    powered = [[0.0, 0.0], [0.1e-3, 5.0]]
    bench = {"duration_s": 4e-3, "step_s": 2e-6, "probes": [voltage("OUT")],
             "sources": [{"id": "supply", "net": "IN", "kind": "pwl", "value": 0.0, "points": [*powered, [4e-3, 5.0]]},
                         {"id": "enable", "net": "EN", "kind": "pwl", "value": 0.0,
                          "points": [*powered, [off, 5.0], [off + 1e-6, 0.0], [4e-3, 0.0]]}]}
    result = run(circuit({"U1": part("ap2112", vin="IN", gnd="GND", en="EN", out="OUT"),
                          "C1": part("capacitor", "10uF", p="OUT", n="GND")}, bench))
    regulated = result.at("OUT", off)
    assert regulated == pytest.approx(3.3, rel=5e-3)
    for after in (0.3e-3, 1.2e-3):
        assert result.at("OUT", off + 1e-6 + after) == pytest.approx(regulated * math.exp(-after / (60 * farad)), rel=5e-3)


def _step_down(duration: float, step: float, **bench) -> dict:
    """A disabled 3.3 V converter without a supply; the stored charge is all there is.

    Declare stored voltages that the inductor allows: at the start it carries whatever current they drive.
    """
    parts = {
        "U1": part("lmr36510a", digest=BUCK_V2, pgnd="GND", vin="VIN", en="GND", pg="PG", fb="FB", vcc="VCC",
                   boot="BOOT", sw="SW", gnd="GND"),
        "R3": part("resistor", "100k", p="PG", n="GND"),
        "L1": part("inductor", "10uH", p="SW", n="COIL"), "C1": part("capacitor", "22uF", p="VIN", n="GND"),
        "C2": part("capacitor", "100uF", p="VOUT", n="GND"),
        "R1": part("resistor", "100k", p="VOUT", n="FB"), "R2": part("resistor", "43.2k", p="FB", n="GND"),
    }
    return circuit(parts, {"duration_s": duration, "step_s": step,
                           "sources": [_ammeter("back", "VOUT", "COIL")], **bench})


def test_a_converter_back_feeds_its_dead_input_through_the_body_diode():
    """A bled input follows the charged output one diode drop below, and not one coulomb disappears."""
    input_f, output_f, stored, bleeder, divider = 22e-6, 100e-6, 3.3, 100.0, 143.2e3
    bench = {"initial_v": {"VOUT": stored, "VIN": stored, "FB": stored * 43.2 / 143.2},
             "loads": [{"net": "VIN", "resistance_ohm": bleeder}],
             "probes": [voltage("VIN"), voltage("VOUT"), *_amps("back")]}
    result = run(_step_down(20e-3, 2e-6, **bench))
    thermal, saturation, series = 0.025865, 1e-9, 0.05

    def diode(difference: float) -> float:
        low, high = 0.0, 10.0
        for _ in range(50):
            amps = (low + high) / 2
            low, high = (amps, high) if thermal * math.log1p(amps / saturation) + series * amps < difference else (low, amps)
        return low

    def derivative(_, state):
        dead, charged = state
        back = diode(charged - dead)
        return (back - dead / bleeder) / input_f, -(back + charged / divider) / output_f

    history = integrate(derivative, (stored, stored), 20e-3, 20e-6)
    for time in (1e-3, 5e-3, 10e-3, 19e-3):
        dead, charged = history[round(time / 20e-6)][1]
        assert result.at("VIN", time) == pytest.approx(dead, abs=8e-3)
        assert result.at("VOUT", time) == pytest.approx(charged, abs=8e-3)
    # Without the converter the input would have fallen to 0.4 mV by now.
    assert result.traces["VIN"][-1] > 0.3
    moved = result.integral("back")
    fed_back = output_f * (stored - result.traces["VOUT"][-1]) - result.integral("VOUT", of=lambda volts: volts / divider)
    arrived = (result.integral("VIN", of=lambda volts: volts / bleeder)
               - input_f * (stored - result.traces["VIN"][-1]))
    assert fed_back == pytest.approx(moved, rel=2e-3)
    assert arrived == pytest.approx(moved, rel=2e-3)


def test_an_unloaded_converter_output_keeps_its_charge_for_the_divider_time_constant():
    """Without a load only the feedback divider discharges the output: 143.2 kohm x 100 µF is 14 s."""
    bench = {"initial_v": {"VOUT": 3.3, "VIN": 3.3, "FB": 3.3 * 43.2 / 143.2, "SW": 3.3},
             "probes": [voltage("VIN"), voltage("VOUT")]}
    result = run(_step_down(5.0, 1e-3, **bench))
    for time in (0.15, 1.0, 4.5):
        assert result.at("VOUT", time) == pytest.approx(3.3 * math.exp(-time / (143.2e3 * 100e-6)), rel=3e-3)
    assert result.at("VOUT", 0.15) > 3.2


def test_a_multiplexer_blocks_the_path_back_into_a_dead_input():
    """The output keeps its charge while the abandoned input is pulled to ground."""
    farad, load = 47e-6, 10e3
    bench = {"duration_s": 60e-3, "step_s": 2e-5, "initial_v": {"BUS": 3.3, "MAIN": 0.0},
             "probes": [voltage("BUS"), *_amps("reverse")],
             "sources": [_ammeter("reverse", "MAIN", "PRIMARY")]}
    result = run(circuit({
        "U1": part("tps2116", digest=MUX_V2, gnd="GND", out1="BUS", in1="PRIMARY", pr1="GND", mode="GND",
                   in2="BACKUP", out2="BUS"),
        "R1": part("resistor", "10k", p="BUS", n="GND"), "R2": part("resistor", "100", p="MAIN", n="GND"),
        "R3": part("resistor", "100", p="BACKUP", n="GND"), "C1": part("capacitor", "47uF", p="BUS", n="GND")}, bench))
    for time in (10e-3, 50e-3):
        assert result.at("BUS", time) == pytest.approx(3.3 * math.exp(-time / (load * farad)), rel=2e-3)
    assert max(map(abs, result.traces["reverse"])) < 1e-6
