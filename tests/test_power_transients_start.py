"""A start from declared voltages: they are the only history of a run, and the circuit may not invent more.

The solver holds the declared nets while it looks for the start. A current that flows only for that reason, or the
heat it would leave behind, never existed. What starts how follows from the connections alone, so no test here may
change its outcome with a value. Every waveform has a closed form or an integrator of its own.
"""

import math
from copy import deepcopy
from itertools import pairwise

import pytest
from first_instant import Element, voltages
from power_transients_reference import (
    SeriesRlc,
    circuit,
    integrate,
    part,
    run,
    unknown_charge,
    voltage,
)
from test_interconnect import ENTRY

from tracecad.sim import models
from tracecad.sim.compiler.start import DeclaredStart
from tracecad.sim.connectivity import graph, resolve_elements
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.service import run as report
from tracecad.sim.service import solve

SUPPLY_V, OHM, HENRY, FARAD = 12.0, 0.5, 10e-6, 10e-6
SATURATION = [[0.0, 1.0], [4.0, 0.9], [8.0, 0.5], [30.0, 0.3]]
CERAMIC = [[0.0, 1.0], [5.0, 0.8], [12.0, 0.4], [30.0, 0.2]]
CONSTANT = [[0.0, 1.0], [1000.0, 1.0]]
DELIVERED = {"id": "supply", "kind": "current", "source": "supply"}
PICOSECOND_A = 2e-6  # 12 V drive 1.2 uA into 10 uH within a picosecond. With that current a coil starts.


def _supply(net: str, **lead) -> dict:
    return {"id": "supply", "net": net, "kind": "dc", "value": SUPPLY_V, "resistance_ohm": OHM, **lead}


def _charging(declared: dict | None, *, lead: bool = False, variations: dict | None = None, **bench) -> dict:
    """A supply that charges a capacitor through a coil on the board, or through the inductance of its own lead."""
    parts = {"C1": part("capacitor", "10uF", p="OUT", n="GND")}
    if not lead:
        parts["L1"] = part("inductor", "10uH", p="IN", n="OUT")
    bench = {"duration_s": 150e-6, "step_s": 50e-9, "probes": [voltage("OUT"), DELIVERED],
             "sources": [_supply("OUT", inductance_h=HENRY) if lead else _supply("IN")],
             "corners": [{"id": "c", "variations": variations or {}}], **bench}
    return circuit(parts, bench | ({"initial_v": declared} if declared else {}))


def _ratio(curve: list[list[float]], condition: float) -> float:
    for (left, low), (right, high) in pairwise(curve):
        if abs(condition) <= right:
            return low + (high - low) * (abs(condition) - left) / (right - left)
    return curve[-1][1]


def _peaks(start_v: float, saturation: list, ceramic: list) -> tuple[float, float]:
    """Highest current and voltage of the charging circuit, from zero current."""
    def derivative(_, state):
        amps, volts = state
        return ((SUPPLY_V - OHM * amps - volts) / (HENRY * _ratio(saturation, amps)), amps / (FARAD * _ratio(ceramic, volts)))

    history = integrate(derivative, (0.0, start_v), 60e-6, 10e-9)
    return max(amps for _, (amps, _) in history), max(volts for _, (_, volts) in history)


@pytest.mark.parametrize("start_v", [0.0, 5.0])
@pytest.mark.parametrize(("lead", "coil", "capacitor"), [
    (False, {}, {}),
    (True, {}, {}),
    (False, {"bias": CONSTANT}, {"bias": CONSTANT}),
    (False, {"bias": SATURATION}, {}),
    (False, {}, {"bias": CERAMIC}),
    (True, {}, {"bias": CERAMIC, "esl_h": 1e-10, "esr_ohm": 1e-6}),
], ids=["coil", "lead", "constant-curves", "saturating-coil", "ceramic", "lead-ceramic-with-strays"])
def test_an_inductance_starts_almost_without_current(start_v, lead, coil, capacitor):
    variations = {ref: value for ref, value in (("L1", coil), ("C1", capacitor)) if value}
    result = run(_charging({"OUT": start_v}, lead=lead, variations=variations))
    amps = [-value for value in result.traces["supply"]]
    peak_a, peak_v = _peaks(start_v, coil.get("bias", CONSTANT), capacitor.get("bias", CONSTANT))
    assert abs(amps[0]) < PICOSECOND_A
    assert result.traces["OUT"][0] == pytest.approx(start_v, abs=1e-6)
    assert max(amps) == pytest.approx(peak_a, rel=2e-3)
    assert max(result.traces["OUT"]) == pytest.approx(peak_v, rel=2e-3)


def test_the_overvoltage_of_a_hot_plug_is_that_of_the_closed_form():
    """The solver alone would start the coil with 24 A and report 27 V."""
    expected = SeriesRlc(SUPPLY_V, OHM, HENRY, FARAD).peak_voltage()[1]
    assert run(_charging({"OUT": 0.0})).peak("OUT")[1] == pytest.approx(expected, rel=1e-3)
    assert expected == pytest.approx(17.33, abs=0.01)


@pytest.mark.parametrize("coil", [{}, {"bias": SATURATION}], ids=["constant", "saturating"])
@pytest.mark.parametrize("strays", [{}, {"esr_ohm": 0.02, "esl_h": 1e-9}], ids=["ideal", "with-strays"])
def test_no_start_shows_a_voltage_that_the_circuit_cannot_produce(coil, strays):
    """5 V through 1 ohm and 22 uH into a loaded 10 uF that holds 4 V.

    Without losses the output could reach 2 * 5 V - 4 V, whatever the coil. A winding that started with the current into
    the held net would drive the 1 nH of the capacitor to 15 V within picoseconds. The declared voltage is that of the
    terminals before any current flows, so the load may pull them down until the capacitor delivers.
    """
    parts = {"L1": part("inductor", "22uH", p="IN", n="OUT"), "C1": part("capacitor", "10uF", p="OUT", n="GND"),
             "R1": part("resistor", "20", p="OUT", n="GND")}
    variations = {ref: value for ref, value in (("L1", coil), ("C1", strays)) if value}
    bench = {"duration_s": 200e-6, "step_s": 100e-9, "initial_v": {"OUT": 4.0}, "probes": [voltage("OUT"), DELIVERED],
             "sources": [{"id": "supply", "net": "IN", "kind": "dc", "value": 5.0, "resistance_ohm": 1.0}],
             "corners": [{"id": "c", "variations": variations}]}
    result = run(circuit(parts, bench))
    assert result.traces["supply"][0] == pytest.approx(0.0, abs=PICOSECOND_A)
    assert result.traces["OUT"][0] == pytest.approx(4.0, abs=1e-6)
    assert 4.0 < max(result.traces["OUT"]) < 6.0
    assert min(result.traces["OUT"]) > -1e-3
    assert result.at("OUT", 5e-9) == pytest.approx(4.0, abs=0.01)
    assert result.traces["OUT"][-1] == pytest.approx(5.0 * 20 / 21, abs=0.02)


@pytest.mark.parametrize("solver", [{}, {"reltol": 1e-6}, {"method": "gear", "reltol": 1e-5}])
def test_an_idle_coil_does_not_slow_the_solver_down(solver):
    """A switch with a conductance adds rounding to the tiny current of an idle coil, and the steps collapse."""
    contact = {"closed_s": [[100e-6, 1.0]], "closed_ohm": 1e-3, "open_ohm": 1e9, "transition_s": 1e-9}
    design = _charging({"OUT": 0.0}, lead=True, solver=solver)
    design["simulation_spec"]["testbenches"][0]["sources"][0]["contact"] = contact
    result = run(design)
    assert result.at("OUT", 99e-6) == pytest.approx(0.0, abs=1e-6)
    assert result.peak("OUT")[1] == pytest.approx(SeriesRlc(SUPPLY_V, OHM, HENRY, FARAD).peak_voltage()[1], rel=2e-3)
    assert len(result.times) < 2 * 150e-6 / 50e-9


def test_without_declared_voltages_the_circuit_starts_settled():
    design = _charging(None, loads=[{"net": "OUT", "resistance_ohm": 5.5}])
    result = run(design)
    assert -result.traces["supply"][0] == pytest.approx(2.0, rel=1e-6)
    assert max(result.traces["OUT"]) - min(result.traces["OUT"]) < 1e-5
    assert "start" not in solve(design, {}).compiled["deck"]


