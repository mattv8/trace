import copy
import time

import pytest

from tracecad import engine
from tracecad.cli import example
from tracecad.manufacturing import collect_blockers
from tracecad.open_points import KINDS, PROBLEMS, points_by_step
from tracecad.pcbway import evidence_blockers

REVISION = "a" * 32


def record(identifier="heat", **changes):
    return {"id": identifier, "category": "question", "text": "Does it stay cool?", "status": "open", **changes}


def disposition(**changes):
    return {"needs": "measurement", "responsible": "Matt", "action": "Measure it.", "risk": "It gets too hot.", **changes}


def opened(entry):
    return {"severity": "warning", "code": "open_" + entry["category"], "message": entry["text"],
            "evidence": entry["id"], "step": "checks", "kind": "warning"}


def check(kind="warning", **changes):
    return {"severity": "warning", "code": "silk_overlap", "message": "Silkscreen overlap", "step": "checks",
            "kind": kind, **changes}


def open_points(design, blockers):
    return [point for point, _ in points_by_step(design, blockers)]


@pytest.mark.parametrize(("kind", "signable"), [
    ("broken", False), ("error", True), ("simulation", True), ("firmware", True), ("warning", True),
])
def test_a_check_point_carries_what_was_found(kind, signable):
    blocker = check(kind, names=["bench/hot"], ref="U1")
    assert open_points({}, [blocker]) == [{
        "kind": kind, "code": "silk_overlap", "message": "Silkscreen overlap", "names": ["bench/hot"],
        "ref": "U1", "count": 1, "signable": signable}]


@pytest.mark.parametrize("kind", [None, "typo", "record", []])
def test_a_blocker_without_a_usable_kind_can_not_be_signed(kind):
    point, = open_points({}, [check(kind)])
    assert (point["kind"], point["signable"]) == ("broken", False)


@pytest.mark.parametrize(("changes", "kind", "signable"), [
    ({}, "record", True),
    ({"risk": None}, "record", False),
    ({"risk": " "}, "record", False),
    ({"needs": "built-board", "limit": "below 70 °C"}, "built_board", True),
    ({"needs": "built-board", "limit": "below 70 °C", "risk": None}, "built_board", False),
])
def test_an_open_record_needs_a_risk(changes, kind, signable):
    entry = record(disposition=disposition(**changes))
    point, = open_points({"evidence": [entry]}, [opened(entry)])
    written = entry["disposition"]
    assert point == {"kind": kind, "record": "heat", "title": "Heat", "risk": written["risk"],
                     "action": "Measure it.", "responsible": "Matt", "limit": written.get("limit"),
                     "findings": [], "signable": signable}


def test_an_open_record_without_a_disposition_can_not_be_signed():
    entry = record()
    point, = open_points({"evidence": [entry]}, [opened(entry)])
    assert (point["risk"], point["action"], point["responsible"], point["signable"]) == (None, None, None, False)


def test_a_missing_topic_is_named_by_the_package():
    blocker = {"code": "pcbway_blocked", "message": "Board stackup: still open (pcbway-stackup).",
               "step": "pcbway_rules", "kind": "record", "evidence": "pcbway-stackup"}
    point, = open_points({}, [blocker])
    assert (point["record"], point["title"], point["findings"]) == ("pcbway-stackup", "Board stackup", [])
    assert point["kind"] == "record" and not point["signable"]


def test_everything_about_one_record_is_one_point():
    entry = record("pin-review", disposition=disposition(needs="review"))
    symbols = check(code="generic_symbols", message="Generated pins are passive.")
    pads = check(code="unlisted_pads", message="U1 has more pads.")
    points = open_points({"evidence": [entry]}, [symbols, opened(entry), pads, dict(pads)])
    assert [(point["record"], point["findings"]) for point in points] == [
        ("pin-review", ["Generated pins are passive.", "U1 has more pads."])]


@pytest.mark.parametrize(("finding", "identifier"), [
    ({"code": "generic_symbols"}, "pin-review"), ({"code": "courtyard_overhang", "ref": "J1"}, "overhang-j1"),
])
def test_a_finding_waits_for_a_record_only_if_there_is_one(finding, identifier):
    alone, = open_points({"evidence": []}, [check(**finding)])
    assert (alone["kind"], alone["signable"]) == ("warning", True)
    folded, = open_points({"evidence": [record(identifier)]}, [check(**finding)])
    assert (folded["record"], folded["signable"]) == (identifier, False)


