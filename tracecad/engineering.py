"""Checks the rules a design states for itself, and the evidence those rules require."""

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction

from .sim.parity import UNLISTED_PADS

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
PIN_REVIEW_ID = "pin-review"
RELEASE_COVERAGE_REVIEW_ID = "release-coverage"
OVERHANG_PREFIX = "overhang-"
FOOTPRINT_PREFIX = "footprint-"
ASSEMBLY_MASK_PREFIX = "assembly-mask-"
ASSEMBLY_HOLES_PREFIX = "assembly-holes-"
ASSEMBLY_EXPORT_PREFIX = "assembly-export-"
REVIEW_CODES = frozenset({"wiring_rule", "physical_only_evidence", "unverified_assumptions", "no_validation_profile"})


def settled_by(finding: dict) -> str | None:
    """Return the record that can accept a warning, if any."""
    if finding.get("severity") != "warning":
        return None
    if finding.get("code") in ("generic_symbols", UNLISTED_PADS, "pin_driver_uncertain"):
        return PIN_REVIEW_ID
    if finding.get("code") == "release_coverage":
        return RELEASE_COVERAGE_REVIEW_ID
    ref = finding.get("ref")
    assembly_prefix = {
        "mask_web_narrow": ASSEMBLY_MASK_PREFIX,
        "thermal_holes_under_paste": ASSEMBLY_HOLES_PREFIX,
        "assembly_export_mismatch": ASSEMBLY_EXPORT_PREFIX,
    }.get(finding.get("code"))
    if assembly_prefix:
        return assembly_prefix + (ref.strip().lower() if isinstance(ref, str) and ref.strip() else "board")
    if finding.get("code") == "courtyard_overhang" and isinstance(ref, str) and ref.strip():
        return OVERHANG_PREFIX + ref.strip().lower()
    return None


def accepted_records(design: dict) -> set[str]:
    """Return the sourced records that can accept findings."""
    return {
        entry.get("id") for entry in design.get("evidence", [])
        if entry.get("status") == "resolved"
        and isinstance(entry.get("source"), str) and entry["source"].strip()
        and (not (str(entry.get("id", "")).startswith((OVERHANG_PREFIX, ASSEMBLY_MASK_PREFIX,
                                                        ASSEMBLY_HOLES_PREFIX, ASSEMBLY_EXPORT_PREFIX))
                  or entry.get("id") == RELEASE_COVERAGE_REVIEW_ID)
             or (entry.get("category") == "decision" and isinstance(entry.get("text"), str) and entry["text"].strip()))
    }


def accepts(finding: dict, records: set[str]) -> bool:
    """Tell whether an accepted record settles this finding."""
    identifier = settled_by(finding)
    return identifier is not None and identifier in records


@dataclass(frozen=True)
class BuiltInReview:
    """Describe a built-in review and its accepted categories."""
    about: str
    categories: tuple[str, ...] | None


def built_in_review(identifier: str) -> BuiltInReview | None:
    """Describe the built-in review for this record, if any."""
    if identifier == ENGINEERING_REVIEW_ID:
        return BuiltInReview("Independent engineering review", ("decision",))
    if identifier == PIN_REVIEW_ID:
        return BuiltInReview("Pin types and package mappings", None)
    if identifier == RELEASE_COVERAGE_REVIEW_ID:
        return BuiltInReview("Release simulation coverage changed", ("decision",))
    for prefix, label in (
        (ASSEMBLY_MASK_PREFIX, "Solder mask web confirmation"),
        (ASSEMBLY_HOLES_PREFIX, "Plated footprint holes beneath solder paste"),
        (ASSEMBLY_EXPORT_PREFIX, "Assembly export verification"),
    ):
        if identifier.startswith(prefix) and identifier[len(prefix):]:
            return BuiltInReview(label, ("decision",))
    if identifier.startswith(FOOTPRINT_PREFIX) and identifier[len(FOOTPRINT_PREFIX):]:
        return BuiltInReview(f"Project footprint {identifier[len(FOOTPRINT_PREFIX):]} against its maker's drawing",
                             ("decision",))
    if identifier.startswith(OVERHANG_PREFIX) and identifier[len(OVERHANG_PREFIX):]:
        return BuiltInReview(f"{identifier[len(OVERHANG_PREFIX):].upper()} crosses the board edge", ("decision",))
    return None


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
    if not isinstance(design, dict) or "components" not in design:
        return []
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


