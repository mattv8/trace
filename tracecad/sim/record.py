"""Every node voltage and the current of every pad of one simulated run, at full resolution.

The circuit runs a second time with a longer list of saved vectors. Its wave has to repeat the one of the report exactly.

The solver stores the current of a nonlinear element from its last iteration but one, so the stored currents at a node can miss
Kirchhoff's law by up to its tolerance. Where they do, the least certain current is not read but derived: from
the others at its node, or from the others of its part. A stored value that is far from the derived one, or a node
that still does not balance, makes its net `missing` instead of wrong.

A run from declared voltages holds them at time zero through a source that is no part of the circuit. The first sample
of its currents therefore repeats the second one, which the circuit itself drives.
"""

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

import numpy as np

from . import service
from .backends import recording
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


def record(design: dict, settings: dict) -> Record:
    """Run the selected bench and record it. ValueError says why there is no trustworthy record."""
    case = service.prepare(design, settings)
    if case.bench["analysis"] == "digital":
        raise ValueError("A digital bench has logic levels only, so there are no currents to record.")
    solution = service.solve(design, settings)
    circuit = _Circuit.of(case, solution.compiled["deck"])
    small_signal = case.bench["analysis"] == "ac"
    reader = _SmallSignals(circuit.bodies) if small_signal else _Samples(circuit.bodies, "initial_v" in case.bench)
    nodes = set(circuit.assembly.located.values()) - {"0"}
    wave, columns = recording.record(solution.compiled, case.bench, sorted({f"v({node})" for node in nodes} | reader.vectors))
    digest = service.waveform_digest(wave)
    if digest != solution.waveform_sha256:
        raise ValueError("The recording run does not repeat the wave of the simulation, so its currents belong to another run.")
    volts = {node: columns[f"v({node})"].copy() for node in nodes} | {"0": np.zeros_like(columns["axis"])}
    balance = _Balance(circuit.bodies, reader.currents(columns))
    placed = place_case(case, {})
    connections = circuit.connections(balance)
    pads = circuit.pads(balance, volts["0"])
    for item in placed:
        if item.id in connections:
            _connect(pads, item, connections[item.id])
    nets_by_pad = circuit.nets_by_pad
    missing = circuit.missing(balance, pads)
    known = {pin: current for pin, current in pads.items() if nets_by_pad[pin] not in missing}
    return Record(
        analysis=case.bench["analysis"], axis=wave["axis"], x=np.array(wave["x"]),
        nets={net: volts[circuit.assembly.located[net]] for net in set(nets_by_pad.values())},
        pads=known, approximate=_approximate(circuit.supply_errors(balance), nets_by_pad, known),
        pad_volts={pin: volts[node] for pin, node in circuit.assembly.wiring.pins.items()},
        missing=missing, waveform_sha256=digest, placed=placed, connections=connections)


def _connect(pads: dict[Pin, np.ndarray], item: Placed, current: np.ndarray) -> None:
    """Add what an item feeds into its net. The pads of one contact get equal shares, which only keep the sum."""
    for contact, sign in ((item.pads, 1), (item.return_pads, -1)):
        for pin in contact:
            if pin in pads:
                pads[pin] = pads[pin] + sign * current / len(contact)


