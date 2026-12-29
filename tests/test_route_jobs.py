import hashlib

import pytest

from tracecad.jobs import SOURCE_FILES, Jobs


class Store:
    def __init__(self, root):
        self.root = root
        self.revision = "a" * 32
        self.base = root / "base"
        self.base.mkdir()
        for name in SOURCE_FILES:
            (self.base / name).write_text("{}" if name == "design.json" else "base")

    def inspect(self, name, revision=None):
        if name != "project" or revision not in (None, self.revision):
            raise ValueError("unknown revision")
        return {"revision": self.revision}

    def source(self, name, revision):
        self.inspect(name, revision)
        return self.base

    def job_dir(self, name, job_id):
        self.inspect(name)
        return self.root / "jobs" / job_id

    def list(self):
        return [{"name": "project"}]


def candidate(tmp_path):
    source = tmp_path / "candidate"
    source.mkdir()
    for name in SOURCE_FILES:
        (source / name).write_text('{"candidate": true}' if name == "design.json" else "candidate")
    return source


def test_candidate_checks_private_inputs_and_binds_digests(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    source = candidate(tmp_path)

    def worker(source_copy, output, kind):
        assert kind == "checks"
        assert (source_copy / "board.kicad_pcb").read_text() == "candidate"
        (output / "board.kicad_pcb").write_text("filled")
        return {"status": "ready", "findings": []}

    monkeypatch.setattr("tracecad.jobs.run_job", worker)
    job = jobs.submit_route_candidate("project", store.revision, source)
    with pytest.raises(ValueError):
        jobs.checked_route("project", store.revision, job["id"])
    (source / "board.kicad_pcb").write_text("changed after submission")
    assert jobs.run_once()
    design, digests = jobs.checked_route("project", store.revision, job["id"])
    assert design == {"candidate": True}
    assert digests == {name: hashlib.sha256(
        ('{"candidate": true}' if name == "design.json" else "candidate").encode()
    ).hexdigest() for name in SOURCE_FILES}
    assert jobs.filled_board("project", store.revision) is None
    (store.job_dir("project", job["id"]) / "candidate" / "board.kicad_pcb").write_text("tampered")
    with pytest.raises(ValueError):
        jobs.checked_route("project", store.revision, job["id"])


def test_candidate_rejects_errors_wrong_revision_and_generic_submission(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    with pytest.raises(ValueError):
        jobs.submit("project", store.revision, "route_candidate")
    job = jobs.submit_route_candidate("project", store.revision, candidate(tmp_path))
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: {
        "status": "ready", "findings": [{"severity": "error"}],
    })
    assert jobs.run_once()
    with pytest.raises(ValueError):
        jobs.checked_route("project", store.revision, job["id"])
    with pytest.raises(ValueError):
        jobs.checked_route("project", "b" * 32, job["id"])


def test_candidate_respects_queue_limit_and_rejects_changed_queued_input(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    source = candidate(tmp_path)
    job = jobs.submit_route_candidate("project", store.revision, source)
    for _ in range(7):
        jobs.submit("project", store.revision, "checks")
    with pytest.raises(RuntimeError, match="too many pending jobs: at most 8 per project; wait until one finishes"):
        jobs.submit_route_candidate("project", store.revision, source)
    private = store.job_dir("project", job["id"]) / "candidate" / "board.kicad_pcb"
    private.write_text("tampered")
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: pytest.fail("tampered input reached worker"))
    # Queue order is by job ID; directly run the candidate for this integrity check.
    jobs._run("project", store.job_dir("project", job["id"]), job)
    assert jobs.get("project", job["id"])["status"] == "failed"
    with pytest.raises(ValueError):
        jobs.checked_route("project", store.revision, job["id"])
