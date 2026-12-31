import hashlib
import json

import anyio
import pytest
from pydantic import ValidationError

from tracecad.cli import example
from tracecad.engine import Design, review_findings
from tracecad.engineering import _measurement_issue, evidence_rules, validate
from tracecad.mcp_server import create_server
from tracecad.store import Store

PHYSICAL_IDS = ["contacts", "slow-power-down", "startup", "stuck-contact", "supply"]
GARAGE_OPEN_WARNING = "Unverified assumptions: external load voltage/current versus PhotoMOS output ratings (contacts); connectivity alone does not establish safety."


def garage():
    return example("garage-controller")


def messages(design, code):
    return [finding["message"] for finding in validate(design) if finding["code"] == code]


def unverified(design):
    return next((f["message"] for f in validate(design) if f["code"] == "unverified_assumptions"), "")


def physical_findings(design):
    return [finding for finding in validate(design) if finding["code"] == "physical_only_evidence"]


def test_example_states_its_rules_and_only_the_contacts_warning_remains():
    design = garage()
    assert [rule["id"] for rule in design["rules"]["evidence"]] == [
        "contacts", "led-drive", "component-values", "isolation",
        "startup", "stuck-contact", "supply", "slow-power-down",
    ]
    assert validate(design) == [{"severity": "warning", "code": "unverified_assumptions", "message": GARAGE_OPEN_WARNING}]


def test_the_rules_in_force_are_the_design_own_and_its_circuit_models():
    design = garage()
    assert [rule["id"] for rule in evidence_rules(design)] == [
        rule["id"] for rule in design["rules"]["evidence"]] * 2


def test_lost_model_rules_are_kept_and_merged():
    from tracecad.engineering import keep_model_rules

    previous = garage()
    design = garage()
    design.pop("rules")
    design["components"].append({**design["components"][0], "ref": "R999"})
    result = keep_model_rules(design, previous)
    assert len(result["rules"]["evidence"]) == 8
    contacts = next(row for row in result["rules"]["evidence"] if row["id"] == "contacts")
    assert contacts["categories"] == ["measurement"]
    assert (contacts["max_voltage_v"], contacts["max_current_a"]) == (48, 0.5)
    Design.model_validate(result)
    design["rules"] = {"evidence": [contacts]}
    merged = keep_model_rules(design, previous)["rules"]["evidence"][0]
    assert Design.model_validate({**design, "rules": {"evidence": [merged]}}).rules.evidence[0] == (
        Design.model_validate({**design, "rules": {"evidence": [contacts]}}).rules.evidence[0]
    )
    assert keep_model_rules(previous, previous) is previous
    assert keep_model_rules({}, {}) == {}
    for invalid in (None, [], {}, {"rules": []}, {"rules": {"evidence": [None, {"id": "contacts", "categories": None}]}}):
        keep_model_rules(invalid, previous)


def _merge_model_rule(identifier, **changes):
    from tracecad.engineering import keep_model_rules

    previous = garage()
    design = garage()
    rule = next(row for row in design["rules"]["evidence"] if row["id"] == identifier)
    rule.update(changes)
    design["rules"]["evidence"] = [rule]
    design["components"].append({**design["components"][0], "ref": "R999"})
    return keep_model_rules(design, previous)["rules"]["evidence"][0]


@pytest.mark.parametrize(("voltage", "current", "expected"), [(1000, 2, (48, 0.5)), (24, 0.1, (24, 0.1))])
def test_the_stricter_measurement_limits_survive_a_model_change(voltage, current, expected):
    row = _merge_model_rule("contacts", max_voltage_v=voltage, max_current_a=current, required=False)
    assert (row["max_voltage_v"], row["max_current_a"]) == expected
    assert row["required"] is True


def test_a_measurement_only_own_rule_stays_measurement_only_without_common_categories():
    row = _merge_model_rule("isolation", categories=["measurement"])
    assert row["categories"] == ["measurement"]


def test_a_measurement_only_model_rule_survives_a_decision_only_own_rule():
    row = _merge_model_rule("contacts", categories=["decision"], max_voltage_v=None, max_current_a=None)
    assert row["categories"] == ["measurement"]
    assert (row["max_voltage_v"], row["max_current_a"]) == (48, 0.5)


def test_rules_with_common_categories_keep_only_the_intersection():
    row = _merge_model_rule("led-drive", categories=["datasheet", "decision"])
    assert row["categories"] == ["datasheet"]


@pytest.mark.parametrize("changes", [{"categories": []}, {"max_voltage_v": "48"}])
def test_malformed_own_rules_are_not_repaired_by_the_model(changes):
    row = _merge_model_rule("contacts", **changes)
    for key, value in changes.items():
        assert row[key] == value
    from tracecad.engine import EvidenceRule
    with pytest.raises(ValidationError):
        EvidenceRule.model_validate(row)


