import hashlib
import json

import pytest

from tracecad.firmware import ledger as module
from tracecad.firmware.ledger import Ledger
from tracecad.firmware.qualification import evaluate

REVISION = "a" * 32
DESIGN = "b" * 64
IMAGE = "c" * 64
SCENARIO = {"id": "é", "end_ns": 10}


def test_sessions_do_not_advance_evidence_transition_order(tmp_path):
    def exercise(root, sessions):
        ledger = Ledger(root)
        ledger.assign(REVISION, "U1", "target", IMAGE)
        ledger.save_scenario(REVISION, "U1", SCENARIO)
        run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
        ledger.claim("local")
        if sessions:
            live = session(ledger, "live")
            ledger.claim("local")
            ledger.finish(live["id"], "unknown", [], "")
            cancelled = session(ledger, "live")
            ledger.ask_to_stop(cancelled["id"], "ann")
            abandoned = session(ledger, "start")
            ledger.claim("local")
            ledger.abandon(abandoned["id"])
        ledger.finish(run["id"], "pass", [], "engine")
        row = ledger.snapshot(REVISION)["history"][0]
        return {key: value for key, value in row.items() if key not in ("id", "seq")}

    assert exercise(tmp_path / "with", True) == exercise(tmp_path / "without", False)


@pytest.fixture
def ledger(tmp_path):
    result = Ledger(tmp_path)
    result.assign(REVISION, "U1", "esp32-mini-1-n4", IMAGE)
    return result


def session(ledger, kind):
    return ledger.enqueue_session(REVISION, DESIGN, "U1", SCENARIO, kind, "local")


def finish(ledger, run):
    assert ledger.claim("local")["id"] == run["id"]
    ledger.finish(run["id"], "pass", [], "engine", b"serial")


