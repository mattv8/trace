"""Split nets at component pads and lower the extracted network between them."""

import math
from dataclasses import replace
from itertools import pairwise

from ..connectivity import Element, Wiring

# Standard annealed copper at 20 °C: NBS Handbook 100, Copper Wire Tables (1966), section 1.2.
_COPPER_PER_K = 3.93e-3
_COPPER_REFERENCE_C = 20.0


def apply(design: dict, parts: list[Element], nodes: dict, corner: dict | None = None) -> Wiring:
    """Give listed pads their own solver nodes and connect those through resistance, inductance and capacitance."""
    corner = corner or {}
    entries = design["simulation_spec"]["interconnect"]
    scales = corner.get("interconnect_scale", {})
    unknown = scales.keys() - {entry["id"] for entry in entries}
    if unknown:
        raise ValueError(f"UNKNOWN_INTERCONNECT: {min(unknown)}: no extracted network has this id")
    lines, pins, links, limitations = [], {}, [], []
    free = max(map(int, nodes.values())) + 1
    for index, entry in enumerate(entries):
        _check_pads(design, entry, nodes)
        names = dict.fromkeys(name for branch in entry["branches"] for name in (branch["start"], branch["end"]))
        located = {entry["anchor"]: nodes[entry["net"]]}
        for name in names:
            if name not in located:
                located[name] = str(free)
                free += 1
        pins.update({(item["ref"], item["pad"]): located[item["node"]] for item in entry["terminals"]})
        links.extend((located[branch["start"]], located[branch["end"]]) for branch in entry["branches"])
        lines.extend(_lower(index, entry, located, nodes[entry["return_net"]], _factors(entry, scales, corner)))
        limitations.append(_scope(entry))
    limitations.extend(_shared_returns(entries))
    return Wiring([_split(design, part, pins) for part in parts], lines, pins, links, limitations)


def _check_pads(design: dict, entry: dict, nodes: dict) -> None:
    pads = {component["ref"]: component["pins"] for component in design["components"]}
    bindings = design["simulation_spec"].get("bindings", {})
    for net in (entry["net"], entry["return_net"]):
        if net not in nodes:
            raise ValueError(f"UNKNOWN_NET: {net}")
    for terminal in entry["terminals"]:
        back = terminal.get("returns_at")
        checks = [(terminal["ref"], terminal["pad"], entry["net"])]
        if back:
            checks.append((back["ref"], back["pad"], entry["return_net"]))
        for ref, pad, net in checks:
            if pads.get(ref, {}).get(pad) != net:
                raise ValueError(f"UNKNOWN_PAD: {ref}.{pad} is not on {net}")
        if bindings.get(terminal["ref"], {}).get("model") == "digital":
            raise ValueError(f"UNSUPPORTED: {terminal['ref']}: a digital gate stays on the common node of its net")


def _factors(entry: dict, scales: dict, corner: dict) -> dict[str, float]:
    """Corner factors on the declared values, with copper resistance following the corner's temperature."""
    scale = {"resistance": 1.0, "inductance": 1.0, "capacitance": 1.0, **scales.get(entry["id"], {})}
    provenance = entry["provenance"]
    for quantity, factor in scale.items():
        limits = provenance[quantity]
        if not limits["low"] <= factor <= limits["high"]:
            raise ValueError(f"INTERCONNECT_SCALE: {entry['id']}: {quantity} factor {factor:g} is outside "
                             f"the extracted range {limits['low']:g} to {limits['high']:g}")
    if "temperature_c" in corner:
        scale["resistance"] *= _copper_factor(corner["temperature_c"]) / _copper_factor(provenance["temperature_c"])
    return scale


def _copper_factor(celsius: float) -> float:
    """Resistance of copper relative to that at 20 °C. The linear law ends where it reaches zero."""
    factor = 1 + _COPPER_PER_K * (celsius - _COPPER_REFERENCE_C)
    if not 0 < factor < math.inf:
        raise ValueError(f"INTERCONNECT_TEMPERATURE: copper resistance is undefined at {celsius:g} °C")
    return factor


def _lower(index: int, entry: dict, located: dict, ground: str, scale: dict[str, float]) -> list[str]:
    names = {branch["id"]: f"ic{index}b{number}" for number, branch in enumerate(entry["branches"])}
    inductances = {branch["id"]: branch["inductance_h"] for branch in entry["branches"] if "inductance_h" in branch}
    drops: dict[str, list[tuple[str, float]]] = {name: [] for name in names}
    lines = []
    for number, item in enumerate(entry["couplings"]):
        first, second = item["first"], item["second"]
        if item.get("resistance_ohm"):
            drops[first].append((second, item["resistance_ohm"] * scale["resistance"]))
            drops[second].append((first, item["resistance_ohm"] * scale["resistance"]))
        if item.get("inductance_h"):
            coefficient = item["inductance_h"] / math.sqrt(inductances[first] * inductances[second])
            lines.append(f"kic{index}c{number} l{names[first]} l{names[second]} {coefficient:.17g}")
    for branch in entry["branches"]:
        name = names[branch["id"]]
        elements = [(f"r{name}", f"{branch['resistance_ohm'] * scale['resistance']:.17g}")]
        if branch["id"] in inductances:
            elements.append((f"l{name}", f"{branch['inductance_h'] * scale['inductance']:.17g}"))
        if drops[branch["id"]]:
            elements.append((f"v{name}", "0"))
        elements += [(f"h{name}x{names[other]}", f"v{names[other]} {ohm:.17g}") for other, ohm in drops[branch["id"]]]
        inner = [f"{name}n{number}" for number in range(1, len(elements))]
        chain = [located[branch["start"]], *inner, located[branch["end"]]]
        lines.extend(f"{element} {a} {b} {value}" for (element, value), (a, b) in zip(elements, pairwise(chain)))
        if "damping_ohm" in branch:
            lines.append(f"rdamp{name} {chain[1]} {chain[2]} {branch['damping_ohm']:.17g}")
    for number, shunt in enumerate(entry["shunts"]):
        value = shunt["capacitance_f"] * scale["capacitance"]
        lines.append(f"cic{index}s{number} {located[shunt['node']]} {ground} {value:.17g}")
    return lines


def _split(design: dict, part: Element, pins: dict) -> Element:
    if not part.nodes:
        return part
    pin_map = design["simulation_spec"]["bindings"][part.ref]["pin_map"]
    return replace(part, nodes=tuple(pins.get((part.ref, pin_map[terminal]), node)
                                     for terminal, node in zip(part.manifest["terminals"], part.nodes, strict=True)))


def _scope(entry: dict) -> str:
    provenance = entry["provenance"]
    ranges = ", ".join(f"{quantity} {provenance[quantity]['low']:.2f}–{provenance[quantity]['high']:.2f}"
                       for quantity in ("resistance", "inductance", "capacitance"))
    return (f"Interconnect {entry['id']}: declared values for {len(entry['terminals'])} pads of {entry['net']} against "
            f"{entry['return_net']}. This run did not check them against a board; the entry names board "
            f"{provenance['board_sha256'][:12]} as its source. Their expected range up to "
            f"{provenance['highest_hz'] / 1e6:g} MHz, as ratios: {ranges}. Other pads stay on the network's anchor.")


def _shared_returns(entries: list[dict]) -> list[str]:
    users: dict[str, list[str]] = {}
    for entry in entries:
        users.setdefault(entry["return_net"], []).append(entry["id"])
    return [f"Interconnects {', '.join(names)} return through {net}. Each counts its own ground copper; the drop that one "
            "causes in copper they share does not reach the others." for net, names in users.items() if len(names) > 1]