def _approximate(errors: dict[str, supplies.Error], nets_by_pad: dict[Pin, str], pads: dict[Pin, np.ndarray]) -> dict[str, str]:
    """A sentence for each net on which the error of ideal blocks is noticeable, or of unknown size."""
    largest = defaultdict(float)
    for pin, current in pads.items():
        largest[nets_by_pad[pin]] = max(largest[nets_by_pad[pin]], _peak(current))
    return {net: error.sentence(net) for net, error in errors.items()
            if error.amperes is None or error.amperes > BALANCE_A and error.amperes >= _NOTICED_SHARE * largest[net]}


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
    def nets_by_pad(self) -> dict[Pin, str]:
        return _nets_by_pad(self.case.design)

    def connections(self, balance: "_Balance") -> dict[str, np.ndarray]:
        found = {}
        for name, body in self.items.items():
            ends = {name: 0, f"{name}:supply": 1} if len(body.nodes) > 2 else {name: 0}
            found |= {end: -balance.current(body, position) for end, position in ends.items() if balance.knows(body, position)}
        return found

    def supply_errors(self, balance: "_Balance") -> dict[str, supplies.Error]:
        """What ideal blocks deliver at most while they source current. A real part sinks one through its ground pin, too."""
        bindings, terminals = self.case.design["simulation_spec"]["bindings"], self._terminals
        delivered = {}
        for body in self.parts:
            if (roles := supplies.IDEAL.get(bindings[body.name]["model"])) is None:
                continue
            _, back, output = (terminals[body.name].index(role) for role in roles)
            # Both pins carry the same current, so one that nothing determines can be told from the other.
            known = [sign * balance.current(body, position) for position, sign in ((output, -1), (back, 1)) if balance.knows(body, position)]
            current = next(iter(known), None)
            delivered[body.name] = None if current is None else _peak(current) if np.iscomplexobj(current) else max(float(np.max(current)), 0.0)
        parameters = {part.ref: part.parameters for part in self.assembly.parts}
        return supplies.errors(self.case.design, self.case.bench, self.case.corner, parameters, delivered)

    @property
    def _terminals(self) -> dict[str, list[str]]:
        return {part.ref: part.manifest["terminals"] for part in self.assembly.parts}

    def pads(self, balance: "_Balance", nothing: np.ndarray) -> dict[Pin, np.ndarray]:
        """What the parts feed into the copper, less what charges its capacitance right at the pad."""
        found = dict.fromkeys(self.nets_by_pad, nothing)
        bindings = self.case.design["simulation_spec"]["bindings"]
        terminals = self._terminals
        for body in self.parts:
            for position, terminal in enumerate(terminals[body.name]):
                pin = body.name, bindings[body.name]["pin_map"][terminal]
                if balance.knows(body, position):
                    found[pin] = found[pin] - balance.current(body, position)
        for body, (pin, back) in zip(self.shunts, self._shunt_pads(), strict=True):
            found[pin] = found[pin] - balance.current(body, 0)
            found[back] = found[back] + balance.current(body, 0)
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

    def missing(self, balance: "_Balance", pads: dict[Pin, np.ndarray]) -> dict[str, str]:
        found, pins = {}, defaultdict(list)
        for pin, net in self.nets_by_pad.items():
            pins[net].append(pin)
        for net, members in sorted(pins.items()):
            nodes = {self.assembly.located[net], *(self.assembly.wiring.pins[pin] for pin in members if pin in self.assembly.wiring.pins)}
            reasons = [balance.doubts[node] for node in nodes if node in balance.doubts]
            if reasons:
                found[net] = reasons[0]
            elif _excess(total := sum(pads[pin] for pin in members), limit := _tolerance([pads[pin] for pin in members])):
                found[net] = f"The currents of its pads add up to {_peak(total):.2g} A instead of zero; {limit:.2g} A would be rounding."
        return found


class _Samples:
    """Currents of an operating point, sweep or transient, as the solver stored them."""

    def __init__(self, bodies: list[Body], starts_held: bool):
        self._components = _components(bodies)
        self._starts_held = starts_held
        self.vectors = {vector for component in self._components for vector in component.vectors}

    def currents(self, columns: dict[str, np.ndarray]) -> dict[str, tuple[np.ndarray, ...]]:
        """What enters each element at its nodes, by its name."""
        found = {}
        for component in self._components:
            entering = [columns[vector].copy() for vector in component.vectors]
            if self._starts_held:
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

    def currents(self, columns: dict[str, np.ndarray]) -> dict[str, tuple[np.ndarray, ...]]:
        found = {}
        for component in self._components:
            current = self._current(component, columns)
            if current is not None:
                found[component.name] = (current, -current)
        return found

    def _current(self, component: Component, columns: dict[str, np.ndarray]) -> np.ndarray | None:
        if component.is_forced_voltage:
            return columns[component.vectors[0]].copy()
        if component.sort == "i":
            words = component.value.split()
            return np.full_like(columns["axis"], float(words[words.index("AC") + 1]) if "AC" in words else 0)
        if component.sort not in "rcg":
            return None
        first, second = (columns[f"v({node})"] if node != "0" else 0 for node in self._sensed(component))
        value = component.magnitude
        admittance = {"r": 1 / value, "g": value}.get(component.sort)
        return (first - second) * (2j * math.pi * columns["axis"].real * value if admittance is None else admittance)


def _components(bodies: list[Body]) -> list[Component]:
    return list(dict.fromkeys(component for body in bodies for ends in body.ends for component, _ in ends))


type _End = tuple[int, int]  # A body and one of its terminals, by their places.


