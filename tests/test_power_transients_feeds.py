"""Whatever defines the voltage of a net at time zero is accepted by a start from declared voltages, and nothing else.

Such a start refuses a net that only an opened coil connects to a supply. It must not refuse one that anything else
feeds. Each case here leads to a net with 1 uF and 2 kohm. A settled run without a coil shows the voltage that the
elements define there. With 10 uH to a declared net it has to start at the same voltage.

The kinds come from the library and from the contracts, so a new one cannot be forgotten. What feeds what comes from the
solver, in both directions: nothing it shows may be missing in the table of the devices, and no entry may be idle.
"""

from dataclasses import replace
from functools import cache
from itertools import product
from random import Random
from typing import get_args

import pytest
from power_transients_reference import circuit, part, run, unknown_charge, voltage

from tracecad.sim import models
from tracecad.sim.compiler import resolve_elements
from tracecad.sim.compiler.start import DeclaredStart
from tracecad.sim.connectivity import graph
from tracecad.sim.contracts import LoadCurrent, PadState, SimulationSpec, Source
from tracecad.sim.devices import _START_FACTS, DEVICES, start_facts

RAIL_V = 5.0
RAILS = [{"id": net.lower(), "net": net, "kind": "dc", "value": volts} for net, volts in (("P12", 12.0), ("P5", RAIL_V), ("N5", -RAIL_V), ("N3", -3.0))]
FED_V = 2e-5 * RAIL_V  # A net at less than this from ground is not fed: its resistor holds it there.
KINDS = [kind for kind in (*models._BUILTINS, *DEVICES) if len(models.inspect(kind)["terminals"]) > 1]
# A chip draws from its supply pins. They feed no net, and no other pin lies below the lowest of them.
SUPPLY_PINS, LOWEST_PINS = {"in", "in1", "in2", "vin", "vdd", "vp", "vn", "gnd", "vss"}, {"vn", "gnd", "vss"}
TIED = {"mr": "vdd", "pgnd": "gnd", "ep": "vss"}  # Pins that belong to the net of another one.
CELLS = 12  # Combinations of rails for each terminal that may feed a net, besides those with a single supply.
MAX_EXHAUSTIVE = 100_000


def _starts(design: dict) -> DeclaredStart:
    """The start of the only bench, without a solver."""
    spec = SimulationSpec.model_validate(design["simulation_spec"]).model_dump(exclude_none=True)
    bench, corner = spec["testbenches"][0], {"id": "nominal"}
    return DeclaredStart(resolve_elements(design, corner), bench, corner, graph(design)["nodes"])


def _bench(parts: dict, nets: list[str], declared: dict | None, **bench) -> dict:
    """The parts with a storage capacitor at each of these nets, and with a coil there if voltages are declared."""
    for net in nets:
        parts |= {f"C{net}": part("capacitor", "1uF", p=net, n="GND"), f"R{net}": part("resistor", "2k", p=net, n="GND")}
        if declared:
            parts.setdefault(f"L{net}", part("inductor", "10uH", p=net, n="OUT"))
    if declared:
        parts |= {"COUT": part("capacitor", "1uF", p="OUT", n="GND")}
        bench |= {"initial_v": declared}
    parts |= {f"R{rail['net']}": part("resistor", "1k", p=rail["net"], n="GND") for rail in RAILS}
    bench["sources"] = RAILS + bench.get("sources", [])
    return circuit(parts, {"duration_s": 1e-9, "step_s": 1e-9, "probes": [voltage(net) for net in nets], **bench})


def _at_time_zero(design: dict) -> dict[str, float]:
    traces = run(design).traces
    return {probe["id"]: traces[probe["id"]][0] for probe in design["simulation_spec"]["testbenches"][0]["probes"]}


# --- Every kind of part ---

