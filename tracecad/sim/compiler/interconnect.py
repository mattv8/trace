"""Split nets at component pads and lower the extracted network between them."""

import math
from dataclasses import replace

from ..connectivity import Element, Wiring
from ..parasitics import METHOD, is_outdated
from ..parasitics.linear import positive_definite, solve
from ..parasitics.stack import COPPER_LINEAR_C

# Standard annealed copper at 20 °C: NBS Handbook 100, Copper Wire Tables (1966), section 1.2.
_COPPER_PER_K = 3.93e-3
_COPPER_REFERENCE_C = 20.0
_AT = {"resistance": " at direct current", "inductance": "", "capacitance": ""}
# Beyond this, pads are effectively one node and inversion loses over six digits.
_MAX_RESISTANCE_CONDITION = 1e6


def apply(design: dict, parts: list[Element], nodes: dict, corner: dict | None = None, sweep: dict | None = None) -> Wiring:
    """Give listed pads their own solver nodes and connect those through resistance, inductance and capacitance.

    `sweep` holds the frequencies of an `ac` bench.
    """
    corner = corner or {}
    entries = design["simulation_spec"]["interconnect"]
    scales = corner.get("interconnect_scale", {})
    unknown = scales.keys() - {entry["id"] for entry in entries}
    if unknown:
        raise ValueError(f"UNKNOWN_INTERCONNECT: {min(unknown)}: no extracted network has this id")
    lines, pins, links, limitations, node_nets = [], {}, [], [], {}
    free = max(map(int, nodes.values())) + 1
    for index, entry in enumerate(entries):
        _refuse_outdated(entry)
        _check_pads(design, entry, nodes)
        names = dict.fromkeys(name for branch in entry["branches"] for name in (branch["start"], branch["end"]))
        located = {entry["anchor"]: nodes[entry["net"]]}
        for name in names:
            if name not in located:
                located[name] = str(free)
                free += 1
        node_nets.update({node: entry["net"] for node in located.values()})
        pins.update({(item["ref"], item["pad"]): located[item["node"]] for item in entry["terminals"]})
        links.extend((located[branch["start"]], located[branch["end"]]) for branch in entry["branches"])
        lines.extend(_lower(index, entry, located, nodes[entry["return_net"]], _factors(entry, scales, corner)))
        limitations.append(_scope(entry, sweep))
    limitations.extend(_shared_returns(entries))
    return Wiring([_split(design, part, pins) for part in parts], lines, pins, links, limitations, node_nets)


def _refuse_outdated(entry: dict) -> None:
    method = entry["provenance"]["method"]
    if is_outdated(method):
        raise ValueError(f"INTERCONNECT_METHOD: {entry['id']} was extracted by {method}, not by the current {METHOD}; "
                         "extract it again")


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
    assigned = {(item["ref"], item["pad"]): item["node"] for item in entry["terminals"]}
    for ref, binding in bindings.items():
        for terminal, extras in (binding.get("shared_pads") or {}).items():
            coassigned = [binding["pin_map"][terminal], *extras]
            present = [assigned[ref, pad] for pad in coassigned if (ref, pad) in assigned]
            if len(set(present)) > 1 or (present and present[0] != entry["anchor"] and len(present) != len(coassigned)):
                raise ValueError(f"INTERCONNECT_SHARED_PAD: {entry['id']}: join co-assigned pads of "
                                 f"{ref}.{terminal} on one interconnect node")


def _factors(entry: dict, scales: dict, corner: dict) -> dict[str, float]:
    """Corner factors on the declared values, with copper resistance following the corner's temperature."""
    scale = {"resistance": 1.0, "inductance": 1.0, "capacitance": 1.0, **scales.get(entry["id"], {})}
    provenance = entry["provenance"]
    for quantity, factor in scale.items():
        limits = provenance.get(quantity)
        if limits is None:
            if factor != 1:
                raise ValueError(f"INTERCONNECT_SCALE: {entry['id']} declares no range of its {quantity}")
        elif not limits["low"] <= factor <= limits["high"]:
            raise ValueError(f"INTERCONNECT_SCALE: {entry['id']}: {quantity} factor {factor:g} is outside "
                             f"the declared range {limits['low']:g} to {limits['high']:g}{_AT[quantity]}")
    extracted, wanted = (_copper_factor(entry["id"], celsius) for celsius in (
        provenance["temperature_c"], corner.get("temperature_c", provenance["temperature_c"])))
    scale["resistance"] *= wanted / extracted
    return scale