def test_lost_model_rules_fit_after_128_own_rules(tmp_path):
    design = garage()
    design["rules"] = {"evidence": [
        {"id": f"own-{number}", "about": "Check", "categories": ["decision"]} for number in range(128)
    ]}
    store = Store(tmp_path)
    original = store.save(design, None)
    changed = original["design"]
    changed["components"].append({**changed["components"][0], "ref": "R999"})
    saved = store.save(changed, original["revision"])
    assert len(saved["design"]["rules"]["evidence"]) > 128


def test_open_findings_identify_their_records():
    entries = [{"id": identifier, "category": "task", "text": "Same", "status": "open"}
               for identifier in ("one", "two")]
    findings = review_findings({"evidence": entries})
    assert [finding["evidence"] for finding in findings if finding["code"] == "open_task"] == ["one", "two"]


def test_an_unsupported_design_with_null_evidence_has_no_validation_profile():
    assert [finding["code"] for finding in validate({"evidence": None})] == ["no_validation_profile"]


def test_rule_states_report_refusal_and_measurement_limits():
    from tracecad.engineering import rule_states

    design = garage()
    design["evidence"] = [{"id": "contacts", "category": "decision", "status": "resolved",
                           "source": "memo", "text": "reviewed"}]
    contact = next(state for state in rule_states(design) if state.id == "contacts")
    assert contact.refusal == "only a measurement resolves it"
    assert contact.is_unverified
    assert not contact._breaks_limits
    design["evidence"][0].update(category="measurement", text="49 V 0.1 A")
    contact = next(state for state in rule_states(design) if state.id == "contacts")
    assert contact.refusal == "48 V voltage limit exceeded"
    assert contact._breaks_limits
    design["evidence"][0]["source"] = ""
    assert next(state for state in rule_states(design) if state.id == "contacts").refusal == "a source is required"


@pytest.mark.parametrize(("change", "expected"), [
    (lambda d: _part(d, "K2").__setitem__("pins", {**_part(d, "K2")["pins"], "4": "DOOR_A"}),
     "DOOR_A must connect exactly J2.1 and K1.3; it connects J2.1, K1.3 and K2.4."),
    (lambda d: _part(d, "R2").__setitem__("pins", {"1": "GPIO26", "2": "LIGHT_LED"}),
     "GPIO26 must stay unused; it connects R2.1."),
    (lambda d: d["components"].append({"ref": "U9", "value": "x", "footprint": "Package_DIP:DIP-8_W7.62mm",
                                       "x": 1, "y": 1, "pins": {"1": "GPIO26"}}),
     "GPIO26 must stay unused; it connects U9.1."),
    (lambda d: d["components"].append({"ref": "U9", "value": "x", "footprint": "Package_DIP:DIP-8_W7.62mm",
                                       "x": 1, "y": 1, "pins": {"1": "DOOR_A"}}),
     "DOOR_A must connect exactly J2.1 and K1.3; it connects J2.1, K1.3 and U9.1."),
    (lambda d: _part(d, "R4").__setitem__("value", "100k"), "R4 must be 10k; it is 100k."),
    (lambda d: d["components"].remove(_part(d, "K1")), "K1 is missing."),
    (lambda d: _part(d, "U1")["pins"].__setitem__("14", "3V3"), "U1.14 must be unconnected; it is on 3V3."),
    (lambda d: _part(d, "K3")["pins"].__setitem__("2", "NOT_GND"), "K3.2 must be on GND; it is on NOT_GND."),
])
def test_wrong_wiring_is_an_error_with_the_rule_message(change, expected):
    design = garage()
    change(design)
    errors = [f for f in validate(design) if f["severity"] == "error" and f["code"] == "wiring_rule"]
    assert expected in [f["message"] for f in errors]


def _part(design, ref):
    return next(part for part in design["components"] if part["ref"] == ref)


def test_resistor_and_value_aliases_are_accepted():
    design = garage()
    _part(design, "R1")["value"] = "220ohm"
    _part(design, "R2")["value"] = "220"
    _part(design, "K1")["value"] = " aqy212s "
    assert messages(design, "wiring_rule") == []


@pytest.mark.parametrize(("actual", "required", "same"), [
    ("220\u03a9", "220", True), ("0.22k\u03a9", "220", True), ("4.7 kohm", "4700", True), ("1M", "1000k", True),
    ("10m", "10M", False), ("10m\u03a9", "0.01", True), ("1" * 40 + "0", "1" * 40 + "1", False),
    ("4.7k", "4.70k", True), ("47k", "4.7k", False), ("aqy212s", "AQY212S", True), ("100nF", "100n", False),
])
def test_resistances_compare_as_numbers_and_other_values_as_text(actual, required, same):
    design = {"components": [{"ref": "R1", "value": actual, "pins": {}}], "rules": {"values": {"R1": required}}}
    assert (messages(design, "wiring_rule") == []) is same


