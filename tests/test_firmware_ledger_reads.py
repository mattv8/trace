import hashlib
import sqlite3
import time

import pytest

from tracecad.firmware import ledger as module
from tracecad.firmware.ledger import Ledger
from tracecad.firmware.refusals import Refusal

REVISION = "a" * 32
OTHER = "b" * 32
DESIGN = "c" * 64
IMAGE = "d" * 64


@pytest.fixture
def ledger(tmp_path):
    result = Ledger(tmp_path)
    result.assign(REVISION, "U1", "target", IMAGE)
    result.save_scenario(REVISION, "U1", {"id": "scenario"})
    return result


def enqueue(ledger, revision=REVISION):
    return ledger.enqueue(revision, DESIGN, "U1", "scenario", "qualification", "local")


def test_uploads_and_existing_database(ledger):
    before = time.time()
    ledger.assign(REVISION, "U1", "target", "e" * 64, from_revision=OTHER)
    upload = ledger.uploads_of(REVISION)["U1"]
    assert upload["image"] == "e" * 64
    assert before <= upload["uploaded"] <= time.time()
    assert upload["from_revision"] == OTHER
    assert ledger.uploads_of(OTHER) == {}
    with pytest.raises(ValueError):
        ledger.assign(REVISION, "U1", "target", IMAGE, from_revision="bad")
    assert ledger.uploads_of(REVISION)["U1"] == upload
    with ledger._db() as db:
        db.execute("DROP TABLE uploads")
    reopened = Ledger(ledger.root)
    reopened.assign(REVISION, "U1", "target", IMAGE)
    assert reopened.uploads_of(REVISION)["U1"]["from_revision"] is None


def test_run_times(ledger):
    run = enqueue(ledger)
    queued = ledger.run_times([run["id"], "missing"])
    assert set(queued) == {run["id"]}
    assert queued[run["id"]]["submitted"] is not None
    assert queued[run["id"]]["started"] is None
    assert queued[run["id"]]["finished"] is None
    ledger.claim("local")
    assert ledger.run_times([run["id"]])[run["id"]]["started"] is not None
    ledger.finish(run["id"], "pass", [], "engine")
    assert ledger.run_times([run["id"]])[run["id"]]["finished"] is not None
    assert ledger.run_times([]) == {}
    with pytest.raises(ValueError):
        ledger.run_times(["missing"] * 201)


def test_older_and_assignments(ledger):
    ledger.assign(OTHER, "U1", "other", IMAGE)
    ledger.save_scenario(OTHER, "U1", {"id": "scenario"})
    first = enqueue(ledger, OTHER)
    enqueue(ledger)
    second = enqueue(ledger, OTHER)
    assert [run["id"] for run in ledger.older(REVISION)] == [second["id"], first["id"]]
    assert [run["id"] for run in ledger.older(REVISION, 1)] == [second["id"]]
    for limit in (0, 101, True):
        with pytest.raises(ValueError):
            ledger.older(REVISION, limit)
    assert {row["revision"] for row in ledger.assignments()} == {REVISION, OTHER}


def test_capacity_refusals(ledger, monkeypatch):
    monkeypatch.setattr(module, "MAX_RUNS", 0)
    with pytest.raises(Refusal, match="^run capacity reached$") as error:
        ledger.check_run_capacity()
    assert isinstance(error.value, ValueError) and error.value.code == "runs-full"
    monkeypatch.setattr(module, "MAX_RUNS", 1)
    monkeypatch.setattr(module, "MAX_PENDING", 0)
    with pytest.raises(Refusal, match="^pending run capacity reached$") as error:
        ledger.check_run_capacity()
    assert isinstance(error.value, ValueError) and error.value.code == "queue-full"


def test_reader(ledger):
    run = enqueue(ledger)
    ledger.claim("local")
    events = [
        {"kind": "gpio", "gpio": 3, "level": 1},
        {"kind": "gpio", "gpio": 4, "level": 1},
        {"kind": "gpio", "gpio": 3, "level": 0},
        {"kind": "other"},
        {"kind": "gpio", "gpio": 3, "level": "Z"},
    ]
    ledger.append(run["id"], events)
    reader = module.Reader(ledger.root)
    before = hashlib.sha256(ledger.path.read_bytes()).digest()
    assert reader.run(run["id"]) == ledger.get(run["id"])
    for after, limit in ((0, 2), (2, 2), (4, 512), (99, 1)):
        assert reader.events(run["id"], after, limit) == ledger.trace(run["id"], after, limit)
    assert reader.levels(run["id"]) == {3: "Z", 4: 1}
    for after, limit in ((-1, 1), (0, 0), (0, 513), (True, 1), (0, False)):
        with pytest.raises(ValueError):
            reader.events(run["id"], after, limit)
    for method in (reader.run, reader.events, reader.levels):
        with pytest.raises(KeyError, match="run not found"):
            method("missing")
    with sqlite3.connect(ledger.path) as db:
        db.execute("BEGIN IMMEDIATE")
        assert reader.run(run["id"]) == run | {"status": "running"}
    assert hashlib.sha256(ledger.path.read_bytes()).digest() == before


def test_reader_missing_file_does_not_create_directory(tmp_path):
    root = tmp_path / "absent"
    reader = module.Reader(root)
    for method in (reader.run, reader.events, reader.levels):
        with pytest.raises(KeyError, match="run not found"):
            method("missing")
    assert not root.exists()


def test_evidence_and_existing_schema(ledger):
    before = ledger.snapshot(REVISION)
    ledger.assign(OTHER, "U1", "target", IMAGE, from_revision=REVISION)
    assert ledger.snapshot(REVISION) == before
    expected = {
        "assignments": "revision ref target image",
        "scenarios": "revision ref id digest scenario",
        "runs": ("seq id revision design_sha256 ref target image scenario digest kind origin status checks engine "
                 "claimed circuit_sha256 finished trace_bytes submitted"),
        "events": "run_id seq event",
        "serial": "run_id content bytes",
        "commands": "seq run_id command dispatched",
        "exceptions": "seq revision record",
        "run_transitions": "seq run_id transition",
        "command_faults": "run_id",
    }
    with ledger._db() as db:
        for table, columns in expected.items():
            assert [row["name"] for row in db.execute(f"PRAGMA table_info({table})")] == columns.split()
def test_reader_handles_special_characters_in_path(tmp_path):
    from tracecad.firmware.ledger import Ledger, Reader

    root = tmp_path / "park#ed 100%"
    ledger = Ledger(root)
    ledger.assign("a" * 32, "U1", "target", "b" * 64)
    run = ledger.enqueue_session("a" * 32, "c" * 64, "U1", {"id": "live"}, "live", "local")
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    assert Reader(root).run(run["id"]) == run
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before
