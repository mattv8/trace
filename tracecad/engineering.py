"""Checks the rules a design states for itself, and the evidence those rules require."""

import re
import unicodedata
from collections.abc import Iterator
from fractions import Fraction

_UNIT = (
    r"(?P<unit>(?i:[kmgmunpµμ]?[va](?:dc|ac|rms|pk|pp|peak)?|volts?|amps?|amperes?|"
    r"(?:milli|kilo|micro|mega)(?:volt|amp)\w*))(?!\w)"
)
_UNIT_IN_WORD = re.compile(_UNIT)
_UNIT_AFTER_SPACE = re.compile(r"\s*" + _UNIT)
_NOT_A_NUMBER = re.compile(r"(?<!\w)(?i:nan|infinity|inf)\s*" + _UNIT)
_WORD = re.compile(r"\S+")
_DIGIT = re.compile(r"\d")
_DECIMAL = re.compile(r"\d+(?:\.\d+)?")
_DIGITS = re.compile(r"\d+")
_THREE_DIGIT_INTEGER = re.compile(r"\d{3}(?:\.\d+)?")
_THOUSANDS_COMMA = re.compile(r"\d,$")
_OPENING = """([{"'“‘/;:,"""
_READING_FORMAT_ISSUE = "measurement must state voltage and current as plain decimal numbers in V, mA or A"

_RESISTANCE = re.compile(r"(\d+(?:\.\d+)?)([rRkKmM]?)(?:(?i:ohms?)|Ω)?")
_OHM_PREFIX = {"": 1, "r": 1, "R": 1, "k": 1000, "K": 1000, "m": Fraction(1, 1000), "M": 1_000_000}


def _readings(text: str) -> Iterator[tuple[str, str, str]]:
    """Each number, its unit and the word before it, in one pass: users write the text, and it can be long."""
    previous, position = "", 0
    while word := _WORD.search(text, position):
        start, end = word.span()
        digit = _DIGIT.search(text, start, end)
        inside = _UNIT_IN_WORD.search(text, digit.end(), end) if digit else None
        reading = inside or (_UNIT_AFTER_SPACE.match(text, end) if digit else None)
        if reading:
            number = text[start:inside.start() if inside else end]
            yield number.lstrip(_OPENING), reading["unit"], previous
            previous, position = "", reading.end() + 1
        else:
            # What follows a reading without a space is no word of its own, so keep the character between them.
            previous, position = text[max(start - 1, 0):end].lstrip(), end


def _is_split_thousands(number: str, previous: str) -> bool:
    """A space splits a thousands group: `1 200`, or `1, 200` with a 3-digit integer part after `digit,`."""
    return bool(_DIGITS.fullmatch(previous)
                or (_THREE_DIGIT_INTEGER.fullmatch(number) and _THOUSANDS_COMMA.search(previous)))


def _measurement_issue(text: str, max_voltage_v: float, max_current_a: float) -> str | None:
    text = unicodedata.normalize("NFKC", text)
    if _NOT_A_NUMBER.search(text):
        return _READING_FORMAT_ISSUE
    voltages, currents = [], []
    for number, unit, previous in _readings(text):
        if unit not in {"V", "mA", "A"} or not _DECIMAL.fullmatch(number) or _is_split_thousands(number, previous):
            return _READING_FORMAT_ISSUE
        value = float(number)
        if unit == "V":
            voltages.append(value)
        else:
            currents.append(value / 1000 if unit == "mA" else value)
    if not voltages or not currents:
        return "measurement must state voltage and current"
    exceeded = []
    if max(voltages) > max_voltage_v:
        exceeded.append(f"{max_voltage_v:g} V voltage limit exceeded")
    if max(currents) > max_current_a:
        exceeded.append(f"{max_current_a:g} A current limit exceeded")
    return "; ".join(exceeded) or None


def _ohms(value: object) -> Fraction | None:
    match = _RESISTANCE.fullmatch("".join(str(value).split()))
    return Fraction(match[1]) * _OHM_PREFIX[match[2]] if match else None


def _connections(components: list[dict], net: str) -> list[tuple[str, str]]:
    return [
        (str(component.get("ref", "")), str(pin))
        for component in components
        for pin, connected in component.get("pins", {}).items()
        if connected == net
    ]


ENGINEERING_REVIEW_ID = "engineering-review"


def engineering_review_valid(design: dict) -> bool:
    """A resolved decision with a non-empty source records the engineering review."""
    return any(
        entry.get("id") == ENGINEERING_REVIEW_ID
        and entry.get("category") == "decision"
        and entry.get("status") == "resolved"
        and str(entry.get("source") or "").strip()
        for entry in design.get("evidence", [])
    )


def _listed(value: object) -> list:
    return value if isinstance(value, list) else []


def _evidence_rows(rules: object) -> list[dict]:
    """The evidence rules with an ID. A design that another release stored can hold rows this one cannot read."""
    rows = _listed(rules.get("evidence")) if isinstance(rules, dict) else []
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)]


def _section(rules: object, key: str) -> dict:
    value = rules.get(key) if isinstance(rules, dict) else None
    return value if isinstance(value, dict) else {}


def _model_evidence(design: dict) -> list[dict]:
    """The evidence rules of the circuit model the design matches; none for other designs."""
    from .cli import example
    from .lab import circuit_model

    try:
        model = circuit_model(design)
    except (AttributeError, KeyError, TypeError, ValueError):
        return []
    return _evidence_rows(example(model.example).get("rules")) if model is not None else []


def evidence_rules(design: dict) -> list[dict]:
    """The evidence rules in force: the design's own, and its circuit model's. Both apply."""
    return [*_evidence_rows(design.get("rules")), *_model_evidence(design)]


