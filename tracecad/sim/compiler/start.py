"""Start a transient from declared voltages without inventing a past.

ngspice holds the declared nets while it solves the operating point. The circuit could not hold them itself, so a
current that flows only for that reason is no history, and every inductance starts without current. Devices handle
their own states; they find `starts_cold` in their corner.
"""

from typing import NamedTuple

from ..connectivity import Element
from .passives import inductances
from .stimuli import in_corner

# Less than this joins two nets: while one is held, the other follows it.
JOINED_OHM = 10.0
# The largest settled current that an inductance may lose at the start.
LOST_A = 1e-3
_OPEN_OHM, _BRIDGE_S = 1e9, 1e6  # Numerical: an interrupted inductance, and the bridge around another one.
_LISTED = 12  # The nets that a note names before it only counts the others.
_LOW_DROP = {"fuse0466", "thermal_fuse", "diode", "led", "ss110"}


class Winding(NamedTuple):
    """An element that carries the current of an inductance.

    Without an owner it is the stray inductance of a resistor or of copper, whose current is too small to matter.
    """

    ends: tuple[str, ...] = ()
    owner: str = ""
    nets: str = ""


class DeclaredStart:
    """The start of a bench with `initial_v`, for one corner."""

    def __init__(self, parts: list[Element], bench: dict, corner: dict, nodes: dict):
        self._parts, self._loads, self._nodes = parts, bench["loads"], nodes
        self._names = {node: str(net) for net, node in nodes.items()}
        self._sources = [in_corner(source, corner) for source in bench["sources"]]
        self._faults = corner.get("faults", {})
        self._declared = {nodes[net] for net in bench["initial_v"]}
        self._held = self._joined()
        self._refuse_unknown_starts()

    @property
    def held(self) -> frozenset[str]:
        """The solver nodes with a declared voltage, and those that follow them."""
        return frozenset(self._held)

    def notes(self) -> list[str]:
        """What the user should know about this start, for the report."""
        notes = ["initial_v: coils and leads start without current, and every part at ambient temperature."]
        left = sorted(self._names[node] for node in self._storing() - self._declared)
        if left:
            listed = ", ".join(left[:_LISTED]) + (f" and {len(left) - _LISTED} more" if len(left) > _LISTED else "")
            notes.append(f"initial_v does not name every net that stores charge: {listed}. They start where the declared "
                         "nets and the sources leave them, with every coil at a declared net open.")
        return notes

    def lower(self, lines: list[str]) -> tuple[list[str], list[dict]]:
        """The circuit with every inductance held without current at time zero, and the guards of that start."""
        windings, states = self._windings(), self._states()
        lowered, guards = [], []
        for line in lines:
            name = line.split(maxsplit=1)[0]
            winding = windings.get(name, Winding() if name.startswith("lic") else None)
            if winding is None:
                if name.startswith("l") and name not in states:
                    raise ValueError(f"INITIAL_V: the start of the inductance {name} is not known")
                lowered.append(line)
                continue
            lowered += _interrupted(line)
            if self._held.isdisjoint(winding.ends):
                lowered += _bridge(line)
                if winding.owner:
                    kept, guard = _lost_current(name, winding)
                    lowered += kept
                    guards.append(guard)
        return lowered, guards

    def _windings(self) -> dict[str, Winding]:
        """The windings of the parts and of the leads, by the name of their element."""
        found = {}
        for index, part in enumerate(self._parts):
            nets = " or ".join(self._names[node] for node in part.nodes if node != "0" and node in self._names)
            for name, role in inductances(part, index).items():
                if role == "current":
                    found[name] = Winding(part.nodes, *((part.ref, nets) if part.kind == "inductor" else ()))
        for index, source in enumerate((source for source in self._sources if source["kind"] != "current"), 1):
            found[f"lsrc{index}"] = Winding(self._ends(source), f"the lead of source {source['id']}", str(source["net"]))
        return found

    def _states(self) -> set[str]:
        return {name for index, part in enumerate(self._parts)
                for name, role in inductances(part, index).items() if role == "state"}

    def _ends(self, item: dict) -> tuple[str, str]:
        return self._nodes[item["net"]], self._nodes[item["return_net"]] if item.get("return_net") else "0"

    def _storing(self) -> set[str]:
        """Nodes that a capacitor of the circuit or of the bench keeps at their voltage."""
        capacitors = [part.nodes for part in self._parts if part.kind == "capacitor" and part.ref not in self._faults]
        capacitors += [self._ends(load) for load in self._loads if load.get("capacitance_f")]
        return {node for ends in capacitors for node in ends} - {"0"}

    def _joined(self) -> set[str]:
        """The declared nodes and those that follow them through a low resistance or a single junction."""
        links = [part.nodes for part in self._parts if len(part.nodes) == 2 and self._conducts(part)]
        links += [self._ends(source) for source in self._sources if source["kind"] != "current"
                  and source.get("resistance_ohm", 0) < JOINED_OHM and not {"inductance_h", "contact"} & set(source)]
        held, todo = set(self._declared), list(self._declared)
        while todo:
            node = todo.pop()
            beyond = {other for ends in links if node in ends and "0" not in ends for other in ends} - held
            held |= beyond
            todo += beyond
        return held

    def _conducts(self, part: Element) -> bool:
        fault = self._faults.get(part.ref)
        if fault is not None:
            return fault == "short"
        return part.kind in _LOW_DROP or (part.kind == "resistor" and part.parameters["value"] < JOINED_OHM)

    def _refuse_unknown_starts(self) -> None:
        for part in self._parts:
            if part.kind == "subckt" and any(line[0] in "lL" for line in part.manifest["spice"].splitlines()[1:-1]):
                raise ValueError(f"INITIAL_V: {part.ref}: the current in an inductance of an imported model cannot be started")
        for source in self._sources:
            if source["kind"] == "current" and not all(map(self._takes_current, self._ends(source))):
                raise ValueError(f"INITIAL_V: at the start only an inductance could take the current of source {source['id']}. "
                                 "Declare the voltage of its net")

    def _takes_current(self, start: str) -> bool:
        """Whether a current into this node has a path that is neither an inductance nor an undeclared capacitor."""
        groups = [part.nodes for part in self._parts if part.kind not in ("inductor", "capacitor", "port")
                  and self._faults.get(part.ref) != "open"]
        groups += [self._ends(item) for item in (*self._sources, *self._loads)
                   if item.get("kind") != "current" and "inductance_h" not in item]
        seen, todo = set(), [start]
        while todo:
            node = todo.pop()
            if node == "0" or node in self._declared:
                return True
            seen.add(node)
            todo += [other for group in groups if node in group for other in group if other not in seen]
        return False