def test_one_wrong_channel_names_only_its_own_rule():
    design = garage()
    _part(design, "R6")["pins"]["2"] = "NOT_GND"
    assert messages(design, "wiring_rule") == ["R6.2 must be on GND; it is on NOT_GND."]


def test_a_copy_of_the_garage_circuit_under_another_name_keeps_its_contacts_rule():
    design = garage()
    design["name"] = "copy-board"
    design["rules"] = {"nets": {"UNUSED": []}}
    assert "(contacts)" in unverified(design)
    design["evidence"] = [{"id": "contacts", "category": "measurement", "status": "resolved",
                           "source": "panel", "text": "230 V, 0.2 A"}]
    assert "48 V voltage limit exceeded" in unverified(design)


def test_an_old_garage_project_without_rules_keeps_its_contacts_rule():
    design = garage()
    del design["rules"]
    assert unverified(design).startswith("Unverified assumptions: external load voltage/current versus PhotoMOS")
    design["evidence"] = [{"id": "contacts", "category": "measurement", "status": "resolved",
                           "source": "panel", "text": "230 V, 0.2 A"}]
    assert "48 V voltage limit exceeded" in unverified(design)


def test_a_general_simulation_does_not_lift_the_rules_of_the_circuits_model():
    design = garage()
    del design["rules"]
    design["simulation_spec"] = {"benches": []}
    design["evidence"] = [
        {"id": "engineering-review", "category": "decision", "status": "resolved", "source": "review", "text": "Done"},
        {"id": "contacts", "category": "decision", "status": "resolved", "source": "panel", "text": "Looks fine"},
    ]
    assert [finding["evidence"] for finding in physical_findings(design)] == ["contacts"]
    assert "(contacts)" in unverified(design)


def test_own_contacts_limit_raised_to_1000_volts_does_not_lift_the_garage_limit():
    design = garage()
    contacts = next(rule for rule in design["rules"]["evidence"] if rule["id"] == "contacts")
    contacts.update(max_voltage_v=1000)
    design["evidence"] = [{"id": "contacts", "category": "measurement", "status": "resolved",
                           "source": "panel", "text": "230 V, 0.2 A"}]
    assert unverified(design).endswith("(contacts): 48 V voltage limit exceeded; connectivity alone does not establish safety.")


@pytest.mark.parametrize("identifier", PHYSICAL_IDS)
@pytest.mark.parametrize(("category", "status", "error"), [
    ("calculation", "resolved", True),
    ("measurement", "resolved", False),
    ("calculation", "open", False),
])
def test_physical_only_evidence(identifier, category, status, error):
    design = garage()
    design["evidence"] = [{"id": identifier, "category": category, "status": status,
                           "source": "test record"}]
    expected = [{
        "severity": "error", "code": "physical_only_evidence", "evidence": identifier,
        "message": f"{identifier} can be resolved only by a measurement on the built board; "
                   "simulation, emulation, calculation and decisions do not resolve it.",
    }] if error else []
    assert physical_findings(design) == expected


@pytest.mark.parametrize("category", ["task", "requirement", "decision", "question", "datasheet"])
def test_other_nonmeasurement_categories_are_rejected(category):
    design = garage()
    design["evidence"] = [{"id": "startup", "category": category, "status": "resolved"}]
    assert [item["evidence"] for item in physical_findings(design)] == ["startup"]


def test_a_design_without_rules_is_not_restricted():
    design = {"name": "other", "components": [], "evidence": [
        {"id": "startup", "category": "calculation", "status": "resolved", "source": "x"}]}
    assert physical_findings(design) == []
    assert [f["code"] for f in validate(design)] == ["no_validation_profile"]


@pytest.mark.parametrize(("field", "value"), [
    ("id", []), ("category", []), ("status", []),
])
def test_malformed_evidence_fields_do_not_raise(field, value):
    design = garage()
    entry = {"id": "contacts", "category": "calculation", "status": "resolved"}
    entry[field] = value
    design["evidence"] = [entry]
    findings = physical_findings(design)
    assert len(findings) == (field == "category")


def test_physical_findings_are_sorted_and_include_each_matching_entry():
    design = garage()
    design["evidence"] = [
        {"id": identifier, "category": "decision", "status": "resolved"}
        for identifier in ("supply", "contacts", "contacts", "startup")
    ]
    assert [f["evidence"] for f in physical_findings(design)] == ["contacts", "contacts", "startup", "supply"]


