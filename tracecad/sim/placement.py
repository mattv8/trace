"""Find the pads through which bench sources, loads, drivers and a generator feed the copper.

A bench names nets, but copper needs pads. The first rule that applies decides:

1. the pad that the bench or the generator names (`bench`);
2. the pads at the anchor of the net's interconnect entry (`copper`), where the circuit connects the item;
3. the pad that the caller names (`override`);
4. the only boundary contact on the net (`only`);
5. of several, the one that fits best (`automatic`): first by its pin name, which can mark a supplier or a consumer,
   then a connector for a source and a chip for a load or driver, then the lowest reference.

Rules 1 and 2 fix an item: the recorded voltages already contain its place, so moving it would show a current that never
flowed. An override of a fixed item is refused.

A boundary contact is all pads of one `port` part on one net. A net without one offers the contacts of its other parts.
Board-only pads stay eligible as physical contacts, but have no model pin names.
The return goes to the same part's pads on the return net, otherwise to the nearest part that has some.
"""

import math
import re
from dataclasses import dataclass

from .connectivity import graph
from .service import Case, prepare

type Pin = tuple[str, str]
type Contact = tuple[Pin, ...]

_SUPPLIERS = {"source", "supplier", "battery", "bat", "cell", "pack", "adapter", "main", "usb", "vbus", "dc"}
_CONSUMERS = {"load", "consumer", "output", "logger", "motor", "radio", "system", "rail", "vdd", "vcc", "vin", "avdd", "dvdd"}
_CONNECTORS = {"J", "P", "X", "CN", "CON", "BT", "TP"}
_CHIPS = {"U", "IC", "Q", "M"}


@dataclass(frozen=True)
class Placed:
    """One bench item at pads. `pads` are one contact, as are `return_pads`."""

    id: str
    kind: str  # source, load, driver, generator
    net: str
    pads: Contact
    return_pads: Contact
    chosen: str  # bench, copper, only, automatic, override
    candidates: tuple[Pin, ...]  # The first pad of each contact that an override may choose, best first.


@dataclass(frozen=True)
class _Item:
    id: str
    kind: str
    net: str
    return_net: str
    at: Pin | None = None
    return_at: Pin | None = None


def place(design: dict, settings: dict, overrides: dict[str, Pin], *, diagnostic_spec: dict | None = None,
          diagnostic_suite_digest: str | None = None) -> tuple[Placed, ...]:
    """Every source, load, driver and generator of the selected run at its pads. ValueError names what does not fit."""
    return place_case(prepare(design, settings, diagnostic_spec=diagnostic_spec,
                              diagnostic_suite_digest=diagnostic_suite_digest), overrides)


def place_case(case: Case, overrides: dict[str, Pin]) -> tuple[Placed, ...]:
    if case.bench["analysis"] == "digital":
        raise ValueError("PLACEMENT: a digital bench has no currents to place.")
    items, board = _items(case), _Board(case.design)
    if unknown := sorted(overrides.keys() - {item.id for item in items}):
        raise ValueError(f"PLACEMENT: this run has no {unknown[0]} to move.")
    return tuple(board.place(item, overrides.get(item.id)) for item in items)


def unmodeled_drivers(case: Case) -> list[Pin]:
    """Pads of chips without a model that share the generator's net, other than the one it stands for."""
    placed = next(item for item in place_case(case, {}) if item.kind == "generator")
    if placed.net in {pad["net"] for pad in case.bench.get("pads", [])}:
        return []
    return [contact[0] for contact in _Board(case.design).boundary(placed.net)
            if _prefix(contact[0][0]) in _CHIPS and placed.pads[0] not in contact]


def _items(case: Case) -> list[_Item]:
    bench, ground = case.bench, case.design["simulation_spec"]["ground"]

    def item(name: str, kind: str, end: dict, net: str = "net", at: str = "at") -> _Item:
        return _Item(name, kind, end[net], end.get("return_net", ground), _pin(end.get(at)), _pin(end.get("return_at")))

    generator = case.generator.source_id if case.generator else None
    items = [item("generator", "generator", source) if source["id"] == generator else item(f"source:{source['id']}", "source", source)
             for source in bench["sources"]]
    items += [item(f"load:{load.get('id', number)}", "load", load) for number, load in enumerate(bench["loads"], 1)]
    for pad in bench.get("pads", []):
        items += [item(f"driver:{pad['id']}", "driver", pad),
                  item(f"driver:{pad['id']}:supply", "driver", pad, "supply_net", "supply_at")]
    return items


def _pin(reference: dict | None) -> Pin | None:
    return (reference["ref"], reference["pad"]) if reference else None


