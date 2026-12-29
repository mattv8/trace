"""Extracted networks in simulated circuits: contract, lowering, binding and transients against closed forms."""

import copy
import json
import math
import re
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from network_reference import Circuit, ramps
from pydantic import ValidationError

from tracecad.engine import Design
from tracecad.sim import qualification
from tracecad.sim.compiler import compile_circuit
from tracecad.sim.compiler.interconnect import _factors, _lower
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.interconnect_contracts import Interconnect
from tracecad.sim.parasitics import METHOD, binding, board_check
from tracecad.sim.parasitics.binding import interconnect, verify
from tracecad.sim.parasitics.board_check import board_findings
from tracecad.sim.parasitics.extraction import extract, extract_from
from tracecad.sim.parasitics.layout import Layout
from tracecad.sim.parasitics.ranges import Limits
from tracecad.sim.parasitics.stack import Stackup
from tracecad.sim.service import run, solve

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "interconnect"
needs_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


def _example(name):
    folder = EXAMPLES / name
    stack = json.loads((folder / "stack.json").read_text())
    return (json.loads((folder / "design.json").read_text()), folder / "board.kicad_pcb",
            Stackup(**{**stack, "permittivity": tuple(stack["permittivity"])}))


def _range(low=0.8, high=1.5):
    return {"low": low, "high": high}


# Two loads behind one supply pad. The numbers are round so that expected voltages are easy to check by hand.
ENTRY = {
    "id": "feed", "net": "OUT", "return_net": "RET", "anchor": "supply",
    "terminals": [{"node": "supply", "ref": "J1", "pad": "1"}, {"node": "near", "ref": "R1", "pad": "1"},
                  {"node": "far", "ref": "R2", "pad": "1", "returns_at": {"ref": "R2", "pad": "2"}}],
    "branches": [{"id": "to-near", "start": "supply", "end": "near", "resistance_ohm": 0.2, "inductance_h": 30e-9},
                 {"id": "to-far", "start": "supply", "end": "far", "resistance_ohm": 0.5, "inductance_h": 80e-9}],
    "couplings": [{"first": "to-near", "second": "to-far", "resistance_ohm": 0.15, "inductance_h": -10e-9}],
    "shunts": [{"node": "far", "capacitance_f": 100e-12}],
    "provenance": {"board_sha256": "a" * 64, "stack_sha256": "b" * 64, "method": METHOD, "temperature_c": 25.0,
                   "resistance": _range(), "inductance": _range(), "capacitance": _range(),
                   "lowest_hz": 0.0, "highest_hz": 1e7, "assumptions": []},
}


def _circuit(bench, entry=ENTRY):
    def part(ref, value, first, second):
        return {"ref": ref, "value": value, "pins": {"1": first, "2": second}}

    def model(name):
        return {"model": name, "pin_map": {"p": "1", "n": "2"}}

    spec = {"version": 1, "ground": "RET", "testbenches": [{"id": "bench", **bench}],
            "bindings": {"J1": model("port"), "R1": model("resistor"), "R2": model("resistor")}}
    if entry:
        spec["interconnect"] = [entry]
    return {"components": [part("J1", "", "OUT", "RET"), part("R1", "2", "OUT", "RET"), part("R2", "5", "OUT", "RET")],
            "simulation_spec": spec}


def _volts(name, ref=None):
    return {"id": name, "kind": "voltage", "net": "OUT", **({"at": {"ref": ref, "pad": "1"}} if ref else {})}


PROBES = [_volts("supply"), _volts("near", "R1"), _volts("far", "R2")]


def _traces(solution):
    return {trace["name"]: np.array(trace["values"]) for trace in solution.wave["traces"]}


def _at(solution, name, time):
    return float(np.interp(time, solution.wave["x"], _traces(solution)[name]))


def _changed(path, value):
    entry = copy.deepcopy(ENTRY)
    *parents, last = path
    target = entry
    for key in parents:
        target = target[key]
    if value is None:
        del target[last]
    else:
        target[last] = value
    return entry


def _network_lines(entry, corner=None):
    nodes = {name: f"p{number}" for number, name in enumerate(
        dict.fromkeys(name for branch in entry["branches"] for name in (branch["start"], branch["end"])))}
    return _lower(0, entry, nodes, "0", _factors(entry, (corner or {}).get("interconnect_scale", {}), corner or {})), nodes


@pytest.mark.parametrize("kind", ["single", "shared", "resistive"])
def test_network_uses_only_required_nodes_and_no_current_probes(kind):
    entry = copy.deepcopy(ENTRY)
    if kind == "single":
        entry["branches"] = entry["branches"][:1]
        entry["couplings"] = []
        entry["shunts"] = []
    if kind == "resistive":
        for branch in entry["branches"]:
            branch.pop("inductance_h")
        entry["couplings"][0].pop("inductance_h")
    lines, nodes = _network_lines(entry)
    assert not any(line[0] in "vh" for line in lines)
    used = set()
    for line in lines:
        fields = line.split()
        if fields[0][0] == "k":
            continue
        used.update(fields[1:5] if fields[0][0] == "g" else fields[1:3])
    used.discard("0")
    assert used == set(nodes.values()) | {
        f"ic0b{number}n1" for number, branch in enumerate(entry["branches"]) if "inductance_h" in branch}


def test_nearly_identical_resistance_is_refused():
    entry = copy.deepcopy(ENTRY)
    for branch in entry["branches"]:
        branch["resistance_ohm"] = 1
    entry["couplings"][0]["resistance_ohm"] = 1 - 1e-7
    with pytest.raises(ValueError, match=r"INTERCONNECT_RESISTANCE: feed: branches to-near and to-far share all but a millionth"):
        _network_lines(entry)
    entry["couplings"][0]["resistance_ohm"] = 0.999
    _network_lines(entry)