@pytest.mark.parametrize(("text", "expected"), [
    ("Measure wall-panel voltages", "state voltage and current"),
    ("24 V, 8 mA", None),
    ("60 V 10 mA", "48 V"),
    ("24 V", "state voltage and current"),
    ("24v, 0.008 a", "plain decimal numbers"),
    ("12 V 24 V 8 mA 600 MA", "plain decimal numbers"),
    ("23.6V 0.012A", None),
    ("Measured voltage 24 V and current 8 mA", None),
    ("24 V, 1,200 mA", "plain decimal numbers"),
    ("24 V, 8 mA, 5.5e1 V peak", "plain decimal numbers"),
    ("24 V, +8 mA", "plain decimal numbers"),
    ("24 V, 8 mA, 55Vpeak", "plain decimal numbers"),
    ("24 V, 8 mA, 1 200 mA", "plain decimal numbers"),
    ("24 V; 1, 200 mA", "plain decimal numbers"),
    ("24 V, 8 mA, NaN V", "plain decimal numbers"),
    ("24 V, 8 mA, NaNmA", "plain decimal numbers"),
    ("24 V, 8 mA, ±55V", "plain decimal numbers"),
])
def test_contacts_require_measured_values_within_ratings(text, expected):
    design = garage()
    design["evidence"] = [{"id": "contacts", "category": "measurement", "status": "resolved",
                           "source": "measurement record", "text": text}]
    message = unverified(design)
    if expected is None:
        assert "(contacts)" not in message
    else:
        assert "(contacts)" in message
        assert expected in message


