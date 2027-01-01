"""Every node voltage and the current of every pad of one simulated run, at full resolution.

The run behind the report also saves what `vectors` names. `read` makes the record of the plot that it leaves.

The solver stores the current of a nonlinear element from its last iteration but one, so the stored currents at a node can miss
Kirchhoff's law by up to its tolerance. Where they do, the least certain current is not read but derived: from
the others at its node, or from the others of its part. A stored value that is far from the derived one, or a node
that still does not balance, makes its net `missing` instead of wrong.

A run from declared voltages holds them at time zero through a source that is no part of the circuit. The first sample
of its currents therefore repeats the second one, which the circuit itself drives.
"""

import math
from collections import defaultdict
from collections.abc import Hashable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path

import numpy as np

from . import service
from .backends import ngspice, recording
from .backends.thinning import thin  # noqa: F401  Whoever reads a long record thins it first.
from .compiler import Assembly, assemble, attachments, supplies
from .compiler.attachments import EXACT, UNKNOWN, Body, Component
from .placement import Pin, Placed, place_case

METHOD = "record-3"  # Changes whenever the same run would give another record.
BALANCE_A, BALANCE_SHARE = 1e-6, 1e-6  # What the currents at a node may miss, absolute and of the largest.
# A stored current may differ from the derived one by this share of the largest at its node. At switching edges it does by up to 2.6 %.
_PLAUSIBLE_SHARE = 0.05
_NOTICED_SHARE = 0.01  # A wrong current below this share of the largest one of its net is not worth a mark.
_CHANNELS = 4


@dataclass(frozen=True)
class Record:
    """Currents flow into the copper at their pad, in amperes. Small signals are complex."""

    analysis: str  # op, dc, tran, ac
    axis: str  # s, V, A, Hz
    x: np.ndarray
    nets: dict[str, np.ndarray]  # Volts against ground.
    pads: dict[Pin, np.ndarray]
    pad_volts: dict[Pin, np.ndarray]  # Where extracted copper gives a pad a node of its own.
    missing: dict[str, str]  # The nets whose currents are unknown, with the reason. `pads` holds none of theirs.
    waveform_sha256: str
    placed: tuple[Placed, ...]  # Where `pads` has the bench items.
    connections: dict[str, np.ndarray]  # What each of them feeds into its net, by its id.
    approximate: dict[str, str] = field(default_factory=dict)  # Nets whose currents fit the model, but no real part, with the reason.

    def moved(self, placed: tuple[Placed, ...]) -> "Record":
        """The record with its bench items at these pads. Each still feeds the same net and returns to the same one."""
        pads = dict(self.pads)
        for items, sign in ((self.placed, -1), (placed, 1)):
            for item in items:
                if item.id in self.connections:
                    _connect(pads, item, sign * self.connections[item.id])
        return replace(self, pads=pads, placed=placed)

    def trace(self, entry: dict) -> np.ndarray:
        """The values of one entry of `traces`: volts, or the amperes from the board into the part, so that a load reads positive."""
        pin = entry["ref"], entry["pad"]
        return 0 - self.pads[pin] if entry["unit"] == "A" else self.volts(pin, entry["net"])

    def volts(self, pin: Pin, net: str) -> np.ndarray:
        return self.pad_volts.get(pin, self.nets[net])


def _case(design: dict, settings: dict, diagnostic_spec: dict | None, diagnostic_suite_digest: str | None) -> service.Case:
    """The case of a release or a pinned companion bench. Only a stored diagnostic result names a companion suite."""
    return service.prepare(design, settings, diagnostic_spec=diagnostic_spec, diagnostic_suite_digest=diagnostic_suite_digest)


def vectors(case: service.Case, compiled: dict) -> list[str]:
    """What a run has to save beside its probes, so that `read` finds every voltage and current. ValueError if there are none."""
    if case.bench["analysis"] == "digital":
        raise ValueError("A digital bench has logic levels only, so there are no currents to record.")
    if compiled["private"]:
        raise ValueError("Imported models run in an isolated solver, which records no currents of parts.")
    circuit = _Circuit.of(case, compiled["deck"])
    return sorted({f"v({node})" for node in circuit.nodes} | circuit.reader.vectors)