def _surroundings(kind: str) -> list[tuple[str, dict[str, str]]]:
    """Terminals that may feed a net, each with combinations of rails for the others."""
    if kind == "tps63802":
        # The two bridge pins and FB need the inductor and divider, not arbitrary rails.
        return [(output, {"vin": "P5", "en": en, "mode": mode})
                for output in ("vout", "pg") for en, mode in product(("P5", "GND"), repeat=2)]
    terminals, chosen = models.inspect(kind)["terminals"], []

    def classify(rails, others, output):
        around, supplies = dict(zip(others, rails, strict=True)), [rail for rail in rails if rail not in ("GND", "OPEN")]
        lowest = [rail for terminal, rail in around.items() if terminal in LOWEST_PINS]
        if supplies and all(rail == min(rails, key=("N5", "N3", "GND", "P5", "P12").index) for rail in lowest):
            return (output, around), len(supplies) == 1 and len(set(rails)) <= 2
        return None, False

    for output in (terminal for terminal in terminals if terminal not in SUPPLY_PINS | set(TIED)):
        others = [terminal for terminal in terminals if terminal != output and terminal not in TIED]
        # A chip gets 5 V, or 2 V, above a lowest pin that lies at ground or at -5 V. A converter starts with 12 V.
        levels = [("GND", "P12" if "sw" in terminals else "P5"), ("N5", "N3", "GND")] if LOWEST_PINS & set(others) else [("N5", "GND", "P5", "OPEN")]
        for level in levels:
            alone, more = [], []

            if len(level) ** len(others) <= MAX_EXHAUSTIVE:
                for rails in product(level, repeat=len(others)):
                    case, single = classify(rails, others, output)
                    if case:
                        (alone if single else more).append(case)
                more = Random(1).sample(more, min(CELLS, len(more)))
            else:
                for index in range(len(others)):
                    for supply in (rail for rail in level if rail not in ("GND", "OPEN")):
                        for base in (rail for rail in level if rail in ("GND", "OPEN")):
                            rails = tuple(supply if i == index else base for i in range(len(others)))
                            case, single = classify(rails, others, output)
                            if case and single:
                                alone.append(case)
                rng, seen = Random(1), set()
                for _ in range(CELLS * 1000):
                    rails = tuple(rng.choice(level) for _ in others)
                    case, single = classify(rails, others, output)
                    if case and not single and rails not in seen:
                        more.append(case)
                        seen.add(rails)
                        if len(more) == CELLS:
                            break
            chosen += alone + more
    if kind == "bq24074":
        # With VSS below the load's ground the open-drain CHG sink is visible while charging.
        low = {"vss", "bat", "bat2", "ce", "en1", "en2"}
        chosen.append(("chg", {pin: "N5" if pin in low else "GND" for pin in terminals if pin not in TIED and pin != "chg"}))
    return chosen


def _cell(kind: str, output: str, around: dict[str, str], net: str) -> tuple[dict, dict]:
    """The part with its output at the net. A converter comes with its coil and output, whose voltage a start has to declare."""
    if kind == "tps63802":
        out = net if output == "vout" else f"V{net}"
        pg = net if output == "pg" else f"PG{net}"
        left, right, fb = f"LEFT{net}", f"RIGHT{net}", f"FB{net}"
        return {
            f"U{net}": part(kind, **around, vout=out, pg=pg, l1=left, l2=right, fb=fb, gnd="GND", agnd="GND"),
            f"Lcoil{net}": part("inductor", "0.47uH", p=left, n=right),
            f"Rtop{net}": part("resistor", "295k", p=out, n=fb),
            f"Rbottom{net}": part("resistor", "50k", p=fb, n="GND"),
            f"Rpg{net}": part("resistor", "100k", p=pg, n=out),
            f"Cload{net}": part("capacitor", "22uF", p=out, n="GND"),
        }, {out: 0.0}
    nets, parts = {output: net}, {}
    for terminal, rail in around.items():
        # No junction or output of a chip sits on an ideal rail.
        direct = terminal in SUPPLY_PINS or rail == "GND" and not LOWEST_PINS & set(around)
        nets[terminal] = rail if direct else f"{terminal.upper()}{net}"
        if rail == "OPEN":
            parts[f"R{terminal.upper()}{net}"] = part("resistor", "1meg", p="GND", n=nets[terminal])
        elif not direct:
            parts[f"R{terminal.upper()}{net}"] = part("resistor", "100", p=rail, n=nets[terminal])
    nets |= {terminal: nets[other] for terminal, other in TIED.items() if terminal in models.inspect(kind)["terminals"]}
    value = {"resistor": "100", "capacitor": "1uF", "inductor": "10uH"}.get(kind, "")
    if "sw" not in nets:
        return parts | {f"U{net}": part(kind, value, **nets)}, {}
    nets["sw"] = net if output == "sw" else f"SW{net}"
    parts |= {f"L{nets['sw']}": part("inductor", "10uH", p=nets["sw"], n=f"V{net}"), f"CV{net}": part("capacitor", "47uF", p=f"V{net}", n="GND"),
              f"RV{net}": part("resistor", "1k", p=f"V{net}", n="GND")}
    return parts | {f"U{net}": part(kind, value, **nets)}, {f"V{net}": 0.0}