def refused_design(**entry):
    return {"rules": {"evidence": [{"id": "contacts", "about": "contact load", "categories": ["measurement"],
                                    "max_voltage_v": 48, "max_current_a": 0.5}]},
            "evidence": [record("contacts", **{"status": "resolved", "source": "Bench", **entry})]}


@pytest.mark.parametrize(("entry", "reason"), [
    ({"category": "measurement", "text": "230 V, 0.2 A"}, "48 V voltage limit exceeded"),
    ({"category": "decision", "text": "Fine"}, "only a measurement resolves it"),
    ({"category": "measurement", "text": "24 V, 0.2 A", "source": " "}, "a source is required"),
])
def test_a_refused_record_has_to_be_opened_again(entry, reason):
    design = refused_design(**entry)
    findings = [f for f in engine.review_findings(design) if f["code"] != "no_validation_profile"]
    point, = open_points(design, [{**f, "step": "checks", "kind": "warning"} for f in findings])
    assert (point["kind"], point["record"], point["title"]) == ("record", "contacts", "Contact load")
    assert point["risk"] is None and not point["signable"]
    assert f"The record is resolved, but it does not count: {reason}." in point["findings"]


@pytest.mark.parametrize(("identifier", "entry", "reason"), [
    ("pcbway-placement-origin", {"category": "datasheet"}, "only a decision resolves it"),
    ("pcbway-placement-origin", {"category": "decision", "text": " "}, "it has no text"),
    ("pcbway-stackup", {"source": None}, "a source is required"),
])
def test_a_refused_topic_of_the_package_says_why(identifier, entry, reason):
    design = {"evidence": [record(identifier, **{"status": "resolved", "source": "PCBWay", **entry})]}
    point = next(point for point in open_points(design, evidence_blockers(design)) if point["record"] == identifier)
    assert point["findings"] == [f"The record is resolved, but it does not count: {reason}."]


def test_an_overhang_has_to_be_a_decision():
    design = {"evidence": [record("overhang-j1", status="resolved", source="Datasheet", category="datasheet")]}
    point, = open_points(design, [check(code="courtyard_overhang", message="J1 crosses the edge.", ref="J1")])
    assert point["findings"] == ["J1 crosses the edge.",
                                 "The record is resolved, but it does not count: only a decision resolves it."]


def test_a_risk_smuggled_into_a_resolved_record_does_not_count():
    design = refused_design(category="measurement", text="230 V, 0.2 A", disposition=disposition())
    point, = open_points(design, [check(code="unverified_assumptions")])
    assert not point["signable"]


def test_assumptions_name_every_record_they_wait_for():
    design = refused_design(category="measurement", text="230 V, 0.2 A")
    design["rules"]["evidence"].append({"id": "heat", "about": "heat", "categories": ["measurement"]})
    points = open_points(design, [check(code="unverified_assumptions")])
    assert [point["record"] for point in points] == ["contacts", "heat"]
    alone, = open_points({}, [check(code="unverified_assumptions")])
    assert alone["code"] == "unverified_assumptions"


def test_internal_ids_go_and_equal_points_are_counted():
    message = "Clearance: Pad 1 at (1, 2) mm [55938837-31c8-58e0-afe2-bf5d70191ece]; Track [net]"
    other = message.replace("55938837", "65938837")
    points = open_points({}, [check("error", message=message), check("error", message=other),
                              check("error", message=other, ref="U1")])
    assert [(point["message"], point["ref"], point["count"]) for point in points] == [
        ("Clearance: Pad 1 at (1, 2) mm; Track [net]", None, 2),
        ("Clearance: Pad 1 at (1, 2) mm; Track [net]", "U1", 1)]


def test_the_worst_kind_comes_first():
    entries = [record("a", disposition=disposition()),
               record("b", disposition=disposition(needs="built-board", limit="below 70 °C"))]
    blockers = [check(kind) for kind in ("warning", "firmware", "simulation", "error", "broken")]
    points = open_points({"evidence": entries}, [*blockers, opened(entries[1]), opened(entries[0])])
    assert [point["kind"] for point in points] == list(KINDS)