def read(design: dict, settings: dict, plot: Path, proof: dict, *, diagnostic_spec: dict | None = None,
         diagnostic_suite_digest: str | None = None) -> Record:
    """The record of a finished run from its binary plot, and from what the run left with it: `rows` and the digests of wave and circuit.

    ValueError says why the plot is not the whole one of this circuit. Its own hash is the caller's to check.
    The companion suite is the pinned one of a diagnostic result; a release result passes none.
    """
    case = _case(design, settings, diagnostic_spec, diagnostic_suite_digest)
    _, _, compiled = service._compile_case(case)
    if proof["compiled_sha256"] != service._hash(compiled):
        raise ValueError("The record of all currents belongs to another circuit.")
    whole = recording.Plot.open(plot)
    if whole.rows != proof["rows"]:
        raise ValueError(f"The record of all currents is incomplete: it has {whole.rows} of {proof['rows']} samples.")
    needed = vectors(case, compiled)
    if not set(whole.names).issuperset(needed):
        raise ValueError("The record of all currents has other columns than this circuit.")
    return _Reading(case, compiled["deck"], whole).record(proof["waveform_sha256"])


class _Reading:
    """What one plot says about a circuit, gathered piece by piece in two passes: the first decides which currents are derived."""

    def __init__(self, case: service.Case, deck: str, plot: recording.Plot):
        self._circuit = _Circuit.of(case, deck)
        self._bench = case.bench
        self._placed = place_case(case, {})
        self._pins = self._circuit.pins_by_net
        self._balance = _Balance(self._circuit.bodies, self._circuit.reader.known)
        self._balance.settle(currents for _, currents in self._circuit.pieces(plot))
        self._x, self._volts, self._connections, self._pads = (_Columns(plot.rows) for _ in range(4))
        self._ends, self._at_pads, self._into_nets, self._delivered = _Extent(), _Peaks(), _Peaks(), _Peaks()
        first = 0
        for columns, currents in self._circuit.pieces(plot):
            self._add(first, columns, self._balance.piece(currents))
            first += len(columns["axis"])
        if not _is_ordered(self._x["x"]):
            raise ValueError("The axis of the record of all currents does not run in one direction.")

    def _add(self, first: int, columns: dict[str, np.ndarray], piece: "_Piece") -> None:
        circuit, nothing = self._circuit, np.zeros_like(columns["axis"])
        entering = circuit.connections(self._balance, piece)
        found = circuit.pads(self._balance, piece, nothing)
        for item in self._placed:
            if item.id in entering:
                _connect(found, item, entering[item.id])
        self._x.put(first, {"x": np.zeros(1) if self._bench["analysis"] == "op" else np.array(recording.as_text(columns["axis"].real))})
        self._volts.put(first, {node: columns[f"v({node})"] for node in circuit.nodes} | {"0": nothing})
        self._connections.put(first, entering)
        self._pads.put(first, {pin: current for pin, current in found.items() if current is not nothing})
        self._balance.measure(piece, self._ends)
        self._at_pads.see(found)
        self._into_nets.see({net: sum(found[pin] for pin in members) for net, members in self._pins.items()})
        self._delivered.see(circuit.delivered(self._balance, piece))

    def record(self, waveform_sha256: str) -> Record:
        circuit, volts = self._circuit, self._volts
        missing = circuit.missing(self._balance.doubts(self._ends), self._at_pads, self._into_nets)
        largest = {net: self._at_pads.largest(members) for net, members in self._pins.items() if net not in missing}
        return Record(
            analysis=self._bench["analysis"], axis=ngspice.axis_unit(self._bench), x=self._x["x"],
            nets={net: volts[circuit.assembly.located[net]] for net in self._pins},
            pads={pin: self._pads.get(pin, volts["0"]) for pin, net in circuit.nets_by_pad.items() if net not in missing},
            approximate=_approximate(circuit.supply_errors(self._delivered), largest),
            pad_volts={pin: volts[node] for pin, node in circuit.assembly.wiring.pins.items()},
            missing=missing, waveform_sha256=waveform_sha256, placed=self._placed, connections=dict(self._connections))


