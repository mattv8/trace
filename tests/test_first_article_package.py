import json
import zipfile

import pytest
from test_fabrication import REVISION, make_design, write_artifacts

from tracecad import fabrication, manufacturing


@pytest.fixture
def first_article_case(tmp_path, monkeypatch):
    design = make_design()
    write_artifacts(tmp_path, design)
    report = json.loads((tmp_path / "simulation.json").read_text())
    monkeypatch.setattr("tracecad.qualification.simulate", lambda *_: report)
    monkeypatch.setattr(fabrication, "_firmware_reasons", lambda *args, **kwargs: [])
    approval = {
        "revision": REVISION, "fingerprint": "a" * 64,
        "approved_by": "owner", "approved_at": "2026-01-01T00:00:00Z", "deferred": [],
    }
    return tmp_path, design, approval


def test_first_article_package_is_distinct_and_verifiable(first_article_case):
    directory, design, approval = first_article_case
    gate = manufacturing.qualify(directory, design, REVISION, [], first_article=approval)
    assert gate["status"] == "eligible", gate["blockers"]
    assert gate["submission_files"] == ["manufacturing-first-article.zip"]
    assert not (directory / "manufacturing-submission.zip").exists()
    with zipfile.ZipFile(directory / "manufacturing-first-article.zip") as archive:
        assert "first article" in archive.read("manufacturing-checklist.md").decode().lower()
    manufacturing.verify_first_article(directory, design, REVISION, gate)
    (directory / "simulation.json").write_text("{}")
    with pytest.raises(ValueError):
        manufacturing.verify_first_article(directory, design, REVISION, gate)


@pytest.mark.parametrize("change", ["approval", "finding", "firmware"])
def test_first_article_blockers_never_leave_archive(first_article_case, monkeypatch, change):
    directory, design, approval = first_article_case
    findings = []
    if change == "approval":
        approval["revision"] = "stale"
    elif change == "finding":
        findings.append({"severity": "error", "code": "drc", "message": "failed"})
    else:
        monkeypatch.setattr(fabrication, "_firmware_reasons", lambda *args, **kwargs: ["firmware: missing"])
    (directory / "manufacturing-first-article.zip").write_text("stale")
    gate = manufacturing.qualify(directory, design, REVISION, findings, first_article=approval)
    assert gate["status"] == "blocked"
    assert not (directory / "manufacturing-first-article.zip").exists()


def test_only_structurally_associated_open_measurements_are_deferred(first_article_case, monkeypatch):
    directory, design, approval = first_article_case
    from tracecad.first_article import deferrals

    design["evidence"].append({
        "id": "scope", "category": "task", "status": "open", "text": "Measure startup",
        "disposition": {"needs": "built-board", "responsible": "Engineer",
                        "action": "Measure startup", "limit": "Below 5 V"},
    })
    approval["deferred"] = deferrals(design)
    report = json.loads((directory / "simulation.json").read_text())
    report["design_sha256"] = fabrication.design_digest(design)
    monkeypatch.setattr("tracecad.qualification.simulate", lambda *_: report)
    finding = {"severity": "warning", "code": "open_task", "evidence": "scope", "message": "Open"}
    gate = manufacturing.qualify(directory, design, REVISION, [finding], first_article=approval)
    assert gate["status"] == "eligible", gate["blockers"]
    assert "Measure startup" in (directory / "manufacturing-checklist.md").read_text()
    gate = manufacturing.qualify(directory, design, REVISION,
                                 [{k: v for k, v in finding.items() if k != "evidence"}],
                                 first_article=approval)
    assert gate["status"] == "blocked"
    assert not (directory / "manufacturing-first-article.zip").exists()


def test_general_release_uses_separate_first_article_evaluator(first_article_case, monkeypatch):
    from tracecad.sim import qualification

    directory, design, approval = first_article_case
    design["simulation_spec"] = {"bindings": {}}
    report = {"revision": REVISION, "release": "first_article", "passed": True, "blockers": []}
    monkeypatch.setattr(qualification, "qualify_first_article", lambda *_: report)
    monkeypatch.setattr(qualification, "exploratory_models", lambda _: ["U1: uncharacterized"])
    monkeypatch.setattr(qualification, "first_article_reasons",
                        lambda archived, _design, revision: [] if archived == report and revision == REVISION
                        else ["simulation: mismatch"])
    gate = manufacturing.qualify(directory, design, REVISION, [], first_article=approval)
    assert gate["status"] == "eligible", gate["blockers"]
    assert gate["exploratory"] == ["U1: uncharacterized"]
    manufacturing.verify_first_article(directory, design, REVISION, gate)
    monkeypatch.setattr(qualification, "first_article_reasons", lambda *_: ["simulation: failed"])
    with pytest.raises(ValueError):
        manufacturing.verify_first_article(directory, design, REVISION, gate)
