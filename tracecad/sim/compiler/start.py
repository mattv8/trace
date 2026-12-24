"""Start a transient from declared voltages without inventing a past.

The declared voltages are the only history of a run. While the solver looks for the operating point, they are held at
the capacitors of their nets. The circuit could not hold them itself, so a current that flows only for that reason
never existed. Which parts that concerns follows from the connections alone, never from a value:

- Ground and nodes held by an ideal source are fixed. They separate what is on their two sides.
- An island is what any element connects without passing a fixed node. One without a declared net stays settled, with
  the currents of its coils and its heat. In all others coils and source leads start open and without current.
- A net at such a coil or lead receives the current that it carries after its first picosecond. This current fades as
  its own one rises. So the solver itself finds where a net starts that nothing but coils reaches. What is held does not
  need it, and what stores charge that nobody declared must not have it.
- A link lets a direct current pass on its own: a part with two terminals that is neither coil nor capacitor. Nodes
  joined by links form a group, which starts at one common history.
- A group stands if something feeds it. Otherwise it does not if an opened inductance or nothing but capacitors touches
  it: what it shows at time zero is then only that the inductance is open.
- What a part with more terminals passes on, the devices state in `StartFacts`. Whether it conducts at time zero is not
  a matter of connections, so a current that a source forces may not rely on it.
- An imported model is the elements inside it, between the nets of its pins, ground and nodes of its own. A source is
  its elements too: itself, its resistance, its lead and its contact.

A circuit remembers three things. The current of a coil starts at zero in a live island. The voltage of a capacitor has
to be known: both of its ends stand, or certain ways join them. A device starts cold or settled, or a note names it.
- Copper and the stray inductance of a resistor are wire. They start with the current of the operating point, which
  fits the held capacitors, and so does the capacitance of copper.
"""

from collections.abc import Iterable
from itertools import pairwise, permutations
from typing import NamedTuple

from .. import models
from ..connectivity import Element
from ..devices import start_facts
from .passives import inductances
from .stimuli import in_corner

_FIRST_STEP_S = 1e-12  # After it an inductance that starts without current carries V * _FIRST_STEP_S / L.
_WEAK_S = 1e-10  # Numerical: how firmly a net follows its inductances if its current could reach charge that nobody declared.
_OPEN_OHM = 1e18  # Numerical: an open inductance. 12 V drive 12 aA, far below every current that the solver looks at.
_LISTED = 12  # The nets that a note names before it only counts the others.
_GROUND = "0"
# The roles of a branch that join two nodes, that let a direct current pass for certain, and that may let it pass.
_JOINING = {"resistor", "link", "contact", "ideal"}
_CERTAIN = {"resistor", "ideal", "pin"}
_POSSIBLE = _CERTAIN | {"link", "device"}
# The roles that may let a current pass or not, however little.
_DOUBTFUL = {"link", "contact", "leak", "demand"}
# The roles that define the voltage of a node by themselves, and that pass on what the other node has.
_FEEDING = {"ideal", "forced"}
_PASSING = _JOINING | {"pin", "demand"}
# What the letters and sorts of an imported model are called here.
_PRIMITIVES = {"r": "resistor", "c": "capacitor", "l": "inductor", "d": "diode"}
# Why a branch is no certain way for a forced current.
_OBSTACLES = {"starts open": {"inductance", "contact"}, "may be open": {"link", "device"}}


class _Branch(NamedTuple):
    """What one element of the circuit or of the bench means for the start.

    The roles are `resistor` (also a closed short or contact), `link` (another part with two terminals), `device` (a part
    with more), `ideal` (the voltage of a source), `contact` (one that starts open), `pin` (from the net of a pin that
    drives to its rail), `leak` (of a pin), `inductance`, `capacitor`, `forced` (the current of a source) and `demand` (the
    current of a load, which fades with its voltage).
    """

    role: str
    nodes: tuple[str, ...]
    name: str = ""
    henry: float = 0.0


