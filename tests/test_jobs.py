import hashlib
import json
import logging
import threading
from contextlib import contextmanager

import pytest
import sexpdata

from tracecad.firmware.refusals import Conflict
from tracecad.jobs import Jobs
from tracecad.manufacturing import SUBMISSION

SOURCE_FILES = ("design.json", "board.kicad_pro", "board.kicad_sch", "board.kicad_pcb")


class Store:
    def __init__(self, root):
        self.root = root
        self.revision = "a" * 32
        self.design = {"components": []}
        self.source_dir = root / "revision"
        self.source_dir.mkdir()
        for name in SOURCE_FILES:
            (self.source_dir / name).write_text(name)

    def list(self):
        return [{"name": "project", "revision": self.revision}]

    def inspect(self, name, revision=None):
        if name != "project" or (revision is not None and revision != self.revision):
            raise FileNotFoundError
        return {"name": name, "revision": self.revision, "design": self.design, "findings": []}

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


WARNING = {"kind": "warning", "code": "silk", "message": "Silkscreen overlap", "names": [], "ref": None,
           "count": 1, "signable": True}


def save_package(store, name="project", identifier="c" * 32, **gate):
    """A finished package run of the current revision that waits for the owner's sign-off."""
    project = store.inspect(name)
    folder = store.job_dir(name, identifier)
    (folder / "files").mkdir(parents=True)
    (folder / "files" / SUBMISSION).write_bytes(b"archive")
    (folder / "files" / "simulation.json").write_text("{}")
    firmware = Jobs(store)._firmware(name, project["revision"])
    job = {"id": identifier, "revision": project["revision"], "kind": "manufacturing", "status": "failed",
           "created_at": "2026-01-01", "findings": [], "files": ["simulation.json"],
           "gate": {"job_id": identifier, "status": "needs_sign_off", "revision": project["revision"], "steps": [],
                    "blockers": [], "points": [WARNING], "sign_off": None, "submission_files": [],
                    "submission_sha256": hashlib.sha256(b"archive").hexdigest(),
                    "simulation_sha256": hashlib.sha256(b"{}").hexdigest(),
                    "firmware": firmware["evaluation"], "firmware_binding": firmware, **gate}}
    write_job(store, job, name)
    return job


