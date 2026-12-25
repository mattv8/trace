"""A net without charge between inductances starts where it stands after the first picosecond, whatever else touches it.

Every combination of what reaches the net and of what leads out of it, and a random campaign over whole circuits. The truth
comes from `first_instant`, which knows neither the solver nor the rules of the start. From 10 ps on it does not know of a
first picosecond either.
"""

import math
from dataclasses import dataclass, field
from random import Random

import pytest
from first_instant import Element, later, voltages
from power_transients_reference import Run, circuit, part, run, voltage

from tracecad.sim import models
from tracecad.sim.devices import DEVICES, start_facts

SUPPLY_V, HELD_V, OUT_V = 12.0, 2.0, 1.0
MOMENTS_S = (10e-12, 100e-12, 1e-9)
WITHIN_V, LATER_WITHIN_V = 2e-3, 10e-3  # Per volt of the largest one in the circuit, but at least of 1 V.
LATE = {"closed_s": [[0.5, 1.0]], "closed_ohm": 0.02, "open_ohm": 1e9, "transition_s": 1e-8}
CLOSED = LATE | {"closed_s": [[0.0, 1.0]]}


@dataclass(frozen=True)
class Piece:
    """Some parts, sources, pins and loads of a design, and the same as elements of the exact circuit."""

    parts: dict = field(default_factory=dict)
    sources: tuple = ()
    pads: tuple = ()
    loads: tuple = ()
    elements: tuple = ()


def _coil(ref: str, first: str, second: str, microhenry: float) -> Piece:
    return Piece({ref: part("inductor", f"{microhenry:g}uH", p=first, n=second)}, elements=(Element("coil", first, second, microhenry * 1e-6),))


def _lead(contact: dict = CLOSED) -> Piece:
    """5 V behind 0.5 ohm, 20 uH and a contact."""
    source = {"id": "lead", "net": "AUX", "kind": "dc", "value": 5.0, "resistance_ohm": 0.5, "inductance_h": 20e-6, "contact": contact}
    return Piece(sources=(source,), elements=(Element("voltage", "SRC", "0", 5.0), Element("resistor", "SRC", "LEAD", 0.5), Element("coil", "LEAD", "GAP", 20e-6),
                                              Element("resistor", "GAP", "AUX", 1e9 if contact is LATE else 0.02)))


def _pin(low: str) -> Piece:
    """A released pin, whose leakage of 1 Gohm goes to its return."""
    pad = {"id": "pin", "net": "AUX", "supply_net": "VIN", "return_net": low, "high_ohm": 25.0, "low_ohm": 25.0, "edge_s": 1e-9, "states": [{"time_s": 0.0, "level": "Z"}]}
    return Piece(pads=(pad,), elements=(Element("resistor", "AUX", low, 1e9),))


def _out(conducting: dict, low: str, ohm: float) -> Piece:
    """A part that conducts from AUX to another net, perhaps next to nothing."""
    return Piece({"W1": conducting}, elements=(Element("resistor", "AUX", low, ohm),))


REACHING = {
    "coil": [_coil("L1", "VIN", "AUX", 10)], "two-coils": [_coil("L1", "VIN", "AUX", 10), _coil("L2", "AUX", "OUT", 30)],
    "lead": [_lead()], "lead-behind-open-contact": [_lead(LATE)],
    "coil-and-lead": [_coil("L1", "VIN", "AUX", 10), _lead()],
    "coil-and-lead-behind-open-contact": [_coil("L1", "VIN", "AUX", 10), _coil("L2", "AUX", "OUT", 30), _lead(LATE)]}
JUNCTION_V = 0.5  # At the most, for the nanoamperes that a tie lets through.
LEAVING = {
    "nothing": Piece(),
    **{f"{name}-to-{low}": _out(make(low), low, ohm) for low in ("GND", "REF", "VIN") for name, (ohm, make) in {
        "resistor": (1e3, lambda low: part("resistor", "1k", p="AUX", n=low)), "100-megohm": (1e8, lambda low: part("resistor", "100meg", p="AUX", n=low)),
        "open-switch": (1e9, lambda low: part("switch", p="AUX", n=low, cp="GND", cn="GND")),
        "open-relay": (6e7, lambda low: part("aqy212sx", a="AUX", b=low, anode="GND", cathode="GND"))}.items()},
    **{f"pin-to-{low}": _pin(low) for low in ("GND", "REF")}}