@pytest.mark.parametrize("kind", ["start", "live"])
def test_session_inputs_and_validation(ledger, kind):
    run = session(ledger, kind)
    digest = hashlib.sha256(json.dumps(SCENARIO, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert (run["kind"], run["status"], run["target"], run["image"], run["scenario"], run["digest"]) == (
        kind, "queued", "esp32-mini-1-n4", IMAGE, SCENARIO, digest
    )
    with ledger._db() as db:
        assert db.execute("SELECT count(*) FROM scenarios").fetchone()[0] == 0
        assert db.execute("SELECT submitted FROM runs WHERE id=?", (run["id"],)).fetchone()[0] is not None
    with pytest.raises(ValueError, match="assignment missing"):
        ledger.enqueue_session(REVISION, DESIGN, "missing", SCENARIO, kind, "local")
    with pytest.raises(ValueError):
        session(ledger, "qualification")
    with pytest.raises(ValueError):
        ledger.enqueue(REVISION, DESIGN, "U1", "é", "live", "local")
    for invalid in ({}, {"id": ""}, {"id": 1}, None):
        with pytest.raises(ValueError):
            ledger.enqueue_session(REVISION, DESIGN, "U1", invalid, kind, "local")


def test_schema_unchanged(ledger):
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


def test_sessions_do_not_change_evidence(ledger):
    design = {"components": []}
    ledger.save_scenario(REVISION, "U1", SCENARIO)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    finish(ledger, run)
    before = ledger.snapshot(REVISION)
    fingerprint = evaluate(design, REVISION, before)["fingerprint"]
    for kind in ("start", "live"):
        finish(ledger, session(ledger, kind))
    after = ledger.snapshot(REVISION)
    assert after == before
    assert evaluate(design, REVISION, after)["fingerprint"] == fingerprint


def test_eviction_preserves_active_and_evidence(ledger):
    ledger.save_scenario(REVISION, "U1", SCENARIO)
    evidence = []
    for kind in ("qualification", "experiment"):
        run = ledger.enqueue(REVISION, DESIGN, "U1", "é", kind, "local")
        finish(ledger, run)
        evidence.append(run["id"])
    finished = []
    for number in range(50):
        run = session(ledger, "start" if number % 2 else "live")
        assert ledger.claim("local")["id"] == run["id"]
        ledger.append(run["id"], [{"n": number}])
        ledger.finish(run["id"], "pass", [], "engine", b"serial")
        finished.append(run["id"])
    running = session(ledger, "live")
    ledger.claim("local")
    queued = session(ledger, "start")
    session(ledger, "live")
    with pytest.raises(KeyError):
        ledger.get(finished[0])
    for run_id in [*finished[1:], *evidence, running["id"], queued["id"]]:
        assert ledger.get(run_id)
    with ledger._db() as db:
        for table in ("events", "serial", "commands", "command_faults", "run_transitions"):
            assert db.execute(f"SELECT count(*) FROM {table} WHERE run_id=?", (finished[0],)).fetchone()[0] == 0


def test_reclaim_sessions(ledger):
    runs = []
    for kind in ("start", "live"):
        run = session(ledger, kind)
        finish(ledger, run)
        runs.append(run["id"])
    images = ledger.root / "images"
    images.mkdir()
    (images / "unreferenced").write_bytes(b"x" * 100)
    ledger.reclaim(REVISION, 1)
    for run_id in runs:
        with pytest.raises(KeyError):
            ledger.get(run_id)


def test_interactive_kinds(ledger):
    live = session(ledger, "live")
    assert ledger.claim("local")["id"] == live["id"]
    ledger.inject(live["id"], 2, 1)
    assert ledger.commands(live["id"]) == [{"gpio": 2, "level": 1}]
    ledger.acknowledge(live["id"], 2, 1)
    ledger.finish(live["id"], "pass", [], "engine")
    ledger.save_scenario(REVISION, "U1", SCENARIO)
    for kind in ("start", "qualification"):
        run = (session(ledger, kind) if kind == "start" else
               ledger.enqueue(REVISION, DESIGN, "U1", "é", kind, "local"))
        ledger.claim("local")
        for method, args in ((ledger.inject, (2, 1)), (ledger.commands, ()), (ledger.acknowledge, (2, 1))):
            with pytest.raises(ValueError, match="run is not a running experiment"):
                method(run["id"], *args)
        ledger.finish(run["id"], "pass", [], "engine")


@pytest.mark.parametrize("dispatch", [False, True])
def test_live_discards_unobserved_commands(ledger, dispatch):
    run = session(ledger, "live")
    ledger.claim("local")
    ledger.inject(run["id"], 2, 1)
    if dispatch:
        ledger.commands(run["id"])
    ledger.finish(run["id"], "pass", [], "engine")
    assert ledger.get(run["id"])["status"] == "pass"
    with ledger._db() as db:
        assert db.execute("SELECT count(*) FROM commands WHERE run_id=?", (run["id"],)).fetchone()[0] == 0


def test_command_fault_and_experiment_behavior(ledger):
    live = session(ledger, "live")
    ledger.claim("local")
    with pytest.raises(ValueError):
        ledger.acknowledge(live["id"], 2, 1)
    ledger.finish(live["id"], "pass", [], "engine")
    assert ledger.get(live["id"])["status"] == "error"
    ledger.save_scenario(REVISION, "U1", SCENARIO)
    experiment = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.inject(experiment["id"], 2, 1)
    ledger.finish(experiment["id"], "pass", [], "engine")
    assert ledger.get(experiment["id"])["status"] == "error"


def test_append_capacity_exception(ledger, monkeypatch):
    run = session(ledger, "live")
    ledger.claim("local")
    monkeypatch.setattr(module, "MAX_EVENTS", 0)
    with pytest.raises(module.CapacityReached, match="event capacity reached"):
        ledger.append(run["id"], [{}])
    monkeypatch.setattr(module, "MAX_EVENTS", 1)
    monkeypatch.setattr(module, "MAX_TRACE_BYTES", 1)
    with pytest.raises(module.CapacityReached, match="trace capacity reached"):
        ledger.append(run["id"], [{}])