class _Columns(dict):
    """Values over the whole run, by their names, filled piece by piece."""

    def __init__(self, rows: int):
        super().__init__()
        self._rows = rows

    def put(self, first: int, piece: dict[Hashable, np.ndarray]) -> None:
        for name, values in piece.items():
            if name not in self:
                self[name] = np.empty(self._rows, values.dtype)
            self[name][first:first + len(values)] = values


class _Peaks(dict):
    """The largest size of several values in the pieces seen so far, by their names."""

    def see(self, piece: dict[Hashable, np.ndarray]) -> None:
        for name, values in piece.items():
            self[name] = max(self.get(name, 0.0), float(np.max(np.abs(values))))

    def largest(self, names: Iterable[Hashable]) -> float:
        return max(self[name] for name in names)

    def tolerance(self, names: Iterable[Hashable]) -> float:
        """What currents of this size may miss together."""
        return BALANCE_A + BALANCE_SHARE * self.largest(names)


def _is_ordered(x: np.ndarray) -> bool:
    return len(x) < 2 or bool(np.all(x[1:] > x[:-1]) or np.all(x[1:] < x[:-1]))


def bytes_per_row(design: dict, settings: dict, *, diagnostic_spec: dict | None = None,
                  diagnostic_suite_digest: str | None = None) -> int:
    """What one sample costs at the peak of `read`, which is what the Record keeps of it if every pad carries a current of its own."""
    case = _case(design, settings, diagnostic_spec, diagnostic_suite_digest)
    _, _, compiled = service._compile_case(case)
    circuit = _Circuit.of(case, compiled["deck"])
    drivers = sum(len(body.nodes) > 2 for body in circuit.items.values())
    columns = len(("axis", "0", *circuit.nodes, *circuit.nets_by_pad, *circuit.items)) + drivers
    return columns * np.dtype(complex if case.bench["analysis"] == "ac" else float).itemsize


def _connect(pads: dict[Pin, np.ndarray], item: Placed, current: np.ndarray) -> None:
    """Add what an item feeds into its net. The pads of one contact get equal shares, which only keep the sum."""
    for contact, sign in ((item.pads, 1), (item.return_pads, -1)):
        for pin in contact:
            if pin in pads:
                pads[pin] = pads[pin] + sign * current / len(contact)


def _approximate(errors: dict[str, supplies.Error], largest: dict[str, float]) -> dict[str, str]:
    """A sentence for each net on which the error of ideal blocks is noticeable, or of unknown size."""
    return {net: error.sentence(net) for net, error in errors.items()
            if error.amperes is None or error.amperes > BALANCE_A and error.amperes >= _NOTICED_SHARE * largest.get(net, 0.0)}