def _started(pieces: list[Piece], declared: dict[str, float], nets: list[str]) -> Run:
    """The first nanosecond in steps of a picosecond.

    The solver's rounding moves a net that only coils reach by up to 1e-16 * L * C / h**2 of the voltages around it. With
    steps h that short, only small capacitors keep that away.
    """
    parts = {ref: item for piece in pieces for ref, item in piece.parts.items()}
    sources = [{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}, *(source for piece in pieces for source in piece.sources)]
    pads = [pad for piece in pieces for pad in piece.pads]
    loads = [load for piece in pieces for load in piece.loads]
    parts |= {f"C{net}": part("capacitor", "1nF", p=net, n="GND") for net in declared if net != "BARE"} | {"RVIN": part("resistor", "1k", p="VIN", n="GND")}
    bench = {"duration_s": 1e-9, "step_s": 1e-12, "initial_v": declared, "sources": sources, "loads": loads, "probes": [voltage(net) for net in nets]}
    return run(circuit(parts, bench | ({"pads": pads} if pads else {})))


def _first_sample(pieces: list[Piece], declared: dict[str, float], nets: list[str]) -> dict[str, float]:
    traces = _started(pieces, declared, nets).traces
    return {net: traces[net][0] for net in nets}


def _elements(pieces: list[Piece], declared: dict[str, float]) -> list[Element]:
    elements = [Element("voltage", "VIN", "0", SUPPLY_V), *(Element("capacitor", net, "0", 1e-9, volts) for net, volts in declared.items()),
                *(item for piece in pieces for item in piece.elements)]
    return [item._replace(first=item.first.replace("GND", "0"), second=item.second.replace("GND", "0")) for item in elements]


def _off(pieces: list[Piece], declared: dict[str, float], nets: list[str], started: Run) -> list[str]:
    """Where the first sample or a later one differs from the exact circuit."""
    elements = _elements(pieces, declared)
    first = voltages(elements)
    scale = max(1.0, *map(abs, first.values()))
    samples = [("first sample", WITHIN_V, {net: started.traces[net][0] for net in nets}, first)]
    samples += [(f"{moment:g} s", LATER_WITHIN_V, {net: started.at(net, moment) for net in nets}, exact)
                for moment, exact in zip(MOMENTS_S, later(elements, MOMENTS_S), strict=True)]
    return [f"{net} at {when}: {volts[net]:.5g} V instead of {exact.get(net, 0.0):.5g} V"
            for when, within, volts, exact in samples for net in nets if abs(volts[net] - exact.get(net, 0.0)) > within * scale]


@pytest.mark.parametrize("inside", ["one-net", "two-nets"])
@pytest.mark.parametrize("leaving", LEAVING)
@pytest.mark.parametrize("reaching", REACHING)
def test_a_net_without_charge_starts_where_it_stands_after_a_picosecond(reaching, leaving, inside):
    """A gate sits on the net. It takes no current, but its transistor belongs to the section of a declared net."""
    pieces = [*REACHING[reaching], LEAVING[leaving], *_gate(inside)]
    declared = {"OUT": OUT_V, "REF": HELD_V}
    nets = ["AUX"] if inside == "one-net" else ["AUX", "FAR"]
    assert not _off(pieces, declared, nets, _started(pieces, declared, nets))


@pytest.mark.parametrize("reaching", REACHING)
def test_the_leakage_to_a_declared_net_without_a_capacitor_counts_like_any_other(reaching):
    """A voltage without charge is held at the net itself. Once the run begins, nothing holds it any more."""
    declared = {"OUT": OUT_V, "REF": 0.0, "BARE": HELD_V}
    pieces = [*REACHING[reaching], *_gate("one-net"), _pin("BARE"), Piece({"Q2": part("nmos", d="D", g="BARE", s="GND")})]
    exact = voltages(_elements(pieces, declared))["AUX"]
    assert _first_sample(pieces, declared, ["AUX"])["AUX"] == pytest.approx(exact, abs=WITHIN_V * SUPPLY_V)


@pytest.mark.parametrize("inside", ["one-net", "two-nets"])
@pytest.mark.parametrize("low", ["GND", "REF", "VIN"])
@pytest.mark.parametrize("junction", ["diode", "reversed-diode", "transistor"])
@pytest.mark.parametrize("reaching", REACHING)
def test_a_junction_at_a_net_without_charge_counts_only_while_it_conducts(reaching, junction, low, inside):
    parts = {"diode": {"W1": part("diode", a="AUX", k=low)}, "reversed-diode": {"W1": part("diode", a=low, k="AUX")},
             "transistor": {"W1": part("npn", c="NC", b=low, e="AUX"), "RC": part("resistor", "1k", p="NC", n="AUX")}}[junction]
    declared = {"OUT": OUT_V, "REF": HELD_V}
    pieces = [*REACHING[reaching], *_gate(inside)]
    alone = voltages(_elements(pieces, declared))["AUX"]
    start = _first_sample([*pieces, Piece(parts)], declared, ["AUX"])["AUX"]
    other = {"GND": 0.0, "REF": HELD_V, "VIN": SUPPLY_V}[low]
    conducts = alone > other if junction == "diode" else alone < other
    if conducts:
        assert abs(start - other) < JUNCTION_V
        assert min(alone, other) <= start <= max(alone, other)
    else:
        # The solver gives every junction 1e-12 S, next to the 1e-9 S of an open contact.
        assert start == pytest.approx(alone, rel=5e-3, abs=2e-3)