class _Balance:
    """The current that enters each body at each terminal, after Kirchhoff's law has settled the uncertain ones."""

    def __init__(self, bodies: list[Body], currents: dict[str, tuple[np.ndarray, ...]]):
        self._bodies = bodies
        self._places = {id(body): index for index, body in enumerate(bodies)}
        self._stored: dict[_End, np.ndarray | None] = {}
        self._rank: dict[_End, int] = {}
        self._at_node: dict[str, list[_End]] = defaultdict(list)
        nothing = np.zeros_like(next(iter(currents.values()))[0])
        for index, body in enumerate(bodies):
            for position, (node, ends) in enumerate(zip(body.nodes, body.ends or ((),) * len(body.nodes), strict=True)):
                end = index, position
                self._at_node[node].append(end)
                known = not body.opaque and all(component.name in currents for component, _ in ends)
                self._stored[end] = sum((currents[component.name][place] for component, place in ends), nothing) if known else None
                self._rank[end] = max((component.rank for component, _ in ends), default=EXACT) if known else UNKNOWN
        self._settled = dict(self._stored)
        self._close_bodies()
        self.doubts: dict[str, str] = {}
        self._settle()

    def knows(self, body: Body, position: int) -> bool:
        return self._settled[self._places[id(body)], position] is not None

    def current(self, body: Body, position: int) -> np.ndarray:
        return self._settled[self._places[id(body)], position]

    def _close_bodies(self) -> None:
        """What enters a body leaves it. So one uncertain end follows from certain others, as behind a series resistance."""
        for index, body in enumerate(self._bodies):
            uncertain = [(index, position) for position in range(len(body.nodes)) if self._rank[index, position] > EXACT]
            if len(uncertain) == 1 and not body.opaque:
                [end] = uncertain
                self._settled[end] = -sum(self._settled[index, position] for position in range(len(body.nodes)) if (index, position) != end)
                self._rank[end] = EXACT

    def _settle(self) -> None:
        open_ends = {end for end, current in self._settled.items() if current is None}
        for ends in self._at_node.values():
            if open_ends.isdisjoint(ends) and self._misses(ends):
                weakest = max(self._rank[end] for end in ends)
                open_ends |= {end for end in ends if self._rank[end] == weakest} if weakest > EXACT else set()
        self._derive(open_ends)
        for node, ends in self._at_node.items():
            if doubt := self._doubt(ends):
                self.doubts[node] = doubt

    def _derive(self, open_ends: set[_End]) -> None:
        """Close one open end after the other from a node, or else a body, where it is the only one."""
        bodies = [[(index, position) for position in range(len(body.nodes))] for index, body in enumerate(self._bodies)]
        groups = [*self._at_node.values(), *bodies]
        while open_ends:
            single = next(((ends, left[0]) for ends in groups if len(left := [end for end in ends if end in open_ends]) == 1), None)
            if single:
                ends, end = single
                self._settled[end] = -sum(self._settled[other] for other in ends if other != end)
            else:
                # Several uncertain currents meet everywhere. The smallest stored one has the smallest error.
                stored = [end for end in open_ends if self._stored[end] is not None]
                if not stored:
                    return
                end = min(stored, key=lambda end: (_peak(self._stored[end]), end))
            open_ends.remove(end)

    def _misses(self, ends: list[_End]) -> bool:
        currents = [self._settled[end] for end in ends]
        return _excess(sum(currents), _tolerance(currents))

    def _doubt(self, ends: list[_End]) -> str | None:
        unknown = sorted({self._bodies[end[0]].name for end in ends if self._settled[end] is None})
        if unknown:
            return f"The solver does not state the currents of {' and '.join(unknown)}, and Kirchhoff's law does not determine them."
        if self._misses(ends):
            return f"The recorded currents add up to {_peak(sum(self._settled[end] for end in ends)):.2g} A instead of zero."
        plausible = BALANCE_A + _PLAUSIBLE_SHARE * max(_peak(self._settled[end]) for end in ends)
        for end in ends:
            if self._stored[end] is not None and (off := _peak(self._settled[end] - self._stored[end])) > plausible:
                return f"The solver's current of {self._bodies[end[0]].name} differs by {off:.2g} A from what Kirchhoff's law gives."
        return None


def _peak(current: np.ndarray) -> float:
    return float(np.max(np.abs(current)))


def _tolerance(currents: list[np.ndarray]) -> float:
    return BALANCE_A + BALANCE_SHARE * max(map(_peak, currents))


def _excess(total: np.ndarray, limit: float) -> bool:
    return _peak(total) > limit


def traces(design: dict, settings: dict, found: Record) -> list[dict]:
    """The voltage and the current of every pad for a scope. The numbers in `default` say which to show first, in order."""
    case = service.prepare(design, settings)
    nets = _nets_by_pad(case.design)
    reported = _reported(case, found)
    first = [item["trace"] for item in moments(design, settings, found)] + list(reported)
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


def moments(design: dict, settings: dict, found: Record) -> list[dict]:
    """When each check that judges one point of a trace is tightest, the tightest check first."""
    case = service.prepare(design, settings)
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
