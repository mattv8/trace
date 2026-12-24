"""Lower resolved terminals to a deck. Only generated names cross the SPICE boundary."""

import math
from itertools import combinations

from ..connectivity import Element, Wiring, graph, resolve_elements
from ..devices import DEVICES
from ..devices.decisions import shortest_decision
from .guards import lower_guards
from .pads import emit_pads
from .passives import PASSIVES, bias_guard, check_series, emit_passive
from .start import DeclaredStart
from .stimuli import assumptions, coarse, emit, tightened


def _device(part: Element, index: int, fault: str | None, **context) -> list[str]:
    kind, pins, params = part.kind, part.nodes, part.parameters
    nodes = " ".join(pins)
    if "saturation_a" in part.manifest:
        raise ValueError(f"SATURATION: {part.ref}: saturation is not modeled")
    check_series(part)
    if kind in DEVICES:
        device = DEVICES[kind]
        if fault and fault not in device.FAULTS:
            raise ValueError(f"FAULT: {part.ref}: unsupported device fault")
        return device.emit(part, index, fault, **context)
    if fault:
        if len(pins) != 2 or fault not in ("open", "short"):
            raise ValueError(f"FAULT: {part.ref}: expected a two-terminal device")
        return [] if fault == "open" else [f"rf{index} {nodes} 1e-6"]
    if kind in ("port", "digital"):
        return []
    if kind in PASSIVES:
        return emit_passive(part, index)
    if kind == "subckt":
        # Only the declaration owns the instance name. Pins may also be called tracepart.
        definition = part.manifest["spice"].splitlines()
        definition[0] = definition[0].replace(".subckt tracepart ", f".subckt part{index} ", 1)
        definition[-1] = f".ends part{index}"
        return [*definition, f"x{index} {nodes} part{index}"]
    if kind in ("opamp", "comparator"):
        plus, minus, vp, vn, out = pins
        expr = f"max(0,min(v({vp},{vn}),{params['gain']:.17g}*v({plus},{minus})))"
        return [f"bx{index} {out} {vn} v={expr}"]
    if kind == "regulator":
        vin, gnd, out = pins
        expr = f"max(0,min({params['voltage']:.17g},v({vin},{gnd})-{params['dropout']:.17g}))"
        return [f"bx{index} {out} {gnd} v={expr}"]
    devices = {"led": ("d", "d"), "diode": ("d", "d"), "switch": ("s", "sw"),
               "npn": ("q", "npn"), "pnp": ("q", "pnp"), "nmos": ("m", "nmos"), "pmos": ("m", "pmos")}
    if kind not in devices:
        raise ValueError(f"UNSUPPORTED: {part.ref}: no device lowering")
    prefix, model = devices[kind]
    if prefix == "m":
        nodes += f" {pins[-1]}"  # Three-terminal MOSFET: bulk tied to source.
    options = " ".join(f"{key}={val:.17g}" for key, val in sorted(params.items()))
    return [f".model md{index} {model}({options})", f"{prefix}x{index} {nodes} md{index}"]


def _surroundings(start: DeclaredStart | None, corner: dict) -> dict:
    """The corner as the devices see it, with `starts_cold` and `held_nodes` when the bench declares its start with `initial_v`.

    The flag is not only about heat. The declared voltages are then the only history of the circuit, and a state that
    needs time to build up may not claim more than they show: heat starts at ambient, a fuse is intact, the ramp of a
    powered and enabled part starts where its output stands, and fault timers and latches start untripped. A device
    reads the flag in `context` and writes such a state as `(time>0) ? dynamics : consistent start`.

    `held_nodes` are the solver nodes that start at a declared voltage. A device that has to know whether its output is
    declared looks there and does not guess from the voltages.
    """
    return {**corner, "starts_cold": True, "held_nodes": start.held} if start else corner


def _context(part: Element, parts: list[Element], corner: dict) -> dict:
    """What a device derives from its neighbours and the corner, as extra emitter arguments."""
    derive = getattr(DEVICES.get(part.kind), "context", None)
    return derive(part, parts, corner) if derive else {}