def write_job(store, job, name="project"):
    folder = store.job_dir(name, job["id"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "job.json").write_text(json.dumps(job))


def stored_job(store, job, name="project"):
    return json.loads((store.job_dir(name, job["id"]) / "job.json").read_text())


@pytest.fixture
def package(tmp_path):
    store = Store(tmp_path)
    return store, Jobs(store), save_package(store)


def test_only_a_sign_off_releases_the_archive(package):
    store, jobs, job = package
    waiting = jobs.get("project", job["id"])
    assert waiting["gate"]["status"] == "needs_sign_off" and SUBMISSION not in waiting["files"]
    with pytest.raises(FileNotFoundError):
        jobs.file("project", job["id"], SUBMISSION)
    signed = jobs.sign_off("project", job["id"], "For the prototype")
    assert signed == stored_job(store, job) == jobs.get("project", job["id"])
    assert signed["gate"]["status"] == "signed_off" and signed["gate"]["submission_files"] == [SUBMISSION]
    assert signed["files"] == [SUBMISSION, "simulation.json"]
    assert signed["gate"]["sign_off"]["name"] is None and signed["gate"]["sign_off"]["note"] == "For the prototype"
    assert signed["gate"]["sign_off"]["at"].endswith("+00:00")
    assert signed["status"] == "failed"
    with jobs.open_submission("project", job["id"]) as handle:
        assert handle.read() == b"archive"


def test_a_package_without_points_still_needs_a_sign_off(tmp_path):
    store = Store(tmp_path)
    job = save_package(store, points=[])
    with pytest.raises(FileNotFoundError):
        Jobs(store).open_submission("project", job["id"])
    assert Jobs(store).sign_off("project", job["id"], "")["gate"]["status"] == "signed_off"


def refuses_to_sign(store, job):
    before = (store.job_dir("project", job["id"]) / "job.json").read_bytes()
    with pytest.raises(Conflict) as refusal:
        Jobs(store).sign_off("project", job["id"], "")
    assert refusal.value.code == "nothing-to-sign"
    assert (store.job_dir("project", job["id"]) / "job.json").read_bytes() == before


def test_a_package_is_signed_once(package):
    store, jobs, job = package
    jobs.sign_off("project", job["id"], "first")
    refuses_to_sign(store, job)


@pytest.mark.parametrize("change", [
    {"status": "blocked"}, {"status": "eligible"}, {"status": []}, {"points": [{**WARNING, "signable": False}]},
    {"points": [WARNING, {}]}, {"points": None}, {"submission_sha256": None}, {"job_id": "d" * 32}, {"revision": "d" * 32},
])
def test_what_is_not_whole_or_not_signable_can_not_be_signed(tmp_path, change):
    store = Store(tmp_path)
    refuses_to_sign(store, save_package(store, **change))


@pytest.mark.parametrize("change", [lambda path: path.unlink(), lambda path: path.write_bytes(b"other")],
                         ids=["missing", "changed"])
def test_a_missing_or_changed_archive_can_not_be_signed(package, change):
    store, _, job = package
    change(store.job_dir("project", job["id"]) / "files" / SUBMISSION)
    refuses_to_sign(store, job)


@pytest.mark.parametrize("change", [{"kind": "checks"}, {"status": "running", "gate": None}])
def test_other_and_running_jobs_can_not_be_signed(package, change):
    store, _, job = package
    job.update(change)
    write_job(store, job)
    refuses_to_sign(store, job)


def newer_revision(store, job):
    store.revision = "e" * 32


def newer_attempt(store, job):
    write_job(store, {"id": "f" * 32, "kind": "manufacturing", "revision": job["revision"], "status": "queued",
                      "created_at": "2026-01-02"})


def changed_firmware(store, job):
    from tracecad.firmware.service import ledger_for

    ledger_for(store, "project").assign(store.revision, "U1", "target", "b" * 64)


def edited_report(store, job):
    (store.job_dir("project", job["id"]) / "files" / "simulation.json").write_text('{"passed": true}')


CHANGES = [newer_revision, newer_attempt, changed_firmware, edited_report]


@pytest.mark.parametrize("change", CHANGES)
def test_a_replaced_package_can_not_be_signed(package, monkeypatch, change):
    store, _, job = package
    # The history still has the old revision.
    monkeypatch.setattr(store, "inspect", lambda name, revision=None: {
        "name": name, "revision": revision or store.revision, "design": store.design, "findings": []})
    change(store, job)
    refuses_to_sign(store, job)


@pytest.mark.parametrize("change", CHANGES)
def test_a_signed_package_is_withdrawn(package, monkeypatch, change):
    store, jobs, job = package
    monkeypatch.setattr(store, "inspect", lambda name, revision=None: {
        "name": name, "revision": revision or store.revision, "design": store.design, "findings": []})
    signed = jobs.sign_off("project", job["id"], "")
    change(store, job)
    withdrawn = jobs.get("project", job["id"])
    gate = withdrawn["gate"]
    assert gate["status"] == "blocked" and gate["submission_files"] == []
    assert [blocker["code"] for blocker in gate["blockers"]] == ["stale"]
    assert (gate["points"], gate["sign_off"]) == (signed["gate"]["points"], signed["gate"]["sign_off"])
    assert SUBMISSION not in withdrawn["files"]
    with pytest.raises(FileNotFoundError):
        jobs.open_submission("project", job["id"])
    refuses_to_sign(store, job)


def test_no_attempt_can_start_while_the_owner_signs(package, monkeypatch):
    from tracecad import jobs as module

    store, jobs, job = package
    queue = store.job_dir("project", job["id"]).parent / ".queue.lock"
    free = []

    def watched(original):
        def call(*args):
            with module._lock(queue, blocking=False) as acquired:
                free.append(acquired)
            return original(*args)
        return call

    monkeypatch.setattr(jobs, "get", watched(jobs.get))
    monkeypatch.setattr(module, "_write_job", watched(module._write_job))
    jobs.sign_off("project", job["id"], "")
    assert free == [False, False]


@pytest.mark.parametrize("change", [
    {"points": [{**WARNING, "signable": False}]}, {"points": [{**WARNING, "signable": "yes"}]}, {"points": [None]},
    {"points": None}, {"sign_off": None}, {"submission_files": []}, {"job_id": "d" * 32}, {"revision": "d" * 32},
    {"submission_sha256": "0" * 64}, {"status": "needs_sign_off"}, {"status": "eligible"},
])
def test_an_edited_record_does_not_release_the_archive(package, change):
    store, jobs, job = package
    signed = jobs.sign_off("project", job["id"], "")
    signed["gate"].update(change)
    write_job(store, signed)
    with pytest.raises(FileNotFoundError):
        jobs.open_submission("project", job["id"])


@pytest.mark.parametrize("change", [{"files": []}, {"files": None}, {"kind": "checks"}, {"created_at": None}, {"gate": []}])
def test_an_edited_job_does_not_release_the_archive(package, change):
    store, jobs, job = package
    write_job(store, {**jobs.sign_off("project", job["id"], ""), **change})
    with pytest.raises(FileNotFoundError):
        jobs.open_submission("project", job["id"])


def test_a_worker_restart_leaves_a_signed_package_alone(package):
    store, jobs, job = package
    jobs.sign_off("project", job["id"], "")
    before = (store.job_dir("project", job["id"]) / "job.json").read_bytes()
    assert Jobs(store).run_once() is False
    assert (store.job_dir("project", job["id"]) / "job.json").read_bytes() == before


def test_a_package_of_an_older_trace_is_withdrawn(package):
    store, jobs, job = package
    old = {**job, "files": [SUBMISSION], "gate": {"status": "eligible", "submission_files": [SUBMISSION], "steps": []}}
    write_job(store, old)
    listed = jobs.refreshed({"name": "project", "history": [store.revision], "jobs": [old]})["jobs"][0]
    for result in (jobs.get("project", job["id"]), listed):
        assert result["gate"]["status"] == "blocked" and result["gate"]["submission_files"] == []
        assert "older Trace" in result["gate"]["blockers"][0]["message"]
        assert result["files"] == []
    with pytest.raises(FileNotFoundError):
        jobs.open_submission("project", job["id"])


def test_a_finished_run_does_not_list_its_archive(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)

    def worker(source, out, kind, **_):
        (out / SUBMISSION).write_bytes(b"archive")
        (out / "simulation.json").write_text("{}")
        return {"status": "partial", "findings": [], "gate": {"status": "needs_sign_off", "revision": store.revision}}

    monkeypatch.setattr("tracecad.jobs.run_job", worker)
    job = jobs.submit("project", store.revision, "manufacturing")
    assert jobs.run_once()
    stored = stored_job(store, job)
    assert "simulation.json" in stored["files"] and SUBMISSION not in stored["files"]
    assert (store.job_dir("project", job["id"]) / "files" / SUBMISSION).is_file()


def test_a_package_run_judges_an_old_revision_by_the_rules_of_today(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.design = {"components": [], "evidence": [
        {"id": "heat", "category": "question", "text": "Hot?", "status": "open"}]}
    old = [{"severity": "warning", "code": "no_validation_profile", "message": "old", "evidence": "engineering-review"},
           {"severity": "warning", "code": "generic_symbols", "message": "passive"}]
    monkeypatch.setattr(store, "inspect", lambda name, revision=None: {
        "name": name, "revision": store.revision, "design": store.design, "findings": old})
    judged = []

    def worker(source, out, kind, generation_findings, **_):
        judged.extend(generation_findings)
        return {"status": "partial", "findings": []}

    monkeypatch.setattr("tracecad.jobs.run_job", worker)
    jobs = Jobs(store)
    jobs.submit("project", store.revision, "manufacturing")
    assert jobs.run_once()
    assert "generic_symbols" in {finding["code"] for finding in judged}
    assert [finding["evidence"] for finding in judged if finding.get("evidence")] == ["heat"]


def test_refreshed_only_reads_open_packages(monkeypatch):
    jobs = Jobs(None)
    calls = []
    monkeypatch.setattr(jobs, "get", lambda name, identifier: calls.append((name, identifier)) or {"id": identifier})
    blocked = {"id": "blocked", "gate": {"status": "blocked"}}
    project = {"name": "board", "jobs": [blocked, {"id": "signed", "revision": "1" * 32, "created_at": "2026-01-01",
                                                  "gate": {"status": "signed_off"}}]}
    result = jobs.refreshed(project)
    assert result["jobs"][0] is blocked
    assert calls == [("board", "signed")]
    assert project["jobs"][1]["gate"]["status"] == "signed_off"


def test_refreshed_withdraws_older_revisions_without_reading_jobs(monkeypatch):
    jobs = Jobs(None)
    calls = []
    rows = [{"id": str(i), "revision": str(i), "kind": "manufacturing", "created_at": "2020",
             "gate": {"status": "signed_off", "submission_files": ["pcbway-submission.zip"]},
             "files": ["pcbway-submission.zip"]} for i in range(3)]
    monkeypatch.setattr(jobs, "get", lambda name, identifier: calls.append(identifier) or rows[int(identifier)])
    result = jobs.refreshed({"name": "project", "history": ["2", "1", "0"], "jobs": rows})
    assert calls == ["2"]
    assert [row["gate"]["status"] for row in result["jobs"]] == ["blocked", "blocked", "signed_off"]
    assert rows[0]["gate"]["status"] == "signed_off"
    assert result["jobs"][0]["gate"]["submission_files"] == []
    assert result["jobs"][0]["files"] == []


@pytest.mark.parametrize("missing", ["id", "revision", "created_at"])
@pytest.mark.parametrize("status", ["blocked", "signed_off"])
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
             "gate": {"status": "signed_off", "submission_files": []}, "files": []}
    newer = {"id": "new", "revision": "rev", "kind": "manufacturing", "created_at": "2"}
    monkeypatch.setattr(jobs, "get", lambda *_: pytest.fail("superseded job was read"))
    result = jobs.refreshed({"name": "project", "jobs": [older, newer]})
    assert result["jobs"][0]["gate"]["status"] == "blocked"


def test_refreshed_withdraws_tied_manufacturing_attempts(monkeypatch):
    jobs = Jobs(None)
    rows = [{"id": identifier, "revision": "rev", "kind": "manufacturing", "created_at": "1",
             "gate": {"status": "signed_off"}, "files": []} for identifier in ("first", "second")]
    monkeypatch.setattr(jobs, "get", lambda *_: pytest.fail("superseded job was read"))
    result = jobs.refreshed({"name": "project", "jobs": rows})
    assert all(row["gate"]["status"] == "blocked" for row in result["jobs"])


@pytest.mark.parametrize(("key", "value"), [("revision", []), ("created_at", []), ("revision", None), ("created_at", None)])
def test_refreshed_preserves_blocked_and_withdraws_malformed_packages(key, value, monkeypatch):
    jobs = Jobs(None)
    blocked = {"id": "blocked", "kind": "manufacturing", "revision": "rev", "created_at": "1",
               "gate": {"status": "blocked"}, key: value}
    signed = {"id": "signed", "kind": "manufacturing", "revision": "rev", "created_at": "1",
                "gate": {"status": "signed_off", "submission_files": ["pcbway-submission.zip"]},
                "files": ["pcbway-submission.zip"], key: value}
    monkeypatch.setattr(jobs, "get", lambda *_: pytest.fail("malformed job was read"))
    result = jobs.refreshed({"name": "project", "jobs": [blocked, signed]})
    assert result["jobs"][0] is blocked
    withdrawn = result["jobs"][1]
    assert withdrawn["gate"]["status"] == "blocked"
    assert withdrawn["gate"]["blockers"][0]["code"] == "stale"
    assert withdrawn["gate"]["submission_files"] == []
    assert withdrawn["files"] == []


def test_project_api_reads_malformed_job_revisions(tmp_path):
    from fastapi.testclient import TestClient

    from tracecad.api import create_app
    from tracecad.cli import example
    from tracecad.store import Store as ProjectStore

    store = ProjectStore(tmp_path)
    store.save(example("led-circuit"), None)
    for identifier, status in (("a" * 32, "blocked"), ("b" * 32, "signed_off")):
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
    assert rows["b" * 32]["gate"]["blockers"][0]["code"] == "stale"


def test_get_ignores_a_manufacturing_attempt_with_malformed_timestamp(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    job = jobs.submit("project", store.revision, "manufacturing")
    job.update(status="ready", files=[], gate={"status": "signed_off"})
    (store.job_dir("project", job["id"]) / "job.json").write_text(json.dumps(job))
    monkeypatch.setattr(jobs, "_jobs", lambda _: iter([
        {"id": "other", "kind": "manufacturing", "revision": store.revision, "created_at": []},
    ]))
    monkeypatch.setattr(jobs, "_firmware", lambda *_: (_ for _ in ()).throw(ValueError("unavailable")))
    assert jobs.get("project", job["id"])["gate"]["status"] == "blocked"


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
    finding = {"severity": "warning", "code": "generation", "message": "assumption"}
    original = store.inspect
    monkeypatch.setattr(store, "inspect", lambda name, revision=None: {**original(name, revision), "findings": [finding]})
    monkeypatch.setattr(jobs, "_firmware", lambda name, revision: {})

    def worker(source, out, kind, generation_findings, *, revision, firmware):
        assert revision == store.revision
        assert finding in generation_findings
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