# --- A voltage belongs to the charge ---

def _copper(terminals: dict[str, str], branches: list[tuple[str, str, float, float]], anchor: str, net: str = "OUT") -> dict:
    """An extracted network: the part, and perhaps its pad, at each of its nodes, and resistance and inductance between them."""
    entry = deepcopy(ENTRY)
    entry |= {"net": net, "return_net": "GND", "anchor": anchor, "couplings": [], "shunts": [],
              "terminals": [{"node": node, "ref": place.partition(".")[0], "pad": place.partition(".")[2] or "1"} for node, place in terminals.items()],
              "branches": [{"id": f"b{number}", "start": start, "end": end, "resistance_ohm": ohm, "inductance_h": henry}
                           for number, (start, end, ohm, henry) in enumerate(branches)]}
    return entry


def _at(name: str, ref: str) -> dict:
    return {"id": name, "kind": "voltage", "net": "OUT", "at": {"ref": ref, "pad": "1"}}


def _on_copper(parts: dict, entry: dict, **bench) -> dict:
    design = circuit(parts, {"duration_s": 20e-9, "step_s": 50e-12, "sources": [], **bench})
    design["simulation_spec"]["interconnect"] = [entry]
    return design


def test_a_load_behind_copper_starts_with_the_current_of_its_track():
    """12 V in the capacitor, 0.2 ohm and 30 nH of copper, 2 ohm at its end: 10.909 V, and nothing jumps."""
    parts = {"C1": part("capacitor", "100uF", p="OUT", n="GND"), "R1": part("resistor", "2", p="OUT", n="GND")}
    result = run(_on_copper(parts, _copper({"store": "C1", "load": "R1"}, [("store", "load", 0.2, 30e-9)], "store"),
                            initial_v={"OUT": 12.0}, probes=[_at("store", "C1"), _at("load", "R1")]))
    assert result.traces["store"][0] == pytest.approx(12.0, rel=1e-9)
    assert result.traces["load"][0] == pytest.approx(12.0 * 2.0 / 2.2, rel=1e-9)
    # 5.45 A for 20 ns take 1 mV from the capacitor.
    assert max(result.traces["load"]) - min(result.traces["load"]) < 1.2e-3


@pytest.mark.parametrize("second_store", ["part", "load"])
def test_every_capacitor_of_a_declared_net_starts_at_its_voltage(second_store):
    """One capacitor at each end of the copper and the load between them, which alone sees the drop."""
    parts = {"C1": part("capacitor", "100uF", p="OUT", n="GND"), "R1": part("resistor", "2", p="OUT", n="GND"),
             "X2": part("capacitor", "100uF", p="OUT", n="GND") if second_store == "part" else part("resistor", "1meg", p="OUT", n="GND")}
    loads = [] if second_store == "part" else [{"net": "OUT", "at": {"ref": "X2", "pad": "1"}, "capacitance_f": 100e-6}]
    entry = _copper({"near": "C1", "middle": "R1", "far": "X2"}, [("near", "middle", 0.2, 30e-9), ("middle", "far", 0.6, 80e-9)], "middle")
    result = run(_on_copper(parts, entry, initial_v={"OUT": 12.0}, loads=loads,
                            probes=[_at("near", "C1"), _at("middle", "R1"), _at("far", "X2")]))
    for name in ("near", "far"):
        assert result.traces[name][0] == pytest.approx(12.0, rel=1e-9)
        assert min(result.traces[name]) > 12.0 - 2e-3
    parallel = 0.2 * 0.6 / 0.8
    assert result.traces["middle"][0] == pytest.approx(12.0 * 2.0 / (2.0 + parallel), rel=1e-9)
    assert max(result.traces["middle"]) - min(result.traces["middle"]) < 2e-3


def test_a_declared_net_without_a_capacitor_starts_at_its_voltage_too():
    parts = {"R1": part("resistor", "1k", p="IN", n="OUT"), "R2": part("resistor", "1k", p="OUT", n="GND"),
             "L1": part("inductor", "1mH", p="OUT", n="FAR"), "R3": part("resistor", "1k", p="FAR", n="GND")}
    result = run(circuit(parts, {"duration_s": 5e-6, "step_s": 5e-9, "initial_v": {"OUT": 3.0}, "probes": [voltage("OUT"), voltage("FAR")],
                                 "sources": [_supply("IN")]}))
    assert result.traces["OUT"][0] == pytest.approx(3.0, abs=1e-6)
    # Nothing keeps it there: the divider takes over at once, and the coil still carries nothing.
    assert result.traces["OUT"][1] == pytest.approx(SUPPLY_V / 2.0005, rel=1e-3)
    assert abs(result.traces["FAR"][0]) < 1e-4


# --- Islands ---

def _two_sections(supply: dict, declared: dict, **bench) -> dict:
    """A fused, filtered branch with a load of 17.3 ohm, beside a capacitor that starts from a declared voltage."""
    parts = {"R1": part("resistor", "100", p="IN", n="OUT"), "C1": part("capacitor", "1uF", p="OUT", n="GND"),
             "F1": part("fuse0466", p="IN", n="FUSED"), "L2": part("inductor", "10uH", p="FUSED", n="AUX"),
             "C2": part("capacitor", "10uF", p="AUX", n="GND"), "R2": part("resistor", "17.3", p="AUX", n="GND")}
    return circuit(parts, {"duration_s": 50e-6, "step_s": 100e-9, "initial_v": declared, "sources": [supply],
                           "probes": [voltage("OUT"), voltage("AUX"), {"id": "branch", "kind": "device_current", "ref": "F1", "observable": "fuse"},
                                      {"id": "melting", "kind": "device_state", "ref": "F1", "observable": "melting"}], **bench})


IDEAL = {"id": "supply", "net": "IN", "kind": "dc", "value": SUPPLY_V}


def test_an_ideal_source_separates_what_it_feeds():
    """Nothing in one branch can reach the other, so the undeclared one stays settled: with its current and its heat."""
    result = run(_two_sections(IDEAL, {"OUT": 0.0}))
    melting = result.traces["melting"][0]
    amps = SUPPLY_V / (17.3 + 0.106 * (1 + 0.9 * melting))
    assert melting == pytest.approx((amps / 1.17)**2 * (1 + 0.9 * melting) / 1.9, rel=1e-3)
    assert result.traces["OUT"][0] == pytest.approx(0.0, abs=1e-9)
    assert result.traces["branch"] == pytest.approx([amps] * len(result.times), rel=1e-4)
    assert max(result.traces["AUX"]) - min(result.traces["AUX"]) < 1e-4


def test_a_source_with_resistance_connects_what_it_feeds():
    """The branches share the drop of the source, so the declared start concerns both. Both ends must then be declared."""
    supply = _supply("IN")
    with pytest.raises(ValueError, match=unknown_charge("AUX")):
        run(_two_sections(supply, {"OUT": 0.0}))
    result = run(_two_sections(supply, {"OUT": 0.0, "AUX": 11.0}))
    assert result.traces["AUX"][0] == pytest.approx(11.0, abs=1e-9)
    assert result.traces["branch"][0] == pytest.approx(0.0, abs=PICOSECOND_A)
    assert result.traces["melting"][0] == pytest.approx(0.0, abs=1e-9)


def test_a_bench_whose_every_net_is_declared_or_settled_may_mix_both():
    """The settled branch does not notice the start of the other one."""
    alone = _two_sections(IDEAL, {"OUT": 0.0})
    for ref in ("R1", "C1"):
        alone["components"] = [item for item in alone["components"] if item["ref"] != ref]
        del alone["simulation_spec"]["bindings"][ref]
    bench = alone["simulation_spec"]["testbenches"][0]
    del bench["initial_v"]
    bench["probes"] = [probe for probe in bench["probes"] if probe["id"] != "OUT"]
    beside, by_itself = run(_two_sections(IDEAL, {"OUT": 0.0})), run(alone)
    for moment in (0.0, 1e-6, 20e-6, 49e-6):
        assert beside.at("branch", moment) == pytest.approx(by_itself.at("branch", moment), rel=1e-6)


# --- No limit value decides ---

