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
    archive = folder / "files" / "pcbway-submission.zip"
    archive.write_bytes(b"fixture")
    steps = ["checks", "simulation", "firmware", "pcbway_rules", "review_package", "submission_package"]
    gate = {"job_id": job["id"], "status": "eligible", "revision": store.revision,
            "steps": [{"id": key, "status": "pass", "revision": store.revision} for key in steps],
            "blockers": [], "submission_files": [archive.name],
            "submission_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "firmware": firmware["evaluation"], "firmware_binding": firmware}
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


def test_legacy_garage_submission_rechecks_current_policy(tmp_path, monkeypatch):
    import hashlib

    from tracecad import lab
    from tracecad.circuits.garage import model as garage_model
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
    archive = files / "pcbway-submission.zip"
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
    steps = ["checks", "simulation", "firmware", "pcbway_rules", "review_package", "submission_package"]
    gate = {"job_id": job["id"], "status": "eligible", "revision": store.revision,
            "steps": [{"id": key, "status": "pass", "revision": store.revision} for key in steps],
            "blockers": [], "submission_files": [archive.name],
            "submission_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "firmware": firmware["evaluation"], "firmware_binding": firmware}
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

    def worker(source, out, kind):
        entered.set()
        assert release.wait(5)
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


def test_layer_files_are_served_and_generation_findings_passed(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    original = store.inspect
    finding = {"severity": "warning", "code": "generation", "message": "assumption"}
    monkeypatch.setattr(store, "inspect", lambda name, revision=None: {**original(name, revision), "findings": [finding]})

    monkeypatch.setattr(jobs, "_firmware", lambda name, revision: {})

    def worker(source, out, kind, generation_findings, *, revision, firmware):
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
