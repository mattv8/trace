import json
import re
import zipfile
from contextlib import contextmanager
from html import unescape

import pytest
from fastapi.testclient import TestClient

from tracecad.fabrication import _checklist, _firmware_reasons
from tracecad.firmware.ledger import Ledger
from tracecad.firmware.qualification import (
    digest,
    evaluate,
    record_exception,
    release_firmware_summary,
)
from tracecad.firmware.service import Lab, ledger_for
from tracecad.firmware.work import STOPPED
from tracecad.jobs import Jobs


def assert_escaped_literal(document, text):
    entity = r"(?:&#\d+;|&#[xX][0-9a-fA-F]+;|&[A-Za-z][A-Za-z0-9]+;)"
    pattern = "".join(re.escape(char) if char.isalnum() or char.isspace() else entity for char in text)
    assert any(unescape(match.group()) == text for match in re.finditer(pattern, document))


def test_clear_chips_pass_manufacturing_and_appear_safely(tmp_path, monkeypatch, clear_chip_library):
    from test_fabrication import make_design, passing_garage_runs, write_artifacts

    from tracecad.manufacturing import qualify

    design = make_design()
    design["components"][0].update(value="LM358", mpn="LM358", footprint="Package_SO:SOIC-8")
    design["components"][0].pop("mcu")
    revision = "a" * 32
    write_artifacts(tmp_path, design)
    report = {"revision": revision, "design_sha256": digest(design), "profile": "garage",
              "passed": True, "blockers": [], "runs": passing_garage_runs()}
    monkeypatch.setattr("tracecad.qualification.simulate", lambda *args: report)
    evaluation = evaluate(design, revision, {})
    trusted = {"revision": revision, "design_sha256": digest(design), "evaluation": evaluation}
    gate = qualify(tmp_path, design, revision, [], trusted)
    assert gate["status"] == "eligible", gate["blockers"]
    checklist = (tmp_path / "manufacturing-checklist.md").read_text()
    assert "## Chips accepted from KiCad's library" in checklist
    assert "Amplifier_Operational" in unescape(checklist)
    assert "https://example.com" in unescape(checklist)
    assert "## Chips accepted from KiCad" not in _checklist({"components": []}, revision, [])


def test_catalog_metadata_does_not_stale_evaluation(tmp_path, clear_chip_library, monkeypatch):
    design = {"components": [{"ref": "U1", "mpn": "LM358", "value": "LM358", "pins": {}}]}
    before = evaluate(design, "revision", {})
    other = tmp_path / "new-symbols"
    other.mkdir()
    (other / "Amplifier_Operational.kicad_sym").write_text(
        '(kicad_symbol_lib\n\t(symbol "LM358"\n'
        '\t\t(property "Description" "changed")\n'
        '\t\t(property "Datasheet" "https://example.com/changed")\n'
        '\t\t(symbol "unit" (pin input line (name "VCC")))\n\t)\n)\n')
    (other / "trace-library.json").write_text('{"version":"10.1.0","date":"2026-12-11"}')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(other))
    assert evaluate(design, "revision", {}) == before
    missing = tmp_path / "missing-symbols"
    missing.mkdir()
    (missing / "Memory_Test.kicad_sym").write_text('(kicad_symbol_lib\n\t(symbol "LM358"\n\t)\n)')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(missing))
    assert evaluate(design, "revision", {}) != before


@pytest.fixture
def simulated_board_review(monkeypatch):
    """Give the synthetic solver used by the firmware tests its matching evidence rule."""
    monkeypatch.setattr("tracecad.engineering._model_evidence", lambda _: [
        {"id": "pin-review", "about": "Fixture pin mapping", "categories": ["decision"]},
    ])