def _measurement_only(rules: list[dict]) -> list[str]:
    return sorted({rule["id"] for rule in rules if rule.get("categories") == ["measurement"]})


def measurement_only_ids(design: dict) -> list[str]:
    """Evidence IDs that only a measurement on the built board resolves."""
    return _measurement_only(evidence_rules(design))


def reopened_ids(design: dict) -> set[str]:
    """Evidence IDs that a change to the design reopens: every rule in force except measurement-only ones."""
    return {rule["id"] for rule in evidence_rules(design) if rule.get("categories") != ["measurement"]}


def _text(value: object) -> str:
    return "".join(str(value).split()).casefold()


def _same_value(actual: object, expected: str) -> bool:
    resistances = _ohms(actual), _ohms(expected)
    if None in resistances:
        return _text(actual) == _text(expected)
    return resistances[0] == resistances[1]


def _join(items: list[str]) -> str:
    if not items:
        return "nothing"
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def _component(components: list[dict], ref: str) -> dict | None:
    return next((component for component in components if component.get("ref") == ref), None)


def _wiring_findings(components: list[dict], rules: object) -> list[dict]:
    findings = []

    def wiring(message: str, ref: str | None = None) -> None:
        finding = {"severity": "error", "code": "wiring_rule", "message": message}
        if ref is not None:
            finding["ref"] = ref
        findings.append(finding)

    for net, pads in _section(rules, "nets").items():
        expected = sorted(set(_listed(pads)))
        actual = sorted(f"{ref}.{pin}" for ref, pin in _connections(components, net))
        if not expected and actual:
            wiring(f"{net} must stay unused; it connects {_join(actual)}.")
        elif expected and actual != expected:
            wiring(f"{net} must connect exactly {_join(expected)}; it connects {_join(actual)}.")
    for pad, net in _section(rules, "pads").items():
        ref, _, pin = pad.partition(".")
        component = _component(components, ref)
        if component is None:
            if net:
                wiring(f"{ref} is missing.", ref)
            continue
        actual = component.get("pins", {}).get(pin) or ""
        if actual == net:
            continue
        if not net:
            wiring(f"{pad} must be unconnected; it is on {actual}.", ref)
        else:
            where = f"on {actual}" if actual else "unconnected"
            wiring(f"{pad} must be on {net}; it is {where}.", ref)
    for ref, value in _section(rules, "values").items():
        component = _component(components, ref)
        if component is None:
            wiring(f"{ref} is missing.", ref)
        elif not _same_value(component.get("value"), value):
            wiring(f"{ref} must be {value}; it is {component.get('value')}.", ref)
    return findings


def _physical_findings(evidence_items: list[dict], identifiers: list[str]) -> list[dict]:
    return [
        {
            "severity": "error", "code": "physical_only_evidence", "ref": identifier,
            "message": f"{identifier} can be resolved only by a measurement on the built board; "
                       "simulation, emulation, calculation and decisions do not resolve it.",
        }
        for identifier in identifiers
        for entry in evidence_items
        if entry.get("id") == identifier and entry.get("status") == "resolved"
        and entry.get("category") != "measurement"
    ]


def _assumption_findings(evidence_items: list[dict], rules: list[dict]) -> list[str]:
    pending, issues = [], []
    for rule in rules:
        identifier, categories = rule["id"], _listed(rule.get("categories"))
        settled = [entry for entry in evidence_items if entry.get("id") == identifier and entry.get("status") == "resolved"]
        resolved = next((
            entry for entry in settled
            if entry.get("category") in categories
            and isinstance(entry.get("source"), str) and entry["source"].strip()
        ), None)
        if resolved is None:
            # An error already names an entry that only a measurement may resolve.
            if rule.get("required", True) or (settled and categories != ["measurement"]):
                pending.append(f"{rule.get('about')} ({identifier})")
        elif rule.get("max_voltage_v") is not None:
            issue = _measurement_issue(str(resolved.get("text") or ""), rule["max_voltage_v"], rule["max_current_a"])
            if issue:
                issues.append(f"{rule.get('about')} ({identifier}): {issue}")
    return list(dict.fromkeys([*pending, *issues]))


def _profile_available(design: dict, has_model_rules: bool) -> bool:
    if design.get("simulation_spec") is not None:
        # The general spec is qualified by its gate, which separately requires operator policy.
        return engineering_review_valid(design)
    from .engine import SimulationTarget
    from .lab import _profile
    from .lab_spice import validate_network

    try:
        target = SimulationTarget.model_validate(design.get("simulation")).model_dump()
        profile, _, _ = _profile(design)
        validate_network(design, {**target, "mode": "tran"})
        if profile == "passive" and engineering_review_valid(design):
            return True
    except (ValueError, TypeError, KeyError):
        pass
    return has_model_rules


def validate(design: dict) -> list[dict]:
    """Check the design's own rules and the rules of its circuit model, without asserting load safety."""
    components = _listed(design.get("components"))
    evidence_items = _listed(design.get("evidence"))
    model_rules = _model_evidence(design)
    rules = [*_evidence_rows(design.get("rules")), *model_rules]
    findings = _wiring_findings(components, design.get("rules"))
    findings.extend(_physical_findings(evidence_items, _measurement_only(rules)))
    unverified = _assumption_findings(evidence_items, rules)
    if unverified:
        findings.append({
            "severity": "warning", "code": "unverified_assumptions",
            "message": f"Unverified assumptions: {', '.join(unverified)}; connectivity alone does not establish safety.",
        })
    if not _profile_available(design, bool(model_rules)):
        findings.append({"severity": "warning", "code": "no_validation_profile",
                         "message": "No engineering validation profile is available for this design."})
    return findings
