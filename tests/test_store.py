import json
import shutil
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

from tracecad.store import RevisionConflict, Store


@pytest.fixture
def store(tmp_path, monkeypatch):
    def generate(design, dest):
        (dest / "design.json").write_text(json.dumps(design))
        for name in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
            (dest / name).write_text(f"{name}:{design.get('width')}")
        return [{"severity": "info", "code": "generated", "message": "ok"}]

    monkeypatch.setitem(sys.modules, "tracecad.engine", types.SimpleNamespace(generate=generate))
    return Store(tmp_path)


def test_stale_save_raises_revision_conflict(store):
    store.save({"name": "board"}, None)
    with pytest.raises(RevisionConflict, match="^revision conflict$") as error:
        store.save({"name": "board"}, "0" * 32)
    assert isinstance(error.value, RuntimeError)


def test_firmware_write_rejects_superseded_or_damaged_design(store):
    previous = store.save({"name": "board", "width": 1}, None)["revision"]
    current = store.save({"name": "board", "width": 2}, previous)["revision"]
    with pytest.raises(RuntimeError, match="revision conflict"), store.firmware_write("board", previous, "run"):
        pytest.fail("accepted a stale simulation")
    with store.firmware_write("board", current, "write") as design:
        assert design["width"] == 2
    (store.source("board", current) / "design.json").write_text("{}")
    with pytest.raises(ValueError), store.firmware_write("board", current, "run"):
        pytest.fail("accepted a modified design")


def test_agent_cannot_approve_firmware_exceptions_even_as_owner(store):
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.scoped_store import ScopedStore

    revision = store.save({"name": "board"}, None)["revision"]
    with (
        bind(Principal("unused", "owner", "admin", "mcp")),
        pytest.raises(PermissionError),
        ScopedStore(store).firmware_write("board", revision, "share"),
    ):
        pytest.fail("agent opened the approval boundary")


def test_save_history_and_restore(store):
    first = store.save({"name": "example", "width": 1}, None)
    second = store.save({"name": "example", "width": 2}, first["revision"])
    restored = store.restore("example", first["revision"], second["revision"])
    assert len({first["revision"], second["revision"], restored["revision"]}) == 3
    assert restored["design"]["width"] == 1
    assert restored["history"] == [restored["revision"], second["revision"], first["revision"]]
    assert store.inspect("example", first["revision"])["design"]["width"] == 1
    assert store.list() == [{"name": "example", "revision": restored["revision"],
                             "modified_at": json.loads((store.source("example", restored["revision"]) /
                                                        "manifest.json").read_text())["created_at"]}]


def test_restore_verifies_selected_source_once(store, monkeypatch):
    engine = sys.modules["tracecad.engine"]
    generate = engine.generate

    def generate_distinct_findings(design, dest):
        findings = generate(design, dest)
        return [{**finding, "message": str(design["width"])} for finding in findings]

    monkeypatch.setattr(engine, "generate", generate_distinct_findings)
    first = store.save({"name": "example", "width": 1}, None)
    second = store.save({"name": "example", "width": 2}, first["revision"])
    assert first["findings"] != second["findings"]
    original_source = store.source("example", first["revision"])
    original_bytes = {path.name: path.read_bytes() for path in original_source.iterdir()
                      if path.name != "manifest.json"}
    original_revision = store._revision
    verified = []

    def record_revision(name, revision):
        verified.append(revision)
        return original_revision(name, revision)

    monkeypatch.setattr(store, "_revision", record_revision)
    restored = store.restore("example", first["revision"], second["revision"])
    assert verified.count(first["revision"]) == 1
    assert restored["findings"] == first["findings"]
    assert restored["history"] == [restored["revision"], second["revision"], first["revision"]]
    restored_source = store.source("example", restored["revision"])
    assert {name: (restored_source / name).read_bytes() for name in original_bytes} == original_bytes


def test_restore_rejects_revision_outside_history(store):
    first = store.save({"name": "example"}, None)
    source = store.source("example", first["revision"])
    unlisted = "a" * 32 if first["revision"] != "a" * 32 else "b" * 32
    shutil.copytree(source, source.parent / unlisted)
    store._revision("example", unlisted)
    before = store.inspect("example")
    with pytest.raises(FileNotFoundError, match=unlisted):
        store.restore("example", unlisted, first["revision"])
    assert store.inspect("example") == before


