import json
import zipfile
from contextlib import contextmanager
from html import unescape

import pytest
from fastapi.testclient import TestClient

from tracecad.firmware.ledger import Ledger
from tracecad.firmware.qualification import digest, evaluate
from tracecad.firmware.service import Lab, ledger_for
from tracecad.jobs import Jobs
from tracecad.manufacturing import SUBMISSION, qualify
from tracecad.pcbway import checklist, firmware_blockers

NO_CASES = {"passed": 0, "cases": 0}


def kinds(design, revision, firmware):
    return [blocker["kind"] for blocker in firmware_blockers(design, revision, firmware)]


def test_clear_chips_pass_manufacturing_and_appear_safely(tmp_path, monkeypatch, clear_chip_library):
    from test_pcbway import make_design, passing_garage_runs, write_artifacts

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
    assert gate["status"] == "needs_sign_off", gate["blockers"]
    text = (tmp_path / "pcbway-checklist.md").read_text()
    assert "## Chips accepted from KiCad's library" in text
    assert "Amplifier&#95;Operational" in text
    assert "https&#58;&#47;&#47;example&#46;com" in text
    assert "## Chips accepted from KiCad" not in checklist({"components": []}, revision, [], NO_CASES)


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


@pytest.mark.parametrize("statement", [False, True])
def test_catalog_gate_download_stability(tmp_path, clear_chip_library, monkeypatch, statement):
    from test_pcbway import make_design, passing_garage_runs, write_artifacts

    from tracecad import worker

    design = make_design()
    design["components"][0].update(value="LM358", mpn="LM358", footprint="Package_SO:SOIC-8")
    design["components"][0].pop("mcu")
    if statement:
        design["components"][0]["non_programmable"] = {
            "mpn": "LM358", "reason": "Analog amplifier", "source": "https://example.com/lm358"}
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

    if statement:
        monkeypatch.delenv("KICAD10_SYMBOL_DIR")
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
    assert jobs.get("project", submitted["id"])["gate"]["status"] == "needs_sign_off"
    assert jobs.sign_off("project", submitted["id"], "")["gate"]["status"] == "signed_off"
    assert jobs.file("project", submitted["id"], "pcbway-submission.zip").is_file()
    other = tmp_path / "new-symbols"
    other.mkdir()
    (other / "Amplifier_Operational.kicad_sym").write_text(
        '(kicad_symbol_lib\n\t(symbol "LM358"\n'
        '\t\t(property "Description" "changed")\n'
        '\t\t(property "Datasheet" "https://example.com/changed")\n'
        '\t\t(symbol "unit" (pin input line (name "VCC")))\n\t)\n)\n')
    (other / "trace-library.json").write_text('{"version":"10.1.0","date":"2026-12-11"}')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(other))
    assert jobs.file("project", submitted["id"], "pcbway-submission.zip").is_file()
    missing = tmp_path / "missing-symbols"
    missing.mkdir()
    (missing / "Memory_Test.kicad_sym").write_text('(kicad_symbol_lib\n\t(symbol "LM358"\n\t)\n)')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(missing))
    if statement:
        assert jobs.file("project", submitted["id"], "pcbway-submission.zip").is_file()
    else:
        with pytest.raises(FileNotFoundError):
            jobs.file("project", submitted["id"], "pcbway-submission.zip")


def test_checklist_renders_reason_as_literal_text():
    reason = "# title | `code` [link](https://example.com) <tag>"
    design = {"components": [{"ref": "U1", "mpn": "LM358", "value": "LM358",
                              "non_programmable": {"mpn": "LM358", "reason": reason,
                                                   "source": "https://example.com/data.pdf"}}]}
    text = checklist(design, "a" * 32, [], NO_CASES)
    assert "&#35; title &#124; &#96;code&#96;" in text
    assert "&#91;link&#93;&#40;https&#58;&#47;&#47;example&#46;com&#41;" in text
    assert "&#60;tag&#62;" in text