def _gate(inside: str) -> list[Piece]:
    """A transistor whose gate takes no current, at the net or behind 1 ohm. It belongs to the section of a declared net."""
    gate = Piece({"Q1": part("nmos", d="D", g="AUX" if inside == "one-net" else "FAR", s="GND"), "RD": part("resistor", "1k", p="REF", n="D")})
    return [gate] if inside == "one-net" else [gate, Piece({"RF": part("resistor", "1", p="AUX", n="FAR")}, elements=(Element("resistor", "AUX", "FAR", 1.0),))]


@pytest.mark.parametrize("far", ["GND", "REF", "AUX"])
def test_a_floating_supply_whose_contact_closes_later_does_not_stop_the_start(far):
    """Only nodes inside its lead lie between the lead and the open contact. Nobody sees them, and nothing needs them."""
    source = {"id": "cell", "net": far, "return_net": "OUT", "kind": "dc", "value": 5.0, "inductance_h": 10e-6, "contact": LATE}
    elements = (Element("voltage", "LEAD", "OUT", 5.0), Element("coil", "LEAD", "GAP", 10e-6), Element("resistor", "GAP", far, 1e9))
    pieces, declared = [Piece(sources=(source,), elements=elements), _coil("L1", "AUX", "OUT", 10)], {"OUT": -2.0, "REF": HELD_V}
    exact = voltages(_elements(pieces, declared))
    assert _first_sample(pieces, declared, ["OUT", "AUX"]) == pytest.approx({net: exact[net] for net in ("OUT", "AUX")}, abs=WITHIN_V * SUPPLY_V)


# --- Parts at a net without charge ---

BEAD = {"L1": part("inductor", "10uH", p="DRIVE", n="GATE")}
FOLLOWER = {"Q1": part("nmos", d="DRAIN", g="GATE", s="GND", parameters={"vto": 3.0, "kp": 1e-3}), "RD": part("resistor", "100k", p="VIN", n="DRAIN")}


@pytest.mark.parametrize(("parts", "driver_v", "declared", "expected"), [
    # The current through the regulator says nothing about its input: 10 uH and 30 uH share 12 V.
    ({"L1": part("inductor", "10uH", p="VIN", n="IN"), "L2": part("inductor", "30uH", p="IN", n="LOW"), "U1": part("regulator", "3.3", **{"in": "IN", "gnd": "GND", "out": "RAIL"})},
     None, {"LOW": 0.0, "RAIL": 3.3}, {"IN": 9.0}),
    # Nothing but the leakage of the diode reaches the gate, so it follows the rail, and the transistor conducts 45 uA.
    ({"L1": part("inductor", "10uH", p="GATE", n="NEAR"), "R1": part("resistor", "1k", p="GATE", n="NEAR"), "D1": part("diode", a="RAIL", k="NEAR"), **FOLLOWER},
     None, {"RAIL": 3.3}, {"GATE": 3.3, "NEAR": 3.3, "DRAIN": 7.5}),
    ({**BEAD, "D1": part("diode", a="GATE", k="RAIL"), **FOLLOWER}, 0.0, {"RAIL": 3.3}, {"GATE": 0.0, "DRAIN": SUPPLY_V}),
    # The bead lets 0.13 uA into the clamp, and 25.9 mV * ln(0.13 uA / 10 fA) are 0.42 V.
    ({**BEAD, "D1": part("diode", a="GATE", k="RAIL"), **FOLLOWER}, 5.0, {"RAIL": 3.3}, {"GATE": 3.723, "DRAIN": 0.17}),
    # The body diode blocks.
    ({"L1": part("inductor", "10uH", p="DRIVE", n="SW"), "Q1": part("nmos", d="SW", g="GND", s="GND"), "RG": part("resistor", "1M", p="SW", n="RAIL")}, 5.0, {"RAIL": 0.0}, {"SW": 5.0 / 11}),
], ids=["regulator-input", "leakage-turns-a-transistor-on", "clamp-blocks", "clamp-conducts", "body-diode-blocks"])
def test_what_a_part_does_to_the_net_follows_from_the_part(parts, driver_v, declared, expected):
    drive = () if driver_v is None else ({"id": "drive", "net": "DRIVE", "kind": "dc", "value": driver_v},)
    first = _first_sample([Piece(parts, sources=drive)], declared, list(expected))
    assert first == pytest.approx(expected, abs=0.02)