@pytest.mark.parametrize("name", ["garage-controller", "led-circuit", "amplifier"])
def test_no_blocker_of_an_example_gets_lost(name, tmp_path):
    design = example(name)
    design.setdefault("evidence", [])
    findings = [*engine.review_findings(design),
                {"severity": "warning", "code": "generic_symbols", "message": "Generated pins are passive."},
                {"severity": "error", "code": "clearance", "message": "Too close"}]
    report = {"runs": [], "blockers": ["ngspice is unavailable."], "passed": False, "inventory": [],
              "open": [{"message": "2 cases did not run.", "names": ["a/b", "a/c"], "failed": False}]}
    (tmp_path / "simulation.json").write_text("{}")
    blockers = collect_blockers(tmp_path, design, REVISION, findings, report, None)
    points = open_points(design, blockers)
    records = {point["record"] for point in points if "record" in point}
    messages = {point["message"] for point in points if "message" in point}
    folded = {message for point in points for message in point.get("findings", [])}
    states = {entry["id"]: entry for entry in design["evidence"]}
    for blocker in blockers:
        if blocker.get("evidence"):
            assert blocker["evidence"] in records
        elif blocker["code"] == "unverified_assumptions":
            assert records
        else:
            assert blocker["message"] in messages | folded
    assert {entry["id"] for entry in states.values() if entry["status"] == "open"} <= records
    assert all(point["signable"] is bool(point["risk"]) for point in points if "record" in point)


def test_the_design_and_the_blockers_stay_as_they_are():
    entry = record(disposition=disposition())
    design, blockers = {"evidence": [entry]}, [opened(entry), check()]
    before = copy.deepcopy((design, blockers))
    open_points(design, blockers)
    assert (design, blockers) == before


def test_a_check_that_did_not_run_is_broken_only_as_an_error(tmp_path):
    (tmp_path / "simulation.json").write_text("{}")
    report = {"runs": [], "blockers": [], "passed": False}
    for severity, kind in (("error", "broken"), ("warning", "warning"), ("info", "warning")):
        findings = [{"severity": severity, "code": code, "message": code} for code in sorted(PROBLEMS)]
        blockers = [b for b in collect_blockers(tmp_path, {}, REVISION, findings, report, None) if b["step"] == "checks"]
        assert [b["kind"] for b in blockers] == [kind] * len(PROBLEMS)


def test_many_findings_take_no_time():
    blockers = [check("error", message=f"Clearance {number}") for number in range(20_000)] * 2
    began = time.monotonic()
    points = open_points({}, blockers)
    # Comparing each with every other takes minutes, one pass takes a fraction of a second.
    assert time.monotonic() - began < 5
    assert len(points) == 20_000 and {point["count"] for point in points} == {2}


def test_a_failing_routed_path_is_an_error_point_and_an_unknown_one_a_warning():
    failing = check("error", code="routed_path", message="Routed path U17.3 to C33.1 is too long.",
                    rule_id="supply", ref="U17", step="checks")
    unknown = check("warning", code="routed_path", message="Routed path U17.3 to C33.1 cannot be measured.",
                    rule_id="ground", ref="U17", step="checks")
    points = open_points({"evidence": []}, [unknown, failing])
    assert [(point["kind"], point["rule_id"]) for point in points] == [("error", "supply"), ("warning", "ground")]
    assert all(point["signable"] for point in points)


def test_routed_paths_with_one_message_are_two_points():
    blockers = [check("error", code="routed_path", message="Too long.", rule_id=rule, step="checks")
                for rule in ("supply", "ground")]
    points = open_points({"evidence": []}, blockers)
    assert sorted(point["rule_id"] for point in points) == ["ground", "supply"]


def test_release_coverage_names_its_benches_and_its_step():
    blocker = check("warning", code="release_coverage", message="Release coverage changed: power, sense.",
                    benches=["power", "sense"], step="simulation")
    [(point, steps)] = points_by_step({"evidence": []}, [blocker])
    assert point["benches"] == ["power", "sense"]
    assert steps == {"simulation"}


def test_release_coverage_under_its_record_keeps_the_benches():
    design = {"evidence": [{**record("release-coverage", category="decision"), "disposition": disposition()}]}
    blocker = check("warning", code="release_coverage", message="Release coverage changed: power.",
                    benches=["power"], step="simulation")
    [point] = open_points(design, [blocker])
    assert point["record"] == "release-coverage"
    assert point["benches"] == ["power"]