def keep_model_rules(design: dict, previous: object) -> dict:
    """Keep model rules a changed circuit would silently lose, merging stricter rules in the own rule's place."""
    from pydantic import ValidationError

    inherited = _model_evidence(previous)
    still = {rule["id"] for rule in _model_evidence(design)}
    lost = {rule["id"]: rule for rule in inherited if rule["id"] not in still}
    if not lost or not isinstance(design, dict):
        return design
    rules = design.get("rules")
    if rules is not None and not isinstance(rules, dict):
        return design
    rules = dict(rules or {})
    rows = rules.get("evidence", [])
    if not isinstance(rows, list):
        return design
    result = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] not in lost:
            result.append(row)
            continue
        inherited_rule = lost.pop(row["id"])
        from .engine import EvidenceRule

        try:
            own_rule = EvidenceRule.model_validate(row)
        except ValidationError:
            result.append(row)
            continue
        categories = own_rule.categories
        allowed = inherited_rule["categories"]
        common = [category for category in categories if category in allowed]
        categories = common or (["measurement"] if ["measurement"] in (categories, allowed) else allowed)
        merged = {**row, "categories": categories, "required": row.get("required", True) or inherited_rule.get("required", True)}
        for key in ("max_voltage_v", "max_current_a"):
            merged.pop(key, None)
            if categories == ["measurement"]:
                values = [value for value in (row.get(key), inherited_rule.get(key)) if isinstance(value, (int, float))]
                if values:
                    merged[key] = min(values)
        result.append(merged)
    rules["evidence"] = [*result, *lost.values()]
    return {**design, "rules": rules}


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
            "severity": "error", "code": "physical_only_evidence", "evidence": identifier,
            "message": f"{identifier} can be resolved only by a measurement on the built board; "
                       "simulation, emulation, calculation and decisions do not resolve it.",
        }
        for identifier in identifiers
        for entry in evidence_items
        if entry.get("id") == identifier and entry.get("status") == "resolved"
        and entry.get("category") != "measurement"
    ]


PROJECT_RULE = "project_rule"
CIRCUIT_MODEL_RULE = "circuit_model"


@dataclass(frozen=True)
class RuleState:
    """Describe whether a rule's record satisfies it."""
    id: str
    about: str
    categories: tuple[str, ...]
    required: bool
    max_voltage_v: float | None
    max_current_a: float | None
    is_unverified: bool
    refusal: str | None
    _breaks_limits: bool
    origin: str = PROJECT_RULE


def category_refusal(categories: Sequence[str]) -> str:
    """Name the only categories that resolve a record, as a fragment without a period."""
    if not categories:
        return "no category resolves it"
    *others, last = [f"a {category}" for category in categories]
    return f"only {', '.join(others)} or {last} resolves it" if others else f"only {last} resolves it"