@dataclass(frozen=True)
class _Circuit:
    """The bodies of a compiled circuit, and the pads that their terminals stand for."""

    case: service.Case
    assembly: Assembly
    parts: list[Body]
    items: dict[str, Body]
    branches: list[Body]
    shunts: list[Body]

    @classmethod
    def of(cls, case: service.Case, deck: str) -> "_Circuit":
        assembly = assemble(case.design, case.bench, case.corner)
        gates = attachments.gates(assembly, deck.removeprefix(assembly.compiled["deck"]).split("\n")[1:], case.design)
        generator = case.generator.source_id if case.generator else None
        return cls(case, assembly, [*attachments.parts(assembly), *gates], attachments.items(assembly, generator), *attachments.copper(assembly))

    @property
    def bodies(self) -> list[Body]:
        return [*self.parts, *self.items.values(), *self.branches, *self.shunts]

    @property
    def nodes(self) -> set[str]:
        return (set(self.assembly.located.values()) | set(self.assembly.wiring.pins.values())) - {"0"}

    @cached_property
    def reader(self) -> "_Samples | _SmallSignals":
        bench = self.case.bench
        return _SmallSignals(self.bodies) if bench["analysis"] == "ac" else _Samples(self.bodies, "initial_v" in bench)

    def pieces(self, plot: recording.Plot) -> Iterator[tuple[dict[str, np.ndarray], "_Currents"]]:
        """The columns of the plot, piece by piece, and the currents of all elements in them."""
        for index, columns in enumerate(plot.pieces()):
            yield columns, self.reader.currents(columns, index == 0)

    @cached_property
    def nets_by_pad(self) -> dict[Pin, str]:
        return _nets_by_pad(self.case.design)

    @property
    def pins_by_net(self) -> dict[str, list[Pin]]:
        pins = defaultdict(list)
        for pin, net in self.nets_by_pad.items():
            pins[net].append(pin)
        return dict(sorted(pins.items()))

    def connections(self, balance: "_Balance", piece: "_Piece") -> dict[str, np.ndarray]:
        found = {}
        for name, body in self.items.items():
            ends = {name: 0, f"{name}:supply": 1} if len(body.nodes) > 2 else {name: 0}
            found |= {end: -piece.settled[balance.end(body, position)] for end, position in ends.items() if balance.knows(body, position)}
        return found

    def delivered(self, balance: "_Balance", piece: "_Piece") -> dict[str, np.ndarray]:
        """What ideal blocks source, by their names. A real part sinks a current through its ground pin, too."""
        found = {}
        for name, (body, position, sign) in self._outputs(balance).items():
            current = sign * piece.settled[balance.end(body, position)]
            found[name] = current if np.iscomplexobj(current) else np.maximum(current, 0.0)
        return found

    def _outputs(self, balance: "_Balance") -> dict[str, tuple[Body, int, int]]:
        """Where to read the output current of each ideal block, and its sign. Blocks whose current nothing determines are left out."""
        found = {}
        for body, roles in self._ideal_blocks:
            _, back, output = (self._terminals[body.name].index(role) for role in roles)
            # Both pins carry the same current, so one that nothing determines can be told from the other.
            known = [(body, position, sign) for position, sign in ((output, -1), (back, 1)) if balance.knows(body, position)]
            if known:
                found[body.name] = known[0]
        return found

    @property
    def _ideal_blocks(self) -> list[tuple[Body, tuple[str, str, str]]]:
        bindings = self.case.design["simulation_spec"]["bindings"]
        return [(body, roles) for body in self.parts if (roles := supplies.IDEAL.get(bindings[body.name]["model"])) is not None]

    def supply_errors(self, delivered: "_Peaks") -> dict[str, supplies.Error]:
        parameters = {part.ref: part.parameters for part in self.assembly.parts}
        most = {body.name: delivered.get(body.name) for body, _ in self._ideal_blocks}
        return supplies.errors(self.case.design, self.case.bench, self.case.corner, parameters, most)

    @cached_property
    def _terminals(self) -> dict[str, list[str]]:
        return {part.ref: part.manifest["terminals"] for part in self.assembly.parts}

    @cached_property
    def _open_pads(self) -> set[Pin]:
        bindings = self.case.design["simulation_spec"]["bindings"]
        optional = {(part.ref, bindings[part.ref]["pin_map"][terminal])
                    for part in self.assembly.parts for terminal in part.manifest.get("optional_open", ())}
        return optional.difference(self.nets_by_pad)

    def pads(self, balance: "_Balance", piece: "_Piece", nothing: np.ndarray) -> dict[Pin, np.ndarray]:
        """What the parts feed into the copper, less what charges its capacitance right at the pad."""
        found = dict.fromkeys(self.nets_by_pad, nothing)
        bindings = self.case.design["simulation_spec"]["bindings"]
        for body in self.parts:
            shared = bindings[body.name].get("shared_pads") or {}
            for position, terminal in enumerate(self._terminals[body.name]):
                pads = (bindings[body.name]["pin_map"][terminal], *shared.get(terminal, ()))
                if balance.knows(body, position):
                    share = piece.settled[balance.end(body, position)] / len(pads)
                    for pad in pads:
                        pin = body.name, pad
                        if pin not in self._open_pads:
                            found[pin] = found[pin] - share
        for body, (pin, back) in zip(self.shunts, self._shunt_pads(), strict=True):
            current = piece.settled[balance.end(body, 0)]
            found[pin] = found[pin] - current
            found[back] = found[back] + current
        return found

    def _shunt_pads(self) -> Iterable[tuple[Pin, Pin]]:
        """The pad at the node of each capacitance, and the one where its loop closes. An inner node counts for the first pad."""
        for entry in self.case.design["simulation_spec"].get("interconnect", []):
            for shunt in entry["shunts"]:
                end = next((end for end in entry["terminals"] if end["node"] == shunt["node"]), entry["terminals"][0])
                closing = end.get("returns_at")
                back = (closing["ref"], closing["pad"]) if closing else min(
                    (pin for pin, net in self.nets_by_pad.items() if net == entry["return_net"]), key=lambda pin: (pin[0] != end["ref"], pin))
                yield (end["ref"], end["pad"]), back

    def missing(self, doubts: dict[str, str], at_pads: "_Peaks", into_nets: "_Peaks") -> dict[str, str]:
        found = {}
        for net, members in self.pins_by_net.items():
            nodes = {self.assembly.located[net], *(self.assembly.wiring.pins[pin] for pin in members if pin in self.assembly.wiring.pins)}
            reasons = [doubts[node] for node in nodes if node in doubts]
            if reasons:
                found[net] = reasons[0]
            elif into_nets[net] > (limit := at_pads.tolerance(members)):
                found[net] = f"The currents of its pads add up to {into_nets[net]:.2g} A instead of zero; {limit:.2g} A would be rounding."
        return found


