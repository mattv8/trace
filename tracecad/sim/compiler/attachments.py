"""Which elements of a compiled circuit meet at which terminal, so that a run also shows the current of every pad.

A deck line does not say which terminal of a part a node stands for, because two terminals can share a node. So each part
is emitted a second time with nodes that compare like the real ones but are written as marks. Both times the device makes the same
decisions, and the marks show where its terminals went.
"""

import re
from dataclasses import dataclass, replace

from ..connectivity import Element
from . import Assembly, emit_part

# How far the solver's own value of an element's current can be trusted.
EXACT, STORED, ITERATED, UNKNOWN = range(4)
_NODE_COUNT = {"q": 3, "m": 3}
_RANK = {"c": STORED, "d": ITERATED, "q": ITERATED, "m": ITERATED}
_BRANCHES = "vleh"  # Elements whose current is an unknown of the solver.
_DEVICE_CURRENTS = {"q": ("ic", "ib"), "m": ("id",), "d": ("id",), "i": ("current",)}
_SUFFIXES = {"meg": 1e6, "t": 1e12, "g": 1e9, "k": 1e3, "m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15}
_MARK = re.compile(r"§(\d+)§")


class _Marked(str):
    """A node that compares like itself and is written as the position of a terminal."""

    __slots__ = ("mark",)

    def __new__(cls, node: str, position: int):
        marked = super().__new__(cls, node)
        marked.mark = f"§{position}§"
        return marked

    def __str__(self) -> str:
        return self.mark

    def __format__(self, _: str) -> str:
        return self.mark


@dataclass(frozen=True)
class Component:
    """One element of the circuit, with the vectors that hold its current.

    The current enters at the first node and leaves at the second. A transistor has three nodes and a vector for each of
    the currents that enter its first ones.
    """

    name: str
    nodes: tuple[str, ...]
    value: str
    is_reversed: bool = False  # The solver states the drain current of a P-channel transistor the other way round.

    @property
    def sort(self) -> str:
        return self.name[0]

    @property
    def magnitude(self) -> float:
        """The last number of the line: a resistance, capacitance or transconductance."""
        text = self.value.split()[-1].lower()
        digits, factor = next(((text.removesuffix(suffix), factor) for suffix, factor in _SUFFIXES.items() if text.endswith(suffix)), (text, 1.0))
        return float(digits) * factor

    @property
    def is_forced_voltage(self) -> bool:
        return self.sort in _BRANCHES or self.sort == "b" and self.value.startswith("v")

    @property
    def rank(self) -> int:
        return ITERATED if self.sort == "b" and not self.is_forced_voltage else _RANK.get(self.sort, EXACT)

    @property
    def vectors(self) -> tuple[str, ...]:
        """What to save in an analysis of real values. A small-signal one knows the branch currents only."""
        if self.is_forced_voltage:
            return (f"i({self.name})",)
        return tuple(f"@{self.name}[{current}]" for current in _DEVICE_CURRENTS.get(self.sort, ("i",)))


@dataclass(frozen=True)
class Body:
    """A part, bench item or piece of copper: what meets the circuit at each of its terminals.

    `ends` holds (component, position of its node) for each terminal. An imported model is opaque and has none.
    """

    name: str
    nodes: tuple[str, ...]
    ends: tuple[tuple[tuple[Component, int], ...], ...]
    opaque: bool = False


def parts(assembly: Assembly) -> list[Body]:
    """The electrical parts of the circuit, with their terminals in the order of their models."""
    found = []
    for index, part in enumerate(assembly.parts):
        if not part.nodes:
            continue
        marked = replace(part, nodes=tuple(_Marked(node, position) for position, node in enumerate(part.nodes)))
        lines = [line for text in emit_part(assembly, index, marked) for line in text.splitlines()]
        opaque = part.kind == "subckt" and part.ref not in assembly.faults
        found.append(Body(part.ref, part.nodes, () if opaque else _ends(part, lines), opaque))
    return found


def gates(assembly: Assembly, appended: list[str], design: dict) -> list[Body]:
    """The bridges of digital gates, from the three lines that each adds behind the circuit, in the order of their parts."""
    pins = {component["ref"]: component["pins"] for component in design["components"]}
    bindings, found = design["simulation_spec"]["bindings"], []
    references = sorted(ref for ref, binding in bindings.items() if binding["model"] == "digital")
    for number, ref in enumerate(references):
        level, output, store = (_component(line) for line in appended[3 * number:3 * number + 3])
        pin_map = bindings[ref]["pin_map"]
        at = {"out": ((output, 1), (store, 0)), "vn": ((level, 1), (store, 1))}
        found.append(Body(ref, tuple(assembly.located[pins[ref][pad]] for pad in pin_map.values()),
                          tuple(at.get(terminal, ()) for terminal in pin_map)))
    return found


def _ends(part: Element, lines: list[str]) -> tuple[tuple[tuple[Component, int], ...], ...]:
    """What meets each terminal of a part, from its lines with marks."""
    ends = [[] for _ in part.nodes]
    for marked in filter(None, map(_component, lines)):
        nodes, value = (_MARK.sub(lambda mark: part.nodes[int(mark[1])], text) for text in (" ".join(marked.nodes), marked.value))
        component = replace(marked, nodes=tuple(nodes.split()), value=value, is_reversed=part.kind == "pmos")
        for position, node in enumerate(marked.nodes):
            if match := _MARK.fullmatch(node):
                ends[int(match[1])].append((component, position))
    return tuple(map(tuple, ends))


def _component(line: str) -> Component | None:
    """The element of a line, or None for a model, a coupling, an imported part or a directive."""
    words = line.split()
    if not words or words[0][0].lower() in ".kx":
        return None
    name = words[0].lower()
    count = _NODE_COUNT.get(name[0], 2)
    return Component(name, tuple(words[1:count + 1]), " ".join(words[count + 1:]))


def items(assembly: Assembly, generator: str | None) -> dict[str, Body]:
    """Sources, loads and drivers by the ids that placements use. Terminal 0 is the net, the last one the return.

    `generator` is the source of the bench that stands for a signal generator, if there is one.
    """
    circuit = {component.name: component for component in filter(None, map(_component, assembly.compiled["deck"].splitlines()))}
    bench, located = assembly.bench, assembly.located

    def ends_of(item: dict) -> tuple[str, str]:
        return located[item["net"]], located[item["return_net"]] if "return_net" in item else "0"

    def across(*names: str) -> tuple:
        present = [circuit[name] for name in names if name in circuit]
        return tuple((component, 0) for component in present), tuple((component, 1) for component in present)

    found = {"generator" if source["id"] == generator else f"source:{source['id']}": Body(source["id"], ends_of(source), across(assembly.source_names[source["id"]]))
             for source in bench["sources"]}
    for number, load in enumerate(bench["loads"], 1):
        found[f"load:{load.get('id', number)}"] = Body(
            f"the load at {_net(load)}", ends_of(load), across(f"rload{number}", f"cload{number}", f"bdemand{number}"))
    for index, pad in enumerate(bench.get("pads", [])):
        leak, high, low = (circuit[f"{name}{index}"] for name in ("rpad", "bpadhi", "bpadlo"))
        net, back = ends_of(pad)
        found[f"driver:{pad['id']}"] = Body(pad["id"], (net, located[pad["supply_net"]], back),
                                            (((leak, 0), (high, 1), (low, 1)), ((high, 0),), ((leak, 1), (low, 0))))
    return found


def _net(item: dict) -> str:
    return item["net"] if isinstance(item["net"], str) else ".".join(item["net"])


def copper(assembly: Assembly) -> tuple[list[Body], list[Body]]:
    """The series branches of extracted copper, and its capacitances to the return net."""
    pieces = [component for component in map(_component, assembly.wiring.lines) if component]
    bodies = [Body("the copper", piece.nodes, (((piece, 0),), ((piece, 1),))) for piece in pieces]
    return ([body for body in bodies if body.ends[0][0][0].sort != "c"], [body for body in bodies if body.ends[0][0][0].sort == "c"])
