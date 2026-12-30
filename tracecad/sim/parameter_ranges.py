"""Advisories comparing parameter overrides with pinned characterization."""

import math

from . import models


def _classification(value: float, fact: dict | None, assumption: dict | None) -> str | None:
    if fact:
        low, typical, high = fact.get("min"), fact.get("typ"), fact.get("max")
        if low is not None or high is not None:
            if (low is not None and value < low) or (high is not None and value > high):
                return "outside_published"
            if (low is not None and value == low) or (high is not None and value == high):
                return "at_published_bound"
            return None
        if typical is not None:
            return "typical_only" if value != typical else None
    return "assumption" if not fact and assumption else "no_comparable_fact"


def _message(ref: str, parameter: str, value: float, unit: str, basis: str, fact: dict, conditions: str) -> str:
    requested = f"{value} {unit}".strip()
    low, high = fact.get("min"), fact.get("max")
    if basis in {"outside_published", "at_published_bound"}:
        bounds = (f"{low} to {high}" if low is not None and high is not None
                  else f"at least {low}" if low is not None else f"at most {high}")
        description = f"{basis.replace('_', ' ')} range {bounds} {unit}".strip()
    elif basis == "typical_only":
        description = f"differs from the typical value {fact['typ']} {unit}; no published bounds".strip()
    elif basis == "assumption":
        description = "is based on an assumption, not a published bound"
    elif basis == "independent_characterization":
        description = "uses independent characterization rather than a manufacturer bound"
    else:
        description = "has no comparable published fact"
    return f"{ref}.{parameter} requested {requested}: {description}.{f' {conditions}' if conditions else ''}"


def check_case_overrides(design: dict, bench: dict, corner: dict, resolved_models: dict[str, dict]) -> list[dict]:
    """Return advisories for explicit overrides, including independent_characterization."""
    bindings = (design.get("simulation_spec") or {}).get("bindings") or {}
    diagnostics = []
    for ref in sorted(resolved_models):
        manifest = resolved_models[ref]
        binding = (bindings.get(ref) or {}).get("parameters") or {}
        overrides = (corner.get("parameters") or {}).get(ref) or {}
        effective = {**manifest.get("parameters", {}), **binding, **overrides}
        names = set(binding) | set(overrides)
        characterization = manifest.get("characterization") or {}
        facts = characterization.get("facts") or {}
        assumptions = characterization.get("assumptions") or {}
        for parameter in sorted(names):
            raw = effective.get(parameter)
            if not isinstance(raw, (int, float)) or isinstance(raw, bool) or not math.isfinite(raw):
                continue
            value = float(raw)
            fact, assumption = facts.get(parameter), assumptions.get(parameter)
            basis = _classification(value, fact, assumption)
            maker = (manifest.get("manufacturer") or "").casefold()
            source = ((fact or {}).get("source") or "").casefold()
            vendors = ("stmicroelectronics", "texas instruments", "bourns", "littelfuse", "onsemi", "diodes incorporated")
            independent = "the same type" in source or (maker and maker.split()[0] not in source and any(
                vendor in source and vendor not in maker and maker not in vendor for vendor in vendors))
            if (manifest["kind"] in models.DEVICES and maker and fact
                    and (fact.get("min") is not None or fact.get("max") is not None) and independent):
                basis = "independent_characterization"
            if basis is None:
                continue
            fact = fact or {}
            source = fact.get("source") or (assumption or {}).get("rationale")
            unit = fact.get("unit", (assumption or {}).get("unit", ""))
            temperature = corner.get("temperature_c")
            conditions = ""
            if temperature is not None and temperature != 25 and source and "25 °C" in source:
                conditions = f"Source specifies 25 °C; corner temperature is {temperature} °C."
            diagnostics.append({
                "code": "PARAMETER_RANGE", "bench": bench["id"], "corner": corner.get("id", "nominal"),
                "ref": ref, "model": manifest["id"], "version": manifest.get("version"),
                "parameter": parameter, "requested": value, "unit": unit,
                "min": fact.get("min"), "typ": fact.get("typ"), "max": fact.get("max"),
                "basis": basis, "source": source, "conditions": conditions,
                "message": _message(ref, parameter, value, unit, basis, fact, conditions),
            })
    return diagnostics


def inspect_design_overrides(
    design: dict, resolved_models: dict[str, dict], benches_with_purpose: list[tuple[dict, str]]
) -> tuple[list[dict], list[dict]]:
    """Return all advisories and the release-bench published excursions."""
    records, excursions = [], []
    for bench, purpose in benches_with_purpose:
        for corner in bench.get("corners") or [{"id": "nominal"}]:
            diagnostics = check_case_overrides(design, bench, corner, resolved_models)
            records.extend({**item, "purpose": purpose} for item in diagnostics)
            if purpose == "release":
                excursions.extend(item for item in diagnostics if item["basis"] == "outside_published")
    return records, excursions