def _copper_factor(name: str, celsius: float) -> float:
    """Resistance of copper relative to that at 20 °C, where its linear law holds."""
    lowest, highest = COPPER_LINEAR_C
    if not lowest <= celsius <= highest:
        raise ValueError(f"INTERCONNECT_TEMPERATURE: {name}: {celsius:g} °C is outside {lowest:g} to {highest:g} °C, where the "
                         "resistance of copper is known to be linear")
    return 1 + _COPPER_PER_K * (celsius - _COPPER_REFERENCE_C)


def _conductances(entry: dict, scale: float) -> dict[str, dict[str, float]]:
    branches = {branch["id"]: branch for branch in entry["branches"]}
    shared = {name: {} for name in branches}
    for item in entry["couplings"]:
        if item.get("resistance_ohm"):
            first, second = item["first"], item["second"]
            shared[first][second] = shared[second][first] = item["resistance_ohm"] * scale
    result = {}
    remaining = {name for name in branches if shared[name]}
    while remaining:
        group = [next(name for name in branches if name in remaining)]
        for name in group:
            group.extend(other for other in shared[name] if other not in group)
        remaining.difference_update(group)
        roots = [math.sqrt(branches[name]["resistance_ohm"] * scale) for name in group]
        matrix = [[1.0 if i == j else shared[a].get(b, 0.0) / roots[i] / roots[j]
                   for j, b in enumerate(group)] for i, a in enumerate(group)]
        first, second = max(((i, j) for i in range(len(group)) for j in range(i + 1, len(group))),
                            key=lambda pair: abs(matrix[pair[0]][pair[1]]))
        message = (f"INTERCONNECT_RESISTANCE: {entry['id']}: branches {group[first]} and {group[second]} "
                   "share all but a millionth of their resistance; join their pads in one terminal")
        if not positive_definite(matrix):
            raise ValueError(message)
        identity = [[float(i == j) for i in range(len(group))] for j in range(len(group))]
        inverse = solve(matrix, identity)
        norm = max(sum(abs(value) for value in row) for row in matrix)
        inverse_norm = max(sum(abs(inverse[j][i]) for j in range(len(group))) for i in range(len(group)))
        if norm * inverse_norm > _MAX_RESISTANCE_CONDITION:
            raise ValueError(message)
        for i, name in enumerate(group):
            result[name] = {other: inverse[j][i] / roots[i] / roots[j] for j, other in enumerate(group)}
    return result


def _lower(index: int, entry: dict, located: dict, ground: str, scale: dict[str, float]) -> list[str]:
    names = {branch["id"]: f"ic{index}b{number}" for number, branch in enumerate(entry["branches"])}
    inductances = {branch["id"]: branch["inductance_h"] for branch in entry["branches"] if "inductance_h" in branch}
    conductances = _conductances(entry, scale["resistance"])
    ports = {branch["id"]: (located[branch["start"]],
                            f"{names[branch['id']]}n1" if branch["id"] in inductances else located[branch["end"]])
             for branch in entry["branches"]}
    lines = []
    for number, item in enumerate(entry["couplings"]):
        first, second = item["first"], item["second"]
        if item.get("inductance_h"):
            coefficient = item["inductance_h"] / math.sqrt(inductances[first] * inductances[second])
            lines.append(f"kic{index}c{number} l{names[first]} l{names[second]} {coefficient:.17g}")
    for branch in entry["branches"]:
        name = names[branch["id"]]
        start, inner = ports[branch["id"]]
        values = conductances.get(branch["id"])
        resistance = 1 / values[branch["id"]] if values else branch["resistance_ohm"] * scale["resistance"]
        lines.append(f"r{name} {start} {inner} {resistance:.17g}")
        if values:
            for other, value in values.items():
                if other != branch["id"] and value:
                    control_start, control_inner = ports[other]
                    lines.append(f"g{name}x{names[other]} {start} {inner} {control_start} {control_inner} {value:.17g}")
        if branch["id"] in inductances:
            end = located[branch["end"]]
            lines.append(f"l{name} {inner} {end} {branch['inductance_h'] * scale['inductance']:.17g}")
        if "damping_ohm" in branch:
            lines.append(f"rdamp{name} {inner} {end} {branch['damping_ohm']:.17g}")
    for number, shunt in enumerate(entry["shunts"]):
        value = shunt["capacitance_f"] * scale["capacitance"]
        lines.append(f"cic{index}s{number} {located[shunt['node']]} {ground} {value:.17g}")
    return lines