# --- Charge that nobody declared ---

CHARGED_V = 5.0


@pytest.mark.parametrize("microhenry", [1e-3, 0.1, 10.0])
@pytest.mark.parametrize("between", ["itself", "resistor", "conducting-diode", "closed-switch", "closed-relay", "supply-switch"])
def test_an_inductance_does_not_charge_a_net_that_something_else_feeds(between, microhenry):
    """5 V through 1 kohm at 1 uF, which stays there. The inductance from 12 V ends at that net, or at one next to it."""
    links = {"itself": {}, "resistor": {"W1": part("resistor", "1k", p="NEXT", n="STORE")}, "conducting-diode": {"W1": part("diode", a="NEXT", k="STORE")},
             "closed-switch": {"W1": part("switch", p="NEXT", n="STORE", cp="VIN", cn="GND")},
             "closed-relay": {"W1": part("aqy212sx", a="NEXT", b="STORE", anode="LIT", cathode="GND"), "RL": part("resistor", "1k", p="VIN", n="LIT")},
             "supply-switch": {"W1": part("pmos", d="STORE", g="GND", s="NEXT", parameters={"vto": -1.0, "kp": 1.0})}}
    parts = {"R1": part("resistor", "1k", p="RAIL", n="STORE"), "C1": part("capacitor", "1uF", p="STORE", n="GND"), "L2": part("inductor", "10uH", p="STORE", n="OUT"), **links[between]}
    pieces = [Piece(parts), _coil("L1", "VIN", "STORE" if between == "itself" else "NEXT", microhenry), _rail(CHARGED_V)]
    assert _first_sample(pieces, {"OUT": 0.0}, ["STORE"])["STORE"] == pytest.approx(CHARGED_V, abs=1e-3)


@pytest.mark.parametrize("coil_at", ["STORE", "NEXT"])
def test_an_inductance_does_not_even_move_a_charge_that_is_fed_through_100_megohm(coil_at):
    parts = {"R1": part("resistor", "100meg", p="RAIL", n="STORE"), "C1": part("capacitor", "1uF", p="STORE", n="GND"), "L2": part("inductor", "10uH", p="STORE", n="OUT"),
             "W1": part("resistor", "1k", p="NEXT", n="STORE")}
    first = _first_sample([Piece(parts), _coil("L1", "VIN", coil_at, 10), _rail(CHARGED_V)], {"OUT": 0.0}, ["STORE"])
    assert first["STORE"] == pytest.approx(CHARGED_V, abs=1e-3)


@pytest.mark.parametrize("way", [part("diode", a="NEXT", k="STORE"), part("switch", p="NEXT", n="STORE", cp="VIN", cn="GND")], ids=["diode", "switch"])
def test_what_a_part_lets_through_moves_a_charge_by_the_stated_limit_at_the_most(way):
    """At 12 V 1.2 nA may flow. Through 100 Mohm that is 0.12 V."""
    parts = {"R1": part("resistor", "100meg", p="RAIL", n="STORE"), "C1": part("capacitor", "1uF", p="STORE", n="GND"), "L2": part("inductor", "10uH", p="STORE", n="OUT"), "W1": way}
    first = _first_sample([Piece(parts), _coil("L1", "VIN", "NEXT", 10), _rail(CHARGED_V)], {"OUT": 0.0}, ["STORE"])
    assert CHARGED_V - 1e-3 < first["STORE"] < CHARGED_V + 0.12


def test_the_limit_counts_for_each_coil_that_reaches_the_charge():
    parts = {"R1": part("resistor", "100meg", p="RAIL", n="STORE"), "C1": part("capacitor", "1uF", p="STORE", n="GND"), "L4": part("inductor", "10uH", p="STORE", n="OUT")}
    parts |= {f"D{number}": part("diode", a=f"N{number}", k="STORE") for number in (1, 2, 3)}
    coils = [_coil(f"L{number}", "VIN", f"N{number}", 10) for number in (1, 2, 3)]
    first = _first_sample([Piece(parts), *coils, _rail(CHARGED_V)], {"OUT": 0.0}, ["STORE"])
    assert CHARGED_V + 0.12 < first["STORE"] < CHARGED_V + 3 * 0.12