@pytest.mark.parametrize("ohm", ["0.001", "9.999", "10", "1k", "1meg"])
def test_no_resistance_elsewhere_changes_how_a_net_starts(ohm):
    """Two branches at one supply. The start of the filtered one may not flip with the resistor of the other one."""
    parts = {"R1": part("resistor", ohm, p="IN", n="OUT"), "C1": part("capacitor", "10uF", p="OUT", n="GND"),
             "L2": part("inductor", "10uH", p="IN", n="AUX"), "C2": part("capacitor", "1uF", p="AUX", n="GND"),
             "R2": part("resistor", "1meg", p="AUX", n="GND")}
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "sources": [_supply("IN")], "probes": [voltage("AUX")]}
    with pytest.raises(ValueError, match=unknown_charge("AUX")):
        run(circuit(parts, bench | {"initial_v": {"OUT": 0.0}}))
    assert run(circuit(parts, bench | {"initial_v": {"OUT": 0.0, "AUX": 5.0}})).traces["AUX"][0] == pytest.approx(5.0, abs=1e-9)


@pytest.mark.parametrize("ohm", ["1", "10k", "10meg"])
def test_a_net_that_any_resistor_joins_to_a_declared_one_starts_there(ohm):
    """Both sides of a filter have the same past. The report names the side that was not declared."""
    parts = {"R1": part("resistor", ohm, p="OUT", n="FAR"), "C1": part("capacitor", "10uF", p="OUT", n="GND"),
             "C2": part("capacitor", "1uF", p="FAR", n="GND"), "L1": part("inductor", "10uH", p="IN", n="FAR")}
    design = circuit(parts, {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 4.0}, "sources": [_supply("IN")],
                             "probes": [voltage("OUT"), voltage("FAR"), DELIVERED]})
    result = run(design)
    assert result.traces["FAR"][0] == pytest.approx(4.0, abs=1e-6)
    assert abs(result.traces["supply"][0]) < PICOSECOND_A
    assert "initial_v does not name every net that stores charge: FAR. They start" in " ".join(report(design, {})["limitations"])


# --- What cannot start is refused by name ---

def test_all_hidden_nets_are_named_in_one_message():
    parts = {"R1": part("resistor", "1", p="IN", n="OUT"), "C1": part("capacitor", "1uF", p="OUT", n="GND")}
    for number in (2, 3):
        parts |= {f"L{number}": part("inductor", "10uH", p="IN", n=f"AUX{number}"), f"C{number}": part("capacitor", "1uF", p=f"AUX{number}", n="GND"),
                  f"R{number}": part("resistor", "1k", p=f"AUX{number}", n="GND")}
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "sources": [_supply("IN")], "probes": [voltage("OUT")]}
    with pytest.raises(ValueError, match=unknown_charge("AUX2", "AUX3")):
        run(circuit(parts, bench | {"initial_v": {"OUT": 0.0}}))
    # A net with a supply of its own behind a resistance shows where that supply leaves it.
    fed = [_supply("IN"), *({"id": f"s{number}", "net": f"AUX{number}", "kind": "dc", "value": 5.0, "resistance_ohm": 10.0} for number in (2, 3))]
    assert run(circuit(parts, bench | {"initial_v": {"OUT": 0.0}, "sources": fed, "probes": [voltage("AUX2")]})
               ).traces["AUX2"][0] == pytest.approx(5.0 * 1000 / 1010, rel=1e-6)


def test_a_resistor_to_an_ideal_supply_feeds_a_net_as_well():
    parts = {"L1": part("inductor", "10uH", p="IN", n="OUT"), "C1": part("capacitor", "1uF", p="OUT", n="GND"),
             "L2": part("inductor", "10uH", p="OUT", n="AUX"), "C2": part("capacitor", "1uF", p="AUX", n="GND"),
             "R2": part("resistor", "1k", p="VCC", n="AUX"), "R3": part("resistor", "1k", p="AUX", n="GND")}
    sources = [_supply("IN"), {"id": "vcc", "net": "VCC", "kind": "dc", "value": 5.0}]
    result = run(circuit(parts, {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 0.0}, "sources": sources, "probes": [voltage("AUX")]}))
    assert result.traces["AUX"][0] == pytest.approx(2.5, rel=1e-5)


def test_the_loss_resistance_of_a_lead_feeds_its_net():
    """The lead starts open, but the resistor across it conducts, so its net shows the supply and is not hidden."""
    parts = {"C1": part("capacitor", "1uF", p="IN", n="GND"), "R1": part("resistor", "1k", p="IN", n="GND"),
             "L2": part("inductor", "10uH", p="IN", n="OUT"), "C2": part("capacitor", "1uF", p="OUT", n="GND")}
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 0.0}, "probes": [voltage("IN")]}
    lead = _supply("IN", inductance_h=HENRY)
    with pytest.raises(ValueError, match=unknown_charge("IN")):
        run(circuit(parts, bench | {"sources": [lead]}))
    result = run(circuit(parts, bench | {"sources": [lead | {"damping_ohm": 5.5}]}))
    assert result.traces["IN"][0] == pytest.approx(SUPPLY_V * 1000 / 1006, rel=1e-6)


@pytest.mark.parametrize("fed", [True, False])
def test_a_bootstrap_capacitor_is_known_while_its_switching_node_is_fed(fed):
    """It hangs between two moving nodes. The coil alone leaves the voltage of one of them open."""
    parts = {"L1": part("inductor", "10uH", p="SW", n="OUT"), "C1": part("capacitor", "10uF", p="OUT", n="GND"),
             "C2": part("capacitor", "100nF", p="BOOT", n="SW"), "R1": part("resistor", "1k", p="SW", n="GND"),
             "R2": part("resistor", "1meg", p="BOOT", n="GND")}
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 5.0}, "probes": [voltage("SW"), voltage("OUT")],
             "sources": [_supply("SW")] if fed else []}
    if not fed:
        with pytest.raises(ValueError, match=r"INITIAL_V: the voltage of C2 \(BOOT to SW\) at time zero is not known, .* connect SW to a source"):
            run(circuit(parts, bench))
        return
    result = run(circuit(parts, bench))
    assert result.traces["OUT"][0] == pytest.approx(5.0, abs=1e-9)
    assert result.traces["SW"][0] == pytest.approx(SUPPLY_V * 1000 / (1000 + OHM), rel=1e-6)


THREE_COILS = {"L1": part("inductor", "10uH", p="VIN", n="A"), "L2": part("inductor", "10uH", p="A", n="B"), "L3": part("inductor", "10uH", p="B", n="OUT"),
               "C1": part("capacitor", "1uF", p="OUT", n="GND")}


def _between_coils(parts: dict, declared: dict, *nets: str) -> dict:
    """12 V, three coils in a row, an output with 1 uF, and more parts. A source among them is called `floating`."""
    more = [parts["floating"]] if "floating" in parts else []
    parts = {ref: item for ref, item in parts.items() if ref != "floating"}
    return circuit(THREE_COILS | parts, {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": declared, "probes": [voltage(net) for net in ("OUT", *nets)],
                                         "sources": [{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}, *more]})


@pytest.mark.parametrize(("parts", "named", "loose"), [
    ({"C2": part("capacitor", "1uF", p="A", n="B")}, r"C2 \(A to B\)", ("A", "B")),
    ({"C2": part("capacitor", "1uF", p="S", n="B"), "R2": part("resistor", "100", p="A", n="S")}, r"C2 \(S to B\)", ("B", "S")),
    ({"C2": part("capacitor", "1uF", p="A", n="D"), "L4": part("inductor", "22uH", p="VIN", n="D"), "L5": part("inductor", "22uH", p="D", n="GND")},
     r"C2 \(A to D\)", ("A", "D")),
    ({"C2": part("capacitor", "1uF", p="B", n="GND"), "floating": {"id": "cell", "net": "B", "return_net": "A", "kind": "dc", "value": 3.0, "resistance_ohm": 1.0}},
     r"C2 \(B to GND\)", ("B",)),
    ({"C2": part("capacitor", "1uF", p="OUT", n="M"), "C3": part("capacitor", "1uF", p="M", n="GND")}, r"C2 \(OUT to M\), C3 \(M to GND\)", ("M",))], ids=["alone", "snubber", "two-dividers", "floating-source", "in-series"])
