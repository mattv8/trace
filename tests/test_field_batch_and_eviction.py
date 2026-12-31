import json
import time
import uuid
from types import SimpleNamespace

import field_calculation
import pytest
from test_field_jobs import NAME, project, run  # noqa: F401

from tracecad import field_batch, field_jobs, field_store, lab_results
from tracecad.field_store import Code, Reason


@pytest.mark.parametrize(("container", "pending", "lanes", "expected"), [
    (True, False, 2, 1),
    (False, True, 2, 1),
    (False, False, 2, 2),
    (True, True, 4, 4),
])
def test_field_request_limits_threads_on_small_containers_or_pending_jobs(
    tmp_path, monkeypatch, container, pending, lanes, expected
):
    store = SimpleNamespace(root=tmp_path, source=lambda *_: tmp_path)
    lane = object.__new__(field_jobs.FieldLane)
    lane.store = store
    monkeypatch.setattr(field_jobs.host, "cpu_lanes", lambda: lanes)
    monkeypatch.setattr(field_jobs.host, "container_memory_bytes", lambda: 1024 if container else None)
    monkeypatch.setattr(field_jobs, "Jobs", lambda _: SimpleNamespace(
        is_pending=lambda: pending, filled_board=lambda *_: None
    ))
    monkeypatch.setattr(field_jobs.lab_results, "get_summary", lambda *_: {
        "settings": {}, "waveform_sha256": "a" * 64,
    })
    monkeypatch.setattr(field_jobs.field_store, "board_path", lambda *_: tmp_path / "board")
    monkeypatch.setattr(field_jobs.field_store, "traces_key", lambda _: "key")
    row = {"revision": "r", "options": "{}", "result": "x", "token": "t", "limit_s": 1}
    assert lane._request("project", row, tmp_path)["threads"] == expected


def test_budget_compact_summary_is_bounded_and_retains_ranked_places():
    summary = {"analysis": "tran", "places": [{"net": "A", "description": "x" * 5000}] * 20,
               "connections": [{"description": "y" * 5000}] * 20}
    compact = field_store._compact_summary(summary)
    assert len(compact.encode()) <= 32768
    saved = json.loads(compact)
    assert saved["analysis"] == "tran"
    assert len(saved["places"]) == 12
    assert len(saved["connections"]) == 16
    assert saved["places"][0]["net"] == "A"


def test_budget_stopping_evicted_retry_restores_summary(project, run, monkeypatch):  # noqa: F811
    first = run()
    lane = field_jobs.FieldLane(project)
    assert lane.run_once()
    second = run()
    assert lane.run_once()
    monkeypatch.setattr(field_store, "MAX_BYTES", 1)
    field_store.prune(project, NAME)
    before = field_store.state(project, NAME, first)
    assert before["state"] == "evicted"
    assert field_store.start(project, NAME, first, {})["state"] == "waiting"
    after = field_store.stop(project, NAME, first, None)
    assert after["state"] == "evicted"
    assert after["summary"] == before["summary"]
    assert field_store.state(project, NAME, second)["state"] == "ready"
    described = field_store.describe(project, NAME, first)
    assert "Summary retained; raw field pictures were evicted." in described["text"]
    assert described["summary"]["places"] == before["summary"]["places"]
    assert field_store.start(project, NAME, first, {})["state"] == "waiting"
    assert lane.run_once()
    assert field_store.state(project, NAME, first)["state"] == "ready"