def test_restore_recovers_from_damaged_current_revision(store):
    first = store.save({"name": "example", "width": 1}, None)
    second = store.save({"name": "example", "width": 2}, first["revision"])
    (store.source("example", second["revision"]) / "design.json").write_text("damaged")

    with pytest.raises(RuntimeError, match="revision conflict"):
        store.restore("example", first["revision"], first["revision"])
    with pytest.raises(ValueError):
        store.save({"name": "example", "width": 3}, second["revision"])

    restored = store.restore("example", first["revision"], second["revision"])
    assert restored["design"]["width"] == 1
    assert restored["history"] == [restored["revision"], second["revision"], first["revision"]]


def test_concurrent_compare_and_swap(store):
    revision = store.save({"name": "example"}, None)["revision"]
    barrier = threading.Barrier(2)

    def save(width):
        barrier.wait()
        try:
            return store.save({"name": "example", "width": width}, revision)
        except RuntimeError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, [1, 2]))
    assert sum(result is not None for result in results) == 1


def test_failed_generation_preserves_head(store, monkeypatch):
    first = store.save({"name": "example"}, None)

    def fail(design, dest):
        (dest / "design.json").write_text("incomplete")
        raise ValueError("invalid design")

    monkeypatch.setitem(sys.modules, "tracecad.engine", types.SimpleNamespace(generate=fail))
    with pytest.raises(ValueError):
        store.save({"name": "example"}, first["revision"])
    assert store.inspect("example")["revision"] == first["revision"]
    assert store.inspect("example")["history"] == [first["revision"]]


def test_existing_project_cannot_be_created_again(store):
    store.save({"name": "example"}, None)
    with pytest.raises(RuntimeError):
        store.save({"name": "example"}, None)


@pytest.mark.parametrize("name", ["../outside", "Upper", "", "a/b", ".hidden", "a--b"])
def test_invalid_names_rejected(store, name):
    with pytest.raises(ValueError):
        store.save({"name": name}, None)
    with pytest.raises(ValueError):
        store.inspect(name)


def test_missing_and_invalid_revision_or_job(store):
    with pytest.raises(FileNotFoundError):
        store.inspect("missing")
    with pytest.raises(FileNotFoundError):
        store.save({"name": "missing"}, "a" * 32)
    with pytest.raises(ValueError):
        store.source("example", "../elsewhere")
    with pytest.raises(ValueError):
        store.job_dir("example", "../elsewhere")
    with pytest.raises(FileNotFoundError):
        store.source("example", "a" * 32)


@pytest.mark.parametrize("filename", ["design.json", "board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"])
def test_detects_changed_source_files(store, filename):
    saved = store.save({"name": "example"}, None)
    path = store.source("example", saved["revision"])
    (path / filename).write_text("manually changed")
    with pytest.raises(ValueError):
        store.inspect("example")
    with pytest.raises(ValueError):
        store.source("example", saved["revision"])
    with pytest.raises(ValueError):
        store.restore("example", saved["revision"], saved["revision"])


def test_inspect_jobs_newest_first_and_filter_revision(store):
    first = store.save({"name": "example"}, None)
    second = store.save({"name": "example", "width": 2}, first["revision"])
    for job_id, revision, timestamp in [
        ("a" * 32, first["revision"], "2024-01-01T00:00:00Z"),
        ("b" * 32, second["revision"], "2025-01-01T00:00:00Z"),
    ]:
        directory = store.job_dir("example", job_id)
        directory.mkdir(parents=True)
        (directory / "job.json").write_text(json.dumps({
            "id": job_id, "revision": revision, "created_at": timestamp,
            "kind": "preview", "status": "queued", "findings": [], "files": [],
        }))
    assert [job["id"] for job in store.inspect("example")["jobs"]] == ["b" * 32, "a" * 32]
    assert [job["id"] for job in store.inspect("example", first["revision"])["jobs"]] == ["a" * 32]
