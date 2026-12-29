import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest

from tracecad.firmware.ledger import Ledger

REVISION = "a" * 32
DESIGN = "b" * 64
IMAGE = "c" * 64


def prepared(tmp_path):
    ledger = Ledger(tmp_path)
    ledger.assign(REVISION, "U1", "esp32-mini-1-n4", IMAGE)
    scenario = {"id": "é", "end_ns": 10}
    digest = ledger.save_scenario(REVISION, "U1", scenario)
    assert digest == hashlib.sha256(
        json.dumps(scenario, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return ledger


def test_run_captures_immutable_inputs_and_complete_history(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "hosted")
    ledger.save_scenario(REVISION, "U1", {"id": "é", "end_ns": 20})
    ledger.assign(REVISION, "U1", "tinypico", "d" * 64)
    assert ledger.get(run["id"])["scenario"]["end_ns"] == 10
    assert ledger.get(run["id"])["image"] == IMAGE
    assert ledger.claim("hosted")["id"] == run["id"]
    ledger.append(run["id"], [{"at_ns": 0}, {"at_ns": 1}])
    assert ledger.trace(run["id"], limit=1) == {
        "events": [{"at_ns": 0}], "next": 1, "more": True
    }
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    with pytest.raises(ValueError):
        ledger.finish(run["id"], "fail", [], "engine")
    assert ledger.snapshot(REVISION)["runs"][0]["status"] == "pass"


def test_claim_is_atomic_and_experiments_are_separate(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(lambda _: Ledger(tmp_path).claim("local"), range(8)))
    assert [claim["id"] for claim in claims if claim] == [run["id"]]
    ledger.inject(run["id"], 2, 1)
    assert ledger.commands(run["id"]) == [{"gpio": 2, "level": 1}]
    assert ledger.commands(run["id"]) == []
    assert ledger.snapshot(REVISION)["runs"] == []


def test_exceptions_and_invalid_states(tmp_path):
    ledger = prepared(tmp_path)
    ledger.exception({"revision": REVISION, "ref": "U1"})
    assert ledger.snapshot(REVISION)["exceptions"] == [{"revision": REVISION, "ref": "U1"}]
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "hosted")
    with pytest.raises(ValueError):
        ledger.inject(run["id"], 2, 1)
    with pytest.raises(ValueError):
        ledger.finish(run["id"], "pass", [], "engine")


def test_experiment_pins_source_configuration(tmp_path):
    ledger = prepared(tmp_path)
    assert ledger.root == tmp_path
    source = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "hosted")
    ledger.assign(REVISION, "U1", source["target"], "d" * 64)
    ledger.save_scenario(REVISION, "U1", {"id": "é", "end_ns": 20})
    experiment = ledger.enqueue(
        REVISION, DESIGN, "U1", "é", "experiment", "local", source_run=source["id"]
    )
    assert (experiment["image"], experiment["scenario"], experiment["digest"]) == (
        source["image"], source["scenario"], source["digest"]
    )
    ledger.assign("f" * 32, "U1", source["target"], IMAGE)
    ledger.assign(REVISION, "U2", source["target"], IMAGE)
    for revision, design, ref, scenario, kind in [
        (REVISION, DESIGN, "U1", "é", "qualification"),
        ("f" * 32, DESIGN, "U1", "é", "experiment"),
        (REVISION, "e" * 64, "U1", "é", "experiment"),
        (REVISION, DESIGN, "U2", "é", "experiment"),
        (REVISION, DESIGN, "U1", "other", "experiment"),
    ]:
        with pytest.raises((ValueError, KeyError)):
            ledger.enqueue(revision, design, ref, scenario, kind, "local", source_run=source["id"])
    ledger.assign(REVISION, "U1", "tinypico", "d" * 64)
    with pytest.raises(ValueError):
        ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local", source_run=source["id"])
    with pytest.raises(KeyError):
        ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local", source_run="missing")


def test_pending_capacity_is_atomic_and_released_on_finish(tmp_path):
    ledger = prepared(tmp_path)

    def enqueue(_):
        try:
            return Ledger(tmp_path).enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(enqueue, range(12)))
    assert sum(result is not None for result in results) == 8
    run = ledger.claim("local")
    with pytest.raises(ValueError):
        ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    ledger.finish(run["id"], "unknown", [], "engine")
    assert ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")


def test_scenario_and_exception_capacities(tmp_path):
    ledger = prepared(tmp_path)
    for number in range(63):
        ledger.save_scenario(REVISION, "U1", {"id": str(number)})
    ledger.save_scenario(REVISION, "U1", {"id": "0", "updated": True})
    with pytest.raises(ValueError):
        ledger.save_scenario(REVISION, "U1", {"id": "overflow"})
    ledger.save_scenario(REVISION, "U2", {"id": "separate"})
    for number in range(1024):
        ledger.exception({"revision": REVISION, "number": number})
    with pytest.raises(ValueError):
        ledger.exception({"revision": REVISION})
    ledger.exception({"revision": "f" * 32})
    assert len(ledger.snapshot(REVISION)["exceptions"]) == 1024