@pytest.mark.usefixtures("simulated_board_review")
@pytest.mark.parametrize("statement", [False, True])
def test_catalog_gate_download_stability(tmp_path, clear_chip_library, monkeypatch, statement):
    from test_fabrication import make_design

    design = make_design()
    design["components"][0].update(value="LM358", mpn="LM358", footprint="Package_SO:SOIC-8")
    design["components"][0].pop("mcu")
    if statement:
        design["components"][0]["non_programmable"] = {
            "mpn": "LM358", "reason": "Analog amplifier", "source": "https://example.com/lm358"}
        monkeypatch.delenv("KICAD10_SYMBOL_DIR")
    jobs, submitted = _eligible_package(tmp_path, monkeypatch, design)
    other = tmp_path / "new-symbols"
    other.mkdir()
    (other / "Amplifier_Operational.kicad_sym").write_text(
        '(kicad_symbol_lib\n\t(symbol "LM358"\n'
        '\t\t(property "Description" "changed")\n'
        '\t\t(property "Datasheet" "https://example.com/changed")\n'
        '\t\t(symbol "unit" (pin input line (name "VCC")))\n\t)\n)\n')
    (other / "trace-library.json").write_text('{"version":"10.1.0","date":"2026-12-11"}')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(other))
    assert jobs.file("project", submitted["id"], "manufacturing-submission.zip").is_file()
    missing = tmp_path / "missing-symbols"
    missing.mkdir()
    (missing / "Memory_Test.kicad_sym").write_text('(kicad_symbol_lib\n\t(symbol "LM358"\n\t)\n)')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(missing))
    if statement:
        assert jobs.file("project", submitted["id"], "manufacturing-submission.zip").is_file()
    else:
        with pytest.raises(FileNotFoundError):
            jobs.file("project", submitted["id"], "manufacturing-submission.zip")


@pytest.mark.usefixtures("simulated_board_review")
@pytest.mark.parametrize("change", ["target", "missing_rules_step"])
def test_stale_gate_is_withdrawn(tmp_path, clear_chip_library, monkeypatch, change):
    from test_fabrication import make_design

    design = make_design()
    design["components"][0].update(value="LM358", mpn="LM358", footprint="Package_SO:SOIC-8")
    design["components"][0].pop("mcu")
    jobs, submitted = _eligible_package(tmp_path, monkeypatch, design)
    if change == "target":
        design["fabrication"] = {"profile": "jlcpcb", "scope": "assembly"}
    else:
        job_path = tmp_path / "jobs" / "project" / submitted["id"] / "job.json"
        job = json.loads(job_path.read_text())
        job["gate"]["steps"] = [step for step in job["gate"]["steps"] if step["id"] != "manufacturing_rules"]
        job_path.write_text(json.dumps(job))
    assert jobs.get("project", submitted["id"])["gate"]["status"] != "eligible"
    with pytest.raises(FileNotFoundError):
        jobs.open_submission("project", submitted["id"], "manufacturing-submission.zip")
    with pytest.raises(FileNotFoundError):
        jobs.file("project", submitted["id"], "manufacturing-submission.zip")


def _eligible_package(tmp_path, monkeypatch, design):
    """Submit a manufacturing job for ``design`` and assert its gate is eligible."""
    from test_fabrication import passing_garage_runs, write_artifacts

    from tracecad import worker

    revision = "a" * 32

    class Store:
        def __init__(self):
            self.root = tmp_path
            self.source_dir = tmp_path / "source"
            self.source_dir.mkdir()
            (self.source_dir / "design.json").write_text(json.dumps(design))
            for name in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
                (self.source_dir / name).write_text("fixture")

        def inspect(self, name, rev=None):
            root = self.root / "jobs" / name
            saved = [json.loads(path.read_text()) for path in root.glob("*/job.json")]
            return {"name": name, "revision": revision, "design": design, "findings": [], "jobs": saved}

        def source(self, name, rev):
            return self.source_dir

        def job_dir(self, name, job_id):
            return self.root / "jobs" / name / job_id

        def evidence_dir(self, name):
            return self.root / "evidence" / name

        @contextmanager
        def release_read(self, name, rev):
            yield design

        def list(self):
            return [{"name": "project"}]

    store = Store()
    monkeypatch.setattr(worker.shutil, "which", lambda _: "/bin/true")
    monkeypatch.setattr(worker, "prepare_libraries", lambda _: None)
    monkeypatch.setattr(worker, "_ground_plane_findings", lambda *args: [])
    monkeypatch.setattr(worker._Job, "checks", lambda job: setattr(job, "board_filled", True))
    monkeypatch.setattr(worker._Job, "manufacturing", lambda job, layers: write_artifacts(job.artifacts, design))
    report = {"revision": revision, "design_sha256": digest(design), "profile": "garage",
              "passed": True, "blockers": [], "runs": passing_garage_runs()}
    monkeypatch.setattr("tracecad.qualification.simulate", lambda *args: report)
    jobs = Jobs(store)
    submitted = jobs.submit("project", revision, "manufacturing")
    assert jobs.run_once()
    assert jobs.get("project", submitted["id"])["gate"]["status"] == "eligible"
    assert jobs.file("project", submitted["id"], "manufacturing-submission.zip").is_file()
    return jobs, submitted