def _split(design: dict, part: Element, pins: dict) -> Element:
    if not part.nodes:
        return part
    binding = design["simulation_spec"]["bindings"][part.ref]
    shared = binding.get("shared_pads") or {}
    return replace(part, nodes=tuple(
        next((pins[part.ref, pad] for pad in (binding["pin_map"][terminal], *shared.get(terminal, ()))
              if (part.ref, pad) in pins), node)
        for terminal, node in zip(part.manifest["terminals"], part.nodes, strict=True)))


def _scope(entry: dict, sweep: dict | None) -> str:
    """What an entry holds, at which frequencies, and how far its values can be trusted."""
    provenance = entry["provenance"]
    return " ".join([
        f"Interconnect {entry['id']}: {len(entry['terminals'])} pads of {entry['net']} against {entry['return_net']}.",
        _origin(provenance), _content(entry), *_outside(entry, sweep), _factor_ranges(provenance), *_fast_loss(entry), *provenance.get("doubts", ()),
        "Other pads stay on the network's anchor."])


def _origin(provenance: dict) -> str:
    if provenance["method"] != METHOD:
        return f"Made by: {provenance['method']}. Trace neither extracted nor checked the values."
    return (f"Declared as extracted by Trace. This run did not check the values against a board; the entry names board "
            f"{provenance['board_sha256'][:12]} as its source and describes the copper as saved there.")


def _band(entry: dict) -> tuple[float, float]:
    """Lowest and highest frequency at which everything that the entry holds is right."""
    provenance = entry["provenance"]
    if _is_inductive(entry):
        return provenance["lowest_hz"], provenance["highest_hz"]
    return 0.0, provenance.get("resistive_to_hz", provenance["highest_hz"])


def _is_inductive(entry: dict) -> bool:
    return any("inductance_h" in branch for branch in entry["branches"])


def _content(entry: dict) -> str:
    held, (lowest, highest) = "resistance and capacitance" if entry["shunts"] else "resistance", map(_frequency, _band(entry))
    if _is_inductive(entry):
        return f"It holds {held}, and inductance from {lowest} to {highest}."
    reason = ", because it leaves out the inductance" if "resistive_to_hz" in entry["provenance"] else ""
    return f"It holds {held} only, up to {highest}{reason}."


def _outside(entry: dict, sweep: dict | None) -> list[str]:
    lowest, highest = _band(entry)
    if sweep is None or lowest <= sweep["start"] and sweep["stop"] <= highest:
        return []
    return [f"The sweep of this bench goes beyond that, from {_frequency(sweep['start'])} to {_frequency(sweep['stop'])}."]


def _factor_ranges(provenance: dict) -> str:
    ranges = ", ".join(f"{quantity} {provenance[quantity]['low']:.2f}–{provenance[quantity]['high']:.2f}{_AT[quantity]}"
                       for quantity in _AT if quantity in provenance)
    if opened := provenance.get("opened_limits"):
        limits = ", ".join(f"{name} {value:g}" for name, value in opened.items())
        return f"Estimated range of the values, because limits were opened ({limits}), as factors: {ranges}."
    return f"Declared range of the values, as factors: {ranges}."


def _fast_loss(entry: dict) -> list[str]:
    provenance = entry["provenance"]
    if "fast_resistance" not in provenance:
        return []
    upper = "an estimated" if provenance.get("opened_limits") else "up to"
    held = ("The damping in the network stands for the loss in the route and its return, so this is no factor for the resistance."
            if any("damping_ohm" in branch for branch in entry["branches"]) else "The network does not contain that loss.")
    return [(f"At {_frequency(provenance['highest_hz'])} the copper loses {upper} {provenance['fast_resistance']:.2f} times as much "
             f"as at direct current. {held}")]


def _frequency(hertz: float) -> str:
    unit, name = next(((unit, name) for unit, name in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")) if hertz >= unit), (1.0, "Hz"))
    return f"{hertz / unit:.3g} {name}"


def _shared_returns(entries: list[dict]) -> list[str]:
    users: dict[str, list[str]] = {}
    for entry in entries:
        users.setdefault(entry["return_net"], []).append(entry["id"])
    return [f"Interconnects {', '.join(names)} return through {net}. Each counts its own ground copper; the drop that one "
            "causes in copper they share does not reach the others." for net, names in users.items() if len(names) > 1]