def test_stale_claim_is_preserved_as_error_and_late_finish_rejected(tmp_path, monkeypatch):
    ledger = prepared(tmp_path)
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1000)
    old = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    ledger.claim("local")
    new = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1899)
    assert ledger.claim("hosted") is None
    assert ledger.get(old["id"])["status"] == "running"
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1901)
    assert ledger.claim("local") is None
    ledger.expire({old["id"]})
    assert ledger.get(old["id"])["status"] == "running"
    ledger.expire(set())
    assert ledger.claim("local")["id"] == new["id"]
    assert ledger.get(old["id"])["status"] == "error"
    with pytest.raises(ValueError):
        ledger.finish(old["id"], "pass", [], "old engine")
    assert len(ledger.snapshot(REVISION)["runs"]) == 2


def test_qualifying_attempts_for_same_test_do_not_run_concurrently(tmp_path):
    ledger = prepared(tmp_path)
    first = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    second = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "hosted")
    assert ledger.claim("local")["id"] == first["id"]
    assert ledger.claim("hosted") is None
    ledger.finish(first["id"], "fail", [{"status": "fail"}], "engine")
    assert ledger.claim("hosted")["id"] == second["id"]


def test_exception_decision_holds_write_lock_through_insertion(tmp_path):
    ledger = prepared(tmp_path)
    entered, release, attempted, written = (Event() for _ in range(4))

    def decide(snapshot):
        assert snapshot["assignments"]["U1"]["image"] == IMAGE
        entered.set()
        assert release.wait(5)
        return {"revision": REVISION, "image": IMAGE}

    def assign():
        attempted.set()
        ledger.assign(REVISION, "U1", "esp32-mini-1-n4", "d" * 64)
        written.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        decision = pool.submit(ledger.decide_exception, REVISION, decide)
        assert entered.wait(5)
        mutation = pool.submit(assign)
        assert attempted.wait(5)
        assert not written.wait(0.1)
        release.set()
        assert decision.result(timeout=5)["exceptions"][0]["image"] == IMAGE
        mutation.result(timeout=5)
    assert ledger.snapshot(REVISION)["assignments"]["U1"]["image"] == "d" * 64


@pytest.mark.parametrize("dispatched", [False, True])
def test_unobserved_accepted_command_fails_experiment(tmp_path, dispatched):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.inject(run["id"], 2, 1)
    if dispatched:
        assert ledger.commands(run["id"]) == [{"gpio": 2, "level": 1}]
        assert ledger.commands(run["id"]) == []
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    assert ledger.get(run["id"])["status"] == "error"


def test_unmatched_live_observation_permanently_fails_experiment(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.inject(run["id"], 2, 1)
    ledger.inject(run["id"], 2, 0)
    ledger.commands(run["id"])
    with pytest.raises(ValueError):
        ledger.acknowledge(run["id"], 2, 0)
    ledger.acknowledge(run["id"], 2, 1)
    ledger.acknowledge(run["id"], 2, 0)
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    assert ledger.get(run["id"])["status"] == "error"


def test_ordered_live_observations_acknowledge_commands(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.inject(run["id"], 2, 1)
    ledger.inject(run["id"], 2, 0)
    ledger.commands(run["id"])
    ledger.acknowledge(run["id"], 2, 1)
    ledger.acknowledge(run["id"], 2, 0)
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    assert ledger.get(run["id"])["status"] == "pass"


def test_generic_scripted_or_pull_events_do_not_acknowledge_commands(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.inject(run["id"], 2, 1)
    ledger.commands(run["id"])
    ledger.append(run["id"], [{"kind": "input", "gpio": 2, "level": 1, "at_ns": 0}])
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    assert ledger.get(run["id"])["status"] == "error"


def test_concurrent_first_access_adds_each_column_once(tmp_path):
    def first_access(root, barrier):
        barrier.wait()
        return Ledger(root)

    with ThreadPoolExecutor(8) as pool:
        for attempt in range(20):
            barrier = Barrier(8)
            opened = [pool.submit(first_access, tmp_path / str(attempt), barrier) for _ in range(8)]
            for result in opened:
                result.result()


def test_abandon_and_usage_record_finished_run(tmp_path, monkeypatch):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1000.5)
    ledger.claim("local")
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1002.5)
    ledger.abandon(run["id"])
    assert ledger.usage(run["id"]) == {
        "status": "error", "started_at": 1000, "finished_at": 1002, "duration_ms": 2000
    }
    assert ledger.get(run["id"])["checks"] == [
        {"status": "error", "detail": "worker stopped before the run ended"}
    ]
    ledger.abandon(run["id"])
    with ledger._db() as db:
        assert db.execute("SELECT count(*) FROM run_transitions WHERE transition='finish'").fetchone()[0] == 1


def test_trace_byte_capacity(tmp_path, monkeypatch):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    monkeypatch.setattr("tracecad.firmware.ledger.MAX_TRACE_BYTES", 20, raising=False)
    ledger.append(run["id"], [{"v": "12345"}])
    with pytest.raises(ValueError, match="trace capacity reached"):
        ledger.append(run["id"], [{"v": "12345"}])


def test_reclaim_preserves_qualification_and_active_images(tmp_path):
    ledger = prepared(tmp_path)
    images = tmp_path / "images"
    images.mkdir()
    (images / IMAGE).write_bytes(b"a" * 100)
    orphan = images / ("d" * 64)
    orphan.write_bytes(b"b" * 100000)
    experiment = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.append(experiment["id"], [{"x": "y" * 10000}])
    ledger.finish(experiment["id"], "pass", [], "")
    qualification = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    before = ledger.retained_bytes()
    freed = ledger.reclaim(REVISION, 100000)
    assert freed == before - ledger.retained_bytes()
    with pytest.raises(KeyError):
        ledger.get(experiment["id"])
    assert ledger.get(qualification["id"])["status"] == "queued"
    assert (images / IMAGE).exists()
    assert not orphan.exists()


@pytest.mark.parametrize(("content", "text", "total", "truncated"), [
    (b"hello \xff", "hello \ufffd", 7, False),
    (b"x" * 65536, "x" * 65536, 65536, False),
    (b"x" * 65537, "x" * 65536, 65537, True),
    (b"x" * 65535 + "é".encode(), "x" * 65535 + "\ufffd", 65537, True),
    (b"", "", 0, False),
])
def test_serial_round_trip_and_byte_limit(tmp_path, content, text, total, truncated):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "pass", [], "engine", serial=content)
    assert ledger.serial(run["id"]) == {"text": text, "bytes": total, "truncated": truncated}
    with ledger._db() as db:
        assert db.execute("SELECT 1 FROM serial WHERE run_id=?", (run["id"],)).fetchone()