def test_checklist_renders_source_as_literal_text():
    source = "https://example.com/a_(b)?x=[y]&z=*bold*"
    design = {"components": [{"ref": "U1", "mpn": "LM358", "value": "LM358",
                              "non_programmable": {"mpn": "LM358", "reason": "analog",
                                                   "source": source}}]}
    text = checklist(design, "a" * 32, [], NO_CASES)
    assert "https&#58;&#47;&#47;example&#46;com&#47;a&#95;&#40;b&#41;" in text
    assert "&#91;y&#93;&#38;z&#61;&#42;bold&#42;" in text


def test_checklist_states_when_no_non_programmable_declarations():
    text = checklist({"components": []}, "a" * 32, [], NO_CASES)
    assert "## Non-programmable declarations\n\n- None.\n" in text


def test_missing_and_stale_firmware_evaluation_block():
    design = {"components": [{"ref": "U1", "value": "mystery", "pins": {}}]}
    revision = "a" * 32
    evaluation = evaluate(design, revision, {})
    trusted = {"revision": revision, "design_sha256": digest(design), "evaluation": evaluation}
    assert kinds(design, revision, None) == ["broken"]
    assert kinds(design, revision, trusted) == ["firmware"]
    assert kinds(design, "b" * 32, trusted) == ["broken"]


@pytest.mark.parametrize("change", [
    {"rows": []}, {"rows": None}, {"rows": ["pass"]}, {"fingerprint": "short"}, {"blockers": ["U1: hidden"]},
    {"status": "blocked"}, {"status": "exception"},
])
def test_firmware_results_that_contradict_themselves_are_broken(change):
    design = {"components": [{"ref": "U1", "value": "mystery", "pins": {}}]}
    evaluation = {"status": "pass", "blockers": [], "fingerprint": "a" * 64,
                  "rows": [{"ref": "U1", "scenario": "functional", "status": "pass", "detail": "Run result: pass"}]}
    trusted = {"revision": "a" * 32, "design_sha256": digest(design), "evaluation": evaluation}
    assert kinds(design, "a" * 32, trusted) == []
    assert kinds(design, "a" * 32, {**trusted, "evaluation": {**evaluation, **change}}) == ["broken"]


def test_every_firmware_test_that_did_not_pass_is_one_blocker():
    design = {"components": [{"ref": "U1", "value": "mystery", "pins": {}}]}
    rows = [{"ref": "U1", "scenario": status, "status": status, "detail": f"Detail {status}"}
            for status in ("pass", "fail", "missing", "unknown", "unsupported")]
    evaluation = {"status": "blocked", "blockers": ["some"], "fingerprint": "a" * 64, "rows": rows}
    trusted = {"revision": "a" * 32, "design_sha256": digest(design), "evaluation": evaluation}
    blockers = firmware_blockers(design, "a" * 32, trusted)
    assert [blocker["kind"] for blocker in blockers] == ["error", "firmware", "firmware", "firmware"]
    assert (blockers[0]["ref"], blockers[0]["message"]) == ("U1", "U1: fail: Detail fail")


def test_non_mcu_does_not_require_firmware_evaluation():
    assert kinds({"components": []}, "a" * 32, None) == []


def test_lm358_classification_allows_full_manufacturing_gate(tmp_path, monkeypatch):
    from test_pcbway import make_design, passing_garage_runs, write_artifacts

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
    assert [(point["kind"], point["ref"]) for point in gate["points"]] == [("firmware", "U1")]
    statement = {"mpn": "LM358", "reason": "Analog amplifier", "source": "https://example.com/lm358.pdf"}
    design["components"][0]["non_programmable"] = statement
    report["design_sha256"] = digest(design)
    evaluation = evaluate(design, revision, {})
    trusted = {"revision": revision, "design_sha256": digest(design), "evaluation": evaluation}
    gate = qualify(tmp_path, design, revision, [], trusted)
    assert gate["status"] == "needs_sign_off" and gate["points"] == []
    text = (tmp_path / "pcbway-checklist.md").read_text()
    assert "LM358" in text and statement["source"] in unescape(text) and "not checked" in text