def _old_network(entry, nodes, scale):
    names = {branch["id"]: f"oldb{number}" for number, branch in enumerate(entry["branches"])}
    inductances = {branch["id"]: branch["inductance_h"] for branch in entry["branches"] if "inductance_h" in branch}
    drops = {name: [] for name in names}
    lines = []
    for number, item in enumerate(entry["couplings"]):
        first, second = item["first"], item["second"]
        if item.get("resistance_ohm"):
            drops[first].append((second, item["resistance_ohm"] * scale["resistance"]))
            drops[second].append((first, item["resistance_ohm"] * scale["resistance"]))
        if item.get("inductance_h"):
            coefficient = item["inductance_h"] / math.sqrt(inductances[first] * inductances[second])
            lines.append(f"koldc{number} l{names[first]} l{names[second]} {coefficient:.17g}")
    for branch in entry["branches"]:
        name = names[branch["id"]]
        elements = [(f"r{name}", f"{branch['resistance_ohm'] * scale['resistance']:.17g}")]
        if branch["id"] in inductances:
            elements.append((f"l{name}", f"{branch['inductance_h'] * scale['inductance']:.17g}"))
        if drops[branch["id"]]:
            elements.append((f"v{name}", "0"))
        elements += [(f"h{name}x{names[other]}", f"v{names[other]} {ohm:.17g}") for other, ohm in drops[branch["id"]]]
        chain = [nodes[branch["start"]], *(f"{name}n{i}" for i in range(1, len(elements))), nodes[branch["end"]]]
        lines.extend(f"{element} {a} {b} {value}" for (element, value), a, b in zip(elements, chain, chain[1:]))
        if "damping_ohm" in branch:
            lines.append(f"rdamp{name} {chain[1]} {chain[2]} {branch['damping_ohm']:.17g}")
    for number, shunt in enumerate(entry["shunts"]):
        lines.append(f"cold{number} {nodes[shunt['node']]} 0 {shunt['capacitance_f'] * scale['capacitance']:.17g}")
    return lines


def _comparison_entry(kind):
    entry = copy.deepcopy(ENTRY)
    if kind == "single":
        entry["branches"] = entry["branches"][:1]
        entry["couplings"], entry["shunts"] = [], []
    elif kind == "four":
        entry["branches"] += [
            {"id": "third", "start": "supply", "end": "third", "resistance_ohm": 0.4,
             "inductance_h": 50e-9, "damping_ohm": 3.0},
            {"id": "fourth", "start": "supply", "end": "fourth", "resistance_ohm": 0.3}]
        entry["couplings"].append({"first": "to-far", "second": "third", "resistance_ohm": 0.08})
    elif kind == "resistive":
        for branch in entry["branches"]:
            branch.pop("inductance_h")
        entry["couplings"][0].pop("inductance_h")
    elif kind == "near":
        for branch in entry["branches"]:
            branch["resistance_ohm"] = 1.0
        entry["couplings"][0]["resistance_ohm"] = 0.999
    return entry


