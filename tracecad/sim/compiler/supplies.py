"""Which nets carry a wrong current because an ideal block draws no supply current.

The current that such a block delivers comes out of its return pin instead of its supply pin. So the way from a bench source
to the supply pin lacks it, and the way from the return pin to a source or ground has too much. The ways follow from a small
network of the parts that pass a direct current: it is driven at the pin with 1 A, and a net counts if it passes a share of it.
A divider or a load beside a rail is a dead end there and carries nothing, and parallel ways share.
"""

from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from .stimuli import in_corner

# Their supply, return and output.
IDEAL = {"regulator": ("in", "gnd", "out"), "opamp": ("vp", "vn", "out"), "comparator": ("vp", "vn", "out"), "digital": ("vp", "vn", "out")}
# Terminals between which other parts pass a supply current, either way or only from the first to the second.
_EITHER_WAY = {"resistor": [("p", "n")], "inductor": [("p", "n")], "switch": [("p", "n")], "aqy212sx": [("a", "b")], "nmos": [("d", "s")],
               "pmos": [("d", "s")], "tps2116": [("out1", "out2")], "fuse0466": [("p", "n")], "thermal_fuse": [("p", "n")]}
_ONE_WAY = {"diode": [("a", "k")], "led": [("a", "k")], "ss110": [("a", "k")], "npn": [("c", "e")], "pnp": [("e", "c")],
            "ap2112": [("vin", "out")], "tps2116": [("in1", "out1"), ("in2", "out1")], "power_mux": [("in1", "out"), ("in2", "out")],
            "tps63802": [("vin", "l1"), ("l2", "vout")],
            **{kind: [("vin", "sw")] for kind in ("lmr36510a", "lmr36510a_switching", "buck_averaged", "buck_switching")},
            **{kind: [(supply, output)] for kind, (supply, _, output) in IDEAL.items()}}
_OPEN_FAULTS = {"open", "contact_open"}
_WIRE_OHM = 0.01  # Any other part than a resistor, and the least of a resistor.
_IDEAL_OHM = 1e-6  # So stiff that nothing behind a net that an ideal source holds counts.
_SUPPLY_SHARE = 1e-3  # A way that carries less than this share is a pull-up or a bleeder beside the supply.


@dataclass(frozen=True)
class _Way:
    start: str
    end: str
    siemens: float
    is_one_way: bool


@dataclass
class Error:
    """What is wrong on one net: the blocks with their amperes, or None where the size is unknown, and the nets it is there for."""

    blocks: dict[str, float | None] = field(default_factory=dict)
    supplied: set[str] = field(default_factory=set)
    returned: set[str] = field(default_factory=set)

    @property
    def amperes(self) -> float | None:
        return None if None in self.blocks.values() else sum(self.blocks.values())

    def sentence(self, net: str) -> str:
        is_single = len(self.blocks) == 1
        subject = " and ".join(sorted(self.blocks)) + (" is an ideal block: its" if is_single else " are ideal blocks: their")
        roles = [f"{does} {' and '.join(sorted(nets))}" for does, nets in (("feeds", self.supplied), ("takes the return current of", self.returned)) if nets]
        role = f", which {' and '.join(roles)}," if roles else ""
        size = "an unknown amount" if self.amperes is None else f"up to {self.amperes:.2g} A"
        return (f"{subject} output current comes out of the ground pin instead of the supply pin, "
                f"so the current in {net}{role} is wrong by {size}.")


def errors(design: dict, bench: dict, corner: dict, parameters: dict[str, dict], delivered: dict[str, float | None]) -> dict[str, Error]:
    """The error of each net, from the values of all parts and what each ideal block delivers at most, in amperes."""
    spec, pins = design["simulation_spec"], {part["ref"]: part["pins"] for part in design["components"]}
    ways, found = _ways(design, corner, parameters), defaultdict(Error)
    feeds = defaultdict(float)
    for source in (in_corner(source, corner) for source in bench["sources"]):
        if source["kind"] != "current":
            for net in (source["net"], source.get("return_net", spec["ground"])):
                feeds[net] += 1 / max(source.get("resistance_ohm") or 0, _IDEAL_OHM)
    drains = {**feeds, spec["ground"]: 1 / _IDEAL_OHM}
    feeds.pop(spec["ground"], None)
    for ref, amperes in delivered.items():
        binding = spec["bindings"][ref]
        supply, back = (pins[ref][binding["pin_map"][terminal]] for terminal in IDEAL[binding["model"]][:2])
        for net in _passed(supply, -1, [way for way in ways if spec["ground"] not in (way.start, way.end)], feeds):
            found[net].blocks[ref] = amperes
            found[net].supplied |= {supply} - {net}
        for net in {back} if back == spec["ground"] else _passed(back, 1, ways, drains):
            found[net].blocks[ref] = amperes
            found[net].returned |= {back} - {net}
    return dict(found)


def _ways(design: dict, corner: dict, parameters: dict[str, dict]) -> list[_Way]:
    pins, found = {part["ref"]: part["pins"] for part in design["components"]}, []
    for ref, binding in design["simulation_spec"]["bindings"].items():
        if corner.get("faults", {}).get(ref) in _OPEN_FAULTS:
            continue
        ohm = parameters[ref].get("value", _WIRE_OHM) if binding["model"] == "resistor" else _WIRE_OHM
        for table, is_one_way in ((_EITHER_WAY, False), (_ONE_WAY, True)):
            for ends in table.get(binding["model"], ()):
                start, end = (pins[ref][binding["pin_map"][terminal]] for terminal in ends)
                if start != end:
                    found.append(_Way(start, end, 1 / max(ohm, _WIRE_OHM), is_one_way))
    return found


def _passed(net: str, driven: int, ways: list[_Way], ends: dict[str, float]) -> set[str]:
    """The nets that a current of 1 A into this net, or -1 A out of it, passes on its way between here and the ends."""
    while True:
        adjacency = defaultdict(list)
        for way in ways:
            adjacency[way.start].extend((way.start, way.end))
            if way.end != way.start:
                adjacency[way.end].extend((way.start, way.end))
        reached, todo = {net}, [net]
        while todo:
            here = todo.pop()
            beside = {other for other in adjacency[here]} - reached
            reached |= beside
            todo += beside
        if reached.isdisjoint(ends):
            return {net}
        volts, used = _solved(net, driven, sorted(reached), ways, ends), [way for way in ways if way.start in reached]
        amperes = {way: (volts[way.start] - volts[way.end]) * way.siemens for way in used}
        backwards = [way for way in used if way.is_one_way and amperes[way] < -_SUPPLY_SHARE]
        if not backwards:
            break
        selected = min(backwards, key=amperes.__getitem__)
        ways = [way for way in ways if way is not selected]
    through = {name: abs(volts[name]) * ends.get(name, 0) for name in reached}
    for way in used:
        for name in (way.start, way.end):
            through[name] += abs(amperes[way])
    return {net} | {name for name, total in through.items() if total / 2 >= _SUPPLY_SHARE}


def _solved(net: str, driven: int, names: list[str], ways: list[_Way], ends: dict[str, float]) -> dict[str, float]:
    place = {name: index for index, name in enumerate(names)}
    matrix, current = np.diag([ends.get(name, 0.0) for name in names]), np.zeros(len(names))
    current[place[net]] = driven
    for way in ways:
        if way.start in place:
            first, second = place[way.start], place[way.end]
            matrix[[first, second], [first, second]] += way.siemens
            matrix[[first, second], [second, first]] -= way.siemens
    return dict(zip(names, np.linalg.solve(matrix, current).tolist(), strict=True))