def _voltages(cells: dict[str, tuple[dict, dict]], *, coil: bool) -> dict[str, float]:
    """The voltage of the net of each cell. Cells that do not solve together are solved in halves, and left out alone."""
    parts = {ref: item for own, _ in cells.values() for ref, item in own.items()}
    declared = {"OUT": 1.0} | {net: volts for _, own in cells.values() for net, volts in own.items()}
    try:
        return _at_time_zero(_bench(parts, list(cells), declared if coil else None)) if cells else {}
    except ValueError:
        halves = list(cells.items())
        middle = len(halves) // 2
        return _voltages(dict(halves[:middle]), coil=coil) | _voltages(dict(halves[middle:]), coil=coil) if middle else {}


def _refusal(net: str, cell: tuple[dict, dict]) -> str:
    """Why this cell cannot start from declared voltages, or nothing if it can."""
    parts, declared = cell
    try:
        _starts(_bench(dict(parts), [net], {"OUT": 1.0, **declared}))
    except ValueError as refusal:
        return str(refusal)
    return ""


@cache
def _settled_cells(kind: str) -> tuple[dict, dict, dict]:
    """The cases of a kind, their cells, and the voltages that the solver finds without a coil."""
    cases = {f"A{number}": case for number, case in enumerate(_surroundings(kind))}
    cells = {net: _cell(kind, *case, net) for net, case in cases.items()}
    if kind == "bq24074":
        # Isolate IN → OUT: disable charging and clamp BAT so IN → BAT → OUT cannot mask it.
        pins = dict.fromkeys(models.inspect(kind)["terminals"], "GND")
        pins.update({"in": "P5", "ce": "P5", "out": "SYS", "out2": "SYS"})
        cases["SYS"] = ("out", pins)
        cells["SYS"] = ({"UIN": part(kind, **pins), "RLOAD": part("resistor", "30", p="SYS", n="GND")}, {})
    return cases, cells, _voltages(cells, coil=False)


@pytest.mark.parametrize("kind", KINDS)
def test_a_net_that_a_part_feeds_starts_as_if_no_coil_were_there(kind):
    cases, cells, settled = _settled_cells(kind)
    assert len(settled) > 0.8 * len(cells)
    accepted = {}
    for net, volts in settled.items():
        refusal = _refusal(net, cells[net])
        if not refusal:
            accepted[net] = cells[net]
        # A coil passes nothing on before its current has built up.
        assert not refusal or abs(volts) < FED_V or kind == "inductor", (cases[net], volts, refusal)
    started = _voltages(accepted, coil=True)
    assert set(started) == set(accepted)
    # Converter outputs and switch pins can start cold instead of at their settled values.
    comparable = {net for net in started if cases[net][0] != "sw"
                  and not (kind == "tps63802" and cases[net][0] in ("vout", "pg"))}
    if kind == "tps63802":
        assert started == pytest.approx(dict.fromkeys(started, 0.0), abs=0.01)
    assert {net: started[net] for net in comparable} == pytest.approx({net: settled[net] for net in comparable}, rel=0.01, abs=0.01)


