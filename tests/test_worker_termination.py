import fcntl
import io
import json
import logging
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from tracecad import field_jobs, worker
from tracecad.jobs import SOURCE_FILES, Jobs, _digest


class Process:
    def __init__(self):
        self.stdout = io.BytesIO(b"0 violations Saved board /secret/path")
        self.args = ["kicad"]

    def kill(self):
        pass

    def wait(self):
        return 0


@pytest.mark.parametrize(("code", "counts", "kind", "transient"), [
    (-9, [3, 4], "memory", True),
    (-9, [3, 3], "signal", True),
    (2, [3, 3], "exit", False),
])
def test_command_failure_diagnostics(tmp_path, monkeypatch, caplog, code, counts, kind, transient):
    caplog.set_level(logging.DEBUG)
    job = worker._Job("kicad", tmp_path, tmp_path)
    monkeypatch.setattr(worker, "_cgroup_oom_kills", lambda: (tmp_path / "events", counts.pop(0)))
    monkeypatch.setattr(worker.subprocess, "Popen", lambda *a, **kw: Process())
    monkeypatch.setattr(job, "_wait", lambda process: code)
    assert not job.command([], "parity.json")
    assert job.failed and not job.board_filled
    assert job.termination["kind"] == kind
    assert job.termination["transient"] is transient
    message = job.findings[0]["message"]
    assert "/secret/path" not in message and "0 violations" not in message
    assert "/secret/path" not in caplog.text
    assert ("memory limit" in message) == (kind == "memory")
    if code < 0:
        assert job.termination["signal"] == 9
    else:
        assert job.termination["exit_code"] == 2