type _Currents = dict[str, tuple[np.ndarray, ...]]  # What enters each element at its nodes, by its name.


class _Samples:
    """Currents of an operating point, sweep or transient, as the solver stored them."""

    def __init__(self, bodies: list[Body], starts_held: bool):
        self._components = _components(bodies)
        self._starts_held = starts_held
        self.vectors = {vector for component in self._components for vector in component.vectors}

    @property
    def known(self) -> set[str]:
        """The elements whose currents `currents` finds."""
        return {component.name for component in self._components}

    def currents(self, columns: dict[str, np.ndarray], is_start: bool) -> _Currents:
        found = {}
        for component in self._components:
            entering = [columns[vector].copy() for vector in component.vectors]
            if self._starts_held and is_start:
                for current in entering:
                    current[0] = current[1]
            if component.sort == "m":
                drain = -entering[0] if component.is_reversed else entering[0]
                entering = [drain, np.zeros_like(drain)]
            found[component.name] = (*entering, -sum(entering))
        return found


class _SmallSignals:
    """Complex currents of a sweep over frequency, from the laws of the linear elements.

    The solver stores none itself. What a transistor or a controlled source draws there follows from the balance alone.
    """

    def __init__(self, bodies: list[Body]):
        self._components = _components(bodies)
        self.vectors = {vector for component in self._components if component.is_forced_voltage for vector in component.vectors}
        self.vectors |= {f"v({node})" for component in self._components if component.sort in "rcg" for node in self._sensed(component) if node != "0"}

    @staticmethod
    def _sensed(component: Component) -> tuple[str, ...]:
        """The nodes whose voltage drives the element."""
        return tuple(component.value.split()[:2]) if component.sort == "g" else component.nodes

    @property
    def known(self) -> set[str]:
        return {component.name for component in self._components if self._is_linear(component)}

    @staticmethod
    def _is_linear(component: Component) -> bool:
        return component.is_forced_voltage or component.sort in "ircg"

    def currents(self, columns: dict[str, np.ndarray], _is_start: bool) -> _Currents:
        found = {component.name: self._current(component, columns) for component in self._components if self._is_linear(component)}
        return {name: (current, -current) for name, current in found.items()}

    def _current(self, component: Component, columns: dict[str, np.ndarray]) -> np.ndarray:
        if component.is_forced_voltage:
            return columns[component.vectors[0]].copy()
        if component.sort == "i":
            words = component.value.split()
            return np.full_like(columns["axis"], float(words[words.index("AC") + 1]) if "AC" in words else 0)
        first, second = (columns[f"v({node})"] if node != "0" else 0 for node in self._sensed(component))
        value = component.magnitude
        admittance = {"r": 1 / value, "g": value}.get(component.sort)
        return (first - second) * (2j * math.pi * columns["axis"].real * value if admittance is None else admittance)


def _components(bodies: list[Body]) -> list[Component]:
    return list(dict.fromkeys(component for body in bodies for ends in body.ends for component, _ in ends))


type _End = tuple[int, int]  # A body and one of its terminals, by their places.