def test_budget_batch_recovers_interruption_and_preserves_interactive_coalescing(project, run, tmp_path, monkeypatch):  # noqa: F811
    calls = tmp_path / "solver-reruns"
    monkeypatch.setenv("FIELD_RUNS", str(calls))
    results = [run() for _ in range(11)]
    for result in results:
        field_store.keep_record(project, NAME, result, field_calculation.left_record(tmp_path / result))
    batch = field_batch.submit_or_resume(project, NAME, results)
    assert batch["queue"]["explicit_open"] == 8
    assert batch["counts"]["queued_for_slot"] == 3
    assert sum(case["state"] == "queued_for_slot" for case in batch["cases"]) == 3
    interrupted = results[0]
    row = field_store._row(project, NAME, interrupted)
    assert field_store.update(project, NAME, row, state="calculating")
    auto_old, auto_new = run(), run()
    assert field_store.state(project, NAME, auto_old)["code"] == "REPLACED"
    assert field_store.state(project, NAME, auto_new)["state"] == "waiting"
    field_store.keep_record(project, NAME, auto_new, field_calculation.left_record(tmp_path / auto_new))
    lane = field_jobs.FieldLane(project)
    for _ in range(12):
        assert lane.run_once()
    final = field_batch.status(project, NAME, batch["id"])
    assert final["status"] == "completed", final
    assert final["counts"]["ready"] == 11
    assert not calls.exists()


def test_budget_batch_eviction_is_terminal_and_retains_error(project, run, tmp_path, monkeypatch):  # noqa: F811
    results = [run() for _ in range(11)]
    for result in results:
        field_store.keep_record(project, NAME, result, field_calculation.left_record(tmp_path / result))
    publish = field_store.publish

    def with_error(store, name, row, work, summary):
        summary["limits"]["mesh"]["error_pct"] = 4.25
        return publish(store, name, row, work, summary)

    monkeypatch.setattr(field_store, "publish", with_error)
    monkeypatch.setattr(field_store, "MAX_BYTES", 1)
    batch = field_batch.submit_or_resume(project, NAME, results)
    lane = field_jobs.FieldLane(project)
    for _ in results:
        assert lane.run_once()
    final = field_batch.status(project, NAME, batch["id"])
    assert final["status"] == "completed", final
    assert final["counts"]["evicted"] == 10
    assert all(case["has_summary"] and case["error_pct"] == 4.25 for case in final["cases"])
    assert {case["state"] for case in final["cases"]} == {"ready", "evicted"}
    assert all(case["scope"] is None for case in final["cases"])
    assert field_batch.advance(project, NAME) == 0


def test_budget_batch_explicit_resume_requeues_stopped_item(project, run):  # noqa: F811
    result = run()
    batch = field_batch.submit_or_resume(project, NAME, [result])
    assert field_store.stop(project, NAME, result, None)["code"] == "STOPPED"
    assert field_batch.status(project, NAME, batch["id"])["counts"]["superseded"] == 1
    resumed = field_batch.submit_or_resume(project, NAME, batch_id=batch["id"])
    assert resumed["counts"]["waiting"] == 1
    assert field_jobs.FieldLane(project).run_once()
    assert field_batch.status(project, NAME, batch["id"])["counts"]["ready"] == 1


def test_budget_batch_rejects_invalid_inputs(project, run):  # noqa: F811
    result = run()
    for results in ([], ["invalid"]):
        with pytest.raises(ValueError):
            field_batch.submit_or_resume(project, NAME, results)
    with pytest.raises(ValueError, match="results must be unique"):
        field_batch.submit_or_resume(project, NAME, [result, result])
    with pytest.raises(ValueError, match="results must contain 1 to 64"):
        field_batch.submit_or_resume(project, NAME, [f"{index:064x}" for index in range(65)])
    with pytest.raises(ValueError):
        field_batch.submit_or_resume(project, NAME, [result], options=[])
    with pytest.raises(ValueError):
        field_batch.submit_or_resume(project, NAME, ["0" * 64])


def test_budget_batch_command_line_completion_fills_slot(project, run):  # noqa: F811
    results = [run() for _ in range(9)]
    batch = field_batch.submit_or_resume(project, NAME, results)
    assert batch["counts"]["queued_for_slot"] == 1
    field_jobs.FieldLane(project).run_result(NAME, results[0])
    rows = field_store.query(project, NAME, "SELECT count(*) AS total FROM fields WHERE explicit = 1 AND state = 'waiting'")
    assert rows[0]["total"] == 8