def test_timeout(tmp_path, monkeypatch):
    job = worker._Job(sys.executable, tmp_path, tmp_path)
    processes = []
    popen = subprocess.Popen

    def spawn(*args, **kwargs):
        process = popen(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(worker.subprocess, "Popen", spawn)
    monkeypatch.setattr(worker, "TIMEOUT_SECONDS", 0.1)
    try:
        assert not job.command(["-c", "import time; time.sleep(60)"], "parity.json")
        assert job.termination == {"kind": "timeout", "step": "parity.json", "transient": False}
        assert len(processes) == 1
        assert processes[0].returncode is not None
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait()


def test_nontransient_failure_overrides_prior_signal(tmp_path, monkeypatch):
    job = worker._Job("kicad", tmp_path, tmp_path)
    monkeypatch.setattr(worker, "_cgroup_oom_kills", lambda: None)
    monkeypatch.setattr(worker.subprocess, "Popen", lambda *args, **kwargs: Process())
    codes = iter([-9, 2])
    monkeypatch.setattr(job, "_wait", lambda process: next(codes))
    assert not job.command([], "erc.json")
    assert not job.command([], "parity.json")
    assert job.termination == {"kind": "exit", "step": "parity.json", "exit_code": 2, "transient": False}
    jobs = Jobs(SimpleNamespace())
    monkeypatch.setattr(jobs, "get", lambda *args: {"status": "failed", "termination": job.termination})
    with pytest.raises(ValueError, match="not a transient"):
        jobs.retry_transient("project", "a" * 32)


def test_oserror_overrides_prior_transient_signal(tmp_path, monkeypatch):
    job = worker._Job("kicad", tmp_path, tmp_path)
    monkeypatch.setattr(worker, "_cgroup_oom_kills", lambda: None)
    calls = iter([lambda *a, **kw: Process(), lambda *a, **kw: (_ for _ in ()).throw(PermissionError("denied"))])
    monkeypatch.setattr(worker.subprocess, "Popen", lambda *args, **kwargs: next(calls)(*args, **kwargs))
    monkeypatch.setattr(job, "_wait", lambda process: -9)
    assert not job.command([], "erc.json")
    assert job.termination["transient"] is True
    assert not job.command([], "parity.json")
    assert job.termination == {"kind": "unknown", "step": "parity.json", "transient": False}
    jobs = Jobs(SimpleNamespace())
    monkeypatch.setattr(jobs, "get", lambda *args: {"status": "failed", "termination": job.termination})
    with pytest.raises(ValueError, match="not a transient"):
        jobs.retry_transient("project", "a" * 32)


@pytest.mark.parametrize("exception", [SystemExit, KeyboardInterrupt])
def test_shutdown_waiting_for_kicad_lock_persists_failure(tmp_path, monkeypatch, exception):
    from tracecad import jobs as jobs_module

    source = tmp_path / "source"
    source.mkdir()
    for filename in SOURCE_FILES:
        (source / filename).write_text("{}")
    directory = tmp_path / "job"
    directory.mkdir()
    jobs = Jobs(SimpleNamespace(root=tmp_path))
    monkeypatch.setattr(jobs, "_revision", lambda *args: source)

    job = {"id": "a" * 32, "kind": "checks", "revision": "b" * 32}
    lock_path = tmp_path / "locks" / worker.KICAD_LOCK
    lock_path.parent.mkdir()
    flock = fcntl.flock
    with lock_path.open("a") as held:
        flock(held, fcntl.LOCK_EX)

        def interrupted_flock(handle, operation):
            assert operation == fcntl.LOCK_EX
            with pytest.raises(BlockingIOError):
                flock(handle, operation | fcntl.LOCK_NB)
            raise exception()

        monkeypatch.setattr(jobs_module.fcntl, "flock", interrupted_flock)
        with pytest.raises(exception):
            jobs._run("project", directory, job)
        flock(held, fcntl.LOCK_UN)
    saved = json.loads((directory / "job.json").read_text())
    assert saved["status"] == "failed" and saved["finished_at"]
    assert saved["termination"] == {"kind": "cancelled", "step": "queue", "transient": True}


def test_partial_parity_output_is_not_published(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "board.kicad_pro").write_text("{}")
    (source / "board.kicad_sch").write_text("{}")
    (source / "board.kicad_pcb").write_text("(kicad_pcb)")
    (source / "design.json").write_text('{"layers": 2, "components": []}')
    monkeypatch.setattr(worker.shutil, "which", lambda _: "/fake/kicad")
    monkeypatch.setattr(worker, "prepare_libraries", lambda _: None)
    counts = iter([1, 1, 2])
    monkeypatch.setattr(worker, "_cgroup_oom_kills", lambda: (tmp_path / "events", next(counts)))

    def spawn(args, **kwargs):
        target = Path(args[args.index("-o") + 1])
        if "erc" in args:
            target.write_text('{"sheets": [{"violations": []}]}')
        else:
            target.write_text('{"violations": [], "unconnected_items": [], "schematic_parity": []}')
        process = Process()
        process.code = 0 if "erc" in args else -9
        return process

    monkeypatch.setattr(worker.subprocess, "Popen", spawn)
    monkeypatch.setattr(worker._Job, "_wait", lambda self, process: process.code)
    result = worker.run_job(source, tmp_path / "out", "checks")
    assert result["status"] == "failed"
    assert result["termination"]["kind"] == "memory"
    assert not (tmp_path / "out" / "parity.json").exists()
    assert not (tmp_path / "out" / "board.kicad_pcb").exists()


@pytest.mark.parametrize("kind", ["memory", "signal"])
def test_retry_transient_preserves_old_record(tmp_path, monkeypatch, kind):
    job_id = "a" * 32
    directory = tmp_path / "projects" / "project" / "jobs" / job_id
    directory.mkdir(parents=True)
    record = {"id": job_id, "status": "failed", "kind": "preview", "revision": "rev",
              "termination": {"kind": kind, "transient": True}}
    path = directory / "job.json"
    path.write_text(json.dumps(record))
    store = SimpleNamespace(job_dir=lambda name, ident: tmp_path / "projects" / name / "jobs" / ident)
    jobs = Jobs(store)
    monkeypatch.setattr(jobs, "submit", lambda *args, **kwargs: {"id": "new", "status": "queued"})
    assert jobs.retry_transient("project", job_id)["id"] == "new"
    assert json.loads(path.read_text()) == record


@pytest.mark.parametrize(("status", "termination"), [
    ("failed", {"kind": "timeout", "transient": False}),
    ("failed", {"kind": "exit", "transient": False}),
    ("running", {"kind": "signal", "transient": True}),
    ("ready", {"kind": "signal", "transient": True}),
])
def test_retry_rejects_nontransient(tmp_path, status, termination):
    job_id = "a" * 32
    directory = tmp_path / job_id
    directory.mkdir()
    (directory / "job.json").write_text(json.dumps({"id": job_id, "status": status, "termination": termination}))
    jobs = Jobs(SimpleNamespace(job_dir=lambda name, ident: tmp_path / ident))
    with pytest.raises(ValueError):
        jobs.retry_transient("project", job_id)
    with pytest.raises(ValueError):
        jobs.retry_transient("project", "b" * 32)


def test_field_lane_defers_while_kicad_locked(tmp_path, monkeypatch):
    store = SimpleNamespace(root=tmp_path)
    lane = field_jobs.FieldLane(store)
    monkeypatch.setattr(lane, "_next", lambda: ("project", {}))
    monkeypatch.setattr(field_jobs.Jobs, "is_pending", lambda self: False)
    monkeypatch.setattr(field_jobs.host, "container_memory_bytes", lambda: 2560 * field_jobs.MIB)
    path = tmp_path / "locks" / "kicad.lock"
    path.parent.mkdir()
    with path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert lane.run_once() is False


def test_field_refill_deferral_does_not_consume_attempt(tmp_path):
    lane = field_jobs.FieldLane(SimpleNamespace(root=tmp_path))
    assert lane._attempts_if_put_back({"attempts": 2}, {"event": "deferred"}, False) == 1


def test_cgroup_oom_kills_reads_process_directory(tmp_path, monkeypatch):
    directory = tmp_path / "nested"
    directory.mkdir()
    monkeypatch.setattr(worker.host, "_cgroup_chains", lambda _: [
        SimpleNamespace(kind="v2", resolved=True, directories=[directory])
    ])
    events = directory / "memory.events"
    events.write_text("oom 2\noom_kill 3\n")
    assert worker._cgroup_oom_kills() == (events, 3)
    local = directory / "memory.events.local"
    local.write_text("oom_kill 5\n")
    assert worker._cgroup_oom_kills() == (local, 5)
    local.write_text("oom_kill -1\n")
    assert worker._cgroup_oom_kills() is None


@pytest.mark.parametrize("success", [False, True])
def test_optional_termination_does_not_leak(tmp_path, monkeypatch, success):
    job = worker._Job("kicad", tmp_path, tmp_path)

    def export(args, name):
        if name == "iso.png":
            job.failed = True
            job.termination = {"kind": "signal", "transient": True}
            job.findings.append({"severity": "error"})
        elif not success:
            job.failed = True
            job.termination = {"kind": "exit", "transient": False}

    monkeypatch.setattr(job, "export", export)
    job.export_optional([], "iso.png")
    job.export([], "board.glb")
    assert job.termination == (None if success else {"kind": "exit", "transient": False})
    assert job.findings[0]["severity"] == "warning"


def test_retry_rejects_wrong_project(tmp_path):
    job_id = "a" * 32
    directory = tmp_path / "one" / job_id
    directory.mkdir(parents=True)
    (directory / "job.json").write_text(json.dumps({"id": job_id, "status": "failed",
                                                    "termination": {"transient": True}}))
    jobs = Jobs(SimpleNamespace(job_dir=lambda name, ident: tmp_path / name / ident))
    with pytest.raises(ValueError, match="does not exist"):
        jobs.retry_transient("two", job_id)


@pytest.mark.parametrize("exception", [SystemExit, KeyboardInterrupt])
def test_cancellation_persists_and_unlocks(tmp_path, monkeypatch, exception):
    source = tmp_path / "source"
    source.mkdir()
    for filename in SOURCE_FILES:
        (source / filename).write_text('{"layers": 2, "components": []}' if filename == "design.json" else "{}")
    directory = tmp_path / "job"
    directory.mkdir()
    jobs = Jobs(SimpleNamespace(root=tmp_path))
    monkeypatch.setattr(jobs, "_revision", lambda *args: source)
    monkeypatch.setattr(worker.shutil, "which", lambda _: "/fake/kicad")
    monkeypatch.setattr(worker, "prepare_libraries", lambda _: None)
    process = Process()
    killed = []
    monkeypatch.setattr(process, "kill", lambda: killed.append(True))
    monkeypatch.setattr(worker.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(worker._Job, "_wait", lambda *args: (_ for _ in ()).throw(exception()))
    job = {"id": "a" * 32, "kind": "checks", "revision": "b" * 32}
    with pytest.raises(exception):
        jobs._run("project", directory, job)
    saved = json.loads((directory / "job.json").read_text())
    assert killed and saved["status"] == "failed" and saved["finished_at"]
    assert saved["termination"] == {"kind": "cancelled", "step": "erc.json", "transient": True}
    assert saved["findings"][0]["code"] == "kicad_command_failed"
    with field_jobs._exclusive(SimpleNamespace(root=tmp_path), worker.KICAD_LOCK) as lock:
        assert lock is not None


def test_retry_candidate_rejects_digest_drift(tmp_path, monkeypatch):
    from tracecad.identity import accounting

    job_id = "a" * 32
    directory = tmp_path / "project" / job_id
    candidate = directory / "candidate"
    candidate.mkdir(parents=True)
    for filename in SOURCE_FILES:
        (candidate / filename).write_text(filename)
    digests = {filename: _digest(candidate / filename) for filename in SOURCE_FILES}
    record = {"id": job_id, "status": "failed", "kind": "route_candidate", "revision": "b" * 32,
              "termination": {"transient": True}, "source_digests": digests}
    (directory / "job.json").write_text(json.dumps(record))
    (candidate / SOURCE_FILES[0]).write_text("changed")
    jobs = Jobs(SimpleNamespace(job_dir=lambda name, ident: tmp_path / name / ident))
    monkeypatch.setattr(jobs, "_revision", lambda *args: tmp_path)
    monkeypatch.setattr(accounting, "submit_job", lambda *args: nullcontext())
    with pytest.raises(ValueError, match="inputs changed"):
        jobs.retry_transient("project", job_id)
    assert json.loads((directory / "job.json").read_text()) == record
    assert [path for path in directory.parent.iterdir() if path.is_dir()] == [directory]


def test_retry_rejects_full_queue(tmp_path, monkeypatch):
    from tracecad.jobs import PENDING_LIMIT

    root = tmp_path / "project"
    job_id = "f" * 32
    record = {"id": job_id, "status": "failed", "kind": "checks", "revision": "a" * 32,
              "termination": {"transient": True}}
    for item in [record, *({"id": f"{i:032x}", "status": "queued"} for i in range(PENDING_LIMIT))]:
        directory = root / item["id"]
        directory.mkdir(parents=True)
        (directory / "job.json").write_text(json.dumps(item))
    jobs = Jobs(SimpleNamespace(job_dir=lambda name, ident: tmp_path / name / ident))
    monkeypatch.setattr(jobs, "_revision", lambda *args: tmp_path)
    before = {path.name for path in root.iterdir()}
    with pytest.raises(RuntimeError, match="too many pending jobs"):
        jobs.retry_transient("project", job_id)
    assert {path.name for path in root.iterdir() if path.is_dir()} == before
    assert json.loads((root / job_id / "job.json").read_text()) == record


@pytest.mark.parametrize("kind", ["checks", "manufacturing"])
def test_assembly_findings_reach_job_and_gate(tmp_path, monkeypatch, kind):
    source = tmp_path / "source"
    source.mkdir()
    for filename in SOURCE_FILES:
        (source / filename).write_text('{"layers": 2, "components": []}' if filename == "design.json" else "{}")
    monkeypatch.setattr(worker.shutil, "which", lambda _: "/fake/kicad")
    monkeypatch.setattr(worker, "prepare_libraries", lambda _: None)
    monkeypatch.setattr(worker._Job, "checks", lambda job: setattr(job, "board_filled", True))
    monkeypatch.setattr(worker._Job, "manufacturing", lambda *args: None)
    monkeypatch.setattr(worker, "_ground_plane_findings", lambda *args: [])
    monkeypatch.setattr(worker, "board_findings", lambda *args: [])
    finding = {"severity": "warning", "code": "assembly_test", "message": "test"}
    calls = []
    monkeypatch.setattr(worker, "assembly_findings", lambda design, board, artifacts: calls.append(artifacts) or [finding])
    monkeypatch.setattr(worker, "qualify", lambda artifacts, design, revision, findings, **kwargs:
                        {"status": "blocked", "findings": list(findings)})
    result = worker.run_job(source, tmp_path / "out", kind)
    assert finding in result["findings"]
    assert (calls[0] is not None) == (kind == "manufacturing")
    if kind == "manufacturing":
        assert result["status"] == "partial"
        assert finding in result["gate"]["findings"]
    else:
        assert result["status"] == "ready"