@dataclass(frozen=True)
class _Piece:
    """The current that enters each body at each terminal, in some rows of the run. None where nothing states it."""

    stored: dict[_End, np.ndarray | None]
    settled: dict[_End, np.ndarray | None]


@dataclass(frozen=True)
class _Extent:
    """How large the currents of a run are, and by how much they miss Kirchhoff's law at each node."""

    stored: _Peaks = field(default_factory=_Peaks)
    settled: _Peaks = field(default_factory=_Peaks)
    moved: _Peaks = field(default_factory=_Peaks)  # How far the settled ones are from the stored ones.
    at_node: _Peaks = field(default_factory=_Peaks)


class _Balance:
    """Which currents follow from the others by Kirchhoff's law. Decided once for the whole run, then applied to each piece."""

    def __init__(self, bodies: list[Body], known: set[str]):
        self._bodies = bodies
        self._places = {id(body): index for index, body in enumerate(bodies)}
        self._elements: dict[_End, tuple[tuple[Component, int], ...] | None] = {}
        self._rank: dict[_End, int] = {}
        self._at_node: dict[str, list[_End]] = defaultdict(list)
        for index, body in enumerate(bodies):
            for position, (node, ends) in enumerate(zip(body.nodes, body.ends or ((),) * len(body.nodes), strict=True)):
                end = index, position
                self._at_node[node].append(end)
                is_known = not body.opaque and all(component.name in known for component, _ in ends)
                self._elements[end] = ends if is_known else None
                self._rank[end] = max((component.rank for component, _ in ends), default=EXACT) if is_known else UNKNOWN
        self._derived: list[tuple[_End, list[_End]]] = []  # In this order, each from the others.
        self._close_bodies()
        self._unknown = frozenset(self._unknown_ends())

    def end(self, body: Body, position: int) -> _End:
        return self._places[id(body)], position

    def knows(self, body: Body, position: int) -> bool:
        return self.end(body, position) not in self._unknown

    def _unknown_ends(self) -> set[_End]:
        return {end for end, elements in self._elements.items() if elements is None} - {end for end, _ in self._derived}

    def piece(self, currents: _Currents) -> _Piece:
        nothing = np.zeros_like(next(iter(currents.values()))[0])
        stored = {end: None if elements is None else sum((currents[component.name][place] for component, place in elements), nothing)
                  for end, elements in self._elements.items()}
        settled = dict(stored)
        for end, others in self._derived:
            settled[end] = -sum(settled[other] for other in others)
        return _Piece(stored, settled)

    def measure(self, piece: _Piece, extent: _Extent) -> None:
        stored, settled = piece.stored, piece.settled
        extent.stored.see({end: current for end, current in stored.items() if current is not None})
        extent.settled.see({end: current for end, current in settled.items() if current is not None})
        extent.moved.see({end: settled[end] - stored[end] for end, _ in self._derived if stored[end] is not None})
        unknown = self._unknown
        extent.at_node.see({node: sum(settled[end] for end in ends) for node, ends in self._at_node.items() if unknown.isdisjoint(ends)})

    def _close_bodies(self) -> None:
        """What enters a body leaves it. So one uncertain end follows from certain others, as behind a series resistance."""
        for index, body in enumerate(self._bodies):
            uncertain = [(index, position) for position in range(len(body.nodes)) if self._rank[index, position] > EXACT]
            if len(uncertain) == 1 and not body.opaque:
                [end] = uncertain
                self._derived.append((end, [(index, position) for position in range(len(body.nodes)) if (index, position) != end]))
                self._rank[end] = EXACT

    def settle(self, run: Iterable[_Currents]) -> None:
        extent = _Extent()
        for currents in run:
            self.measure(self.piece(currents), extent)
        open_ends = self._unknown_ends()
        for node, ends in self._at_node.items():
            if open_ends.isdisjoint(ends) and self._misses(node, extent):
                weakest = max(self._rank[end] for end in ends)
                open_ends |= {end for end in ends if self._rank[end] == weakest} if weakest > EXACT else set()
        self._derive(open_ends, extent.stored)
        self._unknown = frozenset(self._unknown_ends())

    def _derive(self, open_ends: set[_End], stored: _Peaks) -> None:
        """Close one open end after the other from a node, or else a body, where it is the only one."""
        bodies = [[(index, position) for position in range(len(body.nodes))] for index, body in enumerate(self._bodies)]
        groups = [*self._at_node.values(), *bodies]
        while open_ends:
            single = next(((ends, left[0]) for ends in groups if len(left := [end for end in ends if end in open_ends]) == 1), None)
            if single:
                ends, end = single
                self._derived.append((end, [other for other in ends if other != end]))
            else:
                # Several uncertain currents meet everywhere. The smallest stored one has the smallest error.
                stated = [end for end in open_ends if end in stored]
                if not stated:
                    return
                end = min(stated, key=lambda end: (stored[end], end))
            open_ends.remove(end)

    def _misses(self, node: str, extent: _Extent) -> bool:
        return extent.at_node[node] > extent.settled.tolerance(self._at_node[node])

    def doubts(self, extent: _Extent) -> dict[str, str]:
        """The nodes that still do not balance, or only with a current far from the stored one, with the reason."""
        found = {node: self._doubt(node, extent) for node in self._at_node}
        return {node: doubt for node, doubt in found.items() if doubt}

    def _doubt(self, node: str, extent: _Extent) -> str | None:
        ends = self._at_node[node]
        unknown = sorted({self._bodies[end[0]].name for end in ends if end in self._unknown})
        if unknown:
            return f"The solver does not state the currents of {' and '.join(unknown)}, and Kirchhoff's law does not determine them."
        if self._misses(node, extent):
            return f"The recorded currents add up to {extent.at_node[node]:.2g} A instead of zero."
        plausible = BALANCE_A + _PLAUSIBLE_SHARE * extent.settled.largest(ends)
        for end in ends:
            if (off := extent.moved.get(end, 0.0)) > plausible:
                return f"The solver's current of {self._bodies[end[0]].name} differs by {off:.2g} A from what Kirchhoff's law gives."
        return None


