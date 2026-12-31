import json
import logging
import threading
from contextlib import contextmanager

import pytest
import sexpdata

from tracecad.jobs import Jobs

SOURCE_FILES = ("design.json", "board.kicad_pro", "board.kicad_sch", "board.kicad_pcb")


class Store:
    def __init__(self, root):
        self.root = root
        self.revision = "a" * 32
        self.source_dir = root / "revision"
        self.source_dir.mkdir()
        for name in SOURCE_FILES:
            (self.source_dir / name).write_text(name)

    def list(self):
        return [{"name": "project", "revision": self.revision}]

    def inspect(self, name, revision=None):
        if name != "project" or (revision is not None and revision != self.revision):
            raise FileNotFoundError
        return {"name": name, "revision": self.revision}

    def source(self, name, revision):
        self.inspect(name, revision)
        return self.source_dir

    def job_dir(self, name, job_id):
        self.inspect(name)
        return self.root / "jobs" / name / job_id

    def evidence_dir(self, name):
        return self.root / "evidence" / name

    @contextmanager
    def release_read(self, name, revision):
        if revision != self.revision:
            raise RuntimeError("revision conflict")
        yield self.inspect(name, revision)["design"]


def test_refreshed_only_reads_eligible_jobs(monkeypatch):
    jobs = Jobs(None)
    calls = []
    monkeypatch.setattr(jobs, "get", lambda name, identifier: calls.append((name, identifier)) or {"id": identifier})
    blocked = {"id": "blocked", "gate": {"status": "blocked"}}
    project = {"name": "board", "jobs": [blocked, {"id": "eligible", "revision": "1" * 32, "created_at": "2026-01-01",
                                                  "gate": {"status": "eligible"}}]}
    result = jobs.refreshed(project)
    assert result["jobs"][0] is blocked
    assert calls == [("board", "eligible")]
    assert project["jobs"][1]["gate"]["status"] == "eligible"


def test_refreshed_withdraws_older_revisions_without_reading_jobs(monkeypatch):
    jobs = Jobs(None)
    calls = []
    rows = [{"id": str(i), "revision": str(i), "kind": "manufacturing", "created_at": "2020",
             "gate": {"status": "eligible", "submission_files": ["manufacturing-submission.zip"]},
             "files": ["manufacturing-submission.zip"]} for i in range(3)]
    monkeypatch.setattr(jobs, "get", lambda name, identifier: calls.append(identifier) or rows[int(identifier)])
    result = jobs.refreshed({"name": "project", "history": ["2", "1", "0"], "jobs": rows})
    assert calls == ["2"]
    assert [row["gate"]["status"] for row in result["jobs"]] == ["blocked", "blocked", "eligible"]
    assert rows[0]["gate"]["status"] == "eligible"
    assert result["jobs"][0]["gate"]["submission_files"] == []
    assert result["jobs"][0]["files"] == []


@pytest.mark.parametrize("missing", ["id", "revision", "created_at"])
@pytest.mark.parametrize("status", ["blocked", "eligible"])
@pytest.mark.parametrize("invalid", [None, 12, "missing"])
def test_refreshed_handles_missing_manufacturing_identity(missing, status, invalid):
    job = {"id": "a" * 32, "revision": "b" * 32, "created_at": "2026", "kind": "manufacturing",
           "gate": {"status": status}, "files": []}
    if invalid == "missing":
        job.pop(missing)
    else:
        job[missing] = invalid
    result = Jobs(None).refreshed({"name": "board", "jobs": [job]})["jobs"][0]
    assert result["gate"]["status"] == "blocked"


def test_refreshed_withdraws_a_superseded_attempt_without_history(monkeypatch):
    jobs = Jobs(None)
    older = {"id": "old", "revision": "rev", "kind": "manufacturing", "created_at": "1",
             "gate": {"status": "eligible", "submission_files": []}, "files": []}
    newer = {"id": "new", "revision": "rev", "kind": "manufacturing", "created_at": "2"}
    monkeypatch.setattr(jobs, "get", lambda *_: pytest.fail("superseded job was read"))
    result = jobs.refreshed({"name": "project", "jobs": [older, newer]})
    assert result["jobs"][0]["gate"]["status"] == "blocked"