def test_a_capacitor_between_open_ends_has_no_known_voltage(parts, named, loose):
    """Without the refusal the numbers that stand for "open" would divide the supply, and the capacitor would start charged."""
    with pytest.raises(ValueError, match=f"voltage of {named} at time zero") as refusal:
        run(_between_coils(parts, {"OUT": 0.0}))
    assert refusal.match(unknown_charge(*loose))
    result = run(_between_coils(parts, {"OUT": 0.0, **dict.fromkeys(loose, 2.0)}, *loose))
    assert all(result.traces[net][0] == pytest.approx(2.0, abs=1e-6) for net in loose)


def test_a_capacitor_whose_ends_a_resistor_joins_starts_empty_wherever_it_hangs():
    """No current flows between the open coils, so the snubber holds no charge. The report has nothing to name."""
    design = _between_coils({"C2": part("capacitor", "1uF", p="A", n="B"), "R2": part("resistor", "1k", p="A", n="B")}, {"OUT": 0.0}, "A", "B")
    result = run(design)
    assert result.traces["A"][0] - result.traces["B"][0] == pytest.approx(0.0, abs=1e-9)
    assert not any("does not name every net" in note for note in report(design, {})["limitations"])


def test_a_pin_behind_a_bead_starts_where_the_other_side_stands():
    """The enable input takes no current, so its bead has none to build up. The regulator is on from the start."""
    parts = {"U1": part("switch", p="VIN", n="AUX", cp="GATE", cn="GND"), "L1": part("inductor", "1uH", p="VIN", n="GATE"),
             "C1": part("capacitor", "1uF", p="AUX", n="GND"), "R1": part("resistor", "1k", p="AUX", n="GND"),
             "L2": part("inductor", "10uH", p="AUX", n="OUT"), "C2": part("capacitor", "1uF", p="OUT", n="GND")}
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 0.0}, "sources": [{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}],
             "probes": [voltage("GATE"), voltage("AUX")]}
    result = run(circuit(parts, bench))
    assert result.traces["GATE"][0] == pytest.approx(SUPPLY_V, rel=1e-6)
    assert result.traces["AUX"][0] == pytest.approx(SUPPLY_V * 1000 / 1001, rel=1e-6)


def test_coils_in_a_row_share_the_voltage_by_their_inductance():
    """Nothing else touches their joint, so it starts where it stays: at the closed form of an inductive divider."""
    parts = {"L1": part("inductor", "10uH", p="VIN", n="JOINT"), "L2": part("inductor", "30uH", p="JOINT", n="OUT"), "C1": part("capacitor", "10uF", p="OUT", n="GND")}
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 0.0}, "sources": [{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}],
             "probes": [voltage("JOINT")]}
    joint = run(circuit(parts, bench)).traces["JOINT"]
    assert joint[0] == pytest.approx(SUPPLY_V * 30 / 40, rel=1e-6)
    assert max(joint) - min(joint) < 2e-3 * SUPPLY_V


def test_the_elements_of_many_coils_have_names_of_their_own():
    """With numbers alone, a second element of the first coil would be the first one of the eleventh."""
    parts = {f"L{number}": part("inductor", "10uH", p=f"N{number}", n=f"N{number + 1}") for number in range(24)}
    parts |= {"C1": part("capacitor", "1uF", p="N24", n="GND"), "R1": part("resistor", "1k", p="N0", n="GND")}
    bench = {"duration_s": 1e-9, "step_s": 1e-12, "initial_v": {"N24": 0.0}, "sources": [{"id": "vin", "net": "N0", "kind": "dc", "value": SUPPLY_V}], "probes": [voltage("N12")]}
    solution = solve(circuit(parts, bench), {})
    names = [line.split()[0] for line in solution.compiled["deck"].splitlines()[1:] if not line.startswith(".")]
    assert len(names) == len(set(names)) > 24 * 3
    assert solution.wave["traces"][0]["values"][0] == pytest.approx(SUPPLY_V / 2, abs=1e-3)


def test_coils_on_copper_share_the_voltage_like_coils_at_one_net():
    parts = {"L1": part("inductor", "10uH", p="VIN", n="JOINT"), "L2": part("inductor", "30uH", p="JOINT", n="OUT"), "C1": part("capacitor", "10uF", p="OUT", n="GND"), "R1": part("resistor", "1meg", p="JOINT", n="GND")}
    entry = _copper({"near": "L1.2", "middle": "R1", "far": "L2"}, [("near", "middle", 0.2, 30e-9), ("middle", "far", 0.2, 30e-9)], "middle", "JOINT")
    result = run(_on_copper(parts, entry, duration_s=1e-9, step_s=1e-12, initial_v={"OUT": 0.0}, sources=[{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}], probes=[voltage("JOINT")]))
    assert result.traces["JOINT"][0] == pytest.approx(9.0 / (1 + 7.5e-6 / 1e-12 / 1e6), abs=1e-3)
    assert result.traces["JOINT"][-1] == pytest.approx(9.0, abs=0.02)


def test_coils_share_the_voltage_by_the_inductance_that_they_have_in_the_corner():
    """The one saturates, but not without current. The other has 20 % more than its value."""
    parts = {"L1": part("inductor", "10uH", p="VIN", n="JOINT"), "L2": part("inductor", "30uH", p="JOINT", n="OUT"), "C1": part("capacitor", "10uF", p="OUT", n="GND")}
    bench = {"duration_s": 1e-9, "step_s": 1e-12, "initial_v": {"OUT": 0.0}, "sources": [{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}],
             "probes": [voltage("JOINT")], "corners": [{"id": "c", "variations": {"L1": {"bias": SATURATION}, "L2": {"tolerance_pct": 20.0}}}]}
    joint = run(circuit(parts, bench)).traces["JOINT"]
    assert joint[0] == pytest.approx(SUPPLY_V * 36 / 46, rel=1e-4)
    assert joint[-1] == pytest.approx(SUPPLY_V * 36 / 46, rel=2e-3)


@pytest.mark.parametrize(("lead", "expected"), [
    ({"inductance_h": 10e-6}, 9.0), ({"inductance_h": 10e-6, "resistance_ohm": 0.5}, 9.0),
    ({"inductance_h": 10e-6, "contact": {"closed_s": [[0.0, 1.0]], "closed_ohm": 0.02, "open_ohm": 1e9, "transition_s": 1e-8}}, 9.0),
    ({"inductance_h": 10e-6, "contact": {"closed_s": [[0.5, 1.0]], "closed_ohm": 0.02, "open_ohm": 1e9, "transition_s": 1e-8}}, 12.0 * 30e6 / (10e6 + 1e9 + 30e6))],
    ids=["lead", "with-resistance", "closed-contact", "open-contact"])
def test_a_lead_shares_the_voltage_like_a_coil_on_the_board(lead, expected):
    """12 V behind 10 uH, then 30 uH to an empty output. An open contact of 1 Gohm soon leaves the joint to the output."""
    parts = {"L2": part("inductor", "30uH", p="JOINT", n="OUT"), "C1": part("capacitor", "10uF", p="OUT", n="GND")}
    source = {"id": "s", "net": "JOINT", "kind": "dc", "value": SUPPLY_V, **lead}
    result = run(circuit(parts, {"duration_s": 5e-9, "step_s": 10e-12, "initial_v": {"OUT": 0.0}, "sources": [source], "probes": [voltage("JOINT")]}))
    assert result.traces["JOINT"][0] == pytest.approx(expected, abs=1e-3)
    assert result.at("JOINT", 1e-9) == pytest.approx(expected if expected > 1 else 0.0, abs=0.02)


@pytest.mark.parametrize(("ohm", "value"), [("1k", 1e3), ("100k", 1e5), ("100meg", 1e8)])
def test_a_resistor_at_a_joint_of_coils_holds_against_them_for_its_time_constant(ohm, value):
    """10 uH and 30 uH in parallel are 7.5 uH. The joint rises to 9 V within 7.5 uH / R, from a picosecond on."""
    parts = {"L1": part("inductor", "10uH", p="VIN", n="JOINT"), "L2": part("inductor", "30uH", p="JOINT", n="OUT"), "C1": part("capacitor", "10uF", p="OUT", n="GND"),
             "R1": part("resistor", ohm, p="JOINT", n="GND")}
    bench = {"duration_s": 1e-9, "step_s": 1e-12, "initial_v": {"OUT": 0.0}, "sources": [{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}], "probes": [voltage("JOINT")]}
    result = run(circuit(parts, bench))
    assert result.traces["JOINT"][0] == pytest.approx(9.0 / (1 + 7.5e-6 / 1e-12 / value), abs=1e-3)
    # Nothing falls back when the coils take over.
    assert result.traces["JOINT"][1] == pytest.approx(result.traces["JOINT"][0], rel=0.02)
    assert result.traces["JOINT"][-1] == pytest.approx(-9.0 * math.expm1(-1e-9 * value / 7.5e-6), abs=0.02)