def traces(design: dict, settings: dict, found: Record, *, diagnostic_spec: dict | None = None,
           diagnostic_suite_digest: str | None = None) -> list[dict]:
    """The voltage and the current of every pad for a scope. The numbers in `default` say which to show first, in order."""
    case = _case(design, settings, diagnostic_spec, diagnostic_suite_digest)
    nets = _nets_by_pad(case.design)
    reported = _reported(case, found)
    companion = {"diagnostic_spec": diagnostic_spec, "diagnostic_suite_digest": diagnostic_suite_digest}
    first = [item["trace"] for item in moments(design, settings, found, **companion)] + list(reported)
    for item in found.placed:
        first += [_trace_id("v", item.pads[0]), _trace_id("i", item.pads[0])]
    entries = [{"id": _trace_id(kind, pin), "label": f"{subject} at {'.'.join(pin)}", "unit": unit, "net": net, "ref": pin[0], "pad": pin[1],
                "report_name": reported.get(_trace_id(kind, pin)), "default": None}
               for pin, net in nets.items() for kind, unit, subject in (("v", "V", net), ("i", "A", "Current"))
               if kind == "v" or pin in found.pads]
    by_id = {entry["id"]: entry for entry in entries}
    for number, name in enumerate([name for name in dict.fromkeys(first) if name in by_id][:_CHANNELS], 1):
        by_id[name]["default"] = number
    return entries


def moments(design: dict, settings: dict, found: Record, *, diagnostic_spec: dict | None = None,
            diagnostic_suite_digest: str | None = None) -> list[dict]:
    """When each check that judges one point of a trace is tightest, the tightest check first."""
    case = _case(design, settings, diagnostic_spec, diagnostic_suite_digest)
    probes = {probe["id"]: probe for probe in case.bench["probes"]}
    judged = []
    for check in case.bench.get("assertions", []):
        shown = _shown(case, found, probes[check["probe"]])
        if shown is None:
            continue
        name, values = shown
        point = _point(check, found.x, values)
        if point is None:
            continue
        at, value = point
        # A peak counts either way, so a negative one meets the mirrored limits.
        mirrored = check["metric"] == "peak_abs" and value < 0
        reached = -value if mirrored else value
        margins = [(reached - check["minimum"], "minimum")] if check.get("minimum") is not None else []
        margins += [(check["maximum"] - reached, "maximum")] if check.get("maximum") is not None else []
        if margins:
            margin, bound = min(margins)
            limit, opposite = check[bound], {"minimum": "maximum", "maximum": "minimum"}
            judged.append((margin / (abs(limit) or 1), {"check": check["id"], "trace": name, "at": at, "limit": -limit if mirrored else limit,
                                                          "bound": opposite[bound] if mirrored else bound}))
    return [item for _, item in sorted(judged, key=lambda pair: pair[0])]


