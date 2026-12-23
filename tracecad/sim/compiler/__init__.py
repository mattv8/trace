"""Lower resolved terminals to a deck. Only generated names cross the SPICE boundary."""

import math
from itertools import combinations

from ..connectivity import Element, graph, resolve_elements
from ..devices import DEVICES, buck
from .stimuli import emit


def _buck_output(part: Element, parts: list[Element], faults: dict) -> str | None:
    switch = part.nodes[buck.TERMINALS.index("sw")]
    outputs = []
    for inductor in parts:
        if inductor.kind != "inductor" or inductor.ref in faults:
            continue
        first, second = inductor.nodes
        if first != second and switch in inductor.nodes:
            outputs.append(second if first == switch else first)
    return outputs[0] if len(outputs) == 1 else None


def _device(part: Element, index: int, fault: str | None, *, output_node: str | None = None) -> list[str]:
    kind, pins, params = part.kind, part.nodes, part.parameters
    nodes = " ".join(pins)
    if "saturation_a" in part.manifest:
        raise ValueError(f"SATURATION: {part.ref}: saturation is not modeled")
    esr = part.manifest.get("esr_ohm")
    if esr is not None and (kind not in ("capacitor", "inductor") or
                            not isinstance(esr, (int, float)) or not math.isfinite(esr) or esr <= 0):
        raise ValueError(f"ESR: {part.ref}: unsupported or invalid series resistance")
    if kind in DEVICES:
        device = DEVICES[kind]
        if fault and fault not in device.FAULTS:
            raise ValueError(f"FAULT: {part.ref}: unsupported device fault")
        if device is buck:
            return buck.emit(part, index, fault, output_node=output_node)
        return device.emit(part, index, fault)
    if fault:
        if len(pins) != 2 or fault not in ("open", "short"):
            raise ValueError(f"FAULT: {part.ref}: expected a two-terminal device")
        return [] if fault == "open" else [f"rf{index} {nodes} 1e-6"]
    if kind in ("port", "digital"):
        return []
    if kind in ("resistor", "capacitor", "inductor"):
        if esr is not None:
            return [f"resr{index} {pins[0]} esr{index} {esr:.17g}",
                    f"{'l' if kind == 'inductor' else kind[0]}x{index} esr{index} {pins[1]} {params['value']:.17g}"]
        return [f"{'l' if kind == 'inductor' else kind[0]}x{index} {nodes} {params['value']:.17g}"]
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
            if target is None or target[1].kind not in DEVICES or observable not in DEVICES[target[1].kind].CURRENTS:
                raise ValueError("PROBE: unknown device current observable")
            vectors.append(f"i(v{observable}z{target[0]})")
            continue
        if kind in ("current", "power"):
            source = sources[probe["source"]]
            name = names[probe["source"]]
            if source["kind"] == "current":
                raise ValueError("PROBE: measure current through a voltage source")
            if kind == "current":
                vectors.append(f"i({name.lower()})")
                continue
            if (bench["analysis"] == "ac" or "resistance_ohm" in source
                    or source["id"] in corner.get("source_resistance_ohm", {})):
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


def _check_islands(parts: list[Element], bench: dict, nodes: dict, faults: dict) -> None:
    adjacent = {node: set() for node in nodes.values()}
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
    for port in bench["sources"] + bench["loads"]:
        a = nodes[port["net"]]
        b = nodes[port["return_net"]] if "return_net" in port else "0"
        adjacent[a].add(b)
        adjacent[b].add(a)
    seen, todo = set(), ["0"]
    while todo:
        node = todo.pop()
        seen.add(node)
        todo.extend(adjacent[node] - seen)
    missing = sorted(net for net, node in nodes.items() if node not in seen)
    if missing:
        raise ValueError(f"FLOATING: no reference path for {missing[0]}")


def compile_circuit(design: dict, bench: dict, corner: dict) -> dict:
    nodes = graph(design)["nodes"]
    parts = resolve_elements(design, corner)
    faults = corner.get("faults", {})
    models = {part.ref: part.manifest for part in parts}
    lines = ["Trace electrical analysis"]
    for index, part in enumerate(parts):
        if part.kind in DEVICES and bench["analysis"] not in part.manifest["effects"]:
            raise ValueError(f"UNSUPPORTED: {part.ref}: device does not support this analysis")
        output_node = _buck_output(part, parts, faults) if DEVICES.get(part.kind) is buck else None
        lines.extend(_device(part, index, faults.get(part.ref), output_node=output_node))
    if "temperature_c" in corner:
        lines.append(f".temp {corner['temperature_c']:.17g}")
    try:
        stimuli, names, directive = emit(bench, corner, nodes)
        if not bench.get("digital"):
            _check_islands(parts, bench, nodes, faults)
        probes, vectors = _probes(bench, nodes, names, parts, corner)
    except KeyError as error:
        raise ValueError(f"UNKNOWN_NET: {error.args[0]}") from None
    deck = "\n".join([*lines, *stimuli, *probes, directive])
    if len(deck) > 1_048_576 or any(not math.isfinite(v) for p in parts for v in p.parameters.values()):
        raise ValueError("BUDGET: invalid or excessive deck")
    return {"deck": deck, "vectors": vectors, "models": models, "nodes": nodes,
            "private": any(m["private"] for m in models.values()),
            "limitations": ["Short faults use 1 µΩ."] if "short" in faults.values() else []}