def test_budget_resume_stopped_case_waits_for_capacity(project, run):  # noqa: F811
    result = run()
    batch = field_batch.submit_or_resume(project, NAME, [result])
    field_store.stop(project, NAME, result, None)
    for _ in range(8):
        field_store.start(project, NAME, run(), {})
    resumed = field_batch.submit_or_resume(project, NAME, batch_id=batch["id"])
    assert resumed["status"] == "waiting_capacity"
    assert resumed["counts"]["queued_for_slot"] == 1
    assert resumed["cases"][0]["state"] == "queued_for_slot"


def test_budget_batch_reuses_only_matching_ready_options(project, run):  # noqa: F811
    result = run()
    field_store.start(project, NAME, result, {"mesh_mm": 0.4})
    lane = field_jobs.FieldLane(project)
    assert lane.run_once()
    same = field_batch.submit_or_resume(project, NAME, [result], options={"mesh_mm": 0.4})
    assert same["status"] == "completed"
    assert not lane.run_once()
    different = field_batch.submit_or_resume(project, NAME, [result], options={"mesh_mm": 0.5})
    assert different["counts"]["waiting"] == 1
    assert lane.run_once()
    assert field_batch.status(project, NAME, different["id"])["counts"]["ready"] == 1


def test_budget_removed_lab_result_does_not_block_later_batches(project, run, monkeypatch):  # noqa: F811
    monkeypatch.setattr(lab_results, "MAX_RESULTS", 1)
    old = run()
    batch = field_batch.submit_or_resume(project, NAME, [old])
    new = run()
    later = field_batch.submit_or_resume(project, NAME, [new])
    assert later["counts"]["waiting"] == 1
    missing = field_batch.status(project, NAME, batch["id"])
    assert missing["counts"]["superseded"] == 1
    assert missing["cases"][0]["code"] == "RESULT_MISSING"


def test_budget_batch_waits_for_other_options_then_calculates_its_own(project, run):  # noqa: F811
    result = run()
    field_store.start(project, NAME, result, {"mesh_mm": 0.4})
    batch = field_batch.submit_or_resume(project, NAME, [result], options={"mesh_mm": 0.5})
    assert batch["status"] == "running"
    assert batch["counts"]["waiting"] == 1
    lane = field_jobs.FieldLane(project)
    assert lane.run_once()
    assert field_store.state(project, NAME, result)["state"] == "waiting"
    assert lane.run_once()
    done = field_store.state(project, NAME, result)
    assert done["options"]["mesh_mm"] == 0.5
    assert field_batch.status(project, NAME, batch["id"])["counts"]["ready"] == 1


def _insert_batch(store, results: list[str], options: dict | None = None) -> str:
    """A batch as a crash leaves it: its rows are stored and nothing has been queued."""
    batch_id = uuid.uuid4().hex
    now = time.time()
    with field_store.transaction(store, NAME) as db:
        field_batch._tables(db)
        db.execute("INSERT INTO field_batches VALUES (?, ?, ?, ?)",
                   (batch_id, now, now, json.dumps(field_store.checked_options(options or {}))))
        db.executemany("INSERT INTO field_batch_items (batch_id, ordinal, result) VALUES (?, ?, ?)",
                       ((batch_id, i, result) for i, result in enumerate(results)))
    return batch_id


def _snapshot(store) -> tuple[list[dict], list[dict]]:
    return (field_store.query(store, NAME, "SELECT * FROM fields ORDER BY result"),
            field_store.query(store, NAME, "SELECT * FROM field_batch_items ORDER BY batch_id, ordinal"))


def _batch_count(store) -> int:
    if not field_store.query(store, NAME, "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'field_batches'"):
        return 0
    return field_store.query(store, NAME, "SELECT count(*) AS total FROM field_batches")[0]["total"]


def test_batch_status_only_reads_even_when_slots_are_free(project, run):  # noqa: F811
    result = run()
    batch_id = _insert_batch(project, [result])
    before = _snapshot(project)
    status = field_batch.status(project, NAME, batch_id)
    assert status["cases"][0]["state"] == "queued_for_slot"
    assert status["queue"]["available_slots"] == 8
    assert _snapshot(project) == before
    with pytest.raises(ValueError):
        field_batch.status(project, NAME, "missing")