@pytest.mark.parametrize("leak", ["pin", "contact", "load"])
def test_a_leak_moves_a_charge_by_the_stated_limit_at_the_most(leak):
    """1.2 nA through the 10 Mohm of a return net are 12 mV."""
    back = {"C1": part("capacitor", "1uF", p="BACK", n="GND"), "R1": part("resistor", "10meg", p="BACK", n="GND")}
    pin = {"id": "z", "net": "AUX", "supply_net": "VIN", "return_net": "BACK", "high_ohm": 25.0, "low_ohm": 25.0, "edge_s": 1e-9, "states": [{"time_s": 0.0, "level": "Z"}]}
    late = {"id": "late", "net": "AUX", "return_net": "BACK", "kind": "dc", "value": 0.0, "contact": LATE}
    draws = {"net": "AUX", "return_net": "BACK", "current": {"kind": "dc", "value": 1e-3, "knee_v": 1.0}}
    pieces = [_coil("L1", "VIN", "AUX", 10), *_gate("one-net"), Piece(back, sources=(late,) if leak == "contact" else (), pads=(pin,) if leak == "pin" else (), loads=(draws,) if leak == "load" else ())]
    assert 0.0 <= _first_sample(pieces, {"REF": HELD_V}, ["BACK"])["BACK"] < 12e-3


@pytest.mark.parametrize("henry", [1e-9, 10e-6])
@pytest.mark.parametrize("farad", [1e-12, 100e-12, 100e-9])
def test_a_declared_capacitor_behind_a_coil_receives_no_charge_before_the_run(farad, henry):
    """The exact answer of an ideal source, a coil and a capacitor is 12 V * (1 - cos(t / sqrt(L * C)))."""
    parts = {"L1": part("inductor", f"{henry * 1e9:g}nH", p="VIN", n="OUT"), "C1": part("capacitor", f"{farad * 1e12:g}pF", p="OUT", n="GND"), "RVIN": part("resistor", "1k", p="VIN", n="GND")}
    bench = {"duration_s": 1e-9, "step_s": 1e-13, "initial_v": {"OUT": 0.0}, "sources": [{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}], "probes": [voltage("OUT")]}
    result = run(circuit(parts, bench))
    assert result.traces["OUT"][0] == pytest.approx(0.0, abs=1e-9)
    for moment in (1e-12, 10e-12, 1e-9):
        assert result.at("OUT", moment) == pytest.approx(SUPPLY_V * (1 - math.cos(moment / math.sqrt(henry * farad))), rel=0.02, abs=2e-6)


@pytest.mark.parametrize("farad", [1e-12, 100e-12])
def test_the_first_current_brings_a_declared_capacitor_behind_a_resistor_six_femtocoulombs(farad):
    """12 V * (1 ps)^2 / (2 * 1 nH), beside what the coil itself delivers."""
    parts = {"R1": part("resistor", "1", p="AUX", n="OUT"), "C1": part("capacitor", f"{farad * 1e12:g}pF", p="OUT", n="GND"), "L1": part("inductor", "1nH", p="VIN", n="AUX"), "RVIN": part("resistor", "1k", p="VIN", n="GND")}
    bench = {"duration_s": 3e-12, "step_s": 1e-14, "initial_v": {"OUT": 0.0}, "sources": [{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}], "probes": [voltage("OUT")]}
    result = run(circuit(parts, bench))
    [exact] = later([Element("voltage", "VIN", "0", SUPPLY_V), Element("coil", "VIN", "AUX", 1e-9), Element("resistor", "AUX", "OUT", 1.0), Element("capacitor", "OUT", "0", farad)], [1e-12])
    assert result.at("OUT", 1e-12) - exact["OUT"] == pytest.approx(6e-15 / farad, rel=0.03)


@pytest.mark.parametrize("names", [("AUX", "TAP"), ("ZAUX", "BTAP")])
@pytest.mark.parametrize("upper", ["10k", "100k", "1meg"])
def test_a_capacitor_beside_the_upper_resistor_of_a_divider_starts_empty(upper, names):
    """With no current in either coil both ends stand at ground, regardless of the order of the nets."""
    top, tap = names
    parts = {"R1": part("resistor", upper, p=top, n=tap), "C1": part("capacitor", "10nF", p=top, n=tap),
             "R2": part("resistor", "10k", p=tap, n="GND")}
    started = _started([Piece(parts), _coil("L1", "VIN", top, 10), _coil("L2", top, "OUT", 30)], {"OUT": 0.0}, [top, tap])
    assert [started.traces[top][0], started.traces[tap][0]] == pytest.approx([0.0, 0.0], abs=1e-6)
    assert started.at(top, 1e-9) - started.at(tap, 1e-9) == pytest.approx(0.0, abs=2e-3)