def test_checklist_renders_reason_as_literal_text():
    reason = "# title | `code` [link](https://example.com) <tag>"
    design = {"components": [{"ref": "U1", "mpn": "LM358", "value": "LM358",
                              "non_programmable": {"mpn": "LM358", "reason": reason,
                                                   "source": "https://example.com/data.pdf"}}]}
    checklist = _checklist(design, "a" * 32, [])
    assert_escaped_literal(checklist, reason)


def test_checklist_renders_source_as_literal_text():
    source = "https://example.com/a_(b)?x=[y]&z=*bold*"
    design = {"components": [{"ref": "U1", "mpn": "LM358", "value": "LM358",
                              "non_programmable": {"mpn": "LM358", "reason": "analog",
                                                   "source": source}}]}
    checklist = _checklist(design, "a" * 32, [])
    assert_escaped_literal(checklist, source)


def test_checklist_states_when_no_non_programmable_declarations():
    checklist = _checklist({"components": []}, "a" * 32, [])
    assert "## Non-programmable declarations\n\n- None.\n" in checklist


FINGERPRINT = "f" * 64
UNTRUSTED = ["firmware: trusted current qualification required"]


def firmware_step(gate):
    return next(step for step in gate["steps"] if step["id"] == "firmware")


def coverage(status, **extra):
    return {"ref": "U1", "scenario": "functional", "status": status, "detail": f"Run result: {status}", **extra}


@pytest.fixture
def manufacturing_case(tmp_path, monkeypatch):
    """A board with an ESP32 whose every other gate passes, and the binding of a firmware evaluation to it."""
    from test_fabrication import make_design, passing_garage_runs, write_artifacts

    design = make_design()
    revision = "a" * 32
    write_artifacts(tmp_path, design)
    report = {"revision": revision, "design_sha256": digest(design), "profile": "garage",
              "passed": True, "blockers": [], "runs": passing_garage_runs()}
    monkeypatch.setattr("tracecad.qualification.simulate", lambda *args: report)

    def bind(snapshot):
        return {"revision": revision, "design_sha256": digest(design), "evaluation": evaluate(design, revision, snapshot)}

    return tmp_path, design, revision, bind


@pytest.mark.parametrize(("rows", "status"), [
    ([], "skipped"),
    ([coverage("pass")], "pass"),
    ([coverage("pass"), coverage("exception", exception={"reason": "bench"})], "exception"),
    ([coverage("pass"), coverage("missing")], "skipped"),
    ([coverage("unknown")], "skipped"),
    ([coverage("unsupported")], "skipped"),
    ([coverage("error")], "skipped"),
    ([coverage("pass"), coverage("error")], "skipped"),
])
def test_release_summary_allows_everything_but_failures(rows, status):
    assert release_firmware_summary({"fingerprint": FINGERPRINT, "rows": rows}) == {
        "valid": True, "status": status, "failed_rows": [], "reasons": []}


def test_release_summary_reports_each_failed_row():
    failed = [coverage("fail"), {"ref": "U2", "scenario": "old", "status": "fail"}]
    summary = release_firmware_summary({"fingerprint": FINGERPRINT, "rows": [coverage("pass"), *failed]})
    assert summary == {"valid": True, "status": "fail", "failed_rows": failed, "reasons": [
        "firmware: U1: functional: Run result: fail", "firmware: U2: old: failed"]}