def test_restarted_worker_discovers_pending_batch_without_status(project, run):  # noqa: F811
    result = run()
    lane = field_jobs.FieldLane(project)
    assert lane.run_once()  # Nothing is open now.
    batch_id = _insert_batch(project, [result], {"mesh_mm": 0.5})  # The batch was stored, then the worker stopped.
    assert field_store.state(project, NAME, result)["options"] == {}
    assert lane.run_once()  # The restarted worker queues and calculates it by itself.
    assert field_store.state(project, NAME, result)["options"]["mesh_mm"] == 0.5
    assert not lane.run_once()
    assert field_batch.status(project, NAME, batch_id)["counts"]["ready"] == 1


def test_batch_with_invalid_board_option_persists_nothing(project, run):  # noqa: F811
    result = run()
    with pytest.raises(ValueError, match="no part"):
        field_batch.submit_or_resume(project, NAME, [result], options={"refine": [{"mesh_mm": 0.2, "ref": "NOT-A-PART"}]})
    assert _batch_count(project) == 0


def test_batch_settles_result_removed_midway_and_continues(project, run, monkeypatch):  # noqa: F811
    gone, kept = run(), run()
    batch_id = _insert_batch(project, [gone, kept])
    real = lab_results.get_summary

    def without_gone(store, name, digest):
        if digest == gone:
            raise FileNotFoundError(digest)
        return real(store, name, digest)

    monkeypatch.setattr(lab_results, "get_summary", without_gone)
    batch = field_batch.submit_or_resume(project, NAME, batch_id=batch_id)
    assert batch["counts"]["superseded"] == 1
    assert batch["cases"][0]["code"] == "RESULT_MISSING"
    assert batch["cases"][1]["state"] == "waiting"


def test_batch_refusal_at_schedule_time_settles_item_and_continues(project, run, monkeypatch):  # noqa: F811
    refused, kept = run(), run()
    batch_id = _insert_batch(project, [refused, kept])
    real = field_store.refusal
    monkeypatch.setattr(field_store, "refusal", lambda store, name, entry: (
        Reason(Code.NOT_ROUTED, "Route it, then run the Lab again.") if entry["id"] == refused else real(store, name, entry)))
    batch = field_batch.submit_or_resume(project, NAME, batch_id=batch_id)
    assert batch["cases"][0]["state"] == "refused"
    assert batch["cases"][0]["code"] == "NOT_ROUTED"
    assert batch["cases"][1]["state"] == "waiting"


def test_failed_recalculation_keeps_earlier_fields_but_fails_its_attempt(project, run):  # noqa: F811
    result = run()
    lane = field_jobs.FieldLane(project)
    assert lane.run_once()
    first = field_batch.submit_or_resume(project, NAME, [result], options={"mesh_mm": 0.4})
    row = field_store._row(project, NAME, result)
    field_store.end(project, NAME, row, "failed", Reason(Code.CRASHED, "The solver crashed."))
    assert field_store.state(project, NAME, result)["state"] == "ready"
    failed = field_batch.status(project, NAME, first["id"])
    assert failed["cases"][0]["state"] == "failed"
    assert failed["cases"][0]["code"] == "CRASHED"
    second = field_batch.submit_or_resume(project, NAME, [result], options={"mesh_mm": 0.5})
    third = field_batch.submit_or_resume(project, NAME, [result], options={"mesh_mm": 0.6})
    assert third["counts"]["waiting"] == 1  # Its options wait for the other batch's calculation, which is explicit.
    assert lane.run_once()
    assert field_batch.status(project, NAME, second["id"])["cases"][0]["state"] == "ready"
    assert lane.run_once()
    assert field_batch.status(project, NAME, third["id"])["cases"][0]["state"] == "ready"
    assert field_batch.status(project, NAME, first["id"])["cases"][0]["state"] == "failed"
    assert field_store.state(project, NAME, result)["options"]["mesh_mm"] == 0.6