def test_a_declared_net_separates_a_net_from_charge_behind_it():
    """The coil lifts AUX against the 100 Mohm alone. The capacitor beyond REF starts at the declared voltage."""
    parts = {"R1": part("resistor", "100meg", p="AUX", n="REF"), "R2": part("resistor", "1k", p="REF", n="STORE"),
             "C1": part("capacitor", "1uF", p="STORE", n="GND")}
    first = _first_sample([Piece(parts), _coil("L1", "VIN", "AUX", 1)], {"REF": HELD_V}, ["AUX", "STORE"])
    assert first == pytest.approx({"AUX": HELD_V + (SUPPLY_V - HELD_V) * 1e8 / (1e8 + 1e6), "STORE": HELD_V}, abs=1e-3)


def test_charge_behind_a_declared_net_does_not_concern_a_net_before_it():
    """The declared net takes every current. So the net before it follows its coil against 1 Gohm of leakage, and the diode blocks."""
    parts = {"D1": part("diode", a="REF", k="AUX"), "R1": part("resistor", "1k", p="REF", n="STORE"), "C1": part("capacitor", "1uF", p="STORE", n="GND")}
    pieces, declared = [_coil("L1", "VIN", "AUX", 10), _pin("GND"), Piece(parts)], {"REF": HELD_V}
    assert _first_sample(pieces, declared, ["AUX", "STORE"]) == pytest.approx({"AUX": SUPPLY_V * 1e9 / (1e9 + 1e7), "STORE": HELD_V}, abs=0.02)


@pytest.mark.parametrize("kind", [kind for kind in DEVICES if "sw" in start_facts(kind).rests])
def test_a_pin_that_a_part_holds_at_rest_starts_near_ground_behind_a_charged_output(kind):
    """Before switching begins the coil carries no current, so a charged output does not pull the resting pin away from ground."""
    pins = {terminal: "GND" for terminal in models.inspect(kind)["terminals"]} | {"vin": "VIN", "en": "VIN", "sw": "SW"}
    pins |= {terminal: terminal.upper() for terminal in ("pg", "vcc", "boot") if terminal in pins}
    parts = {
        "U1": part(kind, **pins),
        "L1": part("inductor", "1uH", p="SW", n="OUT"),
        "COUT": part("capacitor", "47uF", p="OUT", n="GND"),
        "ROUT": part("resistor", "1k", p="OUT", n="GND"),
        "RVIN": part("resistor", "1k", p="VIN", n="GND"),
    }
    bench = {
        "duration_s": 1e-9,
        "step_s": 1e-9,
        "initial_v": {"OUT": 3.3},
        "sources": [{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}],
        "probes": [voltage("SW"), voltage("OUT")],
    }
    traces = run(circuit(parts, bench)).traces
    assert {"SW": traces["SW"][0], "OUT": traces["OUT"][0]} == pytest.approx({"SW": 0.0, "OUT": 3.3}, abs=0.02)


def test_two_coils_at_a_clamped_gate_share_the_voltage_by_their_inductance():
    """With zero initial current 10 uH from 12 V and 30 uH to 0 V hold the gate at 9 V, reverse-biasing the 10 V clamp and turning the transistor on."""
    clamp_v = 10.0
    parts = {
        "R1": part("resistor", "1k", p="RAIL", n="STORE"),
        "C1": part("capacitor", "1uF", p="STORE", n="GND"),
        "D1": part("diode", a="GATE", k="STORE"),
        "Q1": part("nmos", d="DRAIN", g="GATE", s="GND", parameters={"vto": 7.5, "kp": 1.0}),
        "RD": part("resistor", "10k", p="RAIL", n="DRAIN"),
        "C2": part("capacitor", "1uF", p="DRAIN", n="GND"),
        "L3": part("inductor", "10uH", p="DRAIN", n="OUT"),
    }
    pieces = [Piece(parts), _coil("L1", "VIN", "GATE", 10), _coil("L2", "GATE", "OUT", 30), _rail(clamp_v)]
    expected_gate = voltages([Element("voltage", "VIN", "0", SUPPLY_V), Element("coil", "VIN", "GATE", 10e-6), Element("coil", "GATE", "0", 30e-6)])["GATE"]
    first = _first_sample(pieces, {"OUT": 0.0}, ["GATE", "DRAIN", "STORE"])
    assert expected_gate == pytest.approx(9.0, abs=1e-12)
    assert first["GATE"] == pytest.approx(expected_gate, abs=0.02)
    assert first["DRAIN"] == pytest.approx(0.0, abs=5e-3)
    assert first["STORE"] == pytest.approx(clamp_v, abs=5e-3)