def test_refreshed_withdraws_tied_manufacturing_attempts(monkeypatch):
    jobs = Jobs(None)
    rows = [{"id": identifier, "revision": "rev", "kind": "manufacturing", "created_at": "1",
             "gate": {"status": "eligible"}, "files": []} for identifier in ("first", "second")]
    monkeypatch.setattr(jobs, "get", lambda *_: pytest.fail("superseded job was read"))
    result = jobs.refreshed({"name": "project", "jobs": rows})
    assert all(row["gate"]["status"] == "blocked" for row in result["jobs"])


@pytest.mark.parametrize(("key", "value"), [("revision", []), ("created_at", []), ("revision", None), ("created_at", None)])
def test_refreshed_preserves_blocked_and_withdraws_malformed_eligible_jobs(key, value, monkeypatch):
    jobs = Jobs(None)
    blocked = {"id": "blocked", "kind": "manufacturing", "revision": "rev", "created_at": "1",
               "gate": {"status": "blocked"}, key: value}
    eligible = {"id": "eligible", "kind": "manufacturing", "revision": "rev", "created_at": "1",
                "gate": {"status": "eligible", "submission_files": ["manufacturing-submission.zip"]},
                "files": ["manufacturing-submission.zip"], key: value}
    monkeypatch.setattr(jobs, "get", lambda *_: pytest.fail("malformed job was read"))
    result = jobs.refreshed({"name": "project", "jobs": [blocked, eligible]})
    assert result["jobs"][0] is blocked
    withdrawn = result["jobs"][1]
    assert withdrawn["gate"]["status"] == "blocked"
    assert withdrawn["gate"]["blockers"][0]["message"] == "Qualification evidence changed or is unavailable."
    assert withdrawn["gate"]["submission_files"] == []
    assert withdrawn["files"] == []


def test_project_api_reads_malformed_job_revisions(tmp_path):
    from fastapi.testclient import TestClient

    from tracecad.api import create_app
    from tracecad.cli import example
    from tracecad.store import Store as ProjectStore

    store = ProjectStore(tmp_path)
    store.save(example("led-circuit"), None)
    for identifier, status in (("a" * 32, "blocked"), ("b" * 32, "eligible")):
        folder = store.job_dir("led-circuit", identifier)
        folder.mkdir(parents=True)
        job = {"id": identifier, "revision": [], "kind": "manufacturing", "created_at": "2020",
               "gate": {"status": status, "submission_files": []}, "files": []}
        (folder / "job.json").write_text(json.dumps(job))
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    response = client.get("/api/projects/led-circuit", headers={"Authorization": "Bearer secret"})
    assert response.status_code == 200
    rows = {row["id"]: row for row in response.json()["jobs"]}
    assert rows["a" * 32]["gate"]["status"] == "blocked"
    assert rows["b" * 32]["gate"]["status"] == "blocked"
    assert rows["b" * 32]["gate"]["blockers"][0]["message"] == "Qualification evidence changed or is unavailable."