@pytest.mark.parametrize("mode", ["none", "error", "command"])
def test_serial_is_not_stored_without_evaluation(tmp_path, mode):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    if mode == "command":
        ledger.inject(run["id"], 2, 1)
    ledger.finish(run["id"], "error" if mode == "error" else "pass", [], "engine",
                  serial=None if mode == "none" else b"secret")
    assert ledger.serial(run["id"]) == {"text": "", "bytes": 0, "truncated": False}
    with ledger._db() as db:
        assert db.execute("SELECT 1 FROM serial WHERE run_id=?", (run["id"],)).fetchone() is None
    if mode == "command":
        assert ledger.get(run["id"])["status"] == "error"
    with pytest.raises(KeyError, match="run not found"):
        ledger.serial("missing")


def test_old_database_adds_serial_table(tmp_path):
    ledger = prepared(tmp_path)
    with ledger._db() as db:
        db.execute("DROP TABLE serial")
    ledger = Ledger(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "fail", [], "engine", serial=b"old db")
    assert ledger.serial(run["id"])["text"] == "old db"


def test_reclaim_removes_serial_and_counts_freed_space(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "pass", [], "engine", serial=b"x" * 65536)
    before = ledger.retained_bytes()
    freed = ledger.reclaim(REVISION, 1)
    assert freed > 0
    assert freed == before - ledger.retained_bytes()
    with ledger._db() as db:
        assert db.execute("SELECT 1 FROM serial WHERE run_id=?", (run["id"],)).fetchone() is None
    with pytest.raises(KeyError, match="run not found"):
        ledger.serial(run["id"])


def test_serial_content_is_not_in_other_views(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "unknown", [], "engine", serial=b"private-serial-marker")
    views = [ledger.get(run["id"]), ledger.recent(REVISION),
             ledger.snapshot(REVISION), ledger.trace(run["id"])]
    with ledger.frozen(REVISION) as frozen:
        views.append(frozen)
    assert "private-serial-marker" not in json.dumps(views)


@pytest.mark.parametrize("value", ["text", bytearray(b"text"), 0, False])
def test_serial_rejects_invalid_types_before_database_access(tmp_path, monkeypatch, value):
    ledger = prepared(tmp_path)
    def unexpected_db():
        raise AssertionError("database accessed")
    monkeypatch.setattr(ledger, "_db", unexpected_db)
    with pytest.raises(ValueError):
        ledger.finish("missing", "pass", [], "engine", serial=value)


def test_serial_and_result_roll_back_together(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    ledger.claim("local")
    with ledger._db() as db:
        db.execute("""CREATE TRIGGER fail_finish BEFORE INSERT ON run_transitions
                   WHEN NEW.transition='finish' BEGIN SELECT RAISE(ABORT, 'failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="failure"):
        ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine", serial=b"secret")
    assert ledger.get(run["id"])["status"] == "running"
    assert ledger.get(run["id"])["checks"] == []
    with ledger._db() as db:
        assert db.execute("SELECT 1 FROM serial WHERE run_id=?", (run["id"],)).fetchone() is None