@pytest.mark.parametrize(("text", "expected"), [
    ("24 V, 8 mA", None), ("23.6V 0.012A", None), ("24 V; 8 mA.", None),
    ("24 V (8 mA)", None), ("24.0 V/8.0 mA", None),
    ("Fluke 117 at the panel: 24 V, 8 mA", None),
    ("Measured 24 V and 8 mA on 2026-12-01 at the wall panel", None),
    ("24 V at 8 mA across 3 values", None), ("24 V, 8\u00a0mA", None),
    ("24 kV, 12 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("2 kA, 24 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("24 V, 1,200 mA", "plain decimal numbers in V, mA or A"),
    ("5.5e1 V peak and 24 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("60 VDC, 24 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("60 volts, 24 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA (0.6 a peak)", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA, >60 V spikes", "plain decimal numbers in V, mA or A"),
    ("-24 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA, 1 200 mA", "plain decimal numbers in V, mA or A"),
    ("24 V 8 MA", "plain decimal numbers in V, mA or A"),
    ("24 v, 8 ma", "plain decimal numbers in V, mA or A"),
    ("24-28 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("0x30 V 8 mA", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA, -infinityA", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA, +INF A", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA, infinityV", "plain decimal numbers in V, mA or A"),
    ("24 V", "state voltage and current"), ("8 mA", "state voltage and current"),
    ("no numbers", "state voltage and current"),
    ("60 V, 8 mA", "48 V"), ("24 V, 600 mA", "0.5 A"),
    ("24 V 0.6 A", "0.5 A"), ("\uff11\uff12\uff10\uff10 mA 24 V", "0.5 A"),
    ("24 V, 8 mA, 600\u202fmA", "0.5 A"),
    ("Fluke 87V: 24 V open circuit, 8 mA closed", "48 V"),
    ("24 V; 1, 200 mA", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA, 1,  200 mA", "plain decimal numbers in V, mA or A"),
    ("12, 345 V 8 mA", "plain decimal numbers in V, mA or A"),
    ("24 V 1, 200.5 mA", "plain decimal numbers in V, mA or A"),
    ("Measured 2026-12-01, 24 V and 8 mA", None),
    ("channel 1, 24 V; channel 2, 8 mA", None),
    ("24 V, 250 mA", None), ("12V,25 0.2 A", None), ("12V 25 0.2 A", "plain decimal numbers in V, mA or A"),
    ("12V/1, 200 mA", "plain decimal numbers in V, mA or A"),
])
def test_measurement_parsing(text, expected):
    issue = _measurement_issue(text, 48, 0.5)
    if expected is None:
        assert issue is None
    else:
        assert issue is not None and expected in issue


@pytest.mark.parametrize(("text", "expected"), [
    ("1" * 20_000, "state voltage and current"),
    ("(" * 20_000, "state voltage and current"),
    ("1V " * 7_000, "state voltage and current"),
    ("1V/1A," * 4_000, "0.5 A current limit exceeded"),
    ("1 " * 10_000, "state voltage and current"),
    ("inf " * 5_000, "state voltage and current"),
    ("1millivolt" * 2_000, "plain decimal numbers"),
])
def test_long_measurements_report_the_expected_issue(text, expected):
    assert expected in _measurement_issue(text, 48, 0.5)


def board():
    footprint = "Resistor_SMD:R_0402_1005Metric"
    return {
        "name": "relay-timer", "width": 40, "height": 30, "layers": 2,
        "components": [
            {"ref": "U7", "value": "ATTINY", "footprint": "Package_DIP:DIP-8_W7.62mm", "x": 10, "y": 10,
             "pins": {"1": "VBAT", "2": "PWR_EN", "3": ""}},
            {"ref": "R9", "value": "4.7k", "footprint": footprint, "x": 20, "y": 10,
             "pins": {"1": "PWR_EN", "2": "GND"}},
            {"ref": "R8", "value": "1k", "footprint": footprint, "x": 25, "y": 10,
             "pins": {"1": "SPARE", "2": "GND"}},
        ],
        "evidence": [
            {"id": "bench", "category": "calculation", "status": "resolved", "text": "Estimated", "source": "sheet"},
            {"id": "rail", "category": "measurement", "status": "resolved", "text": "6 V, 0.5 A", "source": "bench"},
            {"id": "optional", "category": "question", "status": "open", "text": "Optional"},
        ],
        "rules": {
            "nets": {"PWR_EN": ["R9.1", "U7.2"], "SPARE": []},
            "pads": {"U7.3": "", "U7.9": "GND"},
            "values": {"R9": "10k", "R10": "1k"},
            "evidence": [
                {"id": "bench", "about": "bench measurement of the timer", "categories": ["measurement"]},
                {"id": "rail", "about": "rail voltage and current", "categories": ["measurement"],
                 "max_voltage_v": 5, "max_current_a": 1},
                {"id": "logic-check", "about": "timer logic confirmed", "categories": ["decision"]},
                {"id": "optional", "about": "optional note", "categories": ["question"], "required": False},
            ],
        },
    }


def test_a_design_with_every_kind_of_rule_gets_its_findings():
    design = Design.model_validate(board()).model_dump(mode="json", exclude_none=True)
    assert [(f["severity"], f["code"], f["message"]) for f in validate(design)] == [
        ("error", "wiring_rule", "SPARE must stay unused; it connects R8.1."),
        ("error", "wiring_rule", "U7.9 must be on GND; it is unconnected."),
        ("error", "wiring_rule", "R9 must be 10k; it is 4.7k."),
        ("error", "wiring_rule", "R10 is missing."),
        ("error", "physical_only_evidence", (
            "bench can be resolved only by a measurement on the built board; "
            "simulation, emulation, calculation and decisions do not resolve it.")),
        ("warning", "unverified_assumptions", (
            "Unverified assumptions: bench measurement of the timer (bench), timer logic confirmed (logic-check), "
            "rail voltage and current (rail): 5 V voltage limit exceeded; "
            "connectivity alone does not establish safety.")),
        ("warning", "no_validation_profile", "No engineering validation profile is available for this design."),
    ]


@pytest.mark.parametrize(("entry", "accepted"), [
    (None, True),
    ({"category": "question", "status": "open"}, True),
    ({"category": "datasheet", "status": "resolved"}, True),
    ({"category": "decision", "status": "resolved"}, False),
])
def test_an_optional_rule_still_limits_what_resolves_its_evidence(entry, accepted):
    design = {"components": [], "evidence": [], "rules": {"evidence": [
        {"id": "stackup", "about": "layer stack", "categories": ["datasheet"], "required": False},
    ]}}
    if entry:
        design["evidence"].append({"id": "stackup", "text": "Checked", "source": "Fab", **entry})
    assert ("layer stack (stackup)" in unverified(design)) is not accepted


def test_each_wiring_finding_names_its_component_where_there_is_one():
    design = Design.model_validate(board()).model_dump(mode="json", exclude_none=True)
    refs = {f["message"]: f.get("ref") for f in validate(design) if f["code"] == "wiring_rule"}
    assert refs == {
        "SPARE must stay unused; it connects R8.1.": None,
        "U7.9 must be on GND; it is unconnected.": "U7",
        "R9 must be 10k; it is 4.7k.": "R9",
        "R10 is missing.": "R10",
    }


@pytest.mark.parametrize(("rules", "message"), [
    ({"evidence": [{"id": "a", "about": "x", "categories": ["decision"], "max_voltage_v": 5, "max_current_a": 1}]},
     "voltage and current limits need the measurement category only"),
    ({"evidence": [{"id": "a", "about": "x", "categories": ["measurement"], "max_voltage_v": 5}]},
     "state both voltage and current limits, or neither"),
    ({"evidence": [{"id": "a", "about": "x", "categories": ["measurement"], "max_voltage_v": 0, "max_current_a": 1}]},
     "greater than 0"),
    ({"pads": {"K1": "GND"}}, "String should match pattern"),
    ({"nets": {"GND": ["K1"]}}, "String should match pattern"),
    ({}, "rules must state at least one net, pad, value or evidence rule"),
    ({"evidence": [{"id": "a", "about": "two\nlines", "categories": ["decision"]}]},
     "about must be one line of printable text"),
    ({"evidence": [{"id": "a", "about": "x", "categories": ["decision"]},
                   {"id": "a", "about": "y", "categories": ["decision"]}]}, "duplicate evidence rule ID"),
    ({"evidence": [{"id": "a", "about": "x", "categories": ["decision", "decision"]}]}, "categories must be unique"),
    ({"evidence": [{"id": "a", "about": "x", "categories": ["decision"], "checked": True}]}, "Extra inputs"),
    ({"values": {"R1": "1k"}, "unknown": {}}, "Extra inputs"),
])
def test_bad_rules_are_refused_by_the_schema(rules, message):
    design = board()
    design["rules"] = rules
    with pytest.raises(ValidationError, match=message):
        Design.model_validate(design)


def test_a_design_without_rules_keeps_its_dump_and_digest():
    # Freeze the no-rules dumps independently of the rules in each example.
    expected = {
        "led-circuit": "daffa4e879e7e0a49578e4d63ac670f07f2c433d1ac936e3d337b28bc33dd949",
        "garage-controller": "3b8dd172509a99099ff01a042d7bdebc253f828ca93cb8e98ea07955a4730477",
    }
    for name, digest in expected.items():
        data = example(name)
        data.pop("rules", None)
        dump = Design.model_validate(data).model_dump(mode="json", exclude_none=True)
        assert "rules" not in dump
        assert hashlib.sha256(json.dumps(dump, sort_keys=True).encode()).hexdigest() == digest


def test_the_rules_are_in_the_design_schema_that_design_schema_returns():
    schema = Design.model_json_schema()
    assert "rules" in schema["properties"]
    assert {"EvidenceRule", "Rules"} <= set(schema["$defs"])


def test_design_schema_over_mcp_shows_the_rules_field(tmp_path):
    result = anyio.run(create_server(Store(tmp_path)).call_tool, "design_schema", {})
    schema = result[1].get("result", result[1]) if isinstance(result, tuple) else json.loads(result[0].text)
    assert schema["properties"]["rules"]["anyOf"][0]["$ref"].endswith("/Rules")
    assert {"EvidenceRule", "Rules"} <= set(schema["$defs"])
def test_relaxed_rules_compare_combined_restrictions(monkeypatch):
    from tracecad.engineering import relaxed_rules

    def design(*rules):
        return {"rules": {"evidence": list(rules)}}

    base = {"id": "contacts", "categories": ["measurement"], "required": True,
            "max_voltage_v": 24, "max_current_a": 1}
    before = design(base)
    for after in (design(), design({**base, "categories": ["measurement", "datasheet"]}),
                  design({**base, "required": False}), design({**base, "max_voltage_v": 48}),
                  design({**base, "max_voltage_v": None}), design({**base, "max_current_a": 2})):
        assert relaxed_rules(before, after) == ["contacts"]
    assert relaxed_rules(before, design(base)) == []
    assert relaxed_rules(before, design({**base, "max_voltage_v": 12})) == []
    model = {**base, "categories": ["measurement", "datasheet"], "max_voltage_v": 48}
    monkeypatch.setattr("tracecad.engineering._model_evidence", lambda row: row.get("_model", []))
    assert relaxed_rules({**design(base), "_model": [model]},
                         {**design(model), "_model": [base]}) == []
    assert relaxed_rules({**design(base), "_model": [model]}, design(model)) == ["contacts"]


def test_relaxed_rules_compare_the_real_model_and_own_rule_together():
    from tracecad.engineering import relaxed_rules

    design = example("garage-controller")
    design.pop("rules")
    strict = {**design, "rules": {"evidence": [
        {"id": "contacts", "about": "Contacts", "categories": ["measurement"], "required": True,
         "max_voltage_v": 24, "max_current_a": 0.5},
    ]}}
    assert relaxed_rules(strict, design) == ["contacts"]
    assert relaxed_rules(design, strict) == []


def test_release_coverage_reductions_and_additions():
    from copy import deepcopy

    from tracecad.engineering import (
        reduced_release_coverage,
        release_coverage_fingerprint,
    )

    before = {"simulation_spec": {"requirements": {"req": "Voltage"}, "testbenches": [{
        "id": "power", "analysis": "tran", "sources": [{"id": "s", "value": 5}],
        "corners": [{"id": "nominal"}, {"id": "hot"}],
        "assertions": [{"id": "a", "requirement": "req", "minimum": 4, "maximum": 6}],
    }]}}
    assert reduced_release_coverage(None, before) == []
    after = deepcopy(before)
    after["simulation_spec"]["testbenches"] = []
    assert reduced_release_coverage(before, after) == ["power"]
    after = deepcopy(before)
    after["simulation_spec"]["testbenches"][0]["corners"].pop()
    assert reduced_release_coverage(before, after) == ["power"]
    after = deepcopy(before)
    after["simulation_spec"]["testbenches"][0]["assertions"][0]["minimum"] = 3
    assert reduced_release_coverage(before, after) == ["power"]
    after = deepcopy(before)
    after["simulation_spec"]["testbenches"][0]["assertions"].clear()
    assert reduced_release_coverage(before, after) == ["power", "req"]
    after = deepcopy(before)
    after["simulation_spec"]["requirements"].clear()
    assert reduced_release_coverage(before, after) == ["req"]
    after = deepcopy(before)
    after["simulation_spec"]["testbenches"][0]["sources"][0]["value"] = 3
    assert reduced_release_coverage(before, after) == ["power"]
    after = deepcopy(before)
    bench = after["simulation_spec"]["testbenches"][0]
    bench["assertions"][0]["minimum"] = 5
    bench["assertions"].append({"id": "b", "requirement": "req"})
    bench["corners"].append({"id": "cold"})
    after["simulation_spec"]["testbenches"].append({"id": "extra"})
    assert reduced_release_coverage(before, after) == []
    assert release_coverage_fingerprint(before) != release_coverage_fingerprint(after)
    reordered = deepcopy(before)
    reordered["simulation_spec"]["testbenches"][0]["corners"].reverse()
    assert release_coverage_fingerprint(before) == release_coverage_fingerprint(reordered)


def test_release_coverage_requires_a_sourced_decision():
    from tracecad.engineering import (
        RELEASE_COVERAGE_REVIEW_ID,
        accepted_records,
        accepts,
        built_in_review,
        is_review_finding,
        release_coverage_finding,
        settled_by,
    )

    finding = release_coverage_finding(["power"])
    assert settled_by(finding) == RELEASE_COVERAGE_REVIEW_ID
    assert not is_review_finding(finding)
    assert built_in_review(RELEASE_COVERAGE_REVIEW_ID).categories == ("decision",)
    record = {"id": RELEASE_COVERAGE_REVIEW_ID, "status": "resolved",
              "category": "decision", "text": "Accepted", "source": "review"}
    assert accepts(finding, accepted_records({"evidence": [record]}))
    for change in ({"status": "open"}, {"category": "analysis"}, {"text": ""}, {"source": ""}):
        assert not accepts(finding, accepted_records({"evidence": [{**record, **change}]}))


def test_release_coverage_shared_inputs_and_additive_observations():
    from copy import deepcopy

    from tracecad.engineering import (
        reduced_release_coverage,
        release_coverage_fingerprint,
    )
    from tracecad.sim.contracts import Corner

    before = {"simulation_spec": {
        "ground": "GND", "bindings": {"R1": {"model": "resistor"}},
        "requirements": {"req": "Voltage"}, "testbenches": [{
            "id": "power", "analysis": "op", "probes": [{"id": "p", "kind": "voltage", "net": "V"}],
            "assertions": [{"id": "a", "requirement": "req", "probe": "p", "minimum": 4}],
        }],
    }}
    after = deepcopy(before)
    after["simulation_spec"]["bindings"]["R1"]["model"] = "other"
    assert reduced_release_coverage(before, after) == ["power"]
    assert release_coverage_fingerprint(before) != release_coverage_fingerprint(after)
    for field, value in (("ground", "EARTH"), ("firmware", {"id": "fw"}),
                         ("interconnect", [{"id": "copper"}]), ("couplings", [{"id": "loop"}])):
        after = deepcopy(before)
        after["simulation_spec"][field] = value
        assert reduced_release_coverage(before, after) == ["power"]
        assert release_coverage_fingerprint(before) != release_coverage_fingerprint(after)
    after = deepcopy(before)
    after["simulation_spec"]["studies"] = [{"id": "study"}]
    assert reduced_release_coverage(before, after) == []
    assert release_coverage_fingerprint(before) == release_coverage_fingerprint(after)
    after = deepcopy(before)
    bench = after["simulation_spec"]["testbenches"][0]
    bench["corners"] = [Corner(id="nominal").model_dump(exclude_none=True)]
    assert release_coverage_fingerprint(before) == release_coverage_fingerprint(after)
    bench["corners"].append({"id": "hot"})
    bench["probes"].append({"id": "q", "kind": "voltage", "net": "OUT"})
    bench["assertions"].append({"id": "b", "requirement": "req", "probe": "q", "minimum": 1})
    assert reduced_release_coverage(before, after) == []
    bench["probes"][0]["net"] = "OTHER"
    assert reduced_release_coverage(before, after) == ["power"]
    bench["probes"].pop(0)
    assert reduced_release_coverage(before, after) == ["power"]


def test_release_coverage_removed_requirement_without_benches():
    from tracecad.engineering import reduced_release_coverage

    before = {"simulation_spec": {"requirements": {"req": "Voltage"}, "testbenches": []}}
    after = {"simulation_spec": {"requirements": {}, "testbenches": []}}
    assert reduced_release_coverage(before, after) == ["req"]


def test_target_only_save_reopens_fabrication_reviews_without_changing_sources(tmp_path):
    from tracecad.fabrication import ALL_REQUIRED_EVIDENCE

    store = Store(tmp_path)
    design = example("led-circuit")
    reopened = set(ALL_REQUIRED_EVIDENCE) | {
        "overhang-u1", "assembly-mask-u1", "assembly-holes-u1", "assembly-export-u1",
    }
    preserved = {"pin-review", "engineering-review", "footprint-u1", "electrical"}
    design["rules"] = {"evidence": [{"id": "electrical", "about": "Electrical", "categories": ["decision"]}]}
    design["evidence"] = [
        {"id": identifier, "category": "decision", "status": "resolved", "text": "Reviewed", "source": "test"}
        for identifier in sorted(reopened | preserved)
    ]
    first = store.save(design, None)
    before = store.source(design["name"], first["revision"])
    digests = {name: hashlib.sha256((before / name).read_bytes()).hexdigest()
               for name in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb")}
    updated = store.inspect(design["name"])["design"]
    updated["fabrication"] = {"profile": "generic", "scope": "bare_board"}
    second = store.save(updated, first["revision"])
    after = store.source(design["name"], second["revision"])
    assert digests == {name: hashlib.sha256((after / name).read_bytes()).hexdigest() for name in digests}
    states = {entry["id"]: entry["status"] for entry in store.inspect(design["name"])["design"]["evidence"]}
    assert all(states[identifier] == "open" for identifier in reopened)
    assert all(states[identifier] == "resolved" for identifier in preserved)


def test_bare_board_retains_fabrication_checks_but_skips_assembly_checks(tmp_path):
    from tracecad import assembly_checks

    board_path = tmp_path / "input.kicad_pcb"
    board_path.write_text('''(kicad_pcb
      (footprint "Project:part" (at 0 0) (property "Reference" "U1")
        (pad "1" smd rect (at 0 0) (size 1 1)
          (layers "F.Cu" "F.Paste" "F.Mask") (solder_mask_margin 0.05) (net 1 "A"))
        (pad "2" smd rect (at 1.15 0) (size 1 1)
          (layers "F.Cu" "F.Mask") (solder_mask_margin 0.05) (net 2 "B"))
        (pad "1" thru_hole circle (at 0 0) (size 0.4 0.4) (drill 0.33)
          (layers "*.Cu" "*.Mask") (net 1 "A"))))''')
    for name in ("board-F_Mask.gts", "board-B_Mask.gbs", "board.drl", "board-PTH.drl",
                 "board-F_Paste.gtp", "board-B_Paste.gbp", "assembly.pdf", "position.csv", "board.kicad_pcb"):
        (tmp_path / name).write_text("invalid")
    (tmp_path / "board.kicad_pcb").write_text("(")
    design = {"fabrication": {"scope": "bare_board"}, "components": [{"ref": "U1", "footprint": "Project:part"}],
              "project_footprints": {"part": {"pads": [{"number": "1"}]}}}
    findings = assembly_checks.assembly_findings(design, board_path, tmp_path)
    messages = " ".join(item.get("message", "") for item in findings)
    assert "mask_web_narrow" in {item["code"] for item in findings}
    assert "thermal_holes_under_paste" not in {item["code"] for item in findings}
    assert all(name in messages for name in ("board-F_Mask.gts", "board-B_Mask.gbs", "board.drl",
                                              "board-PTH.drl", "board.kicad_pcb", "U1"))
    assert all(name not in messages for name in ("board-F_Paste.gtp", "board-B_Paste.gbp",
                                                  "assembly.pdf", "position.csv"))
    design["fabrication"]["scope"] = "assembly"
    assembly = assembly_checks.assembly_findings(design, board_path, tmp_path)
    assert "thermal_holes_under_paste" in {item["code"] for item in assembly}
    assembly_messages = " ".join(item.get("message", "") for item in assembly)
    assert all(name in assembly_messages for name in ("board-F_Paste.gtp", "board-B_Paste.gbp",
                                                        "assembly.pdf", "position.csv"))