class _Pull(NamedTuple):
    """The first current of an inductance into one of its nets: `siemens` times the voltage from its other net to this one.

    It comes from ground. The nodes are those of nets, because a coil may be written as several elements.
    """

    into: str
    siemens: float
    other: str
    net: str


class DeclaredStart:
    """The start of a bench with `initial_v`, for one corner."""

    def __init__(self, parts: list[Element], bench: dict, corner: dict, nodes: dict):
        _refuse_unknown_nets(bench, nodes)
        self._parts, self._corner, self._nodes = parts, corner, nodes
        self._loads = bench["loads"]
        self._sources = [in_corner(source, corner) for source in bench["sources"]]
        self._volts = {nodes[net]: volts for net, volts in bench["initial_v"].items()}
        self._branches = [*self._part_branches(), *self._source_branches(), *self._load_branches(), *self._pad_branches(bench)]
        # A node inside an imported model is its own name.
        self._names = {node: node for branch in self._branches for node in branch.nodes} | {node: str(net) for net, node in nodes.items()}
        self._fixed = self._held_by_ideal_sources()
        islands = self._joined({branch.role for branch in self._branches})
        self._live = {node for island in islands if island & set(self._volts) for node in island}
        self._refuse_imported_inductances()
        self._groups = self._joined(_JOINING)
        self._held = frozenset(node for group in self._groups if group & set(self._volts) for node in group)
        self._refuse_trapped_currents()
        self._fallen = self._groups_that_fall()
        self._refuse_hidden_charge()

    # --- What the compiler asks for ---

    def surroundings(self, part: Element) -> dict:
        """The corner as this device sees it.

        `starts_cold` is set where a declared net belongs to the island of the device. It is not only about heat. A
        state that needs time to build up may then not claim more than the declared voltages show: heat starts at
        ambient, a fuse is intact, the ramp of a powered and enabled part starts where its output stands, and fault
        timers and latches start untripped. A device reads the flag in `context` and writes such a state as
        `(time>0) ? dynamics : consistent start`.

        `held_nodes` are the nodes that follow a declared voltage. A device that has to know whether its output is
        declared looks there and does not guess from the voltages.
        """
        if self._live.isdisjoint(part.nodes):
            return self._corner
        return {**self._corner, "starts_cold": True, "held_nodes": self._held}

    def lower(self, lines: list[str]) -> list[str]:
        """The circuit with every coil and lead of a live island open at time zero, and its first currents beside it.

        A net that nothing but coils reaches then starts where they share the voltages around it by their inductance,
        unless something that conducts holds against them.
        """
        opened, known = self._opened_elements()
        lowered = []
        for line in lines:
            name = line.split(maxsplit=1)[0]
            if name.startswith("l") and not name.startswith("lic") and name not in known:
                raise ValueError(f"INITIAL_V: the start of the inductance {name} is not known")
            lowered += _interrupted(line, opened[name]) if name in opened else [line]
        return lowered

    def _first_currents(self, resting: set[str]) -> dict[str, list[_Pull]]:
        """The first currents of each opened inductance into the nets whose voltage is not known, by the name of its branch.

        A capacitor takes no current at the operating point. A current into a net with charge that nobody declared would
        therefore charge it without end, so such a net gets none, nor does any that resistors join to it. Only if nothing
        ties the group to a held node may all currents enter at one node without flowing between the capacitor's ends.
        A held node separates the groups on its two sides. A pin that its part holds at rest stands there.
        """
        opened, held = self._opened(), self._fixed | set(self._volts)
        stored = {node for branch in self._branches if branch.role == "capacitor" for node in branch.nodes} - held
        certain = [set(branch.nodes) for branch in self._branches if branch.role in _CERTAIN]
        groups = self._merged(ends - held for ends in certain)
        tied = {node for ends in certain if ends & held for node in ends}
        loose = {node for group in self._fallen for node in group} - {node for group in groups if group & tied for node in group}
        charged = {node for group in groups if group & stored and not group <= loose for node in group}
        entrance = {node: min(group & set(self._nodes.values()), key=int) for group in groups if group & stored and group <= loose for node in group}
        known, weak = held | charged | resting, self._near_unknown_charge(charged, groups)
        whole = {node: sum(_FIRST_STEP_S / branch.henry for branch in opened if group & set(branch.nodes)) for group in groups for node in group}
        return {branch.name: [
            _Pull(entrance.get(net, net), _FIRST_STEP_S / branch.henry * (min(1.0, _WEAK_S / whole[net]) if net in weak else 1.0), other, net)
            for net, other in permutations(branch.nodes) if net not in known] for branch in opened}

    def _near_unknown_charge(self, charged: set[str], groups: list[set[str]]) -> set[str]:
        """The nodes from which a current could reach one of these through a junction, a part or a leak.

        Whether it does is not a matter of connections. So a net among them follows its inductances weakly: too little to
        charge much, but enough to decide the state of a transistor there. A held node takes every current itself.
        """
        ways = [set(branch.nodes) for branch in self._branches if branch.role in _DOUBTFUL]
        ways += [supplies | {output} for supplies, output in self._passed_on()]
        return _spread(charged, [ends - set(self._volts) - self._fixed for ends in ways + groups])

    def hold(self, parts: list[Element], loads: list[dict], located: dict) -> str:
        """The line that holds the declared voltages at the operating point.

        A voltage belongs to the charge, so it is held at every capacitor of its net, also behind copper. Each then
        takes over exactly the current that its hold had to supply. A net without a capacitor is held at its common
        node. `parts`, `loads` and `located` are those of the circuit with its copper.
        """
        held = {}
        for net_side, pad_side in zip(self._parts, parts, strict=True):
            if self._stores(net_side):
                held |= self._charged(net_side.nodes, pad_side.nodes)
        for load, placed in zip(self._loads, loads, strict=True):
            if load.get("capacitance_f"):
                held |= self._charged(self._ends(load), (located[placed["net"]], self._ends(load)[1]))
        covered = {net for net, _ in held.values()}
        held |= {net: (net, volts) for net, volts in self._volts.items() if net not in covered}
        return ".ic " + " ".join(f"v({node})={held[node][1]:.17g}" for node in sorted(held, key=int))

    def notes(self) -> list[str]:
        """What the user should know about this start, for the report."""
        cold = ("initial_v: in every section with a declared net, coils and leads start without current and parts at ambient "
                "temperature. Any other section starts settled.")
        notes = [cold]
        left = sorted({self._names[node] for branch in self._charges() for node in branch.nodes} - {
            self._names[node] for node in self._fixed | set(self._volts) if node in self._names})
        if left:
            notes.append(f"initial_v does not name every net that stores charge: {_listed(left)}. They start where the "
                         "declared nets and the sources leave them. For each coil or lead that reaches such a net through a junction, "
                         "a part or a leak, that can be off by 1.2 nA at 12 V times the resistance that feeds the net: 12 mV at 10 Mohm. "
                         "Declare its voltage to avoid that.")
        delayed = sorted(part.ref for part in self._parts
                         if start_facts(part.kind).settled_delays and not self._live.isdisjoint(part.nodes))
        if delayed:
            notes.append(f"initial_v: the delays of {' and '.join(delayed)} start as if the voltages at time zero had stood "
                         "for long.")
        return notes

    # --- The circuit as branches ---

    def _part_branches(self) -> Iterable[_Branch]:
        roles = {"capacitor": "capacitor", "inductor": "inductance", "resistor": "resistor"}
        for part in self._present():
            fault, sides = self._fault(part), start_facts(part.kind).sides
            if fault == "short":
                yield _Branch("resistor", part.nodes, part.ref)
            elif sides:
                yield from self._isolated_sides(part)
            else:
                other = "link" if len(part.nodes) == 2 else "device"
                yield _Branch(roles.get(part.kind, other), part.nodes, part.ref, part.parameters.get("value", 0.0) if part.kind == "inductor" else 0.0)

    def _present(self) -> list[Element]:
        present = [part for part in self._parts if part.nodes and part.kind not in ("port", "digital") and self._fault(part) != "open"]
        return [element for part in present for element in ([part] if self._fault(part) else _elements(part))]

    def _fault(self, part: Element) -> str | None:
        return self._corner.get("faults", {}).get(part.ref)

    def _isolated_sides(self, part: Element) -> Iterable[_Branch]:
        """The sides of a part that something else than a current couples, less the one that a fault opens."""
        facts, fault = start_facts(part.kind), self._fault(part)
        nodes = dict(zip(part.manifest["terminals"], part.nodes, strict=True))
        for place, side in enumerate(facts.sides):
            if facts.opened.get(fault) != place:
                role = "resistor" if facts.shorted.get(fault) == place else "device"
                yield _Branch(role, tuple(nodes[terminal] for terminal in side), part.ref)

    def _passed_on(self) -> Iterable[tuple[set[str], str]]:
        """Which nodes of a part together define the voltage of which other one."""
        for part in self._present():
            facts, nodes = start_facts(part.kind), dict(zip(part.manifest["terminals"], part.nodes, strict=True))
            place = facts.opened.get(self._fault(part))
            opened = set(facts.sides[place]) if place is not None else set()
            yield from (({nodes[supply] for supply in supplies}, nodes[output]) for supplies, output in facts.feeds
                        if opened.isdisjoint(supplies))

    def _resting(self) -> set[str]:
        """The nodes that a part holds near its ground until it runs."""
        return {node for part in self._present() for terminal, node in zip(part.manifest["terminals"], part.nodes, strict=True)
                if terminal in start_facts(part.kind).rests}

    def _source_branches(self) -> Iterable[_Branch]:
        """The elements of the sources, between the nodes that the compiler puts into their leads."""
        for source in (source for source in self._sources if source["kind"] == "current"):
            yield _Branch("forced", self._ends(source), f"source {source['id']}")
        for index, source in enumerate((source for source in self._sources if source["kind"] != "current"), 1):
            (net, back), name = self._ends(source), f"source {source['id']}"
            inside = [f"{node}{index}" for key, node in (("resistance_ohm", "src"), ("inductance_h", "lead"), ("contact", "gap")) if source.get(key)]
            places = [*inside, net]
            yield _Branch("ideal", (places[0], back), name)
            ways = pairwise(places)
            if source.get("resistance_ohm"):
                yield _Branch("resistor", next(ways), name)
            if source.get("inductance_h"):
                ends = next(ways)
                yield _Branch("inductance", ends, f"the lead of {name}", source["inductance_h"])
                if source.get("damping_ohm"):
                    yield _Branch("resistor", ends, name)
            if source.get("contact"):
                yield _Branch("contact" if source["contact"]["closed_s"][0][0] > 0 else "resistor", next(ways), name)

    def _load_branches(self) -> Iterable[_Branch]:
        scales = self._corner.get("load_scale", {})
        for load in self._loads:
            ends, name, scale = self._ends(load), f"the load at {load['net']}", scales.get(load.get("id"), 1)
            if load.get("resistance_ohm") and scale:
                yield _Branch("resistor", ends, name)
            if load.get("capacitance_f"):
                yield _Branch("capacitor", ends, name)
            if load.get("current") and scale:
                yield _Branch("demand", ends, name)

    def _pad_branches(self, bench: dict) -> Iterable[_Branch]:
        """A pin that drives at time zero ties its net to a rail. One that is released only leaks."""
        for pad in bench.get("pads") or []:
            (net, low), high, level = self._ends(pad), self._nodes[pad["supply_net"]], pad["states"][0]["level"]
            name = f"pad {pad['id']}"
            yield _Branch("device", (net, high, low), name)
            yield _Branch("leak", (net, low), name)
            if level != "Z":
                yield _Branch("pin", (net, high if level == "1" else low), name)

    def _ends(self, item: dict) -> tuple[str, str]:
        return self._nodes[item["net"]], self._nodes[item["return_net"]] if item.get("return_net") else _GROUND

    # --- What follows from them ---

    def _held_by_ideal_sources(self) -> set[str]:
        fixed, ideal = {_GROUND}, [branch.nodes for branch in self._branches if branch.role == "ideal"]
        while grown := {node for ends in ideal if not fixed.isdisjoint(ends) for node in ends} - fixed:
            fixed |= grown
        return fixed

    def _joined(self, roles: set[str]) -> list[set[str]]:
        """The sets of nodes that branches of these roles connect without passing a fixed node."""
        return self._merged(set(branch.nodes) for branch in self._branches if branch.role in roles)

    def _merged(self, ways: Iterable[set[str]]) -> list[set[str]]:
        """The sets of nodes that these ways connect without passing a fixed node."""
        found = [{node} for node in self._names if node not in self._fixed]
        for ends in ways:
            touched = [nodes for nodes in found if not nodes.isdisjoint(ends)]
            found = [nodes for nodes in found if nodes not in touched] + ([set().union(*touched)] if touched else [])
        return found

    def _opened(self) -> list[_Branch]:
        return [branch for branch in self._branches if branch.role == "inductance" and not self._live.isdisjoint(branch.nodes)]

    def _charges(self) -> list[_Branch]:
        """The capacitors of the live islands that hold a charge of their own. One whose ends certain ways join does not."""
        joined = self._joined(_CERTAIN)
        return [branch for branch in self._branches if branch.role == "capacitor" and not self._live.isdisjoint(branch.nodes)
                and not any(group.issuperset(branch.nodes) for group in joined)]

    def _stores(self, part: Element) -> bool:
        return not self._fault(part) and any(element.kind == "capacitor" for element in _elements(part))

    def _charged(self, net_side: tuple[str, ...], pad_side: tuple[str, ...]) -> dict[str, tuple[str, float]]:
        """The solver nodes of a capacitor on declared nets, each with its net and voltage."""
        return {pad: (net, self._volts[net]) for net, pad in zip(net_side, pad_side, strict=True) if net in self._volts}

    def _opened_elements(self) -> tuple[dict[str, list[_Pull]], set[str]]:
        """The first currents of the inductances that start open, by the names of their elements, and the names of all inductances."""
        resting = self._resting()
        opened, known, currents = {}, set(), self._first_currents(resting)
        for index, part in enumerate(self._parts):
            names = inductances(part, index)
            known |= set(names)
            if part.kind == "inductor" and part.ref in currents:
                # Keep the matrix entry at a resting switch pin. Without it, rounding the capacitor currents at a
                # raised return can swamp its small source current during dead time. The pin draws no first current.
                zeros = [_Pull(net, 0.0, other, net) for net, other in permutations(part.nodes) if net in resting]
                opened |= {name: currents[part.ref] + zeros for name, role in names.items() if role == "current"}
        for index, source in enumerate((source for source in self._sources if source["kind"] != "current"), 1):
            known.add(f"lsrc{index}")
            if (lead := f"the lead of source {source['id']}") in currents:
                opened[f"lsrc{index}"] = currents[lead]
        return opened, known

    # --- What cannot start ---

    def _refuse_hidden_charge(self) -> None:
        """The voltage of a capacitor at time zero is known if both of its ends stand."""
        unknown, loose = set(), set()
        for branch in self._charges():
            down = [node for node in branch.nodes if any(node in group for group in self._fallen)]
            if down:
                unknown.add(f"{branch.name} ({' to '.join(map(self._net_of, branch.nodes))})")
                loose |= set(map(self._net_of, down))
        if unknown:
            inside = loose - {self._names[node] for node in self._nodes.values()}
            advice = (f"Leave initial_v out: {_listed(sorted(inside))} lies inside an imported model" if inside
                      else f"Declare {'its voltage' if len(loose) == 1 else 'their voltages'} too")
            raise ValueError(f"INITIAL_V: the voltage of {_listed(sorted(unknown))} at time zero is not known, because only coils, "
                             f"leads or capacitors connect {_listed(sorted(loose))} to a source. They start without current, and a "
                             f"resistor to ground does not tell how a net was charged. {advice}")

    def _net_of(self, node: str) -> str:
        """The net that a node inside an imported model follows, or the name of the node."""
        nets = sorted(self._names[other] for group in self._groups if node in group for other in group & set(self._nodes.values()))
        return self._names[node] if node in self._nodes.values() or not nets else nets[0]

    def _groups_that_fall(self) -> list[set[str]]:
        """The groups that do not stand: nothing feeds them, and an opened inductance or nothing but capacitors touches them.

        A declared voltage feeds, and a source that some way ties to a fixed node: one that floats states only a difference.
        Both reach through links and loads. A part feeds its output if all its supplies stand and one of them is fed, and a
        pin that drives feeds its net if its rail stands. What a part holds at rest stands without being fed.
        """
        touched = {node for branch in self._opened() for node in branch.nodes}
        tied = {node for branch in self._branches if branch.role not in ("capacitor", "inductance", "forced") for node in branch.nodes}
        resting = self._resting()
        suspects = [group for group in self._groups if not group & resting and (group & touched or not group & tied)]
        ways = [set(branch.nodes) for branch in self._branches if branch.role in _PASSING]
        parts, pins = list(self._passed_on()), [branch.nodes for branch in self._branches if branch.role == "pin"]
        sources = {node for branch in self._branches if branch.role in _FEEDING for node in branch.nodes}
        fed = (set(self._volts) | sources & _spread(self._fixed, ways)) - {_GROUND}
        while True:
            fallen = [group for group in suspects if not group & fed]
            down = {node for group in fallen for node in group}
            grown = {node for ends in ways if ends & fed for node in ends}
            grown |= {output for supplies, output in parts if supplies & fed and not supplies & down}
            grown |= {net for net, rail in pins if rail not in down}
            if grown <= fed | {_GROUND}:
                return fallen
            fed |= grown - {_GROUND}

    def _refuse_trapped_currents(self) -> None:
        """A current that somebody asks for needs a way at time zero, and one that goes on when the hold is released.

        The way leads from one end to the other. All fixed nodes are one node for it, because their sources close it.
        """
        for branch in self._branches:
            if branch.role not in ("forced", "demand"):
                continue
            passing = _CERTAIN if branch.role == "forced" else _POSSIBLE
            for node, other in permutations(branch.nodes):
                reached = self._without_a_way(node, other, passing) if node in self._live else set()
                if reached:
                    raise ValueError(f"INITIAL_V: the current of {branch.name} has no certain way at time zero{self._obstacles(reached, passing)}. "
                                     "Give its net a capacitor to a fixed net and declare its voltage, or leave initial_v out")

    def _without_a_way(self, start: str, end: str, passing: set[str]) -> set[str]:
        """The nodes that a current reaches without finding its other end or a fixed node, or none if it finds one.

        A held node takes it only while it is held. From there on its capacitors have to lead further.
        """
        seen, todo = set(), {(start, False)}
        while todo:
            node, held = todo.pop()
            if node in self._fixed or node == end:
                return set()
            held = held or node in self._volts
            seen |= {(node, held)}
            roles = passing | {"capacitor"} if held else passing
            todo |= {(other, held) for branch in self._branches if branch.role in roles and node in branch.nodes for other in branch.nodes} - seen
        return {node for node, _ in seen}

    def _obstacles(self, reached: set[str], passing: set[str]) -> str:
        """What stands where the current would have to go on, with the reason."""
        found = []
        for reason, roles in _OBSTACLES.items():
            names = sorted({branch.name for branch in self._branches
                            if branch.role in roles - passing and not reached.isdisjoint(branch.nodes)})
            if names:
                verb, rest = reason.split(maxsplit=1)
                verb = verb if len(names) == 1 or verb == "may" else "start"
                found.append(f"{' and '.join(names)}, which {verb} {rest}")
        return f": only through {', and '.join(found)}" if found else ""

    def _refuse_imported_inductances(self) -> None:
        for part in self._parts:
            if part.kind == "subckt" and not self._live.isdisjoint(part.nodes) and any(
                    element.kind == "inductor" for element in _elements(part)):
                raise ValueError(f"INITIAL_V: {part.ref}: the current in an inductance of an imported model cannot be started")