def test_stopped_retry_of_evicted_result_resumes_and_completes(project, run, monkeypatch):  # noqa: F811
    first = run()
    lane = field_jobs.FieldLane(project)
    assert lane.run_once()
    run()
    assert lane.run_once()
    monkeypatch.setattr(field_store, "MAX_BYTES", 1)
    field_store.prune(project, NAME)
    batch = field_batch.submit_or_resume(project, NAME, [first])
    assert batch["cases"][0]["state"] == "waiting"
    assert field_store.stop(project, NAME, first, None)["state"] == "evicted"
    stopped = field_batch.status(project, NAME, batch["id"])
    assert stopped["cases"][0]["state"] == "superseded"
    assert stopped["cases"][0]["code"] == "STOPPED"
    resumed = field_batch.submit_or_resume(project, NAME, batch_id=batch["id"])
    assert resumed["counts"]["waiting"] == 1
    assert lane.run_once()
    assert field_batch.status(project, NAME, batch["id"])["counts"]["ready"] == 1


def test_completed_item_that_is_evicted_stays_evicted_on_resume(project, run, monkeypatch):  # noqa: F811
    first = run()
    lane = field_jobs.FieldLane(project)
    assert lane.run_once()
    batch = field_batch.submit_or_resume(project, NAME, [first])
    assert batch["counts"]["ready"] == 1
    run()
    assert lane.run_once()
    monkeypatch.setattr(field_store, "MAX_BYTES", 1)
    field_store.prune(project, NAME)
    seen = field_batch.status(project, NAME, batch["id"])
    assert seen["cases"][0]["state"] == "evicted"
    assert seen["cases"][0]["has_summary"] is True
    resumed = field_batch.submit_or_resume(project, NAME, batch_id=batch["id"])
    assert resumed["counts"]["evicted"] == 1
    assert resumed["counts"]["waiting"] == 0
    assert resumed["cases"][0] == seen["cases"][0]
    assert not lane.run_once()
    assert field_store.state(project, NAME, first)["state"] == "evicted"


def test_budget_unstarted_batch_records_survive_pruning_with_zero_reruns(project, run, tmp_path, monkeypatch):  # noqa: F811
    calls = tmp_path / "solver-reruns"
    monkeypatch.setenv("FIELD_RUNS", str(calls))
    results = [run() for _ in range(11)]
    spare = run()
    for result in [*results, spare]:
        field_store.keep_record(project, NAME, result, field_calculation.left_record(tmp_path / result))
    for result in [*results[8:], spare]:
        field_store.stop(project, NAME, result, None)  # Their fields wait for a slot or nothing at all.
    records = field_store.folder(project, NAME) / "records"
    total = sum(path.stat().st_size for path in records.glob("*") if path.is_file())
    spare_size = sum(path.stat().st_size for path in records.glob(f"{spare}.*"))
    monkeypatch.setattr(field_store, "HANDOVER_SECONDS", 0)
    batch = field_batch.submit_or_resume(project, NAME, results)
    assert batch["counts"]["queued_for_slot"] == 3
    # Keep a still newer record so the spare is not protected as the newest.
    newest = run()
    field_store.stop(project, NAME, newest, None)
    field_store.keep_record(project, NAME, newest, field_calculation.left_record(tmp_path / newest))
    newest_size = sum(path.stat().st_size for path in records.glob(f"{newest}.*"))
    monkeypatch.setattr(field_store, "MAX_RECORD_BYTES", total - spare_size + newest_size)
    field_store.prune(project, NAME)
    assert not (records / f"{spare}.raw").exists()
    assert all((records / f"{result}.raw").exists() for result in results)
    lane = field_jobs.FieldLane(project)
    for _ in range(11):
        assert lane.run_once()
    final = field_batch.status(project, NAME, batch["id"])
    assert final["counts"]["ready"] == 11, final
    assert not calls.exists()


