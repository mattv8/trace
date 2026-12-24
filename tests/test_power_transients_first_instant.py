"""A net without charge between inductances starts at its exact first instant, whatever else touches it.

Every combination of what reaches the net and of what leads out of it, and a random campaign over whole circuits. The truth
comes from `first_instant`, which knows neither the solver nor the rules of the start.
"""

from dataclasses import dataclass, field
from random import Random

import pytest
from first_instant import Element, voltages
from power_transients_reference import circuit, part, run, voltage

SUPPLY_V, HELD_V, OUT_V = 12.0, 2.0, 1.0
WITHIN_V = 2e-3
LATE = {"closed_s": [[0.5, 1.0]], "closed_ohm": 0.02, "open_ohm": 1e9, "transition_s": 1e-8}
CLOSED = LATE | {"closed_s": [[0.0, 1.0]]}


@dataclass(frozen=True)
class Piece:
    """Some parts, sources and pins of a design, and the same as elements of the exact circuit."""

    parts: dict = field(default_factory=dict)
    sources: tuple = ()
    pads: tuple = ()
    elements: tuple = ()


def _coil(ref: str, first: str, second: str, microhenry: float) -> Piece:
    return Piece({ref: part("inductor", f"{microhenry:g}uH", p=first, n=second)}, elements=(Element("coil", first, second, microhenry * 1e-6),))


def _lead(**contact) -> Piece:
    """5 V behind 0.5 ohm and 20 uH. An open contact takes all of it out of the exact circuit."""
    source = {"id": "lead", "net": "AUX", "kind": "dc", "value": 5.0, "resistance_ohm": 0.5, "inductance_h": 20e-6, **contact}
    elements = (Element("voltage", "SRC", "0", 5.0), Element("resistor", "SRC", "LEAD", 0.5), Element("coil", "LEAD", "AUX", 20e-6))
    return Piece(sources=(source,), elements=() if contact.get("contact") == LATE else elements)


def _pin(low: str) -> Piece:
    """A released pin, whose leakage of 1 Gohm goes to its return."""
    pad = {"id": "pin", "net": "AUX", "supply_net": "VIN", "return_net": low, "high_ohm": 25.0, "low_ohm": 25.0, "edge_s": 1e-9, "states": [{"time_s": 0.0, "level": "Z"}]}
    return Piece(pads=(pad,), elements=(Element("resistor", "AUX", low, 1e9),))


def _out(conducting: dict, low: str) -> Piece:
    """A part that conducts from AUX to another net, perhaps next to nothing. Without a current both have the same voltage."""
    return Piece({"W1": conducting}, elements=(Element("resistor", "AUX", low, 1e3),))


REACHING = {
    "coil": [_coil("L1", "VIN", "AUX", 10)], "two-coils": [_coil("L1", "VIN", "AUX", 10), _coil("L2", "AUX", "OUT", 30)],
    "lead": [_lead()], "lead-with-contact": [_lead(contact=CLOSED)], "lead-behind-open-contact": [_lead(contact=LATE)],
    "coil-and-lead": [_coil("L1", "VIN", "AUX", 10), _lead()],
    "coil-and-lead-behind-open-contact": [_coil("L1", "VIN", "AUX", 10), _coil("L2", "AUX", "OUT", 30), _lead(contact=LATE)]}
JUNCTION_V = 0.5  # At the most, for the nanoamperes that a tie lets through.
LEAVING = {
    "nothing": Piece(),
    **{f"{name}-to-{low}": _out(make(low), low) for low in ("GND", "REF", "VIN") for name, make in {
        "resistor": lambda low: part("resistor", "1k", p="AUX", n=low), "100-megohm": lambda low: part("resistor", "100meg", p="AUX", n=low),
        "open-switch": lambda low: part("switch", p="AUX", n=low, cp="GND", cn="GND"),
        "open-relay": lambda low: part("aqy212sx", a="AUX", b=low, anode="GND", cathode="GND")}.items()},
    **{f"pin-to-{low}": _pin(low) for low in ("GND", "REF")}}


def _first_sample(pieces: list[Piece], declared: dict[str, float], nets: list[str]) -> dict[str, float]:
    parts = {ref: item for piece in pieces for ref, item in piece.parts.items()}
    sources = [{"id": "vin", "net": "VIN", "kind": "dc", "value": SUPPLY_V}, *(source for piece in pieces for source in piece.sources)]
    pads = [pad for piece in pieces for pad in piece.pads]
    parts |= {f"C{net}": part("capacitor", "1uF", p=net, n="GND") for net in declared} | {"RVIN": part("resistor", "1k", p="VIN", n="GND")}
    bench = {"duration_s": 1e-15, "step_s": 1e-15, "initial_v": declared, "sources": sources, "probes": [voltage(net) for net in nets]}
    traces = run(circuit(parts, bench | ({"pads": pads} if pads else {}))).traces
    return {net: traces[net][0] for net in nets}