@pytest.mark.parametrize("evaluation", [
    None, {}, [], {"fingerprint": int("1" * 64), "rows": []}, {"fingerprint": FINGERPRINT}, {"fingerprint": "f" * 63, "rows": []},
    {"fingerprint": FINGERPRINT + "\n", "rows": []}, {"fingerprint": FINGERPRINT, "rows": {}},
    {"fingerprint": FINGERPRINT, "rows": ["pass"]}, {"fingerprint": FINGERPRINT, "rows": [coverage("green")]},
    {"fingerprint": FINGERPRINT, "rows": [coverage(["pass"])]}, {"fingerprint": FINGERPRINT, "rows": [coverage("exception")]},
])
def test_release_summary_refuses_malformed_evaluations(evaluation):
    assert release_firmware_summary(evaluation) == {
        "valid": False, "status": "invalid", "failed_rows": [], "reasons": UNTRUSTED}


def test_unclassified_chip_does_not_block_but_stale_binding_does():
    design = {"components": [{"ref": "U1", "value": "mystery", "pins": {}}]}
    revision = "a" * 32
    trusted = {"revision": revision, "design_sha256": digest(design), "evaluation": evaluate(design, revision, {})}
    assert _firmware_reasons(design, revision, None) == []
    assert _firmware_reasons(design, revision, trusted) == []
    assert _firmware_reasons(design, "b" * 32, trusted) == UNTRUSTED


@pytest.mark.parametrize("change", [
    {"revision": "b" * 32}, {"design_sha256": "0" * 64}, {"evaluation": None}, {"evaluation": {"rows": []}},
])
def test_untrusted_firmware_binding_blocks_manufacturing(manufacturing_case, change):
    from tracecad.manufacturing import qualify

    directory, design, revision, bind = manufacturing_case
    gate = qualify(directory, design, revision, [], {**bind({}), **change})
    assert gate["status"] == "blocked"
    assert firmware_step(gate)["status"] == "fail"
    assert firmware_step(gate)["detail"] == UNTRUSTED[0]
    assert "- Blocked: the firmware qualification is not trusted" in (directory / "manufacturing-checklist.md").read_text()
    assert not (directory / "manufacturing-submission.zip").exists()


def stop_waiting(ledger, run_id):
    ledger.ask_to_stop(run_id, "owner")


def stop_running(ledger, run_id):
    ledger.claim("local")
    assert ledger.ask_to_stop(run_id, "owner")
    ledger.settle(run_id, STOPPED, 1.0)
    ledger.abandon(run_id)


def abandon(ledger, run_id):
    ledger.claim("local")
    ledger.abandon(run_id)


@pytest.mark.parametrize("has_failed_before", [False, True])
@pytest.mark.parametrize("end_early", [stop_waiting, stop_running, abandon])
def test_run_that_ends_early_is_skipped_but_never_hides_a_failure(tmp_path, end_early, has_failed_before):
    design = {"components": [{"ref": "U1", "mpn": "NINA-W106-00B", "pins": {"7": "signal"}}]}
    revision = "a" * 32
    ledger = Ledger(tmp_path / "lab")
    ledger.assign(revision, "U1", "nina-w106-00b", "b" * 64)
    ledger.save_scenario(revision, "U1", {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]})

    def enqueue():
        return ledger.enqueue(revision, digest(design), "U1", "functional", "qualification", "local")["id"]

    if has_failed_before:
        failed = enqueue()
        ledger.claim("local")
        ledger.finish(failed, "fail", [{"status": "fail"}], "engine")
    ended = enqueue()
    end_early(ledger, ended)
    snapshot = ledger.snapshot(revision)
    assert next(run for run in snapshot["runs"] if run["id"] == ended)["status"] == "error"
    evaluation = evaluate(design, revision, snapshot)
    assert evaluation["rows"][0]["status"] == ("fail" if has_failed_before else "error")
    assert release_firmware_summary(evaluation)["status"] == ("fail" if has_failed_before else "skipped")