def test_standalone_manufacturing_blocks_mcu_without_trusted_evaluation(tmp_path, monkeypatch):
    from test_pcbway import make_design, passing_garage_runs, write_artifacts

    design = make_design()
    revision = "a" * 32
    write_artifacts(tmp_path, design)
    (tmp_path / "firmware-qualification.json").write_text('{"status":"pass"}')
    report = {"revision": revision, "design_sha256": digest(design), "profile": "garage",
              "passed": True, "blockers": [], "runs": passing_garage_runs()}
    monkeypatch.setattr("tracecad.qualification.simulate", lambda *args: report)
    gate = qualify(tmp_path, design, revision, [])
    assert gate["status"] == "blocked"
    assert [(item["step"], item["kind"]) for item in gate["blockers"]] == [("firmware", "broken")]
    assert not (tmp_path / "firmware-qualification.json").exists()
    assert not (tmp_path / "pcbway-submission.zip").exists()


def test_current_qualified_firmware_allows_gate(tmp_path):
    design = {"name": "board", "components": [
        {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "signal"},
         "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "source": "https://example.com/mcu"}}
    ]}
    revision = "a" * 32
    ledger = Ledger(tmp_path / "lab")
    ledger.assign(revision, "U1", "esp32-mini-1-n4", "b" * 64)
    scenario = {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]}
    ledger.save_scenario(revision, "U1", scenario)
    run = ledger.enqueue(revision, digest(design), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    evaluation = evaluate(design, revision, ledger.snapshot(revision))
    assert evaluation["status"] == "pass"
    trusted = {"revision": revision, "design_sha256": digest(design), "evaluation": evaluation}
    assert kinds(design, revision, trusted) == []
    assert kinds(design, "c" * 32, trusted) == ["broken"]
    assert kinds({**design, "name": "changed"}, revision, trusted) == ["broken"]


def test_job_archives_real_lab_results_and_invalidates_changed_evidence(tmp_path, monkeypatch):
    from test_pcbway import make_design, passing_garage_runs, write_artifacts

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

        def inspect(self, name, rev=None):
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
    run = ledger.enqueue(revision, digest(design), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine", serial=b"private marker")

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
    assert result["gate"]["status"] == "needs_sign_off", result
    assert result["gate"]["firmware"]["status"] == "pass"
    assert next(step for step in result["gate"]["steps"] if step["id"] == "firmware")["status"] == "pass"
    assert SUBMISSION not in result["files"]
    jobs.sign_off("project", submitted["id"], "")
    submission = jobs.file("project", submitted["id"], "pcbway-submission.zip")
    review = jobs.file("project", submitted["id"], "pcbway-review.zip")
    for archive_path in (submission, review):
        with zipfile.ZipFile(archive_path) as archive:
            assert all(b"private marker" not in archive.read(name) for name in archive.namelist()
                       if not name.endswith("/"))
            saved = json.loads(archive.read("firmware-qualification.json"))
            assert saved["evaluation"] == lab.qualification("project", revision)
            archived_run = next(item for item in saved["snapshot"]["runs"] if item["id"] == run["id"])
            assert archived_run["origin"] == "local"
            assert archived_run["engine"] == "engine"
            assert archived_run["image"] == "b" * 64

    from tracecad.api import create_app

    client = TestClient(create_app(store, None), base_url="http://localhost")
    project_paths = ["/api/projects/project", f"/api/projects/project/revisions/{revision}"]
    for path in project_paths:
        assert client.get(path).json()["jobs"][0]["gate"]["status"] == "signed_off"
    download_path = f"/api/projects/project/jobs/{submitted['id']}/files/pcbway-submission.zip"
    assert client.get(download_path).status_code == 200

    run = ledger.enqueue(revision, digest(design), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "fail", [{"status": "fail"}], "engine")
    assert jobs.get("project", submitted["id"])["gate"]["status"] == "blocked"
    for path in project_paths:
        result = client.get(path)
        assert result.status_code == 200
        stale = result.json()["jobs"][0]
        assert stale["gate"]["status"] == "blocked"
        assert "pcbway-submission.zip" not in stale["files"]
    with pytest.raises(FileNotFoundError):
        jobs.file("project", submitted["id"], "pcbway-submission.zip")
    assert client.get(download_path).status_code == 404