def test_the_joint_of_many_coils_and_leads_starts_where_it_stands_after_a_picosecond():
    """The reference solves the linear circuit in fractions and knows nothing of the solver or the rule."""
    coils = {"L1": ("VIN", "A", 10e-6), "L2": ("A", "B", 22e-6), "L3": ("B", "OUT", 4.7e-6), "L4": ("A", "OUT", 1e-3)}
    parts = {ref: part("inductor", f"{henry * 1e6:g}uH", p=first, n=second) for ref, (first, second, henry) in coils.items()}
    parts |= {"C1": part("capacitor", "1uF", p="OUT", n="GND"), "R1": part("resistor", "50", p="B", n="D"), "L5": part("inductor", "1uH", p="D", n="GND")}
    sources = [{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}, {"id": "aux", "net": "B", "kind": "dc", "value": 5.0, "resistance_ohm": 1.0, "inductance_h": 2e-6}]
    result = run(circuit(parts, {"duration_s": 1e-12, "step_s": 1e-13, "initial_v": {"OUT": 1.0}, "sources": sources, "probes": [voltage(net) for net in "ABD"]}))
    exact = voltages([*(Element("coil", first, second, henry) for first, second, henry in coils.values()), Element("coil", "D", "0", 1e-6), Element("resistor", "B", "D", 50.0),
                      Element("coil", "LEAD", "B", 2e-6), Element("resistor", "AUX", "LEAD", 1.0), Element("voltage", "AUX", "0", 5.0), Element("voltage", "VIN", "0", SUPPLY_V),
                      Element("voltage", "OUT", "0", 1.0)])
    assert {net: result.traces[net][0] for net in "ABD"} == pytest.approx({net: exact[net] for net in "ABD"}, abs=1e-3)


def test_a_net_that_no_coil_touches_starts_as_in_a_settled_run():
    """Two diodes in series from 12 V to a declared net. Nothing was opened there, so nothing may be added there."""
    parts = {"D1": part("diode", a="VIN", k="MID"), "D2": part("diode", a="OUT", k="MID"), "C1": part("capacitor", "1uF", p="OUT", n="GND"), "R1": part("resistor", "1k", p="OUT", n="GND"),
             "L1": part("inductor", "10uH", p="VIN", n="OUT")}
    bench = {"duration_s": 1e-9, "step_s": 1e-9, "sources": [{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}], "probes": [voltage("MID")]}
    without_coil = {ref: item for ref, item in parts.items() if ref != "L1"}
    settled = run(circuit(without_coil, bench)).traces["MID"][0]
    assert 11.5 < settled < SUPPLY_V
    assert run(circuit(parts, bench | {"initial_v": {"OUT": 0.0}})).traces["MID"][0] == pytest.approx(settled, abs=1e-3)


def test_a_net_inside_an_imported_model_cannot_be_declared(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_MODEL_DIR", str(tmp_path))
    split = models.import_model({"mpn": "X1", "manufacturer": "maker", "footprint": "X:Y", "source": "local", "license": "MIT", "version": "1",
                                 "spice": ".subckt split a b\nC1 a middle 1u\nC2 middle b 1u\n.ends"})
    parts = {"X1": part(split["id"], a="OUT", b="GND"), "L1": part("inductor", "10uH", p="IN", n="OUT"), "R1": part("resistor", "1k", p="OUT", n="GND")}
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 0.0}, "sources": [_supply("IN")], "probes": [voltage("OUT")]}
    with pytest.raises(ValueError, match=r"INITIAL_V: the voltage of X1 \(OUT to X1: middle\), .* Leave initial_v out: X1: middle lies inside an imported model"):
        _started(circuit(parts, bench))


def _fed_by_a_current(declared: dict, *, store: bool, bleed: bool = False, kind: str = "source") -> dict:
    """1 A into FEED, whose only other element is a coil to OUT."""
    parts = {"L1": part("inductor", "10uH", p="FEED", n="OUT"), "C1": part("capacitor", "1uF", p="OUT", n="GND"),
             "R1": part("resistor", "1k", p="OUT", n="GND")}
    parts |= {"R2": part("resistor", "10", p="FEED", n="GND")} if bleed else {}
    loads = [{"net": "FEED", "capacitance_f": 1e-6}] if store else []
    loads += [{"net": "FEED", "current": {"kind": "dc", "value": 0.5, "knee_v": 1.0}}] if kind == "load" else []
    feed = {"id": "feed", "net": "GND", "return_net": "FEED", "kind": "current", "value": 1.0}
    return circuit(parts, {"duration_s": 5e-6, "step_s": 5e-9, "initial_v": declared, "loads": loads,
                           "sources": [feed] if kind == "source" else [_supply("OUT")], "probes": [voltage("FEED"), voltage("OUT")]})


def test_a_supply_is_a_certain_way_for_a_current():
    """1 mA into FEED, a 5 V supply from there to LOW, and 1 kohm from LOW to ground. The gate takes no current."""
    parts = {"Q1": part("nmos", d="D", g="FEED", s="GND"), "R1": part("resistor", "1k", p="LOW", n="GND"), "L1": part("inductor", "10uH", p="LOW", n="OUT"), "C1": part("capacitor", "1uF", p="OUT", n="GND")}
    sources = [{"id": "feed", "net": "GND", "return_net": "FEED", "kind": "current", "value": 1e-3}, {"id": "supply", "net": "FEED", "return_net": "LOW", "kind": "dc", "value": 5.0}]
    result = run(circuit(parts, {"duration_s": 1e-9, "step_s": 1e-12, "initial_v": {"OUT": 1.0}, "sources": sources, "probes": [voltage("FEED"), voltage("LOW")]}))
    assert [result.traces[net][0] for net in ("FEED", "LOW")] == pytest.approx([6.0, 1.0], abs=2e-3)


def test_a_current_source_never_charges_a_net_before_the_run():
    """The solver would find 1 GV at the opened coil. With charge of its own the net rises by 1 V per microsecond."""
    with pytest.raises(ValueError, match="INITIAL_V: the current of source feed has no certain way at time zero: only through L1, which starts open"):
        run(_fed_by_a_current({"OUT": 0.0}, store=True))
    # With a resistor to ground it settles at 10 V, although nobody declared it.
    assert run(_fed_by_a_current({"OUT": 0.0}, store=True, bleed=True)).traces["FEED"][0] == pytest.approx(10.0, rel=1e-6)
    result = run(_fed_by_a_current({"OUT": 0.0, "FEED": 0.0}, store=True))
    assert result.traces["FEED"][0] == pytest.approx(0.0, abs=1e-9)
    assert result.at("FEED", 0.5e-6) == pytest.approx(0.5, abs=5e-3)
    assert max(result.traces["FEED"]) < 5.0


@pytest.mark.parametrize("kind", ["source", "load"])
def test_a_current_that_only_an_open_coil_could_take_is_refused(kind):
    """A declared voltage without charge behind it is no way out: once released it would jump by kilovolts."""
    name = "source feed" if kind == "source" else "the load at FEED"
    for declared in ({"OUT": 0.0}, {"OUT": 0.0, "FEED": 0.0}):
        with pytest.raises(ValueError, match=f"INITIAL_V: the current of {name} has no certain way at time zero: only through L1, which starts open"):
            run(_fed_by_a_current(declared, store=False, kind=kind))
    result = run(_fed_by_a_current({"OUT": 0.0}, store=False, bleed=True, kind=kind))
    assert abs(result.traces["FEED"][0]) == pytest.approx(10.0 if kind == "source" else 0.0, abs=1e-3)