@pytest.mark.parametrize("replaced", [False, True])
def test_unresolved_failed_run_blocks_manufacturing(manufacturing_case, tmp_path, replaced):
    from tracecad.manufacturing import qualify

    directory, design, revision, bind = manufacturing_case
    ledger = Ledger(tmp_path / "lab")
    ledger.assign(revision, "U1", "esp32-mini-1-n4", "b" * 64)
    ledger.save_scenario(revision, "U1", {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]})
    run = ledger.enqueue(revision, digest(design), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "fail", [{"status": "fail"}], "engine")
    if replaced:
        ledger.assign(revision, "U1", "esp32-mini-1-n4", "c" * 64)
    gate = qualify(directory, design, revision, [], bind(ledger.snapshot(revision)))
    detail = "Unresolved historical failed test" if replaced else "Unresolved failed test"
    assert gate["status"] == "blocked"
    assert firmware_step(gate)["status"] == "fail"
    assert firmware_step(gate)["detail"] == f"firmware: U1: functional: {detail}"
    assert f"\n- U1: functional: {detail}\n" in (directory / "manufacturing-checklist.md").read_text()
    assert not (directory / "manufacturing-submission.zip").exists()


def test_non_mcu_does_not_require_firmware_evaluation():
    assert not _firmware_reasons({"components": []}, "a" * 32, None)


def test_lm358_classification_allows_full_manufacturing_gate(tmp_path, monkeypatch):
    from test_fabrication import make_design, passing_garage_runs, write_artifacts

    from tracecad.manufacturing import qualify

    design = make_design()
    design["components"][0].update(value="LM358", mpn="LM358", footprint="Package_SO:SOIC-8")
    design["components"][0].pop("mcu")
    revision = "a" * 32
    write_artifacts(tmp_path, design)
    report = {"revision": revision, "design_sha256": digest(design), "profile": "garage",
              "passed": True, "blockers": [], "runs": passing_garage_runs()}
    monkeypatch.setattr("tracecad.qualification.simulate", lambda *args: report)
    evaluation = evaluate(design, revision, {})
    trusted = {"revision": revision, "design_sha256": digest(design), "evaluation": evaluation}
    assert qualify(tmp_path, design, revision, [], trusted)["status"] == "eligible"
    statement = {"mpn": "LM358", "reason": "Analog amplifier", "source": "https://example.com/lm358.pdf"}
    design["components"][0]["non_programmable"] = statement
    report["design_sha256"] = digest(design)
    evaluation = evaluate(design, revision, {})
    trusted = {"revision": revision, "design_sha256": digest(design), "evaluation": evaluation}
    gate = qualify(tmp_path, design, revision, [], trusted)
    assert gate["status"] == "eligible", gate["blockers"]
    assert firmware_step(gate)["status"] == "skipped"
    checklist = (tmp_path / "manufacturing-checklist.md").read_text()
    assert "LM358" in checklist and statement["source"] in unescape(checklist) and "not checked" in checklist


@pytest.mark.parametrize("is_bound", [False, True])
def test_unassigned_mcu_skips_firmware_and_allows_manufacturing(manufacturing_case, is_bound):
    from tracecad.manufacturing import qualify

    directory, design, revision, bind = manufacturing_case
    (directory / "firmware-qualification.json").write_text('{"status":"pass"}')
    gate = qualify(directory, design, revision, [], bind({}) if is_bound else None)
    assert gate["status"] == "eligible", gate["blockers"]
    assert firmware_step(gate)["status"] == "skipped"
    assert firmware_step(gate)["detail"] == "Optional — no failed firmware runs."
    assert (directory / "manufacturing-submission.zip").is_file()
    assert (directory / "firmware-qualification.json").exists() is is_bound
    section = (directory / "manufacturing-checklist.md").read_text().split("## Firmware qualification\n")[1].split("\n## ")[0]
    assert "Optional" in section and "not verified" in section
    assert "pass" not in section.lower()