def _guards(parts: list[Element], faults: dict) -> list[dict]:
    """The range checks of all parts, for `lower_guards`. A part with a fault does not use its data."""
    found = []
    for index, part in enumerate(parts):
        if part.ref in faults:
            continue
        bias = bias_guard(part, index)
        declared = getattr(DEVICES.get(part.kind), "guards", None)
        found += [bias] if bias else []
        found += declared(part, index) if declared else []
    return found


def _probes(bench: dict, nodes: dict, names: dict, parts: list[Element], corner: dict) -> tuple[list, list]:
    vectors, lines = [], []
    sources = {s["id"]: s for s in bench["sources"]}
    by_ref = {part.ref: (index, part) for index, part in enumerate(parts)}
    for index, probe in enumerate(bench["probes"]):
        kind = probe["kind"]
        if kind == "logic" or (kind == "phase" and bench["analysis"] != "ac"):
            raise ValueError("PROBE: incompatible probe and analysis")
        if kind == "device_current":
            target = by_ref.get(probe.get("ref"))
            observable = probe.get("observable")
            if target is None or target[1].kind not in DEVICES or observable not in target[1].manifest.get(
                    "currents", DEVICES[target[1].kind].CURRENTS):
                raise ValueError("PROBE: unknown device current observable")
            vectors.append(f"i(v{observable}z{target[0]})")
            continue
        if kind == "device_state":
            position, target = by_ref.get(probe["ref"], (None, None))
            if target is None or probe["observable"] not in target.manifest.get("states", {}):
                raise ValueError("PROBE: unknown device state observable")
            vectors.append(f"v({probe['observable']}z{position})")
            continue
        if kind in ("current", "power"):
            source = sources[probe["source"]]
            name = names[probe["source"]]
            if source["kind"] == "current":
                raise ValueError("PROBE: measure current through a voltage source")
            if kind == "current":
                vectors.append(f"i({name.lower()})")
                continue
            if (bench["analysis"] == "ac" or {"resistance_ohm", "inductance_h", "contact"} & set(source)
                    or any(source["id"] in corner.get(key, {}) for key in ("source_resistance_ohm", "source_inductance_h"))):
                raise ValueError("PROBE: power requires a direct time-domain or DC voltage source")
            a, b = nodes[source["net"]], nodes.get(source.get("return_net"), "0")
            expression = f"v({a},{b})*i({name})"
        else:
            a = nodes[probe["net"]]
            b = nodes[probe["return_net"]] if "return_net" in probe else "0"
            if a != "0" and b == "0":
                vectors.append(f"v({a})")
                continue
            expression = f"v({a},{b})"
        lines.append(f"bprobe{index} probe{index} 0 v={expression}")
        vectors.append(f"v(probe{index})")
    if not vectors:
        raise ValueError("PROBE: at least one observable is required")
    return lines, vectors


def _wire(design: dict, parts: list[Element], nodes: dict, corner: dict) -> Wiring:
    if not design["simulation_spec"].get("interconnect"):
        return Wiring(parts, [], {}, [], [])
    from .interconnect import apply

    return apply(design, parts, nodes, corner)


def _attach(design: dict, bench: dict, nodes: dict, pins: dict) -> tuple[dict, dict]:
    """Move bench items that name a component pad from their net to that pad's node."""
    pads = {component["ref"]: component["pins"] for component in design["components"]}
    located = dict(nodes)

    def at_pad(item: dict) -> dict:
        if "at" not in item:
            return item
        pin = (item["at"]["ref"], item["at"]["pad"])
        if pads.get(pin[0], {}).get(pin[1]) != item["net"]:
            raise ValueError(f"UNKNOWN_PAD: {pin[0]}.{pin[1]} is not on {item['net']}")
        located[pin] = pins.get(pin, nodes[item["net"]])
        return {**item, "net": pin}

    moved = {kind: [at_pad(item) for item in bench[kind]] for kind in ("loads", "probes", "pads") if kind in bench}
    return {**bench, **moved}, located