@pytest.mark.parametrize(("kind", "way"), [(kind, way) for kind in KINDS for way in start_facts(kind).feeds])
def test_the_solver_shows_every_way_that_the_table_claims(kind, way, monkeypatch):
    """Without the entry, a net that the solver shows as fed is refused. An entry that nothing needs is wrong."""
    facts, (_, cells, settled) = start_facts(kind), _settled_cells(kind)
    accepted = {net for net, volts in settled.items() if abs(volts) > FED_V and not _refusal(net, cells[net])}
    monkeypatch.setitem(_START_FACTS, kind, replace(facts, feeds=tuple(other for other in facts.feeds if other != way)))
    refusals = {net: _refusal(net, cells[net]) for net in accepted}
    assert any(f"C{net} ({net} to GND)" in reason and "at time zero is not known" in reason
               for net, reason in refusals.items()), refusals


@pytest.mark.parametrize(("kind", "terminal"), [(kind, terminal) for kind in KINDS for terminal in start_facts(kind).rests])
def test_a_part_holds_what_it_states_to_rest(kind, terminal):
    """Nothing but the part and an opened coil touches the pin. It starts near ground, and a small current hardly moves it."""
    around = {other: "GND" for other in models.inspect(kind)["terminals"] if other != terminal and other not in TIED} | {"vin": "P12", "en": "P12"}
    parts, declared = _cell(kind, terminal, around, "REST")
    amps = 1e-9 if kind in ("lmr36510a", "buck_averaged") else 1e-6  # The averaged converters bleed their pin through 100 Mohm.
    push = {"net": "P5", "return_net": "REST", "current": {"kind": "dc", "value": amps, "knee_v": 1.0}}
    starts = []
    for loads in ([], [push]):
        bench = _bench(dict(parts), ["REST"], {"OUT": 1.0, **declared}, loads=loads)
        bench["components"] = [item for item in bench["components"] if item["ref"] != "RREST"]
        del bench["simulation_spec"]["bindings"]["RREST"]
        starts.append(run(bench).traces["REST"][0])
    assert starts == pytest.approx([0.0, 0.1], abs=0.02)


@pytest.mark.parametrize("pin", ["chg", "pgood"])
def test_charger_status_needs_a_standing_input(pin):
    rails = {name: "GND" for name in models.inspect("bq24074")["terminals"] if name not in TIED and name != pin}
    rails.update({"vss": "N5", "in": "BEHIND"})
    parts, declared = _cell("bq24074", pin, rails, "FLAG")
    parts["L1"] = part("inductor", "10uH", p="BEHIND", n="P5")
    assert "CFLAG (FLAG to GND)" in _refusal("FLAG", (parts, declared))


def test_charger_output_alone_cannot_charge_the_cell():
    around = {pin: "GND" for pin in models.inspect("bq24074")["terminals"] if pin not in TIED and pin != "bat"}
    around.update(out="P5", out2="P5")
    cell = _cell("bq24074", "bat", around, "CELL")
    assert abs(_voltages({"CELL": cell}, coil=False)["CELL"]) < FED_V
    assert "CCELL (CELL to GND)" in _refusal("CELL", cell)


def test_a_chip_does_not_feed_its_own_ground_pin():
    """An analog ground behind a ferrite. The regulator would pull it to -3.3 V, because its output is held at 0 V."""
    parts = {"U1": part("regulator", **{"in": "P5", "gnd": "AGND", "out": "OUT"}), "L1": part("inductor", "10uH", p="AGND", n="GND"),
             "C1": part("capacitor", "1uF", p="AGND", n="GND"), "C2": part("capacitor", "1uF", p="OUT", n="AGND"), "R1": part("resistor", "100", p="OUT", n="GND")}
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "sources": RAILS[1:2], "probes": [voltage("AGND")]}
    with pytest.raises(ValueError, match=unknown_charge("AGND")):
        _starts(circuit(parts, bench | {"initial_v": {"OUT": 0.0}}))
    _starts(circuit(parts, bench | {"initial_v": {"OUT": 0.0, "AGND": 0.0}}))