@pytest.mark.parametrize("identifier", [
    "checks", "simulation", "firmware", "manufacturing_rules", "review_package", "submission_package",
])
def test_only_the_firmware_step_may_be_skipped(manufacturing_case, identifier):
    from tracecad.jobs import _complete_steps
    from tracecad.manufacturing import qualify, verify_first_article

    directory, design, revision, bind = manufacturing_case
    approval = {"revision": revision, "fingerprint": "a" * 64, "approved_by": "owner",
                "approved_at": "2026-01-01T00:00:00Z", "deferred": []}
    gate = qualify(directory, design, revision, [], bind({}), first_article=approval)
    assert gate["status"] == "eligible", gate["blockers"]
    assert _complete_steps(gate, revision)
    verify_first_article(directory, design, revision, gate)
    next(step for step in gate["steps"] if step["id"] == identifier)["status"] = "skipped"
    is_firmware = identifier == "firmware"
    assert _complete_steps(gate, revision) is is_firmware
    if not is_firmware:
        with pytest.raises(ValueError):
            verify_first_article(directory, design, revision, gate)
    firmware_step(gate)["status"] = "fail"
    assert not _complete_steps(gate, revision)


def test_blocked_gate_reports_board_only_features(tmp_path, monkeypatch):
    from test_fabrication import make_design

    from tracecad.manufacturing import qualify

    design = make_design()
    design["components"].append({"ref": "H1", "assembly": "board-only", "x": 5, "y": 5})
    monkeypatch.setattr("tracecad.qualification.simulate", lambda *args: {
        "passed": False, "blockers": ["unavailable"],
    })
    gate = qualify(tmp_path, design, "a" * 32, [])
    assert gate["excluded"] == ["H1"]
    assert gate["status"] == "blocked"


@pytest.mark.parametrize("decision", ["pass", "exception"])
def test_current_qualified_firmware_allows_gate(tmp_path, decision):
    design = {"name": "board", "components": [
        {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "signal"},
         "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "source": "https://example.com/mcu"}}
    ]}
    revision = "a" * 32
    ledger = Ledger(tmp_path / "lab")
    ledger.assign(revision, "U1", "esp32-mini-1-n4", "b" * 64)
    scenario = {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]}
    ledger.save_scenario(revision, "U1", scenario)
    if decision == "pass":
        run = ledger.enqueue(revision, digest(design), "U1", "functional", "qualification", "local")
        ledger.claim("local")
        ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
        evaluation = evaluate(design, revision, ledger.snapshot(revision))
    else:
        before = evaluate(design, revision, ledger.snapshot(revision))
        evaluation = record_exception(ledger, design, revision, "U1", "functional", "hardware",
                                      "bench verified", "owner", before["fingerprint"])
    assert evaluation["status"] == decision
    trusted = {"revision": revision, "design_sha256": digest(design), "evaluation": evaluation}
    assert not _firmware_reasons(design, revision, trusted)
    assert _firmware_reasons(design, "c" * 32, trusted)
    assert _firmware_reasons({**design, "name": "changed"}, revision, trusted)