def test_evicted_state_compacts_oversized_summary_when_data_file_is_missing(project, run):  # noqa: F811
    result = run()
    assert field_jobs.FieldLane(project).run_once()
    row = field_store._row(project, NAME, result)
    summary = json.loads(row["summary"])
    summary["limits"]["notes"] = ["n" * 1000] * 60
    with field_store.transaction(project, NAME) as db:
        db.execute("UPDATE fields SET summary = ? WHERE result = ?", (json.dumps(summary), result))
    field_store.data_path(project, NAME, row).unlink()
    state = field_store.state(project, NAME, result)
    assert state["state"] == "evicted"
    assert len(json.dumps(state["summary"]).encode()) <= 32768


def _same_numbers_with_qualifiers(monkeypatch):
    """Every calculation gets a mesh error of 2.0%. A scoped one says what that error does not cover."""
    publish = field_store.publish

    def qualified(store, name, row, work, summary):
        scoped = "nets" in json.loads(row["options"])
        limits = summary["limits"]
        limits["mesh"]["error_pct"] = 2.0
        limits["availability"] = {"mesh_convergence": {
            "state": "bounded" if scoped else "converged", "error_pct": 2.0, "limited_by": "time"}}
        if scoped:
            limits["scope"] = {"time_window_s": [0.0, 1.0], "omitted_nets": ["V9"]}
        return publish(store, name, row, work, summary)

    monkeypatch.setattr(field_store, "publish", qualified)


def test_same_mesh_error_keeps_scope_and_convergence_in_batches_and_describe(project, run, monkeypatch):  # noqa: F811
    _same_numbers_with_qualifiers(monkeypatch)
    full = run()
    lane = field_jobs.FieldLane(project)
    assert lane.run_once()
    full_batch = field_batch.submit_or_resume(project, NAME, [full])
    scoped = run()
    scoped_batch = field_batch.submit_or_resume(project, NAME, [scoped], options={"nets": ["V5"]})
    assert lane.run_once()
    full_case = field_batch.status(project, NAME, full_batch["id"])["cases"][0]
    scoped_case = field_batch.status(project, NAME, scoped_batch["id"])["cases"][0]
    assert full_case["error_pct"] == scoped_case["error_pct"] == 2.0
    assert full_case["scope"] is None and full_case["error_state"] == "converged"
    assert scoped_case["scope"]["omitted_nets"] == ["V9"] and scoped_case["error_state"] == "bounded"

    full_described = field_store.describe(project, NAME, full, net="V5")
    scoped_described = field_store.describe(project, NAME, scoped, net="V5")
    assert full_described["summary"]["limits"]["mesh"]["error_pct"] == 2.0
    assert "scope" not in full_described["summary"]["limits"]
    assert full_described["summary"]["limits"]["availability"]["mesh_convergence"]["state"] == "converged"
    assert "Mesh convergence: converged, error 2.0%." in full_described["text"]
    limits = scoped_described["summary"]["limits"]
    assert limits["scope"]["omitted_nets"] == ["V9"]
    assert limits["availability"]["mesh_convergence"]["state"] == "bounded"
    assert "Scope:" in scoped_described["text"]
    assert "Mesh convergence: bounded, error 2.0%." in scoped_described["text"]


def test_small_container_with_kicad_defers_batch_discovered_in_the_same_turn(project, run, monkeypatch):  # noqa: F811
    result = run()
    lane = field_jobs.FieldLane(project)
    assert lane.run_once()
    _insert_batch(project, [result], {"mesh_mm": 0.5})
    monkeypatch.setattr(field_jobs.host, "container_memory_bytes", lambda: 1024)
    monkeypatch.setattr(field_jobs, "_kicad_running", lambda store: True)
    monkeypatch.setattr(field_jobs.FieldLane, "_run", lambda *args, **kwargs: pytest.fail("calculated on a small container"))
    assert not lane.run_once()
    assert field_store.state(project, NAME, result)["state"] == "waiting"