def test_a_supply_pin_that_a_resistor_ties_to_ground_stands():
    parts = {"U1": part("regulator", **{"in": "P5", "gnd": "REF", "out": "AUX"}), "R1": part("resistor", "10", p="REF", n="GND")}
    settled = _at_time_zero(_bench(dict(parts), ["AUX"], None))["AUX"]
    assert settled == pytest.approx(3.3 * 2000 / 2010, rel=1e-6)
    assert _at_time_zero(_bench(dict(parts), ["AUX"], {"OUT": 1.0}))["AUX"] == pytest.approx(settled, rel=1e-6)
    # Behind a coil it does not, and neither does the output then.
    parts["R1"] = part("inductor", "10uH", p="REF", n="GND")
    with pytest.raises(ValueError, match=unknown_charge("AUX")):
        _starts(_bench(parts, ["AUX"], {"OUT": 1.0}))


@pytest.mark.parametrize(("kind", "supplies", "output"), [(kind, *way) for kind in KINDS for way in start_facts(kind).feeds])
def test_a_part_feeds_nothing_while_one_of_its_supplies_hangs_on_an_opened_coil(kind, supplies, output):
    """The part stands on its rails, or one of them reaches it only through a coil."""
    around = {terminal: "GND" for terminal in models.inspect(kind)["terminals"] if terminal != output and terminal not in TIED}
    around |= dict(zip(supplies, ("P5", "N5"), strict=False))
    parts, declared = _cell(kind, output, around, "AUX")
    _starts(_bench(dict(parts), ["AUX"], {"OUT": 1.0, **declared}))
    for supply in supplies:
        parts, declared = _cell(kind, output, around | {supply: "BEHIND"}, "AUX")
        parts |= {"L1": part("inductor", "10uH", p=around[supply], n="BEHIND")}
        with pytest.raises(ValueError, match=unknown_charge("AUX")):
            _starts(_bench(parts, ["AUX"], {"OUT": 1.0, **declared}))


@pytest.mark.parametrize("kind", KINDS)
def test_the_table_of_the_devices_knows_every_part_and_only_real_terminals(kind):
    facts, manifest = start_facts(kind), models.inspect(kind)
    terminals, faults = set(manifest["terminals"]), set(manifest.get("faults", ()))
    assert kind in _START_FACTS or len(terminals) == 2, "State in StartFacts what the part feeds."
    assert set(facts.rests) <= terminals
    assert {terminal for supplies, output in facts.feeds for terminal in (*supplies, output)} | {t for side in facts.sides for t in side} <= terminals
    assert set(facts.opened) | set(facts.shorted) <= faults
    assert all(place < len(facts.sides) for place in (*facts.opened.values(), *facts.shorted.values()))


# --- Every kind of source, load and pin ---

SHAPES = {"dc": {"value": 3.0}, "pulse": {"value": 4.0, "low": 3.0, "delay_s": 1.0, "width_s": 1.0, "period_s": 9.0},
          "sine": {"value": 3.0, "amplitude": 1.0, "frequency_hz": 50.0}, "pwl": {"value": 0.0, "points": [[0.0, 3.0], [1.0, 4.0]]},
          "current": {"value": 3e-3}}
CONTACT = {"closed_ohm": 0.01, "open_ohm": 1e9, "transition_s": 1e-6}
LEADS = {"ideal": {}, "resistance": {"resistance_ohm": 5.0}, "damped-lead": {"inductance_h": 1e-6, "damping_ohm": 5.0},
         "closed-contact": {"contact": {**CONTACT, "closed_s": [[0.0, 1.0]]}}, "open-contact": {"contact": {**CONTACT, "closed_s": [[1.0, 2.0]]}},
         "lead": {"inductance_h": 1e-6}, "lead-behind-contact": {"inductance_h": 1e-6, "contact": {**CONTACT, "closed_s": [[0.0, 1.0]]}}}