def _rule_states(evidence_items: list[dict], rules: list[dict]) -> list[RuleState]:
    states = []
    for rule in rules:
        identifier, categories = rule["id"], _listed(rule.get("categories"))
        settled = [entry for entry in evidence_items if entry.get("id") == identifier and entry.get("status") == "resolved"]
        resolved = next((
            entry for entry in settled
            if entry.get("category") in categories
            and isinstance(entry.get("source"), str) and entry["source"].strip()
        ), None)
        refusal = None
        breaks_limits = False
        if settled and resolved is None:
            if any(entry.get("category") in categories for entry in settled):
                refusal = "a source is required"
            else:
                refusal = category_refusal(categories)
        elif resolved is not None and rule.get("max_voltage_v") is not None:
            refusal = _measurement_issue(str(resolved.get("text") or ""), rule["max_voltage_v"], rule["max_current_a"])
            breaks_limits = refusal is not None
        # An error already names an entry that only a measurement may resolve.
        unverified = ((resolved is None and (rule.get("required", True) or (settled and categories != ["measurement"])))
                      or (resolved is not None and refusal is not None))
        states.append(RuleState(
            id=identifier, about=rule.get("about"), categories=tuple(categories), required=rule.get("required", True),
            max_voltage_v=rule.get("max_voltage_v"), max_current_a=rule.get("max_current_a"),
            is_unverified=bool(unverified), refusal=refusal, _breaks_limits=breaks_limits,
        ))
    return states


def rule_states(design: dict) -> list[RuleState]:
    """Return each own and model evidence rule's current state, tagged with where the rule comes from."""
    evidence = _listed(design.get("evidence"))
    own = _rule_states(evidence, _evidence_rows(design.get("rules")))
    model = _rule_states(evidence, _model_evidence(design))
    return [*own, *(replace(state, origin=CIRCUIT_MODEL_RULE) for state in model)]


def explaining_records(finding: dict, rules: Sequence[RuleState]) -> list[str]:
    """The records that explain a finding, or none if only the design can settle it."""
    if finding.get("evidence"):
        return [finding["evidence"]]
    settled = settled_by(finding)
    if settled:
        return [settled]
    if finding.get("code") == "unverified_assumptions":
        return list(dict.fromkeys(rule.id for rule in rules if rule.is_unverified))
    return []


def record_title(identifier: str, rules: Sequence[RuleState], required: Sequence[dict] = ()) -> str:
    """What a record is about: the words of its rule, of the package, of a built-in review, or its ID."""
    builtin = built_in_review(identifier)
    title = (next((rule.about for rule in rules if rule.id == identifier), None)
             or next((row["about"] for row in required if row.get("id") == identifier and row.get("about")), None)
             or (builtin.about if builtin else identifier.replace("-", " ")))
    return title[0].upper() + title[1:] if title else identifier


def is_review_finding(finding: dict) -> bool:
    """Whether engine.review_findings derives this finding from the design alone."""
    code = str(finding.get("code", ""))
    return code in REVIEW_CODES or code.startswith("open_")


def _release_benches(design: dict | None) -> dict[str, dict]:
    spec = (design or {}).get("simulation_spec") or {}
    return {bench["id"]: bench for bench in spec.get("testbenches", [])
            if bench.get("purpose", "release") == "release"}


def _corners(bench: dict) -> dict[str, dict]:
    return {corner["id"]: {key: value for key, value in corner.items() if value not in (None, {}, [])}
            for corner in (bench.get("corners") or [{"id": "nominal"}])}


def _shared_simulation_inputs(spec: dict) -> dict:
    return {key: value for key, value in spec.items()
            if key not in ("version", "testbenches", "requirements", "studies", "stress_limits") and value not in (None, {}, [])}


def _canonical_bench(bench: dict) -> dict:
    result = {key: value for key, value in bench.items() if key not in ("purpose", "corners")}
    result["corners"] = list(_corners(bench).values())
    for key in ("corners", "assertions", "sources", "loads", "probes", "pads"):
        if key in result:
            result[key] = sorted(result[key] or [], key=lambda row: (row.get("id") or "", json.dumps(row, sort_keys=True)))
    return result