def test_get_ignores_a_manufacturing_attempt_with_malformed_timestamp(tmp_path, monkeypatch):
    from tracecad.cli import example
    from tracecad.fabrication import REQUIRED_STEPS, target_of
    from tracecad.store import Store as ProjectStore

    store = ProjectStore(tmp_path)
    project = store.save(example("led-circuit"), None)
    jobs = Jobs(store)
    name, revision = project["name"], project["revision"]
    job = jobs.submit(name, revision, "manufacturing")
    firmware = jobs._firmware(name, revision)
    gate = {"status": "eligible", "steps": [
        {"id": step, "status": "pass", "revision": revision} for step in REQUIRED_STEPS
    ], "fabrication": target_of(project["design"]), "firmware_binding": firmware,
        "firmware": firmware["evaluation"]}
    job.update(status="ready", files=[], gate=gate)
    (store.job_dir(name, job["id"]) / "job.json").write_text(json.dumps(job))
    assert jobs.get(name, job["id"])["gate"]["status"] == "eligible"
    monkeypatch.setattr(jobs, "_jobs", lambda _: iter([
        {"id": "other", "kind": "manufacturing", "revision": revision, "created_at": []},
    ]))
    assert jobs.get(name, job["id"])["gate"]["status"] == "eligible"
    monkeypatch.setattr(jobs, "_jobs", lambda _: iter([
        {"id": "other", "kind": "manufacturing", "revision": revision, "created_at": job["created_at"]},
    ]))
    gate = jobs.get(name, job["id"])["gate"]
    assert gate["status"] == "blocked"
    assert any("newer revision or manufacturing attempt" in blocker["message"] for blocker in gate["blockers"])


def test_queue_runs_and_serves_only_safe_artifacts(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)

    def worker(source, out, kind):
        assert source != store.source_dir
        assert kind == "preview"
        (out / "schematic.svg").write_text("preview")
        (out / "secret.txt").write_text("secret")
        (out / "top.png").symlink_to(out / "secret.txt")
        return {"status": "ready", "findings": []}

    monkeypatch.setattr("tracecad.jobs.run_job", worker)
    job = jobs.submit("project", store.revision, "preview")
    assert job["status"] == "queued"
    assert jobs.run_once() is True
    result = jobs.get("project", job["id"])
    assert result["status"] == "ready"
    assert set(result["files"]) == set(SOURCE_FILES) | {"schematic.svg"}
    assert jobs.file("project", job["id"], "schematic.svg").read_text() == "preview"
    with pytest.raises((ValueError, FileNotFoundError)):
        jobs.file("project", job["id"], "../secret.txt")
    assert jobs.run_once() is False