@pytest.mark.parametrize("stacked", [False, True])
@pytest.mark.parametrize(("kind", "lead"), [(kind, lead) for kind in get_args(Source.model_fields["kind"].annotation) for lead in LEADS
                                            if kind != "current" or lead == "ideal"])  # A current source has no lead.
def test_a_net_that_a_source_feeds_starts_as_if_no_coil_were_there(kind, lead, stacked):
    # A current flows through its source from net to return_net.
    ends = {"net": "GND", "return_net": "AUX"} if kind == "current" else {"net": "AUX"}
    if stacked:
        ends = {**ends, "net" if kind == "current" else "return_net": "BASE"}
    source = {"id": "s", "kind": kind, **ends, **SHAPES[kind], **LEADS[lead]}
    # Only the damping resistor of a lead conducts at time zero.
    settled_source = {"id": "s", "kind": kind, **ends, **SHAPES[kind], **LEADS["resistance" if lead == "damped-lead" else lead]}
    parts = {"RB": part("resistor", "100", p="BASE", n="GND")}
    settled = _at_time_zero(_bench(dict(parts), ["AUX"], None, sources=[settled_source]))["AUX"]
    started = _bench(dict(parts), ["AUX"], {"OUT": 1.0}, sources=[source])
    if lead.startswith("lead"):
        # The lead is a coil as well: its current has yet to build up.
        with pytest.raises(ValueError, match=unknown_charge("AUX")):
            _starts(started)
        return
    assert abs(settled) > (FED_V if lead != "open-contact" else 1e-7)
    assert _at_time_zero(started)["AUX"] == pytest.approx(settled, rel=1e-3, abs=1e-5)


DEMANDS = {"dc": {"value": 2e-4}, "pulse": {"value": 4e-4, "low": 2e-4, "delay_s": 1.0, "rise_s": 1e-6, "fall_s": 1e-6, "width_s": 1.0, "period_s": 9.0},
           "pwl": {"value": 0.0, "points": [[0.0, 2e-4], [1.0, 3e-4]]}}


@pytest.mark.parametrize("load", [{"resistance_ohm": 500.0}, *(
    {"current": {"kind": kind, "knee_v": 0.5, **DEMANDS[kind], **power}}
    for kind in get_args(LoadCurrent.model_fields["kind"].annotation) for power in ({}, {"power_v": RAIL_V}))])
@pytest.mark.parametrize("ends", [{"net": "P5", "return_net": "AUX"}, {"net": "AUX", "return_net": "N5"}])
def test_a_net_that_a_load_pulls_to_a_supply_starts_as_if_no_coil_were_there(ends, load):
    settled = _at_time_zero(_bench({}, ["AUX"], None, loads=[ends | load]))["AUX"]
    assert abs(settled) > 0.15
    assert _at_time_zero(_bench({}, ["AUX"], {"OUT": 1.0}, loads=[ends | load]))["AUX"] == pytest.approx(settled, rel=1e-3)


@pytest.mark.parametrize("low", ["GND", "N5"])
@pytest.mark.parametrize("level", get_args(PadState.model_fields["level"].annotation))
def test_a_pin_defines_its_net_while_it_drives(level, low):
    pin = {"id": "pin", "net": "AUX", "supply_net": "P5", "return_net": low, "high_ohm": 25.0, "low_ohm": 25.0, "edge_s": 1e-9,
           "states": [{"time_s": 0.0, "level": level}]}
    declared = _bench({}, ["AUX"], {"OUT": 1.0}, pads=[pin])
    if level == "Z":
        with pytest.raises(ValueError, match=unknown_charge("AUX")):
            _starts(declared)
        return
    settled = _at_time_zero(_bench({}, ["AUX"], None, pads=[pin]))["AUX"]
    assert settled == pytest.approx({"1": RAIL_V, "0": -RAIL_V if low == "N5" else 0.0}[level] * 2000 / 2025, abs=1e-6)
    assert _at_time_zero(declared)["AUX"] == pytest.approx(settled, abs=1e-6)