class _Board:
    def __init__(self, design: dict):
        spec = design["simulation_spec"]
        self._bindings = spec["bindings"]
        self._pins = graph(design)["pads"]
        self._places = {part["ref"]: (part.get("x", 0), part.get("y", 0)) for part in design["components"]}
        self._entries = {entry["net"]: entry for entry in spec.get("interconnect", [])}

    def place(self, item: _Item, override: Pin | None) -> Placed:
        if item.net not in {net for pins in self._pins.values() for net in pins.values()}:
            raise ValueError(f"UNKNOWN_NET: {item.net}")
        fixed, by = ((item.at,), "bench") if item.at else (self._at_anchor(item.net), "copper")
        if fixed:
            contacts, pads, chosen = [fixed], fixed, by
        else:
            contacts = self._ranked(item)
            pads, chosen = contacts[0], "only" if len(contacts) == 1 else "automatic"
        if override is not None and tuple(override) not in fixed:
            pads, chosen = self._moved(item, tuple(override), by if fixed else None), "override"
        return Placed(item.id, item.kind, item.net, pads, self._return(item, pads, chosen), chosen, tuple(contact[0] for contact in contacts))

    def _moved(self, item: _Item, pin: Pin, fixed_by: str | None) -> Contact:
        name = ".".join(map(str, pin))
        if fixed_by:
            reason = "the bench names its pad" if fixed_by == "bench" else f"the copper model of {item.net} connects it there"
            raise ValueError(f"PLACEMENT: {item.id} cannot move to {name}, because {reason} and the simulated voltages contain that place.")
        for contact in self._contacts(item.net):
            if pin in contact:
                return contact
        if pin in self._behind_copper(item.net):
            raise ValueError(f"PLACEMENT: {item.id} cannot move to {name}, because the copper model of {item.net} gives that pad a voltage of its own.")
        raise ValueError(f"PLACEMENT: {name} is not a pad on {item.net}, so {item.id} cannot connect there.")

    def boundary(self, net: str) -> list[Contact]:
        """The contacts of parts that only connect the circuit to something outside."""
        return [contact for contact in self._contacts(net) if self._bindings.get(contact[0][0], {}).get("model") == "port"]

    def _behind_copper(self, net: str) -> set[Pin]:
        """Pads that extracted copper separates from the common node of their net."""
        entry = self._entries.get(net)
        return {_pin(end) for end in entry["terminals"] if end["node"] != entry["anchor"]} if entry else set()

    def _contacts(self, net: str) -> list[Contact]:
        """The contacts of all parts at the common node of a net, or on the whole net if none is there."""
        pins = [[(ref, pad) for pad in sorted(pins, key=_natural) if pins[pad] == net] for ref, pins in self._pins.items()]
        away = self._behind_copper(net)
        near = [tuple(pin for pin in contact if pin not in away) for contact in pins]
        return [contact for contact in near if contact] or [tuple(contact) for contact in pins if contact]

    def _ranked(self, item: _Item) -> list[Contact]:
        contacts = self.boundary(item.net) or self._contacts(item.net)
        return sorted(contacts, key=lambda contact: self._fit(contact, item.kind))

    def _fit(self, contact: Contact, kind: str) -> tuple:
        ref = contact[0][0]
        binding = self._bindings.get(ref, {})
        named = {pad: name for name, pad in binding.get("pin_map", {}).items()}
        for name, extras in (binding.get("shared_pads") or {}).items():
            for pad in extras:
                named[pad] = name
        words = {word for _, pad in contact for word in re.split(r"[^a-z]+", named.get(pad, "").lower())}
        supplies = kind != "load"
        wanted, opposite = (_SUPPLIERS, _CONSUMERS) if supplies else (_CONSUMERS, _SUPPLIERS)
        name = 0 if words & wanted else 2 if words & opposite else 1
        preferred = _CONNECTORS if kind in ("source", "generator") else _CHIPS
        return name, _prefix(ref) not in preferred, _natural(ref)

    def _at_anchor(self, net: str) -> Contact:
        entry = self._entries.get(net)
        return tuple(_pin(end) for end in entry["terminals"] if end["node"] == entry["anchor"]) if entry else ()

    def _return(self, item: _Item, pads: Contact, chosen: str) -> Contact:
        if item.return_at and chosen != "override":
            return (item.return_at,)
        contacts = {contact[0][0]: contact for contact in self._contacts(item.return_net)}
        if not contacts:
            raise ValueError(f"UNKNOWN_NET: {item.return_net}")
        entry = self._entries.get(item.net)
        if entry and entry["return_net"] == item.return_net:
            for end in entry["terminals"]:
                if _pin(end) == pads[0] and end.get("returns_at"):
                    return (_pin(end["returns_at"]),)
        origin = pads[0][0]
        nearest = min(contacts, key=lambda ref: (ref != origin, math.dist(self._places[ref], self._places[origin]), _natural(ref)))
        return contacts[nearest]


def _prefix(ref: str) -> str:
    return re.match(r"[A-Za-z]*", ref)[0].upper()


def _natural(name: str) -> list:
    """Sort 2 before 10, and A9 before A12."""
    return [(int(part), "") if part.isdigit() else (-1, part) for part in re.findall(r"\d+|\D+", name)]