def _through_a_part(kind: str, way: dict[str, dict], fault: dict | None = None) -> dict:
    """1 A from a source, or 0.5 A for a load, at FEED. A coil and the given parts are the only ways."""
    parts = {"L1": part("inductor", "10uH", p="FEED", n="OUT"), "C1": part("capacitor", "1uF", p="OUT", n="GND"),
             "R1": part("resistor", "1k", p="OUT", n="GND"), **way}
    feed = {"id": "feed", "net": "GND", "return_net": "FEED", "kind": "current", "value": 1.0}
    dark = {"id": "light", "net": "LED", "kind": "dc", "value": 0.0}
    load = {"net": "FEED", "current": {"kind": "dc", "value": 0.5, "knee_v": 1.0}}
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 0.0}, "probes": [voltage("FEED"), voltage("OUT")],
             "sources": ([feed] if kind == "source" else [_supply("OUT")]) + ([dark] if "K1" in way else []), "loads": [load] if kind == "load" else [],
             "corners": [{"id": "c", "faults": fault or {}}]}
    return circuit(parts, bench)


RELAY = {"K1": part("aqy212sx", anode="LED", cathode="GND", a="FEED", b="GND")}
BUILT_IN = {"D1": part("diode", a="FEED", k="GND")}


@pytest.mark.parametrize(("way", "fault", "obstacle"), [
    (RELAY, None, "K1, which may be open"), (RELAY, {"K1": "contact_open"}, "L1, which starts open"),
    (BUILT_IN, None, "D1, which may be open"), ({"F1": part("fuse0466", p="FEED", n="GND")}, None, "F1, which may be open")],
    ids=["dark-relay", "broken-relay", "diode", "fuse"])
def test_a_forced_current_does_not_rely_on_a_part_that_may_be_open(way, fault, obstacle):
    """Whether a contact conducts is not a matter of connections. A dark relay would let the net rise to 57 MV."""
    with pytest.raises(ValueError, match=f"INITIAL_V: the current of source feed has no certain way at time zero: only through .*{obstacle}"):
        run(_through_a_part("source", way, fault))


@pytest.mark.parametrize(("way", "fault"), [(RELAY, {"K1": "contact_short"}), ({"R9": part("resistor", "10", p="FEED", n="GND")}, None),
                                            ({"C9": part("capacitor", "1uF", p="FEED", n="GND")}, {"C9": "short"})])
def test_a_forced_current_may_rely_on_a_resistor_or_a_closed_short(way, fault):
    result = run(_through_a_part("source", way, fault))
    assert abs(result.traces["FEED"][0]) < 10.1
    assert max(map(abs, result.traces["FEED"])) < 10.1


def test_a_load_may_rely_on_a_part_that_conducts_unless_a_fault_opens_it():
    """A load lets go when its voltage is gone, so a contact that turns out to be open does no harm."""
    assert run(_through_a_part("load", RELAY)).traces["FEED"][0] == pytest.approx(0.0, abs=1e-3)
    assert run(_through_a_part("load", BUILT_IN)).traces["FEED"][0] == pytest.approx(0.0, abs=1e-3)
    with pytest.raises(ValueError, match="INITIAL_V: the current of the load at FEED has no certain way at time zero: only through L1, which starts open"):
        run(_through_a_part("load", RELAY, {"K1": "contact_open"}))


@pytest.mark.parametrize("closes", [0.0, 0.5e-6])
def test_a_supply_behind_a_contact_is_a_way_only_if_it_starts_closed(closes):
    design = _through_a_part("source", {})
    contact = {"closed_s": [[closes, 1.0]], "closed_ohm": 0.01, "open_ohm": 1e9, "transition_s": 1e-9}
    design["simulation_spec"]["testbenches"][0]["sources"].append({**_supply("FEED"), "id": "late", "contact": contact})
    if closes:
        with pytest.raises(ValueError, match="only through L1 and source late, which start open"):
            run(design)
    else:
        assert run(design).traces["FEED"][0] == pytest.approx(SUPPLY_V + OHM + 0.01, rel=1e-6)


@pytest.mark.parametrize("returns", ["across", "through-ground", "nowhere"])
def test_a_forced_current_needs_a_way_back_to_its_source(returns):
    """1 mA from B to A, with 1 uF between them and both declared at 0 V. Only a coil connects B to ground."""
    parts = {"L2": part("inductor", "10uH", p="B", n="GND"), "C1": part("capacitor", "1uF", p="A", n="B")}
    parts |= {"across": {"R1": part("resistor", "1k", p="A", n="B")},
              "through-ground": {"R1": part("resistor", "1k", p="A", n="GND"), "R2": part("resistor", "1k", p="B", n="GND")},
              "nowhere": {"R1": part("resistor", "1k", p="A", n="GND")}}[returns]
    feed = {"id": "feed", "net": "B", "return_net": "A", "kind": "current", "value": 1e-3}
    design = circuit(parts, {"duration_s": 1e-3, "step_s": 1e-6, "initial_v": {"A": 0.0, "B": 0.0}, "sources": [feed], "probes": [voltage("A"), voltage("B")]})
    if returns == "nowhere":
        # The capacitor closes the loop only after time zero, and the current has to flow before.
        design["simulation_spec"]["testbenches"][0]["initial_v"] = {"A": 0.0}
        with pytest.raises(ValueError, match="INITIAL_V: the current of source feed has no certain way at time zero: only through L2, which starts open"):
            run(design)
        return
    result = run(design)
    for moment in (1e-4, 1e-3):
        # The coil settles within microseconds, so B stays at ground.
        assert result.at("A", moment) - result.at("B", moment) == pytest.approx(-math.expm1(-moment / 1e-3), rel=5e-3)


@pytest.mark.parametrize("reference", ["coil", "resistor", "capacitor"])
def test_the_charge_that_takes_a_forced_current_must_lead_on_to_a_fixed_net(reference):
    """1 A into A, and 1 uF from A to B. If B hangs on a coil alone, both plates would jump to 50 kV together."""
    parts = {"L1": part("inductor", "10uH", p="A", n="OUT"), "L2": part("inductor", "10uH", p="B", n="GND"), "C1": part("capacitor", "1uF", p="A", n="B"),
             "C2": part("capacitor", "1uF", p="OUT", n="GND"), "R1": part("resistor", "1k", p="OUT", n="GND")}
    parts |= {"resistor": {"R2": part("resistor", "2", p="B", n="GND")}, "capacitor": {"C3": part("capacitor", "1uF", p="B", n="GND")}}.get(reference, {})
    feed = {"id": "feed", "net": "GND", "return_net": "A", "kind": "current", "value": 1.0}
    design = circuit(parts, {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"A": 0.0, "B": 0.0, "OUT": 0.0}, "sources": [feed],
                             "probes": [voltage("A"), voltage("B")]})
    if reference == "coil":
        with pytest.raises(ValueError, match="INITIAL_V: the current of source feed has no certain way at time zero: only through L1 and L2, which start open"):
            run(design)
        return
    result = run(design)
    # 1 A for 20 ns puts 20 mV on each capacitor in its way, or 2 V across the resistor.
    assert result.at("A", 20e-9) - result.at("B", 20e-9) == pytest.approx(0.02, abs=5e-4)
    assert result.at("B", 20e-9) == pytest.approx(2.0 if reference == "resistor" else 0.02, rel=0.03)


def test_charge_against_a_net_that_follows_a_declared_one_is_not_hidden_from_the_user():
    """The reference of the capacitor rests at a declared net, 10 ohm away. It counts like that net itself."""
    parts = {"C1": part("capacitor", "1uF", p="OUT", n="GND"), "R1": part("resistor", "10", p="OUT", n="RET"),
             "C2": part("capacitor", "1uF", p="AUX", n="RET"), "L1": part("inductor", "10uH", p="VCC", n="AUX")}
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "probes": [voltage("AUX")], "sources": [{"id": "vcc", "net": "VCC", "kind": "dc", "value": SUPPLY_V}]}
    for declared in ({"OUT": 0.0}, {"OUT": 0.0, "RET": 0.0}):
        with pytest.raises(ValueError, match=unknown_charge("AUX")):
            run(circuit(parts, bench | {"initial_v": declared}))
    assert run(circuit(parts, bench | {"initial_v": {"OUT": 0.0, "AUX": 3.0}})).traces["AUX"][0] == pytest.approx(3.0, abs=1e-9)


