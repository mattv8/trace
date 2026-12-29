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
        assert kind == "route_candidate"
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


def test_candidate_routed_paths_are_saved_on_the_job_and_keep_it_ready(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    job = jobs.submit_route_candidate("project", store.revision, candidate(tmp_path))
    routed = {"revision": None, "board_sha256": "f" * 64,
              "rules": [{"rule_id": "supply", "status": "fail", "revision": None, "geometry": None}]}
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: {
        "status": "ready", "findings": [], "routed_paths": routed,
    })
    assert jobs.run_once()
    saved = jobs.get("project", job["id"])
    assert saved["status"] == "ready"
    assert saved["routed_paths"]["revision"] == store.revision
    assert [rule["revision"] for rule in saved["routed_paths"]["rules"]] == [store.revision]
    design, _ = jobs.checked_route("project", store.revision, job["id"])
    assert design == {"candidate": True}


def test_routed_findings_are_stamped_with_the_job_revision(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = Jobs(store)
    job = jobs.submit("project", store.revision, "checks")
    routed_path = {"rule_id": "supply", "status": "fail", "revision": None, "geometry": None}
    finding = {"severity": "error", "code": "routed_path", "rule_id": "supply", "ref": "U17",
               "message": "Too long.", "routed_path": routed_path}
    result = {"status": "partial", "findings": [finding],
              "routed_paths": {"revision": None, "board_sha256": "f" * 64, "rules": [routed_path]}}
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: result)
    assert jobs.run_once()
    saved = jobs.get("project", job["id"])
    [saved_finding] = saved["findings"]
    assert saved_finding["routed_path"]["revision"] == store.revision
    assert saved["routed_paths"]["revision"] == store.revision
    assert saved["routed_paths"]["rules"][0]["revision"] == store.revision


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


def test_judged_today_keeps_routed_path_and_release_coverage_findings():
    from tracecad.cli import example
    from tracecad.jobs import _judged_today

    routed = {"severity": "error", "code": "routed_path", "rule_id": "supply", "ref": "U17",
              "message": "Too long.", "routed_path": {"rule_id": "supply", "status": "fail"}}
    coverage = {"severity": "warning", "code": "release_coverage", "message": "Coverage changed.",
                "benches": ["power"]}
    design = {**example("led-circuit"), "evidence": []}
    kept = _judged_today({"design": design, "findings": [routed, coverage]})
    assert routed in kept
    assert coverage in kept
