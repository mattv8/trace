from types import SimpleNamespace

import pytest

from tracecad import jobs as jobs_module
from tracecad import worker


def test_cpu_throttling_reads_cgroup_v2(monkeypatch, tmp_path):
    (tmp_path / "cpu.stat").write_text("nr_throttled 4\nthrottled_usec 121\n")
    monkeypatch.setattr(worker.host, "_cgroup_chains", lambda _: [
        SimpleNamespace(kind="v2", resolved=True, directories=[tmp_path])])
    assert worker._cgroup_cpu_throttled() == {tmp_path / "cpu.stat": 121}


def test_cpu_throttling_reads_ancestors_when_leaf_is_unreadable(monkeypatch, tmp_path):
    leaf = tmp_path / "leaf"
    leaf.mkdir()
    (tmp_path / "cpu.stat").write_text("throttled_usec 55\n")
    monkeypatch.setattr(worker.host, "_cgroup_chains", lambda _: [
        SimpleNamespace(kind="v2", resolved=True, directories=[tmp_path, leaf])])
    assert worker._cgroup_cpu_throttled() == {tmp_path / "cpu.stat": 55}


@pytest.mark.parametrize(("busy", "cpu_change", "expected"), [(True, False, True), (False, True, True),
                                                               (False, False, False)])
def test_timeout_reports_contention_without_becoming_transient(monkeypatch, tmp_path, busy, cpu_change, expected):
    source = tmp_path / "source"
    source.mkdir()
    for filename in jobs_module.SOURCE_FILES:
        (source / filename).write_text("data")
    directory = tmp_path / "job"
    directory.mkdir()
    store = SimpleNamespace(root=tmp_path)
    queue = jobs_module.Jobs(store)
    monkeypatch.setattr(queue, "_revision", lambda *_: source)
    monkeypatch.setattr(jobs_module.field_store, "held", lambda *_: busy)
    samples = iter([{tmp_path / "parent": 20, tmp_path / "leaf": 4},
                    {tmp_path / "parent": 21 if cpu_change else 20, tmp_path / "leaf": 4}])
    monkeypatch.setattr(worker, "_cgroup_cpu_throttled", lambda: next(samples))
    monkeypatch.setattr(jobs_module, "run_job", lambda *_args, **_kwargs: {
        "status": "failed", "findings": [],
        "termination": {"kind": "timeout", "step": "parity.json", "transient": False},
    })
    job = {"id": "abc", "kind": "checks", "revision": "a" * 32}
    queue._run("board", directory, job)
    assert job["status"] == "failed"
    assert job["termination"]["transient"] is False
    assert job["termination"]["contended"] is expected
    assert job["termination"]["retry_advised"] is expected
    assert job["termination"]["elapsed_ms"] == job["duration_ms"]
    assert "gate" not in job


def test_probe_errors_do_not_replace_worker_timeout(monkeypatch, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for filename in jobs_module.SOURCE_FILES:
        (source / filename).write_text("data")
    directory = tmp_path / "job"
    directory.mkdir()
    queue = jobs_module.Jobs(SimpleNamespace(root=tmp_path))
    monkeypatch.setattr(queue, "_revision", lambda *_: source)
    def denied(*_):
        raise PermissionError("private")
    monkeypatch.setattr(jobs_module.field_store, "held", denied)
    monkeypatch.setattr(worker, "_cgroup_cpu_throttled", denied)
    monkeypatch.setattr(jobs_module, "run_job", lambda *_args, **_kwargs: {
        "status": "failed", "findings": [], "termination": {"kind": "timeout", "step": "parity.json", "transient": False}})
    job = {"id": "abc", "kind": "checks", "revision": "a" * 32}
    queue._run("board", directory, job)
    assert job["termination"]["step"] == "parity.json"
    assert job["termination"]["elapsed_ms"] == job["duration_ms"]
    assert job["termination"]["contended"] is False
    assert job["termination"]["transient"] is False