def _point(check: dict, x: np.ndarray, values: np.ndarray) -> tuple[float, float] | None:
    """Where on the axis a check takes its value, and the value. Checks of a duration or a mean have no such point."""
    find = {"min": np.argmin, "max": np.argmax, "peak_abs": lambda window: np.argmax(np.abs(window))}.get(check["metric"])
    if check["metric"] == "at":
        inside = x[0] <= check["at"] <= x[-1]
        return (check["at"], float(np.interp(check["at"], x, values))) if inside else None
    if check["metric"] == "last":
        end = min(check.get("stop", x[-1]), x[-1])
        return float(end), float(np.interp(end, x, values))
    if find is None:
        return None
    start, stop = max(check.get("start", x[0]), x[0]), min(check.get("stop", x[-1]), x[-1])
    if start > stop:
        return None
    axis = np.concatenate([[start], x[(x > start) & (x < stop)], [stop]])
    window = np.interp(axis, x, values)
    index = int(find(window))
    return float(axis[index]), float(window[index])


def _shown(case: service.Case, found: Record, probe: dict) -> tuple[str, np.ndarray] | None:
    """The trace that shows a probe, with its values. Both count the current of a source from its net into the source."""
    if probe["kind"] == "voltage":
        pin = _voltage_pad(case, found, probe)
        if pin is None:
            return None
        values = found.volts(pin, probe["net"])
        return _trace_id("v", pin), np.abs(values) if np.iscomplexobj(values) else values
    if probe["kind"] != "current" or found.analysis == "ac":
        return None
    generator = case.generator.source_id if case.generator else None
    name = "generator" if probe["source"] == generator else f"source:{probe['source']}"
    item = next(item for item in found.placed if item.id == name)
    if len(item.pads) > 1 or item.pads[0] not in found.pads or not _is_alone(case, found, item):
        return None
    return _trace_id("i", item.pads[0]), 0 - found.pads[item.pads[0]]


def _is_alone(case: service.Case, found: Record, item: Placed) -> bool:
    """Whether the pad of an item carries nothing but its current, so that the trace of the pad shows the item."""
    [pin] = item.pads
    shared = any(pin in (*other.pads, *other.return_pads) for other in found.placed if other is not item)
    return not shared and case.design["simulation_spec"]["bindings"][pin[0]]["model"] == "port"


def _voltage_pad(case: service.Case, found: Record, probe: dict) -> Pin | None:
    """A pad with the voltage of the probe: the named one, or one at the common node of the net, at best that of a bench item."""
    if probe.get("return_net", (ground := case.design["simulation_spec"]["ground"])) != ground or "return_at" in probe:
        return None
    if "at" in probe:
        return probe["at"]["ref"], probe["at"]["pad"]
    placed = [item.pads[0] for item in found.placed if item.net == probe["net"]]
    listed = [pin for pin, net in _nets_by_pad(case.design).items() if net == probe["net"]]
    common = found.nets[probe["net"]]
    return next((pin for pin in (*placed, *listed) if found.volts(pin, probe["net"]) is common
                 or np.array_equal(found.volts(pin, probe["net"]), common)), None)


def _reported(case: service.Case, found: Record) -> dict[str, str]:
    """The names of the traces in the report that repeat a voltage of the record, by the ids of its traces."""
    names = {}
    for probe in case.bench["probes"]:
        if probe["kind"] == "voltage" and (pin := _voltage_pad(case, found, probe)):
            names.setdefault(_trace_id("v", pin), probe["id"])
    return names


def _nets_by_pad(design: dict) -> dict[Pin, str]:
    return {(part["ref"], pad): net for part in design["components"] for pad, net in part["pins"].items() if net}


def _trace_id(kind: str, pin: Pin) -> str:
    return f"{kind}:{pin[0]}.{pin[1]}"