def test_rerun_replaces_files_without_changing_open_handle(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    content = [b"first"]

    def worker(source, out, kind):
        (out / "schematic.svg").write_bytes(content[0])
        return {"status": "ready", "findings": []}

    monkeypatch.setattr("tracecad.jobs.run_job", worker)
    job = jobs.submit("project", store.revision, "preview")
    assert jobs.run_once()
    with jobs.file("project", job["id"], "schematic.svg").open("rb") as handle:
        content[0] = b"second"
        jobs._run("project", store.job_dir("project", job["id"]), jobs.get("project", job["id"]))
        assert handle.read() == b"first"
    assert jobs.file("project", job["id"], "schematic.svg").read_bytes() == b"second"


def test_submission_download_requires_current_complete_evidence(tmp_path, monkeypatch):
    import hashlib

    from tracecad.fabrication import target_of

    store = Store(tmp_path)
    jobs = Jobs(store)
    design = {"components": []}
    original_inspect = store.inspect
    monkeypatch.setattr(store, "inspect", lambda name, revision=None: {
        **original_inspect(name, revision), "design": design,
    })
    firmware = jobs._firmware("project", store.revision)
    monkeypatch.setattr(jobs, "_firmware", lambda name, revision: firmware)
    job = jobs.submit("project", store.revision, "manufacturing")
    folder = store.job_dir("project", job["id"])
    (folder / "files").mkdir()
    archive = folder / "files" / "manufacturing-submission.zip"
    archive.write_bytes(b"fixture")
    steps = ["checks", "simulation", "firmware", "manufacturing_rules", "review_package", "submission_package"]
    gate = {"job_id": job["id"], "status": "eligible", "revision": store.revision,
            "steps": [{"id": key, "status": "pass", "revision": store.revision} for key in steps],
            "blockers": [], "submission_files": [archive.name],
            "submission_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "firmware": firmware["evaluation"], "firmware_binding": firmware, "fabrication": target_of(design)}
    job.update(status="ready", files=[archive.name], gate=gate)
    metadata = folder / "job.json"
    metadata.write_text(json.dumps(job))
    assert jobs.file("project", job["id"], archive.name) == archive
    del gate["firmware_binding"]
    metadata.write_text(json.dumps(job))
    assert jobs.get("project", job["id"])["gate"]["status"] == "blocked"
    with pytest.raises(FileNotFoundError):
        jobs.file("project", job["id"], archive.name)
    gate["firmware_binding"] = firmware
    gate["steps"][1]["status"] = "partial"
    metadata.write_text(json.dumps(job))
    with pytest.raises(FileNotFoundError):
        jobs.file("project", job["id"], archive.name)
    gate["steps"][1]["status"] = "pass"
    metadata.write_text(json.dumps(job))
    monkeypatch.setattr(jobs, "_firmware", lambda name, revision: {"evaluation": {"fingerprint": "b" * 64}})
    assert jobs.get("project", job["id"])["gate"]["status"] == "blocked"
    from tracecad.firmware.service import ledger_for

    ledger_for(store, "project").assign(store.revision, "U1", "target", "b" * 64)
    with pytest.raises(FileNotFoundError):
        jobs.file("project", job["id"], archive.name)
    monkeypatch.setattr(jobs, "_firmware", lambda name, revision: firmware)
    jobs.submit("project", store.revision, "manufacturing")
    with pytest.raises(FileNotFoundError):
        jobs.file("project", job["id"], archive.name)


def test_job_files_filter_out_unsupported_archive_names(tmp_path):
    store = Store(tmp_path)
    jobs = Jobs(store)
    job = jobs.submit("project", store.revision, "preview")
    folder = store.job_dir("project", job["id"])
    job.update(status="ready", files=["schematic.svg", "retired-review.zip", "retired-submission.zip"])
    (folder / "job.json").write_text(json.dumps(job))
    assert jobs.get("project", job["id"])["files"] == ["schematic.svg"]


def test_legacy_garage_submission_rechecks_current_policy(tmp_path, monkeypatch):
    import hashlib

    from tracecad import lab
    from tracecad.circuits.garage import model as garage_model
    from tracecad.fabrication import target_of
    from tracecad.qualification import design_digest

    store = Store(tmp_path)
    jobs = Jobs(store)
    design = {"components": []}
    inspect = store.inspect
    monkeypatch.setattr(store, "inspect", lambda name, revision=None: {
        **inspect(name, revision), "design": design,
    })
    firmware = jobs._firmware("project", store.revision)
    monkeypatch.setattr(jobs, "_firmware", lambda name, revision: firmware)
    monkeypatch.setattr(lab, "model_for", lambda design: garage_model.GARAGE)
    job = jobs.submit("project", store.revision, "manufacturing")
    folder = store.job_dir("project", job["id"])
    files = folder / "files"
    files.mkdir()
    archive = files / "manufacturing-submission.zip"
    archive.write_bytes(b"fixture")
    checks = [{"name": name, "status": "pass"} for name in
              ("Source handover", "Handover continuity", "Command pulse width")]
    runs = [{"settings": garage_model.GarageSettings.model_validate(request).model_dump(),
             "status": "simulated", "engine": "ngspice", "checks": checks,
             "blockers": [], "passed": True, "stimulus": garage_model.capture_identity()}
            for request in garage_model.GARAGE_QUALIFICATION]
    report = {"revision": store.revision, "design_sha256": design_digest(design), "profile": "garage",
              "passed": True, "blockers": [], "runs": runs}
    path = files / "simulation.json"
    steps = ["checks", "simulation", "firmware", "manufacturing_rules", "review_package", "submission_package"]
    gate = {"job_id": job["id"], "status": "eligible", "revision": store.revision,
            "steps": [{"id": key, "status": "pass", "revision": store.revision} for key in steps],
            "blockers": [], "submission_files": [archive.name],
            "submission_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "firmware": firmware["evaluation"], "firmware_binding": firmware, "fabrication": target_of(design)}
    job.update(status="ready", files=[archive.name], gate=gate)
    metadata = folder / "job.json"

    def save():
        path.write_text(json.dumps(report))
        gate["simulation_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        metadata.write_text(json.dumps(job))

    save()
    assert jobs.get("project", job["id"])["gate"]["status"] == "eligible"
    with jobs.open_submission("project", job["id"]) as handle:
        assert handle.read() == b"fixture"
    report["runs"] = [run for run in runs if run["settings"]["scenario"] != "handover_command"]
    save()
    assert jobs.get("project", job["id"])["gate"]["status"] == "blocked"
    with pytest.raises(FileNotFoundError):
        jobs.open_submission("project", job["id"])


def test_pending_limit_validation_and_recovery(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    for _ in range(8):
        job = jobs.submit("project", store.revision, "checks")
    with pytest.raises(RuntimeError):
        jobs.submit("project", store.revision, "checks")
    with pytest.raises(ValueError):
        jobs.submit("project", store.revision, "bad")
    with pytest.raises(ValueError):
        jobs.get("project", "../bad")
    with pytest.raises(ValueError):
        jobs.submit("project", "../bad", "checks")
    path = store.job_dir("project", job["id"]) / "job.json"
    data = json.loads(path.read_text())
    data["status"] = "running"
    path.write_text(json.dumps(data))
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: {"status": "ready", "findings": []})
    for _ in range(8):
        assert jobs.run_once()
    assert jobs.get("project", job["id"])["status"] == "ready"


def test_worker_exception_becomes_failed_job(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    job = jobs.submit("project", store.revision, "checks")

    def fail(*args):
        raise RuntimeError("failure")

    monkeypatch.setattr("tracecad.jobs.run_job", fail)
    assert jobs.run_once()
    assert jobs.get("project", job["id"])["status"] == "failed"


@pytest.mark.parametrize(("status", "level"), [
    ("ready", logging.INFO), ("partial", logging.WARNING), ("failed", logging.ERROR),
])
def test_job_logs_start_and_persisted_finish(tmp_path, monkeypatch, caplog, status, level):
    store = Store(tmp_path)
    jobs = Jobs(store)
    job = jobs.submit("project", store.revision, "checks")
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: {
        "status": status, "findings": [{"message": "private finding"}],
    })
    logger = logging.getLogger("tracecad.jobs")
    caplog.set_level(logging.INFO, logger=logger.name)
    persisted = []

    class CheckPersisted(logging.Handler):
        def emit(self, record):
            if "finished" in record.getMessage():
                persisted.append(json.loads((store.job_dir("project", job["id"]) / "job.json").read_text()))

    handler = CheckPersisted()
    logger.addHandler(handler)
    try:
        assert jobs.run_once()
    finally:
        logger.removeHandler(handler)
    records = [record for record in caplog.records if record.name == logger.name]
    assert len(records) == 2
    assert records[0].levelno == logging.INFO
    assert records[0].getMessage() == f"Job {job['id']} started: project=project kind=checks"
    assert records[1].levelno == level
    assert f"Job {job['id']} finished" in records[1].getMessage()
    assert f"status={status}" in records[1].getMessage()
    assert f"duration_ms={persisted[0]['duration_ms']}" in records[1].getMessage()
    assert persisted[0]["status"] == status
    assert "private finding" not in caplog.text


def test_job_logs_exception_type_without_diagnostics(tmp_path, monkeypatch, caplog):
    store = Store(tmp_path)
    jobs = Jobs(store)
    job = jobs.submit("project", store.revision, "checks")

    def fail(*args):
        raise RuntimeError("secret diagnostics")

    monkeypatch.setattr("tracecad.jobs.run_job", fail)
    caplog.set_level(logging.INFO, logger="tracecad.jobs")
    assert jobs.run_once()
    assert jobs.get("project", job["id"])["findings"][0]["message"] == "secret diagnostics"
    assert "RuntimeError" in caplog.text
    assert "secret diagnostics" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_worker_cannot_replace_revision_sources(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    job = jobs.submit("project", store.revision, "checks")

    def worker(source, out, kind):
        (out / "design.json").write_text("forged")
        return {"status": "ready", "findings": []}

    monkeypatch.setattr("tracecad.jobs.run_job", worker)
    jobs.run_once()
    assert jobs.file("project", job["id"], "design.json").read_text() == "design.json"


def test_filled_board_artifact_preserves_immutable_revision(tmp_path, monkeypatch):
    store = Store(tmp_path)
    (store.source_dir / "design.json").write_text('{"layers": 2, "components": []}')
    (store.source_dir / "board.kicad_pcb").write_text('(kicad_pcb (zone (net 1) (layer "F.Cu")))')
    before = {name: (store.source_dir / name).read_bytes() for name in SOURCE_FILES}
    cli = tmp_path / "kicad-cli"
    cli.write_text("""#!/usr/bin/env python3
import json, pathlib, sys
a = sys.argv[1:]
out = pathlib.Path(a[a.index('-o') + 1])
if a[:2] == ['sch', 'erc']:
    out.write_text(json.dumps({'sheets': [{'violations': []}]}))
else:
    out.write_text(json.dumps({'violations': [], 'unconnected_items': [], 'schematic_parity': []}))
    board = pathlib.Path('board.kicad_pcb')
    board.write_text(board.read_text().replace('(zone ', '(zone (filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 1 0) (xy 0 1))) '))
""")
    cli.chmod(0o755)
    monkeypatch.setenv("KICAD_CLI", str(cli))
    jobs = Jobs(store)
    job = jobs.submit("project", store.revision, "checks")
    jobs.run_once()
    result = jobs.get("project", job["id"])
    assert result["status"] == "ready", result
    assert {name: (store.source_dir / name).read_bytes() for name in SOURCE_FILES} == before
    for name in SOURCE_FILES:
        artifact = jobs.file("project", job["id"], name).read_bytes()
        if name != "board.kicad_pcb":
            assert artifact == before[name]
        else:
            root = sexpdata.loads(artifact.decode())
            zone = root[1]
            assert str(zone[1][0]) == "filled_polygon"
            del zone[1]
            assert root == sexpdata.loads(before[name].decode())


def test_running_job_is_not_claimed_twice(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    jobs.submit("project", store.revision, "checks")
    entered, release = threading.Event(), threading.Event()
    gate_results = []

    def worker(source, out, kind):
        entered.set()
        gate_results.append(release.wait(5))
        return {"status": "ready", "findings": []}

    monkeypatch.setattr("tracecad.jobs.run_job", worker)
    thread = threading.Thread(target=jobs.run_once)
    thread.start()
    try:
        assert entered.wait(5)
        assert not Jobs(store).run_once()
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert gate_results == [True]


def test_layer_files_are_served_and_generation_findings_passed(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    original = store.inspect
    finding = {"severity": "warning", "code": "generation", "message": "assumption"}
    monkeypatch.setattr(store, "inspect", lambda name, revision=None: {
        **original(name, revision), "design": {}, "findings": [finding]})

    def worker(source, out, kind, generation_findings, *, revision, firmware, decisions):
        assert revision == store.revision
        assert generation_findings == [finding]
        (out / "pcb-In1_Cu.svg").write_text("layer")
        (out / "pcb-In30_Cu-nofill.svg").write_text("no fill")
        (out / "pcb-In31_Cu-nofill.svg").write_text("unlisted")
        return {"status": "partial", "findings": generation_findings}

    monkeypatch.setattr("tracecad.jobs.run_job", worker)
    job = jobs.submit("project", store.revision, "manufacturing")
    assert jobs.run_once()
    assert jobs.file("project", job["id"], "pcb-In1_Cu.svg").read_text() == "layer"
    assert jobs.file("project", job["id"], "pcb-In30_Cu-nofill.svg").read_text() == "no fill"
    with pytest.raises(ValueError):
        jobs.file("project", job["id"], "pcb-In31_Cu-nofill.svg")