def _exact(pieces: list[Piece], declared: dict[str, float]) -> dict[str, float]:
    known = {"VIN": SUPPLY_V, **declared}
    elements = [*(Element("voltage", net, "0", volts) for net, volts in known.items()), *(item for piece in pieces for item in piece.elements)]
    return voltages([item._replace(first=item.first.replace("GND", "0"), second=item.second.replace("GND", "0")) for item in elements])


@pytest.mark.parametrize("inside", ["one-net", "two-nets"])
@pytest.mark.parametrize("leaving", LEAVING)
@pytest.mark.parametrize("reaching", REACHING)
def test_a_net_without_charge_starts_at_its_exact_first_instant(reaching, leaving, inside):
    """A gate sits on the net. It takes no current, but its transistor belongs to the section of a declared net.

    Where nothing at all reaches the net, it starts at ground.
    """
    pieces = [*REACHING[reaching], LEAVING[leaving], *_gate(inside)]
    declared = {"OUT": OUT_V, "REF": HELD_V}
    nets = ["AUX"] if inside == "one-net" else ["AUX", "FAR"]
    try:
        exact = _exact(pieces, declared)
    except ValueError:
        exact = {}
    first = _first_sample(pieces, declared, nets)
    assert first == pytest.approx({net: exact.get(net, 0.0) for net in nets}, abs=WITHIN_V)


@pytest.mark.parametrize("inside", ["one-net", "two-nets"])
@pytest.mark.parametrize("low", ["GND", "REF", "VIN"])
@pytest.mark.parametrize("junction", ["diode", "reversed-diode", "transistor"])
@pytest.mark.parametrize("reaching", REACHING)
def test_a_junction_at_a_net_without_charge_counts_only_while_it_conducts(reaching, junction, low, inside):
    parts = {"diode": {"W1": part("diode", a="AUX", k=low)}, "reversed-diode": {"W1": part("diode", a=low, k="AUX")},
             "transistor": {"W1": part("npn", c="NC", b=low, e="AUX"), "RC": part("resistor", "1k", p="NC", n="AUX")}}[junction]
    declared = {"OUT": OUT_V, "REF": HELD_V}
    pieces = [*REACHING[reaching], *_gate(inside)]
    try:
        alone = _exact(pieces, declared)["AUX"]
    except (KeyError, ValueError):
        alone = 0.0
    start = _first_sample([*pieces, Piece(parts)], declared, ["AUX"])["AUX"]
    other = {"GND": 0.0, "REF": HELD_V, "VIN": SUPPLY_V}[low]
    conducts = alone > other if junction == "diode" else alone < other
    if conducts:
        assert abs(start - other) < JUNCTION_V
        assert min(alone, other) <= start <= max(alone, other)
    else:
        assert start == pytest.approx(alone, rel=1e-3, abs=5e-3)


def _gate(inside: str) -> list[Piece]:
    """A transistor whose gate takes no current, at the net or behind 1 ohm. It belongs to the section of a declared net."""
    gate = Piece({"Q1": part("nmos", d="D", g="AUX" if inside == "one-net" else "FAR", s="GND"), "RD": part("resistor", "1k", p="REF", n="D")})
    return [gate] if inside == "one-net" else [gate, Piece({"RF": part("resistor", "1", p="AUX", n="FAR")}, elements=(Element("resistor", "AUX", "FAR", 1.0),))]


@pytest.mark.parametrize("far", ["GND", "REF", "AUX"])
def test_a_floating_supply_whose_contact_closes_later_does_not_stop_the_start(far):
    """Only nodes inside its lead lie between the lead and the open contact. Nobody sees them, and nothing needs them."""
    source = {"id": "cell", "net": far, "return_net": "OUT", "kind": "dc", "value": 5.0, "inductance_h": 10e-6, "contact": LATE}
    pieces = [Piece(sources=(source,)), _coil("L1", "AUX", "OUT", 10)]
    assert _first_sample(pieces, {"OUT": -2.0, "REF": HELD_V}, ["OUT", "AUX"]) == pytest.approx({"OUT": -2.0, "AUX": -2.0}, abs=WITHIN_V)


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
        elements += [] if late else [Element("coil", f"LEAD{number}", end, source["inductance_h"])]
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
def test_random_circuits_start_at_their_exact_first_instant(batch):
    compared = refused = 0
    for seed in range(batch * 100, batch * 100 + 100):
        pieces, declared = _random_pieces(Random(seed))
        nets = sorted(_live(pieces, declared))
        try:
            first = _first_sample(pieces, declared, nets)
        except ValueError as refusal:
            refused += 1
            assert "OPERATING_POINT" not in str(refusal) or _loops_of_settled_coils(pieces, set(nets)), seed
            continue
        try:
            exact = _exact(pieces, declared)
        except ValueError:
            continue  # An open contact leaves a net without any way.
        compared += 1
        assert first == pytest.approx({net: exact.get(net, 0.0) for net in nets}, abs=WITHIN_V * max(1.0, *map(abs, exact.values()))), seed
    assert compared > 25, refused
