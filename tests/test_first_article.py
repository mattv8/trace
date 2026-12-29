import pytest
from pydantic import ValidationError

from tracecad.engine import Disposition
from tracecad.first_article import check_findings, deferrals


def entry(identifier="scope", **changes):
    return {"id": identifier, "category": "task", "text": "Measure startup", "status": "open",
            "disposition": {"needs": "built-board", "responsible": "Engineer",
                            "action": "Measure startup", "limit": "Under 5 V"}, **changes}


def test_disposition_requires_a_printable_limit():
    with pytest.raises(ValidationError):
        Disposition.model_validate({"needs": "built-board", "responsible": "A", "action": "Measure"})
    with pytest.raises(ValidationError):
        Disposition.model_validate({"needs": "built-board", "responsible": "A",
                                    "action": "Measure", "limit": "bad\nline"})


def test_only_open_explicit_measurements_can_be_deferred():
    design = {"components": [], "evidence": [entry(), entry("pin-review"), entry("pcbway-stackup"),
              entry("placement", disposition={"needs": "measurement", "responsible": "A", "action": "measure"}),
              entry("decision", category="decision")]}
    assert deferrals(design) == [{"id": "scope", "responsible": "Engineer",
                                  "action": "Measure startup", "limit": "Under 5 V"}]
    findings = [{"severity": "warning", "code": "open_task", "evidence": "scope", "message": "anything"},
                {"severity": "error", "code": "physical_only_evidence", "evidence": "scope", "message": "failure"},
                {"severity": "warning", "code": "open_task", "message": "scope"}]
    assert check_findings(design, findings) == findings[1:]


def test_project_footprint_requires_sourced_review_even_without_a_record():
    from tracecad.engineering import validate

    design = {"components": [{"ref": "U1", "footprint": "Project:sensor"}],
              "project_footprints": {"sensor": {"source": "Maker drawing"}},
              "evidence": []}
    findings = validate(design)
    assert any(row["code"] == "footprint_review" and row["evidence"] == "footprint-sensor" for row in findings)
    design["evidence"] = [{"id": "footprint-sensor", "status": "resolved", "category": "decision",
                           "text": "Compared with drawing", "source": "Maker drawing"}]
    assert not any(row["code"] == "footprint_review" for row in validate(design))
    design["project_footprints"]["sensor"]["source"] = ""
    assert any(row["code"] == "footprint_review" for row in validate(design))


def test_failed_measurement_remains_a_production_blocker():
    from tracecad.engine import Evidence, review_findings

    record = {"id": "scope", "category": "measurement", "status": "resolved",
              "text": "Startup exceeded the limit", "source": "Scope capture", "result": "fail"}
    assert Evidence.model_validate(record).result == "fail"
    design = {"components": [], "evidence": [record]}
    assert any(row["code"] == "failed_measurement" for row in review_findings(design))


def test_only_measurement_rules_can_be_deferred_and_mixed_findings_stay():
    from tracecad.engine import review_findings

    design = {"components": [], "evidence": [entry("scope"), entry("approval")],
              "rules": {"evidence": [
                  {"id": "scope", "about": "startup", "categories": ["measurement"]},
                  {"id": "approval", "about": "placement", "categories": ["decision"]},
              ]}}
    assert [row["id"] for row in deferrals(design)] == ["scope"]
    findings = review_findings(design)
    remaining = check_findings(design, findings)
    assert any(row["code"] == "unverified_assumptions" for row in remaining)
    design["evidence"].pop()
    design["rules"]["evidence"].pop()
    findings = review_findings(design)
    assert not any(row["code"] == "unverified_assumptions" for row in check_findings(design, findings))
