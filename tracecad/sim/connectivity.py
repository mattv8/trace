"""Deterministic electrical connectivity and resolved model elements."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Element:
    ref: str
    kind: str
    nodes: tuple[str, ...]
    parameters: dict
    manifest: dict


@dataclass(frozen=True)
class Wiring:
    """Circuit elements after the interconnect has split their nets."""

    parts: list[Element]
    lines: list[str]
    pins: dict[tuple[str, str], str]
    links: list[tuple[str, str]]
    limitations: list[str]
    node_nets: dict[str, str] = field(default_factory=dict)


def graph(design: dict) -> dict:
    """Map named nets to solver nodes, retaining intentional unconnected pads."""
    ground = (design.get("simulation_spec") or {}).get("ground")
    components = sorted(design.get("components", []), key=lambda component: component["ref"])
    pads = {component["ref"]: dict(sorted(component["pins"].items())) for component in components}
    nets = {net for pins in pads.values() for net in pins.values() if net}
    if not ground or ground not in nets:
        raise ValueError("MISSING_GROUND: design: ground net is not connected")
    nodes = {ground: "0"}
    nodes.update({net: str(index) for index, net in enumerate(sorted(nets - {ground}), 1)})
    return {"nodes": nodes, "pads": pads}


def resolve_elements(design: dict, corner: dict) -> list[Element]:
    """Resolve explicit bindings and order their nodes by model terminal."""
    from .models import resolve

    connectivity = graph(design)
    components = {component["ref"]: component for component in design.get("components", [])
                  if component.get("assembly") != "board-only"}
    bindings = (design.get("simulation_spec") or {}).get("bindings", {})
    missing = sorted(components.keys() - bindings.keys())
    extra = sorted(bindings.keys() - components.keys())
    if missing:
        raise ValueError(f"MISSING_BINDING: {missing[0]}: model binding is required")
    board_only = {component["ref"] for component in design.get("components", [])
                  if component.get("assembly") == "board-only"}
    stale = sorted(bindings.keys() & board_only)
    if stale:
        raise ValueError(f"EXTRA_BINDING: {stale[0]}: board-only component; remove its binding with testbench_apply")
    if extra:
        raise ValueError(f"EXTRA_BINDING: {extra[0]}: no matching component")
    overrides = corner.get("parameters", {})
    unknown = sorted(overrides.keys() - components.keys())
    if unknown:
        raise ValueError(f"UNKNOWN_OVERRIDE: {unknown[0]}: no matching component")
    variations = corner.get("variations", {})
    unknown_variations = sorted(variations.keys() - components.keys())
    if unknown_variations:
        raise ValueError(f"UNKNOWN_VARIATION: {unknown_variations[0]}: no matching component")
    conflicts = sorted(ref for ref in variations if "value" in overrides.get(ref, {})
                       or "value" in bindings[ref].get("parameters", {}))
    if conflicts:
        raise ValueError(f"VARIATION_CONFLICT: {conflicts[0]}: value override and variation")
    elements = []
    for ref in sorted(components):
        binding = dict(bindings[ref])
        binding["parameters"] = {**binding.get("parameters", {}), **overrides.get(ref, {})}
        try:
            manifest = resolve(components[ref], binding)
            if ref in variations:
                from .variations import apply_variations

                if manifest["kind"] not in {"resistor", "capacitor", "inductor"}:
                    raise ValueError("physical variations require a passive model")
                manifest = apply_variations(ref, manifest, corner)
            if manifest["kind"] in {"port", "digital"}:
                nodes = ()
            else:
                nodes = tuple(
                    connectivity["nodes"][net] if (net := connectivity["pads"][ref][binding["pin_map"][terminal]])
                    else f"open{ref.encode().hex()}z{terminal.encode().hex()}"
                    for terminal in manifest["terminals"]
                )
        except (KeyError, ValueError) as exc:
            raise ValueError(f"INVALID_BINDING: {ref}: {exc}") from exc
        elements.append(Element(ref, manifest["kind"], nodes, dict(manifest["parameters"]), manifest))
    return elements