@needs_ngspice
@pytest.mark.parametrize("kind", ["single", "shared", "four", "resistive", "corner", "near"])
def test_conductance_network_matches_series_reference(kind, tmp_path):
    entry = _comparison_entry(kind)
    corner = {"temperature_c": 100, "interconnect_scale": {"feed": {"resistance": 0.8}}} if kind == "corner" else {}
    new, nodes = _network_lines(entry, corner)
    old_nodes = {name: f"old{node}" for name, node in nodes.items()}
    scale = _factors(entry, corner.get("interconnect_scale", {}), corner)
    old = _old_network(entry, old_nodes, scale)
    ends = [branch["end"] for branch in entry["branches"]]
    # Both forms share every time point and with it the integration error. A tighter tolerance only leads to steps of 1e-21 s,
    # where the rounding of L / step decides, which differs from one processor to another.
    deck = ["comparison", ".options reltol=1e-6 abstol=1e-12 vntol=1e-9",
            f"vnew {nodes[entry['anchor']]} 0 dc 1 ac 1 pulse(0 1 1n 1n 1n 1u 2u)",
            f"vold {old_nodes[entry['anchor']]} 0 dc 1 ac 1 pulse(0 1 1n 1n 1n 1u 2u)", *new, *old]
    for i, end in enumerate(ends):
        deck += [f"rloadn{i} {nodes[end]} 0 {2 + i}", f"rloado{i} {old_nodes[end]} 0 {2 + i}"]
    vectors = " ".join(f"v({nodes[end]}) v({old_nodes[end]})" for end in ends)
    deck += [".control", "set noaskquit", "set wr_singlescale", "set numdgt=15",
             "op", f"wrdata {tmp_path / 'dc'} {vectors}",
             "tran 0.2n 100n", f"wrdata {tmp_path / 'step'} {vectors}",
             "ac dec 10 1k 10meg", f"wrdata {tmp_path / 'ac'} {vectors}", "quit", ".endc", ".end"]
    path = tmp_path / "compare.cir"
    path.write_text("\n".join(deck) + "\n")
    result = subprocess.run(["ngspice", "-b", str(path)], capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    for analysis in ("dc", "step", "ac"):
        data = np.atleast_2d(np.loadtxt(tmp_path / analysis))
        width = 2 if analysis == "ac" else 1
        for i in range(len(ends)):
            first = data[:, 1 + 2 * width * i:1 + width * (2 * i + 1)]
            second = data[:, 1 + width * (2 * i + 1):1 + width * (2 * i + 2)]
            difference = np.max(np.abs(first - second))
            print(f"{kind} {analysis} branch {i}: {difference:.3g} V")
            assert difference < 1e-9
        if analysis == "step":
            assert data[-1, 0] == pytest.approx(100e-9, rel=1e-9, abs=0)


@pytest.mark.parametrize("path, value, reason", [
    (("anchor",), "elsewhere", "connect to the anchor"),
    (("return_net",), "OUT", "return through itself"),
    (("terminals", 1, "node"), "nowhere", "connect to the anchor"),
    (("terminals", 1, "ref"), "R2", "duplicate"),
    (("branches", 1, "id"), "to-near", "duplicate"),
    (("branches", 1, "end"), "supply", "two different nodes"),
    (("branches", 1, "start"), "island", "every branch must connect"),
    (("branches", 0, "resistance_ohm"), 0.0, "greater than 0"),
    (("branches", 0, "inductance_h"), -1e-9, "greater than 0"),
    (("branches", 0, "inductance_h"), None, "only inductive branches"),
    (("branches", 0), {"id": "to-near", "start": "supply", "end": "near", "resistance_ohm": 0.2, "damping_ohm": 9.0},
     "damping requires an inductance"),
    (("couplings", 0, "second"), "to-near", "two different known branches"),
    (("couplings", 0, "resistance_ohm"), 0.4, "resistance_ohm matrix is not passive"),
    (("couplings", 0, "inductance_h"), 60e-9, "inductance_h matrix is not passive"),
    (("shunts", 0, "node"), "nowhere", "connect to the anchor"),
    (("provenance", "board_sha256"), "unknown", "board_sha256"),
    (("provenance", "resistance", "low"), 1.1, "contain the declared value"),
    (("provenance", "stack"), {"layers": {"F.Cu": [0.0, 0.035]}, "resistivity_ohm_m": 1.72e-8, "temperature_c": 25.0,
                               "via_plating_mm": 0.025, "relative_uncertainty": 0.1}, "another digest or temperature"),
    (("provenance", "stack"), {"layers": {"F.Cu": [0.0, 0.0]}, "resistivity_ohm_m": 1.72e-8, "temperature_c": 25.0,
                               "via_plating_mm": 0.025, "relative_uncertainty": 0.1}, "invalid stack dimensions"),
])
def test_networks_that_cannot_exist_are_refused(path, value, reason):
    assert Interconnect.model_validate(ENTRY)
    with pytest.raises(ValidationError, match=reason):
        Interconnect.model_validate(_changed(path, value))


def test_each_net_has_one_network_and_corners_name_known_ones():
    bench = {"analysis": "op", "probes": PROBES, "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1.0}]}
    spec = _circuit(bench)["simulation_spec"]
    with pytest.raises(ValidationError, match="its own id and net"):
        SimulationSpec.model_validate({**spec, "interconnect": [ENTRY, {**ENTRY, "id": "again"}]})
    spec["testbenches"][0]["corners"] = [{"id": "c", "interconnect_scale": {"other": {"inductance": 1.1}}}]
    with pytest.raises(ValidationError, match="unknown corner interconnect"):
        SimulationSpec.model_validate(spec)


@pytest.mark.parametrize("swap", [False, True])
def test_return_copper_cannot_have_a_network_of_its_own(swap):
    """The return's resistance is part of the feed's branches already."""
    bench = {"analysis": "op", "probes": PROBES, "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1.0}]}
    spec = _circuit(bench)["simulation_spec"]
    back = {**ENTRY, "id": "back", "net": "RET", "return_net": "OTHER",
            "terminals": [{"node": node, "ref": ref, "pad": "2"} for node, ref in (("supply", "J1"), ("near", "R1"), ("far", "R2"))]}
    entries = [back, ENTRY] if swap else [ENTRY, back]
    with pytest.raises(ValidationError, match="feed returns through RET, whose copper back describes again"):
        SimulationSpec.model_validate({**spec, "interconnect": entries})


def test_designs_without_a_network_keep_their_saved_form():
    bench = {"analysis": "op", "corners": [{"id": "c"}], "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1.0}]}
    dumped = SimulationSpec.model_validate(_circuit(bench, None)["simulation_spec"]).model_dump(exclude_none=True)
    assert "interconnect" not in dumped and "interconnect_scale" not in dumped["testbenches"][0]["corners"][0]


@needs_ngspice
def test_direct_current_drops_follow_the_resistance_matrix():
    bench = {"analysis": "op", "probes": PROBES, "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 10.0}],
             "corners": [{"id": "nominal"}, {"id": "hot", "temperature_c": 125.0},
                         {"id": "thick", "interconnect_scale": {"feed": {"resistance": 0.8}}}]}
    copper = (1 + 3.93e-3 * 105) / (1 + 3.93e-3 * 5)
    for corner, factor in (("nominal", 1.0), ("hot", copper), ("thick", 0.8)):
        traces = _traces(solve(_circuit(bench), {"corner": corner}))
        loop = factor * np.array([[0.2, 0.15], [0.15, 0.5]]) + np.diag([2.0, 5.0])
        near, far = np.linalg.solve(loop, [10.0, 10.0]) * [2.0, 5.0]
        assert traces["supply"][0] == pytest.approx(10.0)
        assert traces["near"][0] == pytest.approx(near, rel=1e-6)
        assert traces["far"][0] == pytest.approx(far, rel=1e-6)


@needs_ngspice
def test_alternating_current_follows_the_coupled_impedance_matrix():
    bench = {"analysis": "ac", "probes": PROBES, "sweep": {"start": 1e6, "stop": 9e6, "points": 5},
             "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 0.0, "ac": 1.0}]}
    solution = solve(_circuit(bench), {})
    traces = _traces(solution)
    for index, frequency in enumerate(solution.wave["x"]):
        omega = 2 * math.pi * frequency
        loads = np.diag([2.0, 5.0 / (1 + 1j * omega * 5.0 * 100e-12)])
        loop = np.array([[0.2, 0.15], [0.15, 0.5]]) + 1j * omega * np.array([[30e-9, -10e-9], [-10e-9, 80e-9]]) + loads
        near, far = np.abs(np.diag(loads) * np.linalg.solve(loop, [1.0, 1.0]))
        assert traces["near"][index] == pytest.approx(near, rel=1e-5)
        assert traces["far"][index] == pytest.approx(far, rel=1e-5)


@needs_ngspice
def test_bench_loads_attach_behind_the_network_and_the_rest_stays_on_the_anchor():
    source = [{"id": "s", "net": "OUT", "kind": "dc", "value": 10.0}]
    load = {"net": "OUT", "resistance_ohm": 5.0}
    behind = {"analysis": "op", "probes": PROBES, "sources": source, "loads": [{**load, "at": {"ref": "R2", "pad": "1"}}]}
    loop = np.array([[0.2, 0.15], [0.15, 0.5]]) + np.diag([2.0, 2.5])
    far = np.linalg.solve(loop, [10.0, 10.0])[1] * 2.5
    assert _traces(solve(_circuit(behind), {}))["far"][0] == pytest.approx(far, rel=1e-6)
    ahead = {**behind, "loads": [load]}
    plain = _traces(solve(_circuit({**behind, "loads": []}), {}))["far"][0]
    assert _traces(solve(_circuit(ahead), {}))["far"][0] == pytest.approx(plain, rel=1e-9)


@pytest.mark.parametrize("change, corner, reason", [
    ({"net": "NOWHERE"}, {}, "UNKNOWN_NET: NOWHERE"),
    ({"terminals": [*ENTRY["terminals"][:2], {"node": "far", "ref": "R2", "pad": "2"}]}, {}, "UNKNOWN_PAD: R2.2 is not on OUT"),
    ({"terminals": [*ENTRY["terminals"][:2], {"node": "far", "ref": "R2", "pad": "1", "returns_at": {"ref": "R2", "pad": "1"}}]},
     {}, "UNKNOWN_PAD: R2.1 is not on RET"),
    ({}, {"interconnect_scale": {"feed": {"inductance": 1.6}}}, "INTERCONNECT_SCALE: feed: inductance factor 1.6 is outside"),
    ({"provenance": {**ENTRY["provenance"], "resistance": {"low": 0.9, "high": 1.1}, "fast_resistance": 1.98}},
     {"interconnect_scale": {"feed": {"resistance": 1.98}}},
     "INTERCONNECT_SCALE: feed: resistance factor 1.98 is outside the declared range 0.9 to 1.1 at direct current"),
    ({"shunts": [], "provenance": {key: value for key, value in ENTRY["provenance"].items() if key != "capacitance"}},
     {"interconnect_scale": {"feed": {"capacitance": 1.1}}}, "INTERCONNECT_SCALE: feed declares no range of its capacitance"),
    ({}, {"temperature_c": -101.0}, "INTERCONNECT_TEMPERATURE: feed: -101 °C is outside -100 to 300 °C"),
    ({}, {"temperature_c": 301.0}, "INTERCONNECT_TEMPERATURE: feed: 301 °C is outside -100 to 300 °C"),
    ({"provenance": {**ENTRY["provenance"], "temperature_c": -234.45}}, {"temperature_c": 25.0},
     "INTERCONNECT_TEMPERATURE: feed: -234.45 °C is outside"),
    ({"provenance": {**ENTRY["provenance"], "temperature_c": -250.0}}, {}, "INTERCONNECT_TEMPERATURE: feed: -250 °C is outside"),
    ({"provenance": {**ENTRY["provenance"], "method": "trace-parasitics-1"}}, {},
     f"INTERCONNECT_METHOD: feed was extracted by trace-parasitics-1, not by the current {METHOD}; extract it again"),
])
def test_networks_that_do_not_fit_the_circuit_are_refused(change, corner, reason):
    bench = {"analysis": "op", "probes": PROBES, "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1.0}],
             "corners": [{"id": "c", **corner}]}
    report = run(_circuit(bench, {**ENTRY, **change}), {})
    assert report["status"] == "unavailable"
    assert reason in report["limitations"][0]


def _note(design):
    report = run(design, {})
    assert report["status"] == "simulated"
    note, = (note for note in report["limitations"] if note.startswith("Interconnect feed:"))
    return note


OPERATING_POINT = {"analysis": "op", "probes": PROBES, "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1.0}]}
FEED_PADS = [("J1", "1"), ("J2", "1"), ("C1", "1")]


def _feed(limits=None, **options):
    """The example's design with its network extracted again."""
    design, board, stack = _example("plane-feed")
    entry = interconnect(extract(design, board, "V5", FEED_PADS, stack, return_net="GND", limits=limits), "feed", **options)
    design["simulation_spec"]["interconnect"] = [entry]
    return design, board


@needs_ngspice
def test_a_run_says_whose_values_it_uses():
    provenance = {key: value for key, value in ENTRY["provenance"].items() if key not in ("inductance", "capacitance")}
    branches = [{key: value for key, value in branch.items() if key.endswith("d") or key == "resistance_ohm" or key == "start"}
                for branch in ENTRY["branches"]]
    measured = {**ENTRY, "branches": branches, "couplings": [], "shunts": [], "provenance": {**provenance, "method": "VNA measurement"}}
    note = _note(_circuit(OPERATING_POINT, measured))
    assert "Made by: VNA measurement. Trace neither extracted nor checked the values. It holds resistance only, up to 10 MHz." in note
    note = _note(_feed()[0])
    assert "extracted by Trace" in note and "neither extracted" not in note and "stimated" not in note


@needs_ngspice
def test_a_run_states_what_a_network_holds_and_up_to_which_frequency():
    design, board = _feed()
    note = _note(design)
    assert "It holds resistance and capacitance, and inductance from 2.2 MHz to 10 MHz." in note
    assert re.search(r"Declared range of the values, as factors: resistance 0\.80–1\.1\d at direct current, inductance 0\.69–1\.16, "
                     r"capacitance 0\.64–1\.80\. At 10 MHz the copper loses up to 2\.22 times as much as at direct current\. The "
                     r"damping in the network stands for the loss in the route and its return, so this is no factor for the resistance\.", note)
    design, board = _feed(resistive=True)
    note = _note(design)
    assert re.search(r"It holds resistance only, up to \d\d(\.\d)? kHz, because it leaves out the inductance\.", note)
    assert "MHz" not in note and "inductance 0" not in note and "capacitance" not in note
    verify(design, design["simulation_spec"]["interconnect"][0], board)


@needs_ngspice
@pytest.mark.parametrize("resistive, start, stop, beyond", [
    (False, 3e6, 9e6, None), (False, 1e3, 9e6, "from 1 kHz to 9 MHz"), (False, 3e6, 2e8, "from 3 MHz to 200 MHz"),
    (True, 10.0, 5e3, None), (True, 10.0, 1e6, "from 10 Hz to 1 MHz"),
])
def test_a_sweep_beyond_the_band_of_a_network_is_named(resistive, start, stop, beyond):
    design, _ = _feed(resistive=resistive)
    design["simulation_spec"]["testbenches"] = [{
        "id": "sweep", "analysis": "ac", "sweep": {"start": start, "stop": stop, "points": 3},
        "sources": [{"id": "s", "net": "V5", "kind": "dc", "value": 5.0, "ac": 1.0}],
        "probes": [{"id": "load", "kind": "voltage", "net": "V5", "at": {"ref": "J2", "pad": "1"}}]}]
    note = _note(design)
    assert (f"The sweep of this bench goes beyond that, {beyond}." in note) if beyond else ("sweep" not in note)


@needs_ngspice
def test_a_run_calls_values_made_with_opened_limits_estimates():
    design, board = _feed(Limits(void_share=0.9))
    note = _note(design)
    assert "Estimated range of the values, because limits were opened (void_share 0.9), as factors: resistance" in note
    assert "loses an estimated 2.22 times as much" in note and "Declared range" not in note
    verify(design, design["simulation_spec"]["interconnect"][0], board)
    provenance = _feed(Limits(void_share=0.2))[0]["simulation_spec"]["interconnect"][0]["provenance"]
    assert "opened_limits" not in provenance


def test_a_frequency_above_the_default_is_an_opened_limit():
    """The loss beside plane edges and between close tracks was compared at 10 MHz only."""
    design, board = _feed(Limits(highest_hz=20e6))
    entry, = design["simulation_spec"]["interconnect"]
    assert entry["provenance"]["opened_limits"] == {"highest_hz": 20e6}
    assert any("highest_hz 2e+07" in note and "all ranges are estimates" in note for note in entry["provenance"]["assumptions"])
    verify(design, entry, board)


def test_the_range_of_the_resistance_leaves_out_the_loss_that_damping_holds():
    provenance = _feed()[0]["simulation_spec"]["interconnect"][0]["provenance"]
    # The plane adds at most 12 % to its own part of the loop, copper 10 % to all of it. At the low end, copper within pads and
    # at turns takes off another 12 %.
    assert 0.79 < provenance["resistance"]["low"] < 0.8 and 1.1 < provenance["resistance"]["high"] < 1.1 * 1.12
    assert provenance["fast_resistance"] > 2


@pytest.mark.parametrize("missing", ["inductance", "capacitance"])
def test_a_network_declares_the_range_of_everything_it_holds(missing):
    provenance = {key: value for key, value in ENTRY["provenance"].items() if key != missing}
    with pytest.raises(ValidationError, match=f"a network with {missing} needs the range of its {missing}"):
        Interconnect.model_validate({**ENTRY, "provenance": provenance})


@needs_ngspice
def test_a_run_repeats_doubts_about_the_board():
    doubt = "The GND fill on In1.Cu keeps 0.251 mm to V5, less than the 0.6 mm of its own zone."
    assert doubt in _note(_circuit(OPERATING_POINT, {**ENTRY, "provenance": {**ENTRY["provenance"], "doubts": [doubt]}}))


@needs_ngspice
def test_a_probe_at_a_pad_reads_against_the_ground_unless_it_names_a_return():
    """`at` moves the positive side only. Here the return net itself is held at 3 V."""
    probes = [_volts("plain", "R1"), {**_volts("across", "R1"), "return_net": "RET"}]
    sources = [{"id": "lift", "net": "RET", "kind": "dc", "value": 3.0}, {"id": "s", "net": "OUT", "return_net": "RET", "kind": "dc", "value": 5.0}]
    design = _circuit({"analysis": "op", "probes": probes, "sources": sources, "corners": [{"id": "c"}]}, {**ENTRY, "shunts": []})
    design["components"].append({"ref": "R9", "value": "1k", "pins": {"1": "RET", "2": "GND"}})
    design["simulation_spec"].update(ground="GND")
    design["simulation_spec"]["bindings"]["R9"] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
    traces = _traces(solve(design, {}))
    assert traces["plain"][0] - traces["across"][0] == pytest.approx(3.0, abs=1e-6)
    assert 4 < traces["across"][0] < 5


@needs_ngspice
def test_a_run_never_presents_declared_values_as_those_of_a_board():
    """A run has only the design, so it cannot know whether an entry still describes the layout."""
    design, _, _ = _example("routed-return")
    entry, = design["simulation_spec"]["interconnect"]
    entry["provenance"]["board_sha256"] = "0" * 64
    report = run(design, {})
    assert report["status"] == "simulated"
    note, = (note for note in report["limitations"] if note.startswith("Interconnect feed:"))
    assert "This run did not check the values against a board" in note
    assert "from board" not in note


def test_networks_with_a_common_return_state_that_they_do_not_share_its_drop():
    bench = {"analysis": "op", "probes": PROBES, "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1.0}]}
    design = _circuit(bench)
    design["components"] += [{"ref": ref, "value": "5", "pins": {"1": "AUX", "2": "RET"}} for ref in ("R3", "R4")]
    spec = design["simulation_spec"]
    spec["bindings"].update({ref: {"model": "resistor", "pin_map": {"p": "1", "n": "2"}} for ref in ("R3", "R4")})
    branch = {"id": "b", "start": "x", "end": "y", "resistance_ohm": 0.1}
    second = {**ENTRY, "id": "aux", "net": "AUX", "anchor": "x", "branches": [branch], "couplings": [], "shunts": [],
              "terminals": [{"node": "x", "ref": "R3", "pad": "1"}, {"node": "y", "ref": "R4", "pad": "1"}]}

    def notes():
        info = compile_circuit(design, SimulationSpec.model_validate(spec).model_dump(exclude_none=True)["testbenches"][0], {})
        return [note for note in info["limitations"] if "return through RET" in note]

    assert notes() == []
    spec["interconnect"].append(second)
    note, = notes()
    assert note.startswith("Interconnects feed, aux return through RET.") and "does not reach the others" in note


def test_a_digital_gate_cannot_leave_its_net():
    bench = {"analysis": "tran", "duration_s": 1e-6, "step_s": 1e-8, "probes": PROBES[:1],
             "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1.0}],
             "digital": {"gates": [{"ref": "R2", "kind": "not", "vil": 0.3, "vih": 0.7, "resistance_ohm": 10.0, "delay_s": 1e-8}]}}
    design = _circuit(bench)
    design["simulation_spec"]["bindings"]["R2"] = {"model": "digital", "pin_map": {"a": "1", "out": "2"}}
    report = run(design, {})
    assert report["status"] == "unavailable"
    assert "R2: a digital gate stays on the common node" in report["limitations"][0]


@pytest.mark.parametrize("name", ["plane-feed", "routed-return"])
def test_example_networks_belong_to_their_native_boards(name):
    design, board, stack = _example(name)
    assert Design.model_validate(design).simulation_spec.interconnect
    entry, = design["simulation_spec"]["interconnect"]
    verify(design, entry, board, stack)
    verify(design, entry, board)


def test_a_changed_layout_stack_or_value_no_longer_fits_the_entry(tmp_path):
    design, board, stack = _example("plane-feed")
    entry, = design["simulation_spec"]["interconnect"]
    text = board.read_text()
    same_copper, moved = tmp_path / "same.kicad_pcb", tmp_path / "moved.kicad_pcb"
    same_copper.write_text(text + "\n")
    moved.write_text(text.replace("(start 30 10)", "(start 30 10.1)").replace("(end 30 10)", "(end 30 10.1)"))
    assert moved.read_text() != text
    for path in (same_copper, moved):
        with pytest.raises(ValueError, match="extracted from another board"):
            verify(design, entry, path, stack)
    with pytest.raises(ValueError, match="another stack"):
        verify(design, entry, board, replace(stack, resistivity_ohm_m=1.75e-8))
    edited = copy.deepcopy(entry)
    edited["branches"][0]["inductance_h"] *= 0.99
    with pytest.raises(ValueError, match=r"differs from its board in branches\[0\].inductance_h"):
        verify(design, edited, board, stack)
    with pytest.raises(ValueError, match="extract it again"):
        verify(design, {**entry, "provenance": {**entry["provenance"], "method": "trace-parasitics-0"}}, board, stack)


def _with_provenance(design, **change):
    changed = copy.deepcopy(design)
    entry, = changed["simulation_spec"]["interconnect"]
    entry["provenance"].update(change)
    return changed


def test_a_board_check_names_networks_that_the_board_does_not_give(tmp_path):
    design, board, _ = _example("plane-feed")
    text = board.read_text()
    saved_again, moved = tmp_path / "again.kicad_pcb", tmp_path / "moved.kicad_pcb"
    saved_again.write_text(text.replace("(uuid ", "(uuid  "))
    moved.write_text(text.replace("(start 30 10)", "(start 30 10.1)").replace("(end 30 10)", "(end 30 10.1)"))
    # Only the copper counts: every native save writes a new file.
    assert board_findings(design, board) == board_findings(design, saved_again) == []
    finding, = board_findings(design, moved)
    assert (finding["severity"], finding["code"]) == ("warning", "interconnect_differs")
    assert re.search(r"network of V5 whose values this board does not give: feed differs in branches", finding["message"])
    assert board_findings({"components": []}, board) == []


def test_a_zone_rule_changed_after_the_fill_no_longer_fits_the_entry(tmp_path):
    """The saved fill keeps the 0.2 mm of an earlier rule, or of a board rule that the file does not show."""
    design, board, stack = _example("plane-feed")
    changed = tmp_path / "changed.kicad_pcb"
    changed.write_text(re.sub(r"\(clearance 0\.2\)", "(clearance 0.6)", board.read_text()))
    assert changed.read_text() != board.read_text()
    finding, = board_findings(design, changed)
    assert finding["code"] == "interconnect_differs" and "feed differs in provenance.doubts" in finding["message"]
    entry = interconnect(extract(design, changed, "V5", FEED_PADS, stack, return_net="GND"), "feed")
    doubt, = entry["provenance"]["doubts"]
    assert re.match(r"The GND fill on In1\.Cu keeps 0\.20\d mm to V5, less than the 0\.6 mm of its own zone\. Either a board rule allows "
                    r"this, or the fill is older", doubt)
    design["simulation_spec"]["interconnect"] = [entry]
    assert board_findings(design, changed) == []


@pytest.mark.parametrize("change, reason", [
    ({"stack": None}, "feed does not contain its stack"),
    ({"method": "trace-parasitics-1"}, "feed was extracted by trace-parasitics-1"),
    ({"method": "VNA measurement"}, "made by VNA measurement"),
    ({"stack_sha256": "0" * 64}, "another digest"),
    ({"stack": {"resistivity_ohm_m": 5e-324}}, "on this board: Value error, no board has a resistivity of 4.94066e-324 ohm m."),
])
def test_a_board_check_says_why_a_network_is_not_verified(change, reason):
    design, board, _ = _example("plane-feed")
    entry, = design["simulation_spec"]["interconnect"]
    if change.get("stack"):
        change = {"stack": {**entry["provenance"]["stack"], **change["stack"]}}
    finding, = board_findings(_with_provenance(design, **change), board)
    assert (finding["severity"], finding["code"]) == ("warning", "interconnect_unverified")
    assert finding["message"].startswith("The network of V5 was not verified on this board") and reason in finding["message"]


def test_whatever_happens_to_one_network_the_others_are_still_checked(monkeypatch):
    design, board, _ = _example("plane-feed")
    entry, = design["simulation_spec"]["interconnect"]
    design["simulation_spec"]["interconnect"] = [{**entry, "id": name} for name in ("first", "second", "third")]
    count = iter(range(3))

    def failing(*arguments, **options):
        if next(count) == 1:
            raise MemoryError("no room")
        return extract_from(*arguments, **options)

    monkeypatch.setattr(binding, "extract_from", failing)
    assert list(board_check.comparisons(design, board)) == [
        (0, "confirmed", ""), (1, "unverified", "MemoryError: no room"), (2, "confirmed", "")]


def test_a_board_check_reads_the_board_once(monkeypatch):
    design, board, _ = _example("plane-feed")
    entry, = design["simulation_spec"]["interconnect"]
    design["simulation_spec"]["interconnect"] = [{**entry, "id": name} for name in ("first", "second", "third")]
    made = []
    monkeypatch.setattr(board_check, "Layout", lambda *arguments: made.append(arguments) or Layout(*arguments))
    assert [kind for _, kind, _ in board_check.comparisons(design, board)] == ["confirmed"] * 3
    assert len(made) == 1


def _program(tmp_path, body):
    program = tmp_path / "python"
    program.write_text(f"#!{sys.executable}\n{body}")
    program.chmod(0o755)
    return str(program)


@pytest.mark.parametrize("body, reason", [
    (None, "the comparison could not run"),
    ("import time; time.sleep(60)", "the comparison took longer than 1 s"),
    ("import os; os.abort()", "the comparison stopped with code -6"),
    ("raise ImportError('no geometry library')", "the comparison stopped with code 1: ImportError: no geometry library"),
    ("print('no answer')", "the comparison stopped with code 0: no answer"),
    ("import sys; sys.stdout.write('x' * 2**24)", "the comparison wrote more than 262144 bytes"),
])
def test_a_board_check_that_cannot_finish_warns_and_never_raises(tmp_path, monkeypatch, body, reason):
    design, board, _ = _example("plane-feed")
    # Only the program that never ends needs a short budget. A system that reports crashes takes seconds to end an aborted one.
    monkeypatch.setattr(board_check, "BUDGET_S", 1.0 if "sleep" in str(body) else 30.0)
    monkeypatch.setattr(board_check.sys, "executable", _program(tmp_path, body) if body else "/no/such/python")
    finding, = board_findings(design, board)
    assert finding["code"] == "interconnect_unverified" and reason in finding["message"]


def test_a_board_check_that_ran_out_of_time_says_so_however_long_the_kill_takes(tmp_path, monkeypatch):
    """The reader can notice the end of the process before the thread that ended it goes on."""
    def slow_kill(process, kill=subprocess.Popen.kill):
        kill(process)
        time.sleep(0.2)

    design, board, _ = _example("plane-feed")
    monkeypatch.setattr(board_check, "BUDGET_S", 0.5)
    monkeypatch.setattr(board_check.sys, "executable", _program(tmp_path, "import time; time.sleep(60)"))
    monkeypatch.setattr(subprocess.Popen, "kill", slow_kill)
    finding, = board_findings(design, board)
    assert "the comparison took longer than 0.5 s" in finding["message"]


def test_every_valid_answer_counts_whatever_else_a_board_check_writes(tmp_path, monkeypatch):
    design, board, _ = _example("plane-feed")
    entry, = design["simulation_spec"]["interconnect"]
    design["simulation_spec"]["interconnect"] = [{**entry, "id": name} for name in ("first", "second", "third", "fourth")]
    # More than a pipe holds, before the process has read its question.
    lines = ['[0, "confirmed", ""]', "[" * 200_000, "malformed", '[1, "differs", "changed resistance"]', '{"no": "answer"}', '[2, "fine", ""]', '[3, "confirmed", ""']
    monkeypatch.setattr(board_check.sys, "executable", _program(tmp_path, f"import os; os.write(1, {chr(10).join(lines)!r}.encode()); os.abort()"))
    second, third, fourth = board_findings(design, board)
    assert second["code"] == "interconnect_differs" and "changed resistance" in second["message"]
    assert all("stopped with code -6" in finding["message"] for finding in (third, fourth))


def test_a_board_check_ends_itself_when_nobody_waits_any_more():
    """Its own alarm works in every state, also inside the geometry library."""
    code = ("import time; from tracecad.sim.parasitics import board_check; board_check.BUDGET_S = 0.0; "
            "board_check.comparisons = lambda *arguments: time.sleep(60); board_check._main()")
    ended = subprocess.run([sys.executable, "-c", code, "board"], input=b"{}", capture_output=True, timeout=20, check=False)
    assert ended.returncode == -signal.SIGALRM


def test_a_board_check_passes_no_secrets_on(tmp_path, monkeypatch):
    design, board, _ = _example("plane-feed")
    monkeypatch.setenv("TRACE_SECRET", "hidden")
    monkeypatch.setattr(board_check.sys, "executable", _program(tmp_path, "import os; raise ValueError(sorted(os.environ))"))
    finding, = board_findings(design, board)
    assert "ValueError" in finding["message"] and "TRACE_SECRET" not in finding["message"]


def test_extraction_of_the_same_copper_ignores_file_formatting(tmp_path):
    design, board, stack = _example("plane-feed")
    pins = [("J1", "1"), ("J2", "1"), ("C1", "1")]
    copied = tmp_path / "copied.kicad_pcb"
    copied.write_text(" ".join(board.read_text().split()))
    first, second = (extract(design, path, "V5", pins, stack, return_net="GND") for path in (board, copied))
    assert first.board_sha256 != second.board_sha256
    assert first.inductance_h == second.inductance_h and first.resistance_ohm == second.resistance_ohm


def test_a_package_run_says_that_extracted_copper_is_calculated():
    design, _, _ = _example("plane-feed")
    report = qualification.qualify(design, "a" * 32)
    assert not report["passed"]
    assert any("calculated from the layout, not measured" in blocker for blocker in report["blockers"])


class SeriesStep:
    """Capacitor voltage after a supply step through a resistance and an inductance with loss across it."""

    def __init__(self, volts, ohm, henry, farad, damping_ohm):
        total = henry * farad * (ohm + damping_ohm)
        self.volts, self.decay = volts, (ohm * damping_ohm * farad + henry) / (2 * total)
        self.ringing = math.sqrt(damping_ohm / total - self.decay**2)
        self.lag = (self.decay - 1 / (farad * (ohm + damping_ohm))) / self.ringing

    def voltage(self, time):
        phase = self.ringing * np.maximum(time, 0)
        return self.volts * (1 - np.exp(-self.decay * np.maximum(time, 0)) * (np.cos(phase) + self.lag * np.sin(phase)))

    @property
    def peak(self):
        return self.voltage(np.linspace(0, 2 * math.pi / self.ringing, 20001)).max()


def _without_network(design):
    """The same circuit on ideal nets."""
    ideal = copy.deepcopy(design)
    del ideal["simulation_spec"]["interconnect"]
    for bench in ideal["simulation_spec"]["testbenches"]:
        bench["corners"] = [corner for corner in bench["corners"] if "interconnect_scale" not in corner]
    return ideal


def _bench(design, name):
    return next(bench for bench in design["simulation_spec"]["testbenches"] if bench["id"] == name)


@needs_ngspice
def test_step_rings_like_the_closed_form_and_converges_with_the_time_step():
    design, _, _ = _example("routed-return")
    branch = design["simulation_spec"]["interconnect"][0]["branches"][0]
    expected = SeriesStep(5.0, branch["resistance_ohm"] + 0.05, branch["inductance_h"], 1e-6, branch["damping_ohm"])
    errors = []
    for step in (2e-8, 1e-8, 5e-9):
        _bench(design, "step")["step_s"] = step
        solution = solve(design, {"bench": "step", "corner": "nominal"})
        time, voltage = np.array(solution.wave["x"]), _traces(solution)["capacitor"]
        settled = time > 2e-9
        # The supply rises linearly for 1 ns, which delays the response by half of that.
        errors.append(np.max(np.abs(voltage - expected.voltage(time - 0.5e-9))[settled]))
        assert voltage.max() == pytest.approx(expected.peak, abs=3e-3)
    assert errors[0] > 3 * errors[1] > 9 * errors[2]
    assert errors[2] < 5e-4
    ideal = _traces(solve(_without_network(design), {"bench": "step", "corner": "nominal"}))["capacitor"]
    assert ideal.max() < 5.001 < expected.peak - 1


DEMAND = ((5e-7, 0.1), (5.5e-7, 1.1), (2.55e-6, 1.1), (2.6e-6, 0.1))


@needs_ngspice
def test_load_step_at_the_far_pad_matches_an_independent_integration():
    design, _, _ = _example("plane-feed")
    entry, = design["simulation_spec"]["interconnect"]
    reference = Circuit()
    reference.source("anchor", ramps((0, 5.0)), 0.02)
    reference.network(entry)
    reference.capacitor("C1-1", "0", 1e-5)
    reference.demand("J2-1", ramps(*DEMAND))
    times, expected = reference.run(4e-6, 1e-10, settled=True)
    corners = np.array([time for time, _ in DEMAND])
    errors = []
    for step in (2e-9, 1e-9, 5e-10):
        _bench(design, "load-step")["step_s"] = step
        solution = solve(design, {"bench": "load-step", "corner": "nominal"})
        time, traces = np.array(solution.wave["x"]), _traces(solution)
        # The pad voltage jumps at the corners of the ramps, where both solutions depend on their sampling.
        apart = np.all((time[:, None] < corners) | (time[:, None] > corners + 3e-9), axis=1)
        errors.append(max(np.max(np.abs(traces[name] - np.interp(time, times, expected[node]))[apart])
                          for name, node in (("input", "anchor"), ("decoupler", "C1-1"), ("load", "J2-1"))))
        assert traces["load"].min() == pytest.approx(expected["J2-1"].min(), abs=5e-4)
    assert errors[0] > 5 * errors[1] > 25 * errors[2]
    assert errors[2] < 2e-4
    ideal = _traces(solve(_without_network(design), {"bench": "load-step", "corner": "nominal"}))["load"].min()
    # The copper alone costs the load several times the drop of an ideal net.
    assert 5 - expected["J2-1"].min() > 5 * (5 - ideal) > 0


@needs_ngspice
def test_loss_keeps_the_network_from_ringing_far_above_its_declared_band():
    design, _, _ = _example("plane-feed")
    lowest = []
    for damped in (True, False):
        solution = solve(design, {"bench": "load-step", "corner": "nominal"})
        time, load = np.array(solution.wave["x"]), _traces(solution)["load"]
        lowest.append(load[(time > 6e-7) & (time < 9e-7)].min())
        if damped:
            for branch in design["simulation_spec"]["interconnect"][0]["branches"]:
                del branch["damping_ohm"]
    # Pad capacitance and feed inductance resonate near 1 GHz. No solver step for a 10 MHz network resolves that.
    assert lowest[1] < lowest[0] - 0.05


@needs_ngspice
def test_hot_plug_reaches_the_far_pad_through_the_feed():
    design, _, _ = _example("plane-feed")
    entry, = design["simulation_spec"]["interconnect"]
    reference = Circuit()
    reference.source("anchor", ramps((0, 5.0)), 0.035, 5e-7)
    reference.network(entry)
    reference.capacitor("C1-1", "0", 1e-5)
    reference.resistor("J2-1", "0", 50.0)
    _, expected = reference.run(5.9e-5, 1e-9)
    for step in (2e-8, 1e-8):
        _bench(design, "hot-plug")["step_s"] = step
        traces = _traces(solve(design, {"bench": "hot-plug", "corner": "nominal"}))
        for name, node in (("input", "anchor"), ("decoupler", "C1-1"), ("load", "J2-1")):
            assert traces[name].max() == pytest.approx(expected[node].max(), rel=1e-3)
        assert -traces["supply-current"].min() == pytest.approx(expected["supply(anchor)"].max(), rel=1e-3)
    ideal = _traces(solve(_without_network(design), {"bench": "hot-plug", "corner": "nominal"}))
    # The feed's resistance damps the ring between the cable and the capacitor behind it.
    assert expected["J2-1"].max() < ideal["load"].max() - 1
    assert expected["supply(anchor)"].max() < 0.95 * -ideal["supply-current"].min()


@needs_ngspice
def test_branches_reach_their_extracted_resistance_at_the_highest_frequency():
    design, board, stack = _example("plane-feed")
    entry, = design["simulation_spec"]["interconnect"]
    result = extract(design, board, "V5", [("J1", "1"), ("J2", "1"), ("C1", "1")], stack, return_net="GND")
    for load, other in ((0, 1), (1, 0)):
        omega = 2 * math.pi * result.highest_hz
        inductance = np.array(result.inductance_h)
        loss = np.diag([branch["damping_ohm"] for branch in entry["branches"]])
        impedance = np.array(result.resistance_ohm) + np.linalg.inv(np.linalg.inv(1j * omega * inductance) + np.linalg.inv(loss))
        assert impedance[load, load].real == pytest.approx(result.fast_resistance_ohm[load][load], rel=0.02)
        assert impedance[load, load].imag == pytest.approx(omega * inductance[load, load], rel=0.005, abs=0)


@needs_ngspice
@pytest.mark.parametrize("name", ["plane-feed", "routed-return"])
def test_examples_run_through_the_command_line(tmp_path, name):
    environment = {"TRACE_HOME": str(tmp_path / "home"), "PATH": str(Path(shutil.which("ngspice")).parent) + ":/usr/bin:/bin"}
    design, _, _ = _example(name)
    bench = design["simulation_spec"]["testbenches"][0]

    def tracecad(*arguments):
        return subprocess.run([sys.executable, "-c", "from tracecad.cli import main; main()", *arguments], env=environment,
                              capture_output=True, text=True, check=True, cwd=EXAMPLES.parents[1]).stdout

    tracecad("import", str(EXAMPLES / name / "design.json"))
    report = json.loads(tracecad("lab", name, "--settings", json.dumps({"bench": bench["id"], "corner": "nominal"})))
    assert report["status"] == "simulated"
    assert [check["status"] for check in report["checks"]] == ["pass"] * len(bench["assertions"])
    assert any(note.startswith("Interconnect feed:") for note in report["limitations"])


def test_a_resistive_entry_keeps_only_resistance_and_still_belongs_to_its_board():
    design, board, stack = _example("plane-feed")
    result = extract(design, board, "V5", [("J1", "1"), ("J2", "1"), ("C1", "1")], stack, return_net="GND")
    entry = interconnect(result, "feed", resistive=True)
    assert [set(branch) for branch in entry["branches"]] == [{"id", "start", "end", "resistance_ohm"}] * 2
    assert entry["shunts"] == [] and set(entry["couplings"][0]) == {"first", "second", "resistance_ohm"}
    verify(design, entry, board, stack)
    del entry["couplings"][0]["resistance_ohm"]
    with pytest.raises(ValueError, match="a coupling needs a resistance or an inductance"):
        verify(design, entry, board, stack)


def test_binding_names_terminals_by_pad():
    design, board, stack = _example("plane-feed")
    result = extract(design, board, "V5", [("J1", "1"), ("J2", "1"), ("C1", "1")], stack, return_net="GND")
    entry = interconnect(result, "feed")
    assert [branch["id"] for branch in entry["branches"]] == ["J2-1", "C1-1"]
    assert [terminal["node"] for terminal in entry["terminals"]] == ["anchor", "J2-1", "C1-1"]
    assert entry.keys() == design["simulation_spec"]["interconnect"][0].keys()
    verify(design, entry, board, stack)