@pytest.mark.parametrize(("level", "behind", "refused"), [("1", "VDD", ("AUX", "VDD")), ("0", "VDD", ("VDD",)),
                                                          ("0", "VSS", ("AUX", "VSS")), ("1", "VSS", ("VSS",))])
def test_a_pin_passes_on_only_a_rail_that_stands(level, behind, refused):
    """One rail of the pin hangs on a coil, the other one on a resistor. It needs the one that it drives to."""
    pin = {"id": "pin", "net": "AUX", "supply_net": "VDD", "return_net": "VSS", "high_ohm": 25.0, "low_ohm": 25.0, "edge_s": 1e-9,
           "states": [{"time_s": 0.0, "level": level}]}
    source = {"VDD": "P5", "VSS": "GND"}
    parts = {f"R{rail}": part("resistor", "10", p=source[rail], n=rail) for rail in source if rail != behind}
    parts |= {"C1": part("capacitor", "1uF", p=behind, n="GND")}
    coil = {"L1": part("inductor", "10uH", p=source[behind], n=behind)}
    with pytest.raises(ValueError, match=unknown_charge(*refused)):
        _starts(_bench(parts | coil, ["AUX"], {"OUT": 1.0}, pads=[pin]))
    _starts(_bench(parts | {"L1": part("resistor", "10", p=source[behind], n=behind)}, ["AUX"], {"OUT": 1.0}, pads=[pin]))


def test_a_pin_that_drives_high_feeds_its_rail_from_a_net_that_stands():
    pin = {"id": "pin", "net": "SIGNAL", "supply_net": "AUX", "high_ohm": 25.0, "low_ohm": 25.0, "edge_s": 1e-9, "states": [{"time_s": 0.0, "level": "1"}]}
    parts = {"R1": part("resistor", "10", p="P5", n="SIGNAL")}
    settled = _at_time_zero(_bench(dict(parts), ["AUX"], None, pads=[pin]))["AUX"]
    assert settled == pytest.approx(RAIL_V * 2000 / 2035, rel=1e-6)
    assert _at_time_zero(_bench(dict(parts), ["AUX"], {"OUT": 1.0}, pads=[pin]))["AUX"] == pytest.approx(settled, rel=1e-6)


# --- Imported models ---