def test_a_net_that_a_regulator_feeds_is_not_hidden():
    """5 V, a linear regulator with its capacitor, and a filter coil to a net that starts at 3 V."""
    parts = {"U1": part("regulator", **{"in": "VIN", "gnd": "GND", "out": "AUX"}), "C1": part("capacitor", "10uF", p="AUX", n="GND"),
             "R1": part("resistor", "1k", p="AUX", n="GND"), "L1": part("inductor", "10uH", p="AUX", n="OUT"), "C2": part("capacitor", "1uF", p="OUT", n="GND")}
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 3.0}, "probes": [voltage("AUX")]}
    result = run(circuit(parts, bench | {"sources": [{"id": "vin", "net": "VIN", "kind": "dc", "value": 5.0}]}))
    assert result.traces["AUX"][0] == pytest.approx(3.3, abs=0.02)
    # Without a supply of its own it feeds nothing.
    behind_a_coil = {**parts, "L2": part("inductor", "10uH", p="FAR", n="VIN")}
    with pytest.raises(ValueError, match=unknown_charge("AUX")):
        run(circuit(behind_a_coil, bench | {"sources": [{"id": "far", "net": "FAR", "kind": "dc", "value": 5.0}]}))


def test_an_opened_contact_feeds_nothing():
    parts = {"K1": part("aqy212sx", anode="LED", cathode="GND", a="VIN", b="AUX"), "C1": part("capacitor", "1uF", p="AUX", n="GND"),
             "L1": part("inductor", "1uH", p="AUX", n="OUT"), "C2": part("capacitor", "1uF", p="OUT", n="GND"), "R1": part("resistor", "1k", p="AUX", n="GND")}
    sources = [{"id": "vin", "net": "VIN", "kind": "dc", "value": 5.0}, {"id": "light", "net": "LED", "kind": "dc", "value": 0.0}]
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 1.0}, "probes": [voltage("AUX")], "sources": sources}
    assert run(circuit(parts, bench)).traces["AUX"][0] == pytest.approx(0.0, abs=0.01)
    with pytest.raises(ValueError, match=unknown_charge("AUX")):
        run(circuit(parts, bench | {"corners": [{"id": "c", "faults": {"K1": "contact_open"}}]}))


@pytest.mark.parametrize("declared", ["light", "contact"])
def test_light_does_not_carry_a_start_across_a_relay(declared):
    """The two sides of the relay share no current. The one without a declared net keeps the current of its coil."""
    parts = {"K1": part("aqy212sx", anode="LED", cathode="GND", a="PANEL", b="GND"), "C1": part("capacitor", "1uF", p="LED", n="GND"),
             "L1": part("inductor", "10uH", p="IN", n="LED"), "R1": part("resistor", "1k", p="SUPPLY", n="FILTER"),
             "L2": part("inductor", "10uH", p="FILTER", n="PANEL"), "R2": part("resistor", "1k", p="PANEL", n="GND"), "C2": part("capacitor", "1uF", p="PANEL", n="GND")}
    sources = [{"id": "drive", "net": "IN", "kind": "dc", "value": 0.5, "resistance_ohm": 100.0}, {"id": "panel", "net": "SUPPLY", "kind": "dc", "value": 24.0}]
    start, elements = _started(circuit(parts, {"duration_s": 1e-6, "step_s": 1e-9, "sources": sources, "probes": [voltage("PANEL")],
                                               "initial_v": {"LED": 0.0} if declared == "light" else {"PANEL": 1.0}}))
    coils = {"light": "L1", "contact": "L2"}
    lines = [f"lx{index} a b 1u" for index, element in enumerate(elements.values()) if element.kind == "inductor"]
    opened = [line for line in start.lower(lines) if line.startswith("bstart") and "across" not in line]
    assert len(lines) == 2 and len(opened) == 1
    assert opened[0].startswith(f"bstartlx{list(elements).index(coils[declared])} ")


def test_a_settled_coil_takes_the_current_of_a_source():
    """The other island has no declared net, so its coil conducts from the start."""
    design = _fed_by_a_current({"OTHER": 1.0}, store=False)
    design["components"] += [{"ref": "C9", "value": "1uF", "pins": {"1": "OTHER", "2": "GND"}}]
    design["simulation_spec"]["bindings"]["C9"] = {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}}
    assert run(design).traces["OUT"][0] == pytest.approx(1000.0, rel=1e-3)


@pytest.mark.parametrize("change", [
    {"initial_v": {"TYPO": 0.0}}, {"loads": [{"net": "TYPO", "resistance_ohm": 1.0}]}, {"loads": [{"net": "OUT", "return_net": "TYPO", "resistance_ohm": 1.0}]},
    {"sources": [_supply("TYPO")]}, {"pads": [{"id": "pin", "net": "OUT", "supply_net": "TYPO", "high_ohm": 1.0, "low_ohm": 1.0, "edge_s": 1e-9,
                                               "states": [{"time_s": 0.0, "level": "Z"}]}]}], ids=["declared", "load", "return", "source", "pad"])
def test_an_unknown_net_is_named_whoever_names_it(change):
    with pytest.raises(ValueError, match="UNKNOWN_NET: TYPO"):
        solve(_charging(change.get("initial_v", {"OUT": 0.0}), **{key: value for key, value in change.items() if key != "initial_v"}), {})


def test_an_imported_model_with_an_inductance_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_MODEL_DIR", str(tmp_path))
    imported = models.import_model({"mpn": "FB1", "manufacturer": "maker", "footprint": "X:Y", "source": "local", "license": "MIT",
                                    "version": "1", "spice": ".subckt bead a b\nL1 a b 1u\nR1 a b 100\n.ends bead"})
    design = _charging({"OUT": 0.0})
    design["components"].append({"ref": "FB1", "value": "bead", "mpn": "FB1", "footprint": "X:Y", "pins": {"1": "OUT", "2": "FAR"}})
    design["components"].append({"ref": "R9", "value": "1k", "pins": {"1": "FAR", "2": "GND"}})
    design["simulation_spec"]["bindings"] |= {"FB1": {"model": imported["id"], "pin_map": {"a": "1", "b": "2"}},
                                              "R9": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}}
    with pytest.raises(ValueError, match="INITIAL_V: FB1: the current in an inductance of an imported model"):
        solve(design, {})
    # In a section without a declared net it starts settled, like any coil there.
    design["components"][-2]["pins"]["1"] = "SIDE"
    design["simulation_spec"]["testbenches"][0]["sources"].append({**_supply("SIDE"), "id": "side"})
    _started(design)


def test_an_inductance_of_which_the_start_knows_nothing_is_refused(monkeypatch):
    """It would silently start with its settled current."""
    monkeypatch.setattr("tracecad.sim.compiler.start.inductances", lambda part, index: {})
    with pytest.raises(ValueError, match="INITIAL_V: the start of the inductance lx1 is not known"):
        run(_charging({"OUT": 0.0}))


# --- Leads, stray inductance, and what devices are told ---

def test_a_lead_behind_a_resistor_starts_with_the_current_of_a_picosecond_and_without_a_refusal():
    """The far side of the resistor has no charge, so it simply follows the declared net until the lead delivers."""
    parts = {"R1": part("resistor", "100", p="IN", n="OUT"), "C1": part("capacitor", "1uF", p="OUT", n="GND")}
    result = run(circuit(parts, {"duration_s": 0.5e-3, "step_s": 0.5e-6, "probes": [voltage("OUT"), DELIVERED], "initial_v": {"OUT": 0.0},
                                 "sources": [_supply("IN", inductance_h=1e-6)]}))
    assert abs(result.traces["supply"][0]) == pytest.approx(SUPPLY_V * 1e-12 / 1e-6, rel=0.01)
    for moment in (50e-6, 150e-6):
        assert result.at("OUT", moment) == pytest.approx(SUPPLY_V * -math.expm1(-moment / (100.5 * 1e-6)), rel=2e-3)


def test_a_fuse_between_the_lead_and_the_declared_net_changes_nothing():
    parts = {"F1": part("fuse0466", p="IN", n="OUT"), "C1": part("capacitor", "10uF", p="OUT", n="GND")}
    result = run(circuit(parts, {"duration_s": 100e-6, "step_s": 50e-9, "initial_v": {"OUT": 0.0},
                                 "probes": [voltage("OUT"), DELIVERED], "sources": [_supply("IN", inductance_h=HENRY)]}))
    expected = SeriesRlc(SUPPLY_V, OHM + 0.106, HENRY, FARAD)
    assert abs(result.traces["supply"][0]) < PICOSECOND_A
    assert -min(result.traces["supply"]) == pytest.approx(expected.peak_current()[1], rel=5e-3)