@pytest.mark.parametrize("way", ["diode", "regulator"])
def test_charge_behind_a_declared_net_and_a_part_does_not_concern_a_net_before_it(way):
    """A declared net absorbs any first current, even when a junction or a device rather than a resistor leads on to undeclared charge."""
    behind = (
        {"D2": part("diode", a="STORE", k="REF"), "R1": part("resistor", "1k", p="RAIL", n="STORE")}
        if way == "diode"
        else {"U1": part("regulator", "3.3", **{"in": "REF", "gnd": "GND", "out": "STORE"})}
    )
    parts = {"D1": part("diode", a="REF", k="AUX"), "C1": part("capacitor", "1uF", p="STORE", n="GND"), **behind}
    extra = [_rail(HELD_V)] if way == "diode" else []
    pieces = [_coil("L1", "VIN", "AUX", 10), _pin("GND"), Piece(parts), *extra]
    expected_aux = voltages([Element("voltage", "VIN", "0", SUPPLY_V), Element("coil", "VIN", "AUX", 10e-6), Element("resistor", "AUX", "0", 1e9)])["AUX"]
    expected_store = HELD_V if way == "diode" else 3.3
    assert _first_sample(pieces, {"REF": CHARGED_V}, ["AUX", "STORE"]) == pytest.approx({"AUX": expected_aux, "STORE": expected_store}, abs=0.02)


@pytest.mark.parametrize("ends", [{"a": "RAIL", "k": "STORE"}, {"a": "STORE", "k": "RAIL"}])
def test_an_inductance_does_not_charge_a_net_past_its_clamp(ends):
    pieces = [Piece({"D1": part("diode", **ends), "C1": part("capacitor", "1uF", p="STORE", n="GND"), "L2": part("inductor", "10uH", p="STORE", n="OUT")}),
              _coil("L1", "VIN", "STORE", 10), _rail(3.0)]
    assert _first_sample(pieces, {"OUT": 0.0}, ["STORE"])["STORE"] == pytest.approx(3.0, abs=1e-3)


@pytest.mark.parametrize(("driver_v", "drain_v"), [(0.0, CHARGED_V), (12.0, 0.0)])
def test_a_gate_behind_a_bead_and_a_clamp_to_charge_follows_its_driver(driver_v, drain_v):
    """The clamp leads to a net with charge that nobody declared. The gate decides what charge the drain starts with."""
    parts = {"R1": part("resistor", "1k", p="RAIL", n="STORE"), "C1": part("capacitor", "1uF", p="STORE", n="GND"), "D1": part("diode", a="GATE", k="STORE"),
             "L1": part("inductor", "1uH", p="DRIVE", n="GATE"), "Q1": part("nmos", d="DRAIN", g="GATE", s="GND", parameters={"vto": 3.0, "kp": 1.0}),
             "RD": part("resistor", "10k", p="RAIL", n="DRAIN"), "C2": part("capacitor", "1uF", p="DRAIN", n="GND"), "L2": part("inductor", "10uH", p="DRAIN", n="OUT")}
    drive = Piece({"RDRIVE": part("resistor", "1k", p="DRIVE", n="GND")}, sources=({"id": "drive", "net": "DRIVE", "kind": "dc", "value": driver_v},))
    first = _first_sample([Piece(parts), drive, _rail(CHARGED_V)], {"OUT": 0.0}, ["DRAIN", "STORE"])
    assert first == pytest.approx({"DRAIN": drain_v, "STORE": CHARGED_V}, abs=5e-3)


def _rail(volts: float) -> Piece:
    return Piece({"RRAIL": part("resistor", "1k", p="RAIL", n="GND")}, sources=({"id": "rail", "net": "RAIL", "kind": "dc", "value": volts},))


# --- Whole circuits ---