def release_coverage_fingerprint(design: dict) -> str:
    """Fingerprint the canonical release simulation coverage."""
    spec = design.get("simulation_spec")
    projection = {}
    if spec is not None:
        projection = {"shared": _shared_simulation_inputs(spec),
                      "testbenches": [_canonical_bench(bench) for _, bench in sorted(_release_benches(design).items())],
                      "requirements": spec.get("requirements") or {}}
    return hashlib.sha256(json.dumps(projection, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _assertion_weakened(before: dict, after: dict) -> bool:
    bounds = {"minimum", "maximum"}
    if {k: v for k, v in before.items() if k not in bounds} != {
        k: v for k, v in after.items() if k not in bounds
    }:
        return True
    return ((before.get("minimum") is not None
             and (after.get("minimum") is None or after["minimum"] < before["minimum"]))
            or (before.get("maximum") is not None
                and (after.get("maximum") is None or after["maximum"] > before["maximum"])))


def reduced_release_coverage(before: dict | None, after: dict | None) -> list[str]:
    """Name release benches and requirements whose coverage was reduced."""
    old_benches, new_benches = _release_benches(before), _release_benches(after)
    old_spec = (before or {}).get("simulation_spec") or {}
    new_spec = (after or {}).get("simulation_spec") or {}
    affected = []
    shared_changed = bool(old_spec) and _shared_simulation_inputs(old_spec) != _shared_simulation_inputs(new_spec)
    if shared_changed and not old_benches:
        affected.append("simulation_spec")
    for identifier, old in sorted(old_benches.items()):
        new = new_benches.get(identifier)
        if new is None:
            affected.append(identifier)
            continue
        old_corners, new_corners = _corners(old), _corners(new)
        ignored = {"id", "purpose", "corners", "assertions", "probes"}
        old_inputs = _canonical_bench({k: v for k, v in old.items() if k not in ignored})
        new_inputs = _canonical_bench({k: v for k, v in new.items() if k not in ignored})
        old_assertions = {row["id"]: row for row in old.get("assertions", [])}
        new_assertions = {row["id"]: row for row in new.get("assertions", [])}
        old_probes = {row["id"]: row for row in old.get("probes", [])}
        new_probes = {row["id"]: row for row in new.get("probes", [])}
        if (shared_changed or old_inputs != new_inputs
                or any(new_corners.get(key) != value for key, value in old_corners.items())
                or any(new_probes.get(key) != value for key, value in old_probes.items())
                or any(key not in new_assertions or _assertion_weakened(value, new_assertions[key])
                       for key, value in old_assertions.items())):
            affected.append(identifier)
        old_links = {row.get("requirement") for row in old_assertions.values()} - {None}
        new_links = {row.get("requirement") for row in new_assertions.values()} - {None}
        affected.extend(sorted(old_links - new_links))
    affected.extend(sorted(set(old_spec.get("requirements") or {}) - set(new_spec.get("requirements") or {})))
    return list(dict.fromkeys(affected))


def release_coverage_finding(benches: list[str]) -> dict:
    """Describe a reviewable reduction in release coverage."""
    return {"severity": "warning", "code": "release_coverage",
            "message": f"Release coverage changed: {', '.join(benches)}.", "benches": list(benches)}


def relaxed_rules(before: dict, after: dict) -> list[str]:
    """Name rules no longer enforced at their previous strength."""
    later: dict[str, list[RuleState]] = {}
    for state in rule_states(after):
        later.setdefault(state.id, []).append(state)
    relaxed = []
    for previous in rule_states(before):
        current = later.get(previous.id, [])
        if not current:
            relaxed.append(previous.id)
            continue
        categories = set(current[0].categories).intersection(*(set(rule.categories) for rule in current[1:]))
        weaker = not categories.issubset(previous.categories) or (
            previous.required and not any(rule.required for rule in current)
        )
        for field in ("max_voltage_v", "max_current_a"):
            limit = getattr(previous, field)
            limits = [getattr(rule, field) for rule in current if getattr(rule, field) is not None]
            if limit is not None and (not limits or min(limits) > limit):
                weaker = True
        if weaker:
            relaxed.append(previous.id)
    return list(dict.fromkeys(relaxed))


def _assumption_findings(evidence_items: list[dict], rules: list[dict]) -> list[str]:
    pending, issues = [], []
    for state in _rule_states(evidence_items, rules):
        if not state.is_unverified:
            continue
        label = f"{state.about} ({state.id})"
        if state._breaks_limits:
            issues.append(f"{label}: {state.refusal}")
        else:
            pending.append(label)
    return list(dict.fromkeys([*pending, *issues]))


def _applicable_profile(design: dict) -> str | None:
    if design.get("simulation_spec") is not None:
        # The general spec is qualified by its gate, which separately requires operator policy.
        return "general"
    from .engine import SimulationTarget
    from .lab import _profile
    from .lab_spice import validate_network

    try:
        target = SimulationTarget.model_validate(design.get("simulation")).model_dump()
        profile, _, _ = _profile(design)
        validate_network(design, {**target, "mode": "tran"})
        if profile == "passive":
            return "passive"
    except (ValueError, TypeError, KeyError):
        pass
    return None


def validate(design: dict) -> list[dict]:
    """Check the design's own rules and the rules of its circuit model, without asserting load safety."""
    from .pin_roles import validate_pin_roles

    components = _listed(design.get("components"))
    evidence_items = _listed(design.get("evidence"))
    model_rules = _model_evidence(design)
    rules = [*_evidence_rows(design.get("rules")), *model_rules]
    findings = _wiring_findings(components, design.get("rules"))
    findings.extend(validate_pin_roles(design))
    findings.extend({"severity": "warning", "code": "failed_measurement", "evidence": entry["id"],
                     "message": f"{entry['id']}: the recorded measurement failed."}
                    for entry in evidence_items if entry.get("category") == "measurement"
                    and entry.get("status") == "resolved" and entry.get("result") == "fail")
    definitions = design.get("project_footprints") or {}
    used = {part.get("footprint", "").removeprefix("Project:") for part in components
            if isinstance(part.get("footprint"), str) and part["footprint"].startswith("Project:")}
    for name in sorted(used):
        identifier = FOOTPRINT_PREFIX + name
        definition = definitions.get(name) or {}
        sourced = isinstance(definition.get("source"), str) and bool(definition["source"].strip())
        reviewed = any(entry.get("id") == identifier and entry.get("status") == "resolved"
                       and entry.get("category") == "decision"
                       and isinstance(entry.get("source"), str) and entry["source"].strip()
                       and isinstance(entry.get("text"), str) and entry["text"].strip()
                       for entry in evidence_items)
        if not sourced or not reviewed:
            findings.append({"severity": "warning", "code": "footprint_review", "evidence": identifier,
                             "message": f"Project footprint {name} requires its source and a sourced review "
                                        "against the maker's drawing."})
    findings.extend(_physical_findings(evidence_items, _measurement_only(rules)))
    unverified = _assumption_findings(evidence_items, rules)
    if unverified:
        finding = {
            "severity": "warning", "code": "unverified_assumptions",
            "message": f"Unverified assumptions: {', '.join(unverified)}; connectivity alone does not establish safety.",
        }
        if any((entry.get("disposition") or {}).get("needs") == "built-board" for entry in evidence_items):
            finding["evidence_ids"] = list(dict.fromkeys(
                state.id for state in _rule_states(evidence_items, rules) if state.is_unverified
            ))
        findings.append(finding)
    profile = _applicable_profile(design)
    reviewed = engineering_review_valid(design) if profile else False
    available = reviewed if profile == "general" else (profile == "passive" and reviewed) or bool(model_rules)
    if not available:
        finding = {"severity": "warning", "code": "no_validation_profile",
                   "message": "No engineering validation profile is available for this design."}
        if profile and not reviewed:
            finding["message"] = (f"The {profile} simulation profile applies, but no resolved engineering-review "
                                  "decision with a source exists.")
            finding["evidence"] = ENGINEERING_REVIEW_ID
        findings.append(finding)
    return findings