@pytest.fixture
def imported(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_MODEL_DIR", str(tmp_path))

    def imported_part(spice: str, **nets: str) -> dict:
        manifest = models.import_model({"mpn": "X", "manufacturer": "maker", "footprint": "X:Y", "source": "local", "license": "MIT",
                                        "version": "1", "spice": spice})
        return part(manifest["id"], **nets)

    return imported_part


# One element of each sort that an imported model may contain, and the same part on the board.
INSIDE = {"resistor": "R1 {p} {n} 100", "capacitor": "C1 {p} {n} 1u", "diode": "D1 {a} {k} M1\n.model M1 D (is=1e-14)",
          "npn": "Q1 {c} {b} {e} M1\n.model M1 NPN (bf=100)", "pnp": "Q1 {c} {b} {e} M1\n.model M1 PNP (bf=100)",
          "nmos": "M1 {d} {g} {s} {s} M1\n.model M1 NMOS (kp=0.001)", "pmos": "M1 {d} {g} {s} {s} M1\n.model M1 PMOS (vto=-1 kp=0.001)"}


@pytest.mark.parametrize("kind", INSIDE)
def test_an_imported_model_starts_like_its_elements_on_the_board(kind, imported):
    """The author of a model writes its names in any letter case."""
    cases, cells, _ = _settled_cells(kind)
    pins = {terminal: terminal.upper() for terminal in models.inspect(kind)["terminals"]}
    assert len(cells) > 3
    spice = f".subckt PART {' '.join(pins.values())}\n{INSIDE[kind].format(**{pin: pin for pin in pins})}\n.ends"
    for net, (parts, declared) in cells.items():
        board = parts[f"U{net}"]
        nets = {pins[terminal]: board["component"]["pins"][pad] for terminal, pad in board["binding"]["pin_map"].items()}
        inside = parts | {f"U{net}": imported(spice, **nets)}
        assert _refusal(net, (inside, declared)) == _refusal(net, (parts, declared)), cases[net]


def test_the_bulk_of_an_imported_transistor_is_a_way_too(imported):
    switch = imported(".subckt SWITCH D G S B\nM1 D G S B M1\n.model M1 NMOS (kp=0.001)\n.ends", D="NC", G="GND", S="AUX", B="P5")
    _starts(_bench({"M1": switch, "R1": part("resistor", "1k", p="NC", n="GND")}, ["AUX"], {"OUT": 1.0}))


def test_the_channels_of_an_imported_model_stay_apart(imported):
    """AUX has no charge: the capacitor inside the model belongs to its other channel."""
    section = imported(".subckt SECTION a b ret\nR1 a ret 1k\nC1 b ret 10p\n.ends", a="AUX", b="B", ret="GND")
    parts = {"X1": section, "R1": part("resistor", "1k", p="B", n="GND"), "L1": part("inductor", "10uH", p="AUX", n="OUT"), "C1": part("capacitor", "1uF", p="OUT", n="GND")}
    _starts(circuit(parts, {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 1.0}, "probes": [voltage("AUX")], "sources": []}))


# A maker's capacitor with its series resistance, and one that the model ties to ground by itself.
@pytest.mark.parametrize(("spice", "nets"), [(".subckt CERAMIC A B\nRS a inner 10m\nCS inner b 1u\n.ends", {"A": "AUX", "B": "GND"}),
                                             (".subckt SHUNT A NC\nC1 a 0 1u\nR1 nc 0 1k\n.ends", {"A": "AUX", "NC": "B"})])
def test_charge_inside_an_imported_model_is_not_hidden_from_the_user(spice, nets, imported):
    parts = {"C9": imported(spice, **nets), "L1": part("inductor", "10uH", p="P5", n="AUX"), "C1": part("capacitor", "1uF", p="OUT", n="GND"),
             "R1": part("resistor", "1k", p="OUT", n="GND"), "L2": part("inductor", "10uH", p="AUX", n="OUT"), "R2": part("resistor", "1k", p="B", n="GND")}
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "sources": RAILS[1:2], "probes": [voltage("AUX")]}
    with pytest.raises(ValueError, match=unknown_charge("AUX")):
        _starts(circuit(parts, bench | {"initial_v": {"OUT": 0.0}}))
    _starts(circuit(parts, bench | {"initial_v": {"OUT": 0.0, "AUX": 2.0}}))
    # Behind a resistor AUX is fed, and the report names what stores charge.
    fed = _starts(circuit(parts | {"L1": part("resistor", "1k", p="P5", n="AUX")}, bench | {"initial_v": {"OUT": 0.0}}))
    where = "C9: inner" if "inner" in spice else "AUX"
    assert any(f"does not name every net that stores charge: {where}. They start where" in note for note in fed.notes())


def test_an_imported_capacitor_is_held_at_its_pad(imported):
    """The declared voltage belongs to the charge, also behind copper."""
    parts = {"C9": imported(".subckt CERAMIC A B\nRS a inner 10m\nCS inner b 1u\n.ends", A="OUT", B="GND"), "R1": part("resistor", "1k", p="OUT", n="GND")}
    design = circuit(parts, {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 2.0}, "probes": [voltage("OUT")], "sources": []})
    start, nodes = _starts(design), graph(design)["nodes"]
    placed = [replace(item, nodes=("77", *item.nodes[1:])) if item.ref == "C9" else item for item in resolve_elements(design, {})]
    assert start.hold(placed, [], nodes) == ".ic v(77)=2"