def test_the_loss_resistance_of_a_lead_conducts_from_the_start():
    """The inductance starts open, and the resistor across it takes the whole step."""
    parts = {"C1": part("capacitor", "10uF", p="OUT", n="GND")}
    result = run(circuit(parts, {"duration_s": 20e-6, "step_s": 10e-9, "initial_v": {"OUT": 0.0}, "probes": [voltage("OUT"), DELIVERED],
                                 "sources": [_supply("OUT", inductance_h=HENRY, damping_ohm=5.5)]}))
    assert -result.traces["supply"][0] == pytest.approx(SUPPLY_V / (OHM + 5.5), rel=1e-6)


def test_the_stray_inductance_of_a_resistor_is_wire():
    """It starts with the current that the held capacitor keeps up, not with zero."""
    parts = {"R1": part("resistor", "10", p="IN", n="OUT"), "C1": part("capacitor", "100uF", p="OUT", n="GND")}
    result = run(circuit(parts, {"duration_s": 20e-9, "step_s": 50e-12, "initial_v": {"OUT": 5.0}, "probes": [voltage("OUT"), DELIVERED],
                                 "sources": [_supply("IN")], "corners": [{"id": "c", "variations": {"R1": {"esl_h": 10e-9}}}]}))
    assert [-value for value in result.traces["supply"]] == pytest.approx([(SUPPLY_V - 5.0) / 10.5] * len(result.times), rel=1e-3)


def _started(design: dict) -> tuple[DeclaredStart, dict]:
    """The start of a design, and its parts by reference."""
    spec = SimulationSpec.model_validate(design["simulation_spec"]).model_dump(exclude_none=True)
    design = design | {"simulation_spec": spec}
    parts = resolve_elements(design, {})
    return DeclaredStart(parts, spec["testbenches"][0], {}, graph(design)["nodes"]), {part.ref: part for part in parts}


def test_devices_learn_which_nodes_follow_a_declared_voltage():
    """Links of any value pass it on. A coil, a capacitor, ground and a net at an ideal source do not."""
    parts = {"R1": part("resistor", "1meg", p="OUT", n="NEAR"), "D1": part("diode", a="NEAR", k="FAR"), "C1": part("capacitor", "1uF", p="OUT", n="GND"),
             "L1": part("inductor", "1uH", p="OUT", n="COIL"), "C2": part("capacitor", "1uF", p="OUT", n="BOOT"), "R2": part("resistor", "1", p="OUT", n="VCC"),
             "R3": part("resistor", "1", p="VCC", n="OTHER"), "R4": part("resistor", "1", p="COIL", n="GND"), "R5": part("resistor", "1", p="BOOT", n="GND"),
             "F1": part("fuse0466", p="OTHER", n="GND"), "F2": part("fuse0466", p="COIL", n="GND")}
    design = circuit(parts, {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 1.0}, "probes": [voltage("OUT")],
                             "sources": [{"id": "vcc", "net": "VCC", "kind": "dc", "value": 5.0}]})
    start, elements = _started(design)
    nodes = graph(design)["nodes"]
    assert start.surroundings(elements["F2"]) == {"starts_cold": True, "held_nodes": frozenset(nodes[net] for net in ("OUT", "NEAR", "FAR"))}
    # Behind the ideal source nothing knows of the declared net.
    assert start.surroundings(elements["F1"]) == {}


def test_the_report_names_the_delays_that_start_settled():
    """1.2 V at the light of a relay that is declared, not driven: the part has not seen how long it has been there."""
    manifest = models.inspect("aqy212sx")
    parts = {"K1": part("aqy212sx", anode="LED", cathode="GND", a="PANEL", b="GND"), "C1": part("capacitor", "1uF", p="LED", n="GND"),
             "R1": part("resistor", "1k", p="SUPPLY", n="PANEL")}
    design = circuit(parts, {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"LED": 1.2}, "probes": [voltage("PANEL")],
                             "sources": [{"id": "panel", "net": "SUPPLY", "kind": "dc", "value": 24.0}]})
    assert manifest["terminals"]
    notes = report(design, {})["limitations"]
    assert "initial_v: the delays of K1 start as if the voltages at time zero had stood for long." in notes
    assert not any("the delays of" in note for note in report(_charging({"OUT": 0.0}), {})["limitations"])


# --- Heat ---

def test_a_declared_empty_capacitor_does_not_melt_the_fuse_before_the_run():
    """The solver alone heats the element for ever with the 11 A into the held net and opens it."""
    parts = {"F1": part("fuse0466", p="IN", n="OUT"), "C1": part("capacitor", "10uF", p="OUT", n="GND"),
             "R1": part("resistor", "1k", p="OUT", n="GND")}
    states = [{"id": name, "kind": "device_state", "ref": "F1", "observable": name} for name in ("melting", "opened")]
    supply = {"id": "supply", "net": "IN", "kind": "dc", "value": SUPPLY_V, "resistance_ohm": 1.0}
    bench = {"duration_s": 1e-3, "step_s": 1e-6, "probes": [voltage("OUT"), *states], "sources": [supply]}
    declared = run(circuit(parts, bench | {"initial_v": {"OUT": 0.0}}))
    # The same surge without any history: the supply itself rises within 10 ns.
    ramp = supply | {"kind": "pwl", "value": 0.0, "points": [[0.0, 0.0], [10e-9, SUPPLY_V], [1e-3, SUPPLY_V]]}
    ramped = run(circuit(parts, bench | {"sources": [ramp]}))
    assert declared.traces["melting"][0] == pytest.approx(0.0, abs=1e-9)
    assert max(declared.traces["melting"]) == pytest.approx(max(ramped.traces["melting"]), rel=5e-3)
    assert max(declared.traces["melting"]) == pytest.approx(0.0168, rel=0.01)
    assert declared.traces["opened"][-1] < 1e-6
    assert declared.traces["OUT"][-1] == pytest.approx(SUPPLY_V * 1000 / 1001.106, rel=1e-4)


@pytest.mark.parametrize("ambient", [25.0, 85.0])
def test_a_charged_bus_meets_a_suppressor_at_ambient_temperature(ambient):
    """The solver alone lets the 50 V heat the junction for ever, which lifts the clamp and hides the surge."""
    clamp_v, slope_ohm = 38.65 * (1 + 1e-3 * (ambient - 25.0)), 0.43
    bench = {"duration_s": 20e-6, "step_s": 2e-9, "initial_v": {"BUS": 50.0}, "corners": [{"id": "c", "temperature_c": ambient}],
             "probes": [{"id": "amps", "kind": "device_current", "ref": "D1", "observable": "junction"},
                        {"id": "stress", "kind": "device_state", "ref": "D1", "observable": "stress"}]}
    result = run(circuit({"D1": part("smaj33a", k="BUS", a="GND"), "C1": part("capacitor", "1uF", p="BUS", n="GND")}, bench))
    assert result.traces["stress"][0] == pytest.approx(0.0, abs=1e-9)
    assert abs(result.traces["amps"][0]) == pytest.approx((50.0 - clamp_v) / slope_ohm, rel=1e-3)
    assert 0.05 < max(result.traces["stress"]) < 0.1


def test_a_fuse_at_its_rated_current_still_starts_warm_without_declared_voltages():
    """0.75 A for ever is a settled circuit. Its heat is real history."""
    parts = {"F1": part("fuse0466", p="IN", n="GND")}
    bench = {"duration_s": 1e-3, "step_s": 1e-5, "sources": [{"id": "feed", "net": "IN", "kind": "dc", "value": 750.0, "resistance_ohm": 1000.0}],
             "probes": [{"id": "melting", "kind": "device_state", "ref": "F1", "observable": "melting"}]}
    melting = run(circuit(parts, bench)).traces["melting"]
    share = (0.75 / 1.17)**2 / 1.9
    assert melting[0] == pytest.approx(share / (1 - 0.9 * share), rel=5e-3)
    assert melting[-1] == pytest.approx(melting[0], rel=1e-6)
    assert math.isclose(max(melting), min(melting), rel_tol=1e-6)