def _check_islands(parts: list[Element], bench: dict, nodes: dict, faults: dict,
                   links: list[tuple[str, str]] = (), scales: dict | None = None) -> None:
    adjacent = {node: set() for node in (*nodes.values(), *(node for link in links for node in link))}
    for a, b in links:
        adjacent[a].add(b)
        adjacent[b].add(a)
    for part in parts:
        fault = faults.get(part.ref)
        if part.kind == "port" or fault == "open":
            continue
        groups = (part.nodes,)
        if part.kind == "aqy212sx":
            groups = tuple(pair for pair, disconnect in ((part.nodes[:2], "led_open"), (part.nodes[2:], "contact_open"))
                           if fault != disconnect)
        for group in groups:
            for a, b in combinations(group, 2):
                adjacent[a].add(b)
                adjacent[b].add(a)
    # A resistive load scaled to zero is not emitted, so it connects nothing.
    present = [load for load in bench["loads"] if load.get("capacitance_f") or load.get("current")
               or (scales or {}).get(load.get("id"), 1)]
    for port in bench["sources"] + present + bench.get("pads", []):
        a = nodes[port["net"]]
        b = nodes[port["return_net"]] if "return_net" in port else "0"
        adjacent[a].add(b)
        adjacent[b].add(a)
    seen, todo = set(), ["0"]
    while todo:
        node = todo.pop()
        seen.add(node)
        todo.extend(adjacent[node] - seen)
    missing = sorted(str(net) for net, node in nodes.items() if node not in seen)
    if missing:
        raise ValueError(f"FLOATING: no reference path for {missing[0]}")


def compile_circuit(design: dict, bench: dict, corner: dict) -> dict:
    nodes = graph(design)["nodes"]
    joined = resolve_elements(design, corner)
    wiring = _wire(design, joined, nodes, corner)
    parts = wiring.parts
    faults = corner.get("faults", {})
    models = {part.ref: part.manifest for part in parts}
    start = DeclaredStart(joined, bench, corner, nodes) if bench.get("initial_v") else None
    surroundings = _surroundings(start, corner)
    lines, decides = ["Trace electrical analysis"], {}
    for index, part in enumerate(parts):
        if part.kind in DEVICES and bench["analysis"] not in part.manifest["effects"]:
            raise ValueError(f"UNSUPPORTED: {part.ref}: device does not support this analysis")
        # Neighbours share a net, whatever wiring lies between their pads.
        emitted = _device(part, index, faults.get(part.ref), **_context(joined[index], joined, surroundings))
        lines.extend(emitted)
        if within := shortest_decision(emitted):
            decides[part.ref] = within
    lines.extend(wiring.lines)
    if "temperature_c" in corner:
        lines.append(f".temp {corner['temperature_c']:.17g}")
    try:
        bench, located = _attach(design, bench, nodes, wiring.pins)
        bench, tolerances = tightened(bench, parts)
        stimuli, names, directive = emit(bench, corner, located)
        if not bench.get("digital"):
            _check_islands(parts, bench, located, faults, wiring.links, corner.get("load_scale"))
        probes, vectors = _probes(bench, located, names, parts, corner)
        pads = emit_pads(bench.get("pads", []), located)
    except KeyError as error:
        raise ValueError(f"UNKNOWN_NET: {error.args[0]}") from None
    circuit, start_guards = [*lines[1:], *stimuli], []
    if start:
        circuit, start_guards = start.lower(circuit)
    memories, guards = lower_guards(_guards(parts, faults) + start_guards, bench)
    circuit = [lines[0], *circuit, *pads, *probes, *memories]
    deck = "\n".join([*circuit, directive])
    if len(deck) > 1_048_576 or any(not math.isfinite(v) for p in parts for v in p.parameters.values()):
        raise ValueError("BUDGET: invalid or excessive deck")
    limitations = [*wiring.limitations, *assumptions(bench, corner), *tolerances, *coarse(bench, decides), *(start.notes() if start else []),
                   *(["Short faults use 1 µΩ."] if "short" in faults.values() else [])]
    compiled = {"deck": deck, "vectors": vectors, "models": models, "nodes": nodes,
                "private": any(m["private"] for m in models.values()), "limitations": limitations}
    # Only circuits with range checks carry these keys, so the digests of all others stay the same.
    if guards:
        compiled["guards"] = guards
    if guards and bench["analysis"] == "ac":
        # Small signals do not show the point at which they were taken, so the backend solves and checks that first.
        compiled["operating_point"] = "\n".join([*circuit, emit({**bench, "analysis": "op"}, corner, located)[2]])
    return compiled