def _elements(part: Element) -> list[Element]:
    """The part itself, or the elements of an imported model. Its own nodes are named after it."""
    if part.kind != "subckt":
        return [part]
    lines = [line.split() for line in part.manifest["spice"].lower().splitlines()[1:-1]]
    sorts = {words[1]: words[2] for words in lines if words[0] == ".model"}
    places = {"0": _GROUND} | dict(zip(map(str.lower, part.manifest["terminals"]), part.nodes, strict=True))
    found = []
    for name, *ends, value in (words for words in lines if words[0] != ".model"):
        nodes = tuple(places.get(end, f"{part.ref}: {end}") for end in ends)
        kind = _PRIMITIVES.get(name[0]) or _PRIMITIVES.get(sorts[value], sorts[value])
        manifest = models.inspect(kind)
        found.append(Element(part.ref, kind, nodes[:len(manifest["terminals"])], {}, manifest))
        # The bulk of a transistor meets its channel in two junctions.
        found += [Element(part.ref, "diode", (bulk, end), {}, models.inspect("diode")) for bulk in nodes[3:] for end in (nodes[0], nodes[2])]
    return found


def _spread(start: set[str], ways: list[set[str]]) -> set[str]:
    """The nodes that these ways reach from any of the start nodes."""
    reached = set(start)
    while grown := {node for ends in ways if ends & reached for node in ends} - reached:
        reached |= grown
    return reached