def _interrupted(line: str) -> list[str]:
    """An inductance that is open while the operating point is solved, and connected from then on.

    A net behind it starts where the rest of the circuit leaves it. The switch is a voltage, not a conductance: it is
    an exact short after the start and adds no rounding to a small current.
    """
    name, first, second, value = line.split(maxsplit=3)
    begin = f"start{name}"
    return [f"{name} {first} {begin} {value}",
            f"b{begin} {begin} {second} v=(time>0) ? 0 : {_OPEN_OHM:g}*i(b{begin})"]


def _bridge(line: str) -> list[str]:
    """A path around an inductance at time zero, so that the nets behind it keep the voltage of the settled circuit."""
    name, first, second, _ = line.split(maxsplit=3)
    bridge = f"bridge{name}"
    return [f"v{bridge} {first} {bridge} 0",
            f"b{bridge} {bridge} {second} i=(time>0) ? 0 : {_BRIDGE_S:g}*v({bridge},{second})"]


def _lost_current(name: str, winding: Winding) -> tuple[list[str], dict]:
    """Remember the settled current of a bridge, which the start does not keep, and refuse the run if it matters."""
    lost = f"lost{name}"
    lines = [f"b{lost} 0 {lost} i=(time>0) ? 0 : 1m*(i(vbridge{name})-v({lost}))",
             f"c{lost} {lost} 0 1u", f"r{lost} {lost} 0 1e12"]
    return lines, {"quantity": f"v({lost})", "limit": LOST_A, "message": (
        f"INITIAL_V: {winding.owner} carries more than {LOST_A * 1e3:g} mA in the settled circuit, which this start does "
        f"not keep. Declare the voltage of {winding.nets} too, or leave initial_v out")}