@pytest.mark.usefixtures("simulated_board_review")
@pytest.mark.parametrize("decision", ["pass", "exception"])
def test_job_archives_real_lab_decision_and_invalidates_changed_evidence(tmp_path, monkeypatch, decision):
    from test_fabrication import make_design, passing_garage_runs, write_artifacts

    from tracecad import worker

    design = make_design()
    revision = "a" * 32

    class Store:
        def __init__(self):
            self.root = tmp_path
            self.source_dir = tmp_path / "source"
            self.source_dir.mkdir()
            (self.source_dir / "design.json").write_text(json.dumps(design))
            for name in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
                (self.source_dir / name).write_text("fixture")

        def inspect(self, name, rev=None, *, include_revision_created_at: bool = False):
            assert name == "project" and rev in (None, revision)
            root = self.root / "jobs" / name
            saved_jobs = [json.loads(path.read_text()) for path in root.glob("*/job.json")]
            return {"name": name, "revision": revision, "design": design,
                    "findings": [], "jobs": saved_jobs}

        def source(self, name, rev):
            self.inspect(name, rev)
            return self.source_dir

        def job_dir(self, name, job_id):
            return self.root / "jobs" / name / job_id

        def evidence_dir(self, name):
            return self.root / "evidence" / name

        def notes_dir(self, name):
            return self.root / "notes" / name

        @contextmanager
        def release_read(self, name, rev):
            if rev != revision:
                raise RuntimeError("revision conflict")
            yield design

        def list(self):
            return [{"name": "project"}]

    store = Store()
    ledger = ledger_for(store, "project")
    ledger.assign(revision, "U1", "esp32-mini-1-n4", "b" * 64)
    scenario = {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]}
    ledger.save_scenario(revision, "U1", scenario)
    lab = Lab(store, "local")
    if decision == "pass":
        run = ledger.enqueue(revision, digest(design), "U1", "functional", "qualification", "local")
        ledger.claim("local")
        ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine", serial=b"private marker")
    else:
        current = lab.qualification("project", revision)
        record_exception(ledger, design, revision, "U1", "functional", "hardware",
                         "bench verified", "owner", current["fingerprint"])

    monkeypatch.setattr(worker.shutil, "which", lambda _: "/bin/true")
    monkeypatch.setattr(worker, "prepare_libraries", lambda _: None)
    monkeypatch.setattr(worker, "_ground_plane_findings", lambda *args: [])
    monkeypatch.setattr(worker._Job, "checks", lambda job: setattr(job, "board_filled", True))
    monkeypatch.setattr(worker._Job, "manufacturing", lambda job, layers: write_artifacts(job.artifacts, design))
    report = {"revision": revision, "design_sha256": digest(design), "profile": "garage",
              "passed": True, "blockers": [], "runs": passing_garage_runs()}
    monkeypatch.setattr("tracecad.qualification.simulate", lambda *args: report)
    jobs = Jobs(store)
    submitted = jobs.submit("project", revision, "manufacturing")
    assert jobs.run_once()
    result = jobs.get("project", submitted["id"])
    assert result["gate"]["status"] == "eligible", result
    assert result["gate"]["firmware"]["status"] == decision
    assert next(step for step in result["gate"]["steps"] if step["id"] == "firmware")["status"] == "pass"
    submission = jobs.file("project", submitted["id"], "manufacturing-submission.zip")
    review = jobs.file("project", submitted["id"], "manufacturing-review.zip")
    for archive_path in (submission, review):
        with zipfile.ZipFile(archive_path) as archive:
            assert all(b"private marker" not in archive.read(name) for name in archive.namelist()
                       if not name.endswith("/"))
            saved = json.loads(archive.read("firmware-qualification.json"))
            assert saved["evaluation"] == lab.qualification("project", revision)
            if decision == "exception":
                assert saved["evaluation"]["rows"][0]["exception"]["reason"] == "bench verified"
            else:
                archived_run = next(item for item in saved["snapshot"]["runs"] if item["id"] == run["id"])
                assert archived_run["origin"] == "local"
                assert archived_run["engine"] == "engine"
                assert archived_run["image"] == "b" * 64

    from tracecad.api import create_app

    client = TestClient(create_app(store, None), base_url="http://localhost")
    project_paths = ["/api/projects/project", f"/api/projects/project/revisions/{revision}"]
    for path in project_paths:
        assert client.get(path).json()["jobs"][0]["gate"]["status"] == "eligible"
    download_path = f"/api/projects/project/jobs/{submitted['id']}/files/manufacturing-submission.zip"
    assert client.get(download_path).status_code == 200

    run = ledger.enqueue(revision, digest(design), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "fail", [{"status": "fail"}], "engine")
    assert jobs.get("project", submitted["id"])["gate"]["status"] == "blocked"
    with pytest.raises(FileNotFoundError):
        jobs.open_submission("project", submitted["id"])
    for path in project_paths:
        result = client.get(path)
        assert result.status_code == 200
        stale = result.json()["jobs"][0]
        assert stale["gate"]["status"] == "blocked"
        assert "manufacturing-submission.zip" not in stale["files"]
    with pytest.raises(FileNotFoundError):
        jobs.file("project", submitted["id"], "manufacturing-submission.zip")
    assert client.get(download_path).status_code == 404