def _refuse_unknown_nets(bench: dict, nodes: dict) -> None:
    items = (*bench["sources"], *bench["loads"], *(bench.get("pads") or []))
    named = {*bench["initial_v"], *(item[key] for item in items for key in ("net", "return_net", "supply_net") if item.get(key) is not None)}
    unknown = sorted(str(net) for net in named if net not in nodes)
    if unknown:
        raise ValueError(f"UNKNOWN_NET: {', '.join(unknown)}")


def _listed(names: list[str]) -> str:
    return ", ".join(names[:_LISTED]) + (f" and {len(names) - _LISTED} more" if len(names) > _LISTED else "")


def _interrupted(line: str, pulls: list[_Pull]) -> list[str]:
    """An inductance that is open while the operating point is solved, and connected from then on.

    Its first currents fade during the first picosecond as its own current rises, so their sum goes on evenly. Each has a
    node of its own: entries between the nets of a coil would stay in the solver's matrix for the whole run, and with some of
    them it did not get past a diode that turns off. The switch is a voltage, not a conductance: it is an exact short after
    the start and adds no rounding to a small current.
    """
    name, first, second, value = line.split(maxsplit=3)
    begin = f"start{name}"
    lines = [f"{name} {first} {begin} {value}", f"b{begin} {begin} {second} v=(time>0) ? 0 : {_OPEN_OHM:g}*i(b{begin})"]
    for number, pull in enumerate(pulls, 1):
        across = f"{begin}across{number}"
        if pull.siemens == 0:
            lines.append(f"b{across} 0 {pull.net} i=0*v({pull.other},{pull.net})")
            continue
        lines += [f"b{across} {across} 0 v=(time<{_FIRST_STEP_S:g}) ? (1-time/{_FIRST_STEP_S:g})*v({pull.other},{pull.net}) : 0",
                  f"g{across} 0 {pull.into} {across} 0 {pull.siemens:.9g}"]
    return lines