def _random_pieces(random: Random) -> tuple[list[Piece], dict[str, float]]:
    """Up to a dozen elements between six nets. Some nets have charge, and their voltages are declared."""
    nets = [f"N{number}" for number in range(6)]
    declared = {net: random.choice([0.0, 1.0, 3.3, 9.0]) for net in random.sample(nets, random.choice([1, 2, 2, 3]))}
    pieces = []
    for number in range(random.randint(6, 12)):
        first, second = random.choice(nets), random.choice([*nets, "GND", "VIN"])
        if first == second:
            continue
        kind = random.choices(["coil", "resistor", "source", "pin"], [5, 4, 4, 1])[0]
        if kind == "coil":
            pieces.append(_coil(f"L{number}", first, second, random.choice([1e-3, 1.0, 10.0, 47.0, 1e3])))
        elif kind == "resistor":
            text, ohm = random.choice([("1", 1.0), ("100", 100.0), ("10k", 1e4), ("100meg", 1e8)])
            pieces.append(Piece({f"R{number}": part("resistor", text, p=first, n=second)}, elements=(Element("resistor", first, second, ohm),)))
        elif kind == "pin":
            pieces.append(_random_pin(random, number, first, random.choice([net for net in [*nets, "GND"] if net != first])))
        else:
            pieces.append(_random_source(random, number, first, random.choice(["GND", "GND", second if second != "VIN" else "GND"])))
    return pieces, declared


def _random_pin(random: Random, number: int, net: str, low: str) -> Piece:
    level = random.choice("01Z")
    pad = {"id": f"p{number}", "net": net, "supply_net": "VIN", "return_net": low, "high_ohm": 25.0, "low_ohm": 25.0, "edge_s": 1e-9, "states": [{"time_s": 0.0, "level": level}]}
    driven = {"0": low, "1": "VIN"}.get(level)
    return Piece(pads=(pad,), elements=(Element("resistor", net, low, 1e9), *([Element("resistor", net, driven, 25.0)] if driven else [])))


def _random_source(random: Random, number: int, net: str, back: str) -> Piece:
    """A supply, perhaps with a resistance, a lead with its loss, and a contact, in either direction."""
    if random.random() < 0.3 and back == "GND":
        net, back = back, net
    source, elements, end = {"id": f"s{number}", "net": net, "return_net": back, "kind": "dc", "value": random.choice([5.0, -5.0, 12.0])}, [], net
    late = random.random() < 0.15
    if late or random.random() < 0.3:
        source["contact"] = LATE if late else CLOSED
        elements.append(Element("resistor", f"GAP{number}", end, 1e9 if late else 0.02))
        end = f"GAP{number}"
    if random.random() < 0.7:
        source["inductance_h"] = random.choice([1e-7, 1e-6, 2e-5])
        elements.append(Element("coil", f"LEAD{number}", end, source["inductance_h"]))
        if random.random() < 0.2:
            source["damping_ohm"] = 5.0
            elements.append(Element("resistor", f"LEAD{number}", end, 5.0))
        end = f"LEAD{number}"
    source["resistance_ohm"] = random.choice([0.05, 1.0, 100.0])
    return Piece(sources=(source,), elements=(*elements, Element("resistor", f"SRC{number}", end, source["resistance_ohm"]), Element("voltage", f"SRC{number}", back, source["value"])))


def _live(pieces: list[Piece], declared: dict[str, float]) -> set[str]:
    """The nets of the sections with a declared net. Any other section starts settled."""
    fixed, reached = {"GND", "VIN"}, set(declared)
    ends = [{item.first, item.second} for piece in pieces for item in piece.elements]
    ends += [{source["net"], source["return_net"]} for piece in pieces for source in piece.sources]
    while grown := {node for pair in ends if pair & reached - fixed for node in pair} - reached - fixed:
        reached |= grown
    return {net for net in reached if net.startswith("N")}


def _loops_of_settled_coils(pieces: list[Piece], live: set[str]) -> bool:
    """A loop of ideal coils in a settled section carries any current, with or without a declared net elsewhere."""
    joined = {}

    def root(node: str) -> str:
        while node in joined:
            node = joined[node]
        return node

    for item in (item for piece in pieces for item in piece.elements if item.kind == "coil" and not {item.first, item.second} & live):
        first, second = (root("0" if node in ("GND", "VIN") else node) for node in (item.first, item.second))
        if first == second:
            return True
        joined[first] = second
    return False


@pytest.mark.parametrize("batch", range(4))
def test_random_circuits_start_where_they_stand_after_a_picosecond(batch):
    compared = refused = 0
    for seed in range(batch * 100, batch * 100 + 100):
        pieces, declared = _random_pieces(Random(seed))
        nets = sorted(_live(pieces, declared))
        try:
            started = _started(pieces, declared, nets)
        except ValueError as refusal:
            refused += 1
            assert "OPERATING_POINT" not in str(refusal) or _loops_of_settled_coils(pieces, set(nets)), seed
            continue
        compared += 1
        assert not _off(pieces, declared, nets, started), seed
    assert compared > 25, refused
