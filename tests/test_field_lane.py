"""Field calculations from the record of a Lab run: time limit, Stop, earlier fields, records and turns. The physics is replaced."""
# ruff: noqa: F811 - The fixtures come from the other file.

import fcntl
import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import field_calculation
import pytest
from fastapi.testclient import TestClient
from test_field_jobs import (  # noqa: F401
    CHILD,
    FILLING_KICAD,
    FOUR_LAYERS,
    NAME,
    WORKER,
    hosted,
    is_running,
    kicad,
    kisi,
    project,
    report,
    run,
    url,
    wait_for,
)

from tracecad import field_jobs, field_store, lab_results, lab_runs
from tracecad.api import create_app
from tracecad.jobs import Jobs

REAL_COMMAND = field_jobs.FieldLane.command
MOVED = {"placement": {"source:supply": ["J1", "2"]}}


@pytest.fixture
def runs(tmp_path, monkeypatch):
    """How often the calculations simulated again."""
    path = tmp_path / "runs"
    monkeypatch.setenv("FIELD_RUNS", str(path))
    return lambda: len(path.read_text().split()) if path.exists() else 0


@pytest.fixture
def limit(tmp_path, monkeypatch):
    """Set the number of the project, for this process and for the calculations."""
    path = tmp_path / "limit"
    monkeypatch.setenv("FIELD_LIMIT", str(path))
    monkeypatch.setattr(lab_runs, "limit", lambda *_: float(path.read_text()))

    def set_limit(seconds: float) -> None:
        new = path.with_suffix(".new")
        new.write_text(str(seconds))
        new.replace(path)

    set_limit(600)
    return set_limit


@pytest.fixture
def lane(project):
    return field_jobs.FieldLane(project)


def begin(lane) -> threading.Thread:
    thread = threading.Thread(target=lane.run_once, daemon=True)
    thread.start()
    return thread


def state_of(store, result) -> dict:
    return field_store.state(store, NAME, result)


def test_explicit_requests_survive_later_automatic_requests_and_requeue(project, run):
    first = run()
    field_store.start(project, NAME, first, {"mesh_mm": 0.4})
    second = run()
    field_store.start(project, NAME, second, {"mesh_mm": 0.5})
    before = field_store.query(project, NAME, "SELECT * FROM fields WHERE result = ?", (first,))[0]
    run()
    assert field_store.put_back(project, NAME, before, 1)
    after = field_store.query(project, NAME, "SELECT * FROM fields WHERE state = 'waiting'")
    assert {row["result"] for row in after} >= {first, second}
    assert next(row for row in after if row["result"] == first)["options"] == before["options"]


def test_explicit_waiting_capacity_is_bounded(project, run, monkeypatch):
    monkeypatch.setattr(field_store, "MAX_EXPLICIT_WAITING", 2)
    for _ in range(2):
        result = run()
        field_store.start(project, NAME, result, {})
    third = run()
    with pytest.raises(field_store.ExplicitWaitingCapacity, match="waiting capacity"):
        field_store.start(project, NAME, third, {})


def test_capacity_refusal_does_not_remember(project, run, monkeypatch):
    monkeypatch.setattr(field_store, "MAX_EXPLICIT_WAITING", 1)
    field_store.start(project, NAME, run(), {})
    result = run()
    with pytest.raises(field_store.ExplicitWaitingCapacity):
        field_store.start(project, NAME, result, {"stack": FOUR_LAYERS, "remember": True})
    assert field_store.query(project, NAME, "SELECT * FROM remembered") == []


def test_active_explicit_request_reserves_its_requeue_slot(project, run, monkeypatch):
    monkeypatch.setattr(field_store, "MAX_EXPLICIT_WAITING", 1)
    first = run()
    field_store.start(project, NAME, first, {})
    row = field_store.query(project, NAME, "SELECT * FROM fields WHERE result = ?", (first,))[0]
    assert field_store.update(project, NAME, row, state="recording")
    with pytest.raises(field_store.ExplicitWaitingCapacity):
        field_store.start(project, NAME, run(), {})
    assert field_store.put_back(project, NAME, row, 1)


def test_long_auto_request_does_not_give_way_to_another_revision(project, monkeypatch):
    entries = {
        "old": {"revision": "one", "run_seconds": field_store.lab_runs.LONG_SECONDS + 1,
                "settings": {"bench": "bench", "corner": "nominal"}},
        "new": {"revision": "two", "settings": {"bench": "bench", "corner": "nominal"}},
    }
    monkeypatch.setattr(lab_results, "get_summary", lambda _store, _name, result: entries[result])
    assert not field_store._gives_way(project, NAME, "old", "new")


def test_interrupted_explicit_request_is_not_replaced(project, run):
    result = run()
    field_store.start(project, NAME, result, {"mesh_mm": 0.4})
    row = field_store.query(project, NAME, "SELECT * FROM fields WHERE result = ?", (result,))[0]
    assert field_store.update(project, NAME, row, state="recording")
    run()
    assert field_store.put_back(project, NAME, row, 1)
    assert state_of(project, result)["state"] == "waiting"


def test_interrupted_automatic_request_survives_newer_explicit_placement(project, run):
    automatic = run()
    row = field_store.query(project, NAME, "SELECT * FROM fields WHERE result = ?", (automatic,))[0]
    assert field_store.update(project, NAME, row, state="recording")
    explicit = run()
    field_store.start(project, NAME, explicit, MOVED)
    assert field_store.put_back(project, NAME, row, 1)
    current = field_store.query(project, NAME, "SELECT token, state FROM fields WHERE result = ?", (automatic,))[0]
    assert current == {"token": row["token"], "state": "waiting"}


def test_ahead_rotates_projects_after_sorting_each_queue(project, monkeypatch):
    rows = [
        ("a", {"result": "a2", "token": "a2", "requested": 3, "project_turn": 1, "state": "waiting"}),
        ("b", {"result": "b2", "token": "b2", "requested": 4, "project_turn": 1, "state": "waiting"}),
        ("b", {"result": "b1", "token": "b1", "requested": 2, "project_turn": 1, "state": "waiting"}),
        ("a", {"result": "a1", "token": "a1", "requested": 1, "project_turn": 1, "state": "waiting"}),
    ]
    monkeypatch.setattr(field_store, "open_fields", lambda _root: SimpleNamespace(all=lambda: rows))
    monkeypatch.setattr(field_store, "held", lambda *_: False)
    assert {row["token"]: field_store._ahead(project, row) for _, row in rows} == {"a1": 0, "b1": 1, "a2": 2, "b2": 3}


def test_promoted_active_request_stays_explicit_when_requeued(project, run, monkeypatch):
    result = run()
    row = field_store.query(project, NAME, "SELECT * FROM fields WHERE result = ?", (result,))[0]
    assert field_store.update(project, NAME, row, state="recording")
    monkeypatch.setattr(field_store, "held", lambda *_: True)
    field_store.start(project, NAME, result, {})
    run()
    assert field_store.put_back(project, NAME, row, 1)
    assert state_of(project, result)["state"] == "waiting"


@pytest.mark.parametrize("lab_result", [None, "a" * 64])
def test_simulation_summary_id_explains_lab_result(project, lab_result):
    digest = "b" * 64
    folder = project.root / "simulation-results" / NAME / project.revision
    folder.mkdir(parents=True)
    (folder / f"{digest}.json").write_text(json.dumps({"lab_result": lab_result}))
    with pytest.raises(field_store.ResultDiagnostic, match="simulation summary ID.*lab_result") as error:
        state_of(project, digest)
    if lab_result:
        assert lab_result in str(error.value)
    with pytest.raises(FileNotFoundError, match="simulation summary ID.*lab_result"):
        field_store.start(project, NAME, digest, {})
    with pytest.raises(FileNotFoundError, match="simulation summary ID.*lab_result"):
        field_store.describe(project, NAME, digest)


def test_evicted_and_unknown_lab_result_errors(project, run, monkeypatch):
    monkeypatch.setattr(lab_results, "MAX_RESULTS", 1)
    result = run()
    run()
    with pytest.raises(field_store.ResultDiagnostic, match="evicted"):
        state_of(project, result)
    with pytest.raises(FileNotFoundError, match="evicted"):
        field_store.start(project, NAME, result, {})
    with pytest.raises(FileNotFoundError, match="evicted"):
        field_store.describe(project, NAME, result)
    with pytest.raises(FileNotFoundError, match="^Result not found$"):
        state_of(project, "c" * 64)


def test_project_turns_interleave_after_restart(project, run):
    first = run()
    field_store.start(project, NAME, first, {})
    other = project.root / "projects" / "other" / "lab-fields"
    other.mkdir(parents=True)
    (other.parent / "head.json").write_bytes((other.parent.parent / NAME / "head.json").read_bytes())
    with field_store._writing(other) as db:
        db.execute("INSERT INTO fields (result, token, state, requested) VALUES ('other-result', 'other-token', 'waiting', 2)")
        db.execute("INSERT INTO fields (result, token, state, requested) VALUES ('other-second', 'other-token-2', 'waiting', 4)")
    requests = field_store.open_fields(project.root)
    rows = requests.all()
    mine = next(row for name, row in rows if name == NAME)
    with field_store.transaction(project, NAME) as db:
        db.execute("UPDATE fields SET requested = 1 WHERE result = ?", (first,))
        db.execute("INSERT INTO fields (result, token, state, requested) VALUES ('my-second', 'my-token-2', 'waiting', 3)")
    assert requests.next_request()[0] == NAME
    assert field_store.claim(project, NAME, mine, state="recording")
    reopened = field_store.OpenRequests(project.root, requests._statement, fair=True)
    other_name, other_row = reopened.next_request()
    assert other_name == "other"
    with field_store.transaction(project, NAME) as db:
        db.execute("UPDATE fields SET requested = 0 WHERE result = 'my-second'")
    waiting = field_store.query(project, NAME, "SELECT * FROM fields WHERE result = 'my-second'")[0]
    assert field_store._ahead(project, waiting) > 0
    assert field_store.claim(project, other_name, other_row, state="recording")
    assert reopened.next_request()[0] == NAME
    assert not field_store.claim(project, NAME, {**mine, "token": "stale"}, state="recording")


def test_claim_with_min_turn_avoids_site_scan(project, run, monkeypatch):
    result = run()
    field_store.start(project, NAME, result, {})
    row = field_store.query(project, NAME, "SELECT * FROM fields WHERE result = ?", (result,))[0]
    monkeypatch.setattr(field_store, "_next_turn", lambda root: pytest.fail("unexpected site-wide scan"))
    assert field_store.claim(project, NAME, row, min_turn=8 * 10**18, state="recording")


def test_v2_field_database_migrates_explicit_flag(tmp_path):
    directory = tmp_path / "lab-fields"
    directory.mkdir()
    with sqlite3.connect(directory / "fields.sqlite3") as db:
        db.execute("CREATE TABLE fields (result TEXT PRIMARY KEY, state TEXT, token TEXT, options TEXT, summary TEXT)")
        db.execute("INSERT INTO fields VALUES ('old', 'waiting', 'waiting-token', '{}', NULL)")
        db.execute("INSERT INTO fields VALUES ('finished', 'ready', 'finished-token', '{}', 'summary')")
        db.execute("PRAGMA user_version = 2")
    with field_store._writing(directory) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == field_store.SCHEMA
        assert db.execute("SELECT explicit FROM fields WHERE result = 'old'").fetchone()[0] == 0
        assert [tuple(row) for row in db.execute("SELECT result, state, token, options, summary, explicit "
                                                "FROM fields ORDER BY result")] == [
            ("finished", "ready", "finished-token", "{}", "summary", 0),
            ("old", "waiting", "waiting-token", "{}", None, 0)]


def test_placement_is_isolated_between_explicit_results(project, run):
    first = run()
    field_store.start(project, NAME, first, {})
    second = run()
    field_store.start(project, NAME, second, {})
    before = field_store.query(project, NAME, "SELECT token, options FROM fields WHERE result = ?", (second,))[0]
    field_store.start(project, NAME, first, {"placement": {"source:supply": ["J1", "2"]}})
    after = field_store.query(project, NAME, "SELECT token, options FROM fields WHERE result = ?", (second,))[0]
    assert after == before
    assert field_store.query(project, NAME, "SELECT * FROM remembered") == []


@pytest.mark.parametrize("denial", [FileNotFoundError, PermissionError])
def test_access_denial_never_searches_simulation_summaries(project, monkeypatch, denial):
    from tracecad.identity import policy
    from tracecad.identity.scoped_store import ScopedStore

    def denied(_name, _capability):
        raise denial("access denied")

    def unexpected(*_args):
        raise AssertionError("unauthorized fallback access")

    monkeypatch.setattr(policy, "authorize", denied)
    monkeypatch.setattr(Path, "glob", unexpected)
    monkeypatch.setattr(lab_results, "was_evicted", unexpected)
    with pytest.raises(denial, match="access denied"):
        field_store.state(ScopedStore(project), NAME, "a" * 64)


def test_explicit_change_keeps_automatic_neighbor(project, run):
    first = run()
    field_store.start(project, NAME, first, {})
    automatic = run()
    before = field_store.query(project, NAME, "SELECT token, state FROM fields WHERE result = ?", (automatic,))[0]
    field_store.start(project, NAME, first, MOVED)
    assert field_store.query(project, NAME, "SELECT token, state FROM fields WHERE result = ?", (automatic,))[0] == before


def leave_record(store, result, folder, **values) -> None:
    field_store.keep_record(store, NAME, result, field_calculation.left_record(folder, **values))


def change_summary(store, result, **values) -> None:
    """What the summary of a stored result says, such as how long its run took."""
    path = field_store.folder(store, NAME).parent / "lab-results" / "results.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        summary, = db.execute("SELECT summary FROM results WHERE id = ?", (result,)).fetchone()
        db.execute("UPDATE results SET summary = ? WHERE id = ?", (json.dumps({**json.loads(summary), **values}), result))


# Records


def test_a_calculation_from_the_record_of_its_run_does_not_simulate(project, run, lane, runs, tmp_path):
    result = run(compiled_sha256="c" * 64)
    leave_record(project, result, tmp_path / "left")
    assert not list((tmp_path / "left").iterdir())
    for options in (None, {"mesh_mm": 0.4}, {"stack": FOUR_LAYERS}, MOVED):
        if options:
            field_store.start(project, NAME, result, options)
        assert lane.run_once()
        assert state_of(project, result)["state"] == "ready"
    assert runs() == 0


def spoil(store, result, kind) -> None:
    raw, proof = field_store.record_paths(store, NAME, result)
    entry = json.loads(proof.read_text())
    match kind:
        case "other bytes":
            raw.write_text("of the same result, but written half")
        case "cut":
            raw.write_text("cut")
            proof.write_text(json.dumps({**entry, "sha256": field_jobs._sha256(raw)}))
        case "of another waveform":
            proof.write_text(json.dumps({**entry, "waveform_sha256": "b" * 64}))
        case "of another circuit":
            proof.write_text(json.dumps({**entry, "compiled_sha256": "b" * 64}))
        case "without its proof":
            proof.unlink()
        case "without its currents":
            raw.unlink()
        case "half a proof":
            proof.write_text(proof.read_text()[:20])
        case "a proof of nothing":
            proof.write_text("[]")
        case "a proof of nothing without its currents":
            raw.unlink()
            proof.write_text("[]")
        case "a reason that is no text":
            raw.unlink()
            proof.write_text('{"missing": {"bad": true}}')


@pytest.mark.parametrize("kind", ["other bytes", "cut", "of another waveform", "of another circuit", "without its proof",
                                  "without its currents", "half a proof", "a proof of nothing",
                                  "a proof of nothing without its currents", "a reason that is no text"])
def test_a_record_that_does_not_fit_is_made_again_once(project, run, lane, runs, tmp_path, kind):
    result = run(compiled_sha256="c" * 64)
    leave_record(project, result, tmp_path / "left")
    spoil(project, result, kind)
    assert lane.run_once()
    assert (state_of(project, result)["state"], runs()) == ("ready", 1)
    field_store.start(project, NAME, result, {"mesh_mm": 0.4})
    assert lane.run_once()
    assert (state_of(project, result)["state"], runs()) == ("ready", 1)


def test_a_start_by_hand_does_not_stumble_over_a_proof_of_nothing(project, run, tmp_path):
    result = run()
    leave_record(project, result, tmp_path / "left")
    spoil(project, result, "a proof of nothing without its currents")
    assert field_store.start(project, NAME, result, {"mesh_mm": 0.4})["state"] == "waiting"


def test_a_run_without_room_for_its_currents_is_only_made_again_by_hand(project, run, lane, runs, tmp_path):
    result = run()
    left = tmp_path / "left"
    left.mkdir()
    (left / "record.json").write_text(json.dumps({"missing": "The disk had no room for the currents."}))
    field_store.keep_record(project, NAME, result, left)
    assert lane.run_once()
    state = state_of(project, result)
    assert (state["state"], state["code"], state["reason"]) == ("refused", "NOT_RECORDED", "The disk had no room for the currents.")
    assert runs() == 0
    field_store.start(project, NAME, result, {})
    assert lane.run_once()
    assert (state_of(project, result)["state"], runs()) == ("ready", 1)


def test_handing_over_a_record_can_be_repeated(project, run, tmp_path):
    result = run()
    left = field_calculation.left_record(tmp_path / "left")
    proof = (left / "record.json").read_text()
    (left / "record.json").unlink()
    field_store.keep_record(project, NAME, result, left)
    assert not field_store.has_record(project, NAME, result)
    (left / "record.json").write_text(proof)
    for _ in range(2):
        field_store.keep_record(project, NAME, result, left)
        assert field_store.has_record(project, NAME, result)
    (left / "record.json").write_text(json.dumps({"missing": "no room"}))
    field_store.keep_record(project, NAME, result, left)
    assert field_store.has_record(project, NAME, result), "a record is worth more than the reason why there is none"


def test_a_record_does_not_bring_back_a_project_that_is_gone(project, run, tmp_path):
    result = run()
    left = field_calculation.left_record(tmp_path / "left")
    folder = field_store.folder(project, NAME).parent
    folder.rename(tmp_path / "gone")
    with pytest.raises(FileNotFoundError):
        field_store.keep_record(project, NAME, result, left)
    assert not folder.exists()


def test_a_long_record_is_thinned_once_and_the_result_says_so(project, run, lane, runs, tmp_path):
    result = run()
    leave_record(project, result, tmp_path / "left", rows=1_000_000)
    assert lane.run_once()
    notes = state_of(project, result)["summary"]["limits"]["notes"]
    assert any("within 0.05 %" in note and "or within 1 µA or 1 µV" in note for note in notes)
    raw, proof = field_store.record_paths(project, NAME, result)
    entry = json.loads(proof.read_text())
    assert raw.read_text() == "fewer currents" and entry["sha256"] == field_jobs._sha256(raw)
    assert entry["share"] == 0.0005 and 100_000 <= entry["rows"] < 1_000_000
    written = raw.stat().st_mtime_ns
    field_store.start(project, NAME, result, {"mesh_mm": 0.4})
    assert lane.run_once()
    assert state_of(project, result)["summary"]["limits"]["notes"] == notes
    assert (raw.stat().st_mtime_ns, runs()) == (written, 0)


def test_a_record_that_is_thinned_again_says_what_both_times_cost(project, run, lane, tmp_path, monkeypatch):
    monkeypatch.setattr(field_jobs, "memory_limit", lambda: 1400 * field_jobs.MIB)
    result = run()
    leave_record(project, result, tmp_path / "left", rows=1_000_000, share=0.002, rounding=1e-6)
    assert lane.run_once()
    entry = json.loads(field_store.record_paths(project, NAME, result)[1].read_text())
    assert (entry["share"], entry["rounding"]) == (0.0025, 2e-6)
    note, = (note for note in state_of(project, result)["summary"]["limits"]["notes"] if "straight line" in note)
    assert "within 0.25 %" in note and "within 2 µA or 2 µV" in note


def test_a_record_with_a_value_that_is_no_number_gives_no_fields(project, run, lane, runs, tmp_path, monkeypatch):
    monkeypatch.setenv("FIELD_CALCULATION", "no number")
    result = run()
    leave_record(project, result, tmp_path / "left", rows=1_000_000)
    assert lane.run_once()
    assert runs() == 1, "the run is made again, as for any record that cannot be read"


def test_too_many_samples_are_refused_with_what_to_do(project, run, lane, tmp_path, monkeypatch):
    monkeypatch.setenv("FIELD_CALCULATION", "too many samples")
    result = run()
    leave_record(project, result, tmp_path / "left", rows=1_000_000)
    assert lane.run_once()
    state = state_of(project, result)
    assert (state["state"], state["code"]) == ("refused", "TOO_MANY_SAMPLES") and "Record a shorter part" in state["reason"]


def test_the_number_of_samples_follows_the_memory():
    mib = field_jobs.MIB
    assert field_jobs.rows_for(2160, 1400 * mib) == 100_000
    # Measured on plane-feed in 2 GB: 953 MiB with 201,000 samples, 1,633 MiB with 402,000.
    assert 190_000 < field_jobs.rows_for(104, 1400 * mib) < 210_000 < field_jobs.rows_for(104, 2800 * mib)


def test_the_calculation_runs_no_code_from_the_current_folder(project, run, lane, monkeypatch, tmp_path):
    """The real command. The stand-in wave belongs to no real run, so it ends by saying so."""
    monkeypatch.setattr(field_jobs.FieldLane, "command", REAL_COMMAND)
    foreign, mark = tmp_path / "foreign", tmp_path / "ran"
    (foreign / "tracecad").mkdir(parents=True)
    for path in (foreign / "tracecad" / "__init__.py", foreign / "numpy.py"):
        path.write_text(f"open({str(mark)!r}, 'w').close()\n")
    monkeypatch.chdir(foreign)
    monkeypatch.setenv("PYTHONPATH", str(foreign))
    result = run()
    assert lane.run_once()
    assert not mark.exists()
    assert state_of(project, result)["code"] == "NOT_REPRODUCED"


@pytest.mark.parametrize(("place", "first", "repeats"), [("thinning", "failed", 0), ("after .raw", "failed", 1), ("after .json", "ready", 0)])
def test_a_calculation_killed_while_it_thins_the_record_leaves_nothing_wrong(project, run, lane, runs, tmp_path, monkeypatch, place, first, repeats):
    """Each turn has two tries. The second one after .raw finds no record that fits, so it simulates again,
    and is killed at the same place."""
    result = run()
    leave_record(project, result, tmp_path / "left", rows=1_000_000)
    monkeypatch.setenv("FIELD_KILL", place)
    assert lane.run_once()
    assert state_of(project, result)["state"] == first
    monkeypatch.delenv("FIELD_KILL")
    field_store.start(project, NAME, result, {"mesh_mm": 0.4})
    assert lane.run_once()
    assert (state_of(project, result)["state"], runs()) == ("ready", repeats)


def left_records(store) -> set[str]:
    return {path.stem for path in (field_store.folder(store, NAME) / "records").iterdir()}


def test_old_records_make_room_and_those_of_long_runs_go_last(project, run, lane, tmp_path, monkeypatch):
    results = []
    for number in range(5):
        results.append(run())
        leave_record(project, results[-1], tmp_path / "left", text="x" * 10_000)
        os.utime(field_store.record_paths(project, NAME, results[-1])[1], (number, number))
        os.utime(field_store.record_paths(project, NAME, results[-1])[0], (number, number))
    change_summary(project, results[1], run_seconds=61)
    waiting, = field_store.query(project, NAME, "SELECT result FROM fields WHERE state = 'waiting'")
    assert waiting["result"] == results[4]
    assert field_store.start(project, NAME, results[0], {})["state"] == "waiting", "the oldest one is needed now"
    for budget, expected in ((45_000, [0, 1, 3, 4]), (32_000, [0, 1, 4]), (22_000, [0, 4]), (1, [0, 4])):
        monkeypatch.setattr(field_store, "MAX_RECORD_BYTES", budget)
        field_store.prune(project, NAME)
        assert left_records(project) == {results[number] for number in expected}, budget
    assert lane.run_once()
    monkeypatch.setattr(lab_results, "MAX_RESULTS", 1)
    lab_results.remember(project, NAME, project.revision, "agent", json.dumps(report(999)))
    assert left_records(project) == set(), "their results are gone"


def test_a_record_that_was_just_handed_over_stays_until_its_fields_are_asked_for(project, run, lane, tmp_path, monkeypatch):
    first, second = run(), run()
    monkeypatch.setattr(field_store, "MAX_RECORD_BYTES", 1)
    with field_store.transaction(project, NAME) as db:
        db.execute("DELETE FROM fields")
    leave_record(project, second, tmp_path / "left")
    a_second_ago = time.time() - 1  # Two records within one tick of the file system's clock would be equally new.
    for path in field_store.record_paths(project, NAME, second):
        os.utime(path, (a_second_ago, a_second_ago))
    left = field_calculation.left_record(tmp_path / "left")
    for path in left.iterdir():
        os.utime(path, (1, 1))  # Written long before the other one, and handed over late.
    field_store.keep_record(project, NAME, first, left)
    field_store.prune(project, NAME)
    assert left_records(project) == {first, second}
    field_store.start(project, NAME, first, {})
    field_store.start(project, NAME, second, {})
    assert left_records(project) == {first, second}
    field_store.prune(project, NAME)
    assert left_records(project) == {first, second}, "the last one handed over, and the one that waits"
    assert lane.run_once()
    assert left_records(project) == {first, second}, "the other explicit request still waits"
    assert lane.run_once()
    assert left_records(project) == {first}


def test_the_reason_for_no_record_stays_with_its_result(project, run, tmp_path, monkeypatch):
    first, second = run(), run()
    left = tmp_path / "left"
    left.mkdir()
    (left / "record.json").write_text(json.dumps({"missing": "no room"}))
    field_store.keep_record(project, NAME, first, left)
    os.utime(field_store.record_paths(project, NAME, first)[1], (1, 1))
    monkeypatch.setattr(field_store, "MAX_RECORD_BYTES", 1)
    leave_record(project, second, left)
    field_store.prune(project, NAME)
    assert field_store.missing_record(project, NAME, first) == "no room"


# The time limit


def test_a_calculation_that_ends_at_the_limit_has_a_result_and_says_which_it_was(project, run, lane, limit, monkeypatch):
    monkeypatch.setenv("FIELD_CALCULATION", "until the limit")
    limit(1)
    result = run()
    assert lane.run_once()
    state = state_of(project, result)
    assert (state["state"], state["limit_s"], state["project_limit_s"]) == ("ready", 1, 1)
    assert state["summary"]["limits"]["mesh"]["limited_by"] == "time" and state["elapsed_s"] >= 1


def test_a_limit_raised_while_it_calculates_gives_more_time_and_a_lower_one_takes_none(project, run, lane, limit, monkeypatch):
    monkeypatch.setenv("FIELD_CALCULATION", "until the limit")
    limit(2)
    result = run()
    thread = begin(lane)
    wait_for(lambda: state_of(project, result)["state"] == "calculating")
    limit(5)
    wait_for(lambda: field_store._row(project, NAME, result)["limit_s"] == 5)
    limit(1)
    state = state_of(project, result)
    assert (state["limit_s"], state["project_limit_s"]) == (5, 1)
    thread.join(30)
    state = state_of(project, result)
    assert (state["state"], state["limit_s"]) == ("ready", 5) and 4.5 < state["elapsed_s"]


def test_another_process_raises_the_limit_of_a_calculation_that_runs(project, run, lane, monkeypatch):
    monkeypatch.setenv("FIELD_CALCULATION", "hang")
    result = run()
    thread = begin(lane)
    wait_for(lambda: state_of(project, result)["state"] == "calculating")
    program = "import sys; from pathlib import Path; from tracecad import lab_runs, store; lab_runs.set_limit(store.Store(Path(sys.argv[1])), sys.argv[2], 1200)"
    subprocess.run([sys.executable, "-c", program, str(project.root), NAME], check=True)
    state = state_of(project, result)
    assert (state["limit_s"], state["project_limit_s"]) == (1200, 1200)
    wait_for(lambda: field_store._row(project, NAME, result)["limit_s"] == 1200)  # The calculation itself has seen it.
    field_store.stop(project, NAME, result, None)
    thread.join(30)


def test_the_slower_of_two_that_ask_does_not_lower_the_limit(project, run, monkeypatch):
    result = run()
    row, limit_now = field_store._row(project, NAME, result), field_store.limit_now

    def then_raised_by_the_other(*arguments) -> float:
        found = limit_now(*arguments)
        field_store.update(project, NAME, row, limit_s=1800)
        return found

    monkeypatch.setattr(field_store, "limit_now", then_raised_by_the_other)
    assert field_store.time_limit(project, NAME, row) == 1800
    assert field_store._row(project, NAME, result)["limit_s"] == 1800


def test_a_waiting_calculation_follows_the_number_of_the_project(project, run, lane, limit):
    result = run()
    for seconds in (1200, 30):
        limit(seconds)
        assert state_of(project, result)["limit_s"] == seconds
    assert lane.run_once()
    assert state_of(project, result)["limit_s"] == 30


def test_the_repeated_simulation_has_the_limit_for_itself(project, run, lane, limit, monkeypatch, tmp_path):
    monkeypatch.setenv("FIELD_RECORD_GATE", str(tmp_path / "gate"))
    limit(3)
    result = run()
    thread = begin(lane)
    wait_for(lambda: state_of(project, result)["progress"] == 0.42)
    assert state_of(project, result)["state"] == "recording"
    limit(8)
    wait_for(lambda: state_of(project, result)["elapsed_s"] > 4)
    monkeypatch.setenv("FIELD_CALCULATION", "ready")
    (tmp_path / "gate").touch()
    thread.join(30)
    state = state_of(project, result)
    assert state["state"] == "ready" and state["elapsed_s"] < 4 and state["summary"]["left"] > 5


@pytest.mark.parametrize(("end", "ended_by", "words"), [
    ("record until the limit", "LIMIT", "minute limit ended it at 4.2 of 10 ms"),
    ("record out of memory", "MEMORY", "Its samples filled the memory at 4.2 of 10 ms")])
def test_a_repeated_simulation_that_ends_early_says_so(project, run, lane, limit, monkeypatch, end, ended_by, words):
    monkeypatch.setenv("FIELD_CALCULATION", end)
    limit(1)
    result = run()
    assert lane.run_once()
    state = state_of(project, result)
    assert (state["state"], state["code"], state["ended_by"], state["limit_s"]) == ("failed", "RECORDING", ended_by, 1)
    assert state["reason"].startswith("The simulation had to run again for the currents. ") and words in state["reason"]


def test_a_calculation_with_a_number_of_its_own_does_not_follow_the_project(project, run, lane, limit):
    result = run()
    state = field_store.start(project, NAME, result, {"max_seconds": 1800})
    assert (state["options"], state["limit_s"], state["project_limit_s"]) == ({"max_seconds": 1800}, 1800, 600)
    limit(7200)
    assert state_of(project, result)["limit_s"] == 1800
    assert lane.run_once()
    assert state_of(project, result)["summary"]["limit_s"] == 1800


def test_a_higher_number_of_its_own_reaches_a_calculation_that_runs(project, run, lane, limit, monkeypatch, tmp_path):
    monkeypatch.setenv("FIELD_GATE", str(tmp_path / "gate"))
    monkeypatch.setenv("FIELD_BUDGET_OBSERVED", str(tmp_path / "observed"))
    result = run()
    thread = begin(lane)
    try:
        wait_for(lambda: state_of(project, result)["state"] == "calculating")
        token = field_store._row(project, NAME, result)["token"]
        assert field_store.start(project, NAME, result, {"max_seconds": 1800})["limit_s"] == 1800
        wait_for((tmp_path / "observed").exists)
    finally:
        (tmp_path / "gate").touch()
        thread.join(30)
        if thread.is_alive():
            lane.stop()
            thread.join(30)
    assert not thread.is_alive()
    assert field_store._row(project, NAME, result)["token"] == token
    assert state_of(project, result)["limit_s"] == 1800


def test_the_same_options_calculate_again_only_if_time_ended_them_and_there_is_more_now(project, run, lane, limit, monkeypatch):
    agreed = run()
    assert lane.run_once()
    limit(1200)
    assert field_store.start(project, NAME, agreed, {})["state"] == "ready"
    limit(600)
    monkeypatch.setenv("FIELD_CALCULATION", "short of time")
    short = run()
    assert lane.run_once()
    for options in ({}, {"max_seconds": 600}, {"max_seconds": 300}):
        assert field_store.start(project, NAME, short, options)["state"] == "ready"
    limit(1200)
    assert field_store.start(project, NAME, short, {"max_seconds": 600})["state"] == "ready"
    assert field_store.start(project, NAME, short, {})["state"] == "waiting"


def test_kicad_gets_the_time_of_the_calculation(project, run, lane, limit, kicad, monkeypatch):
    kicad.write_text(FILLING_KICAD.replace("import json", "import time; time.sleep(3)\nimport json"))
    monkeypatch.setenv("KICAD_LEAST_SECONDS", "0.5")
    result = run()
    assert lane.run_once()
    assert state_of(project, result)["state"] == "ready"
    limit(1)
    field_store.board_path(project, NAME, project.revision).unlink()
    other = run()
    assert lane.run_once()
    state = state_of(project, other)
    assert (state["state"], state["code"], state["ended_by"]) == ("failed", "NOT_FILLED", "LIMIT")


@pytest.mark.parametrize(("end", "state", "code"), [("hang", "failed", "TIMEOUT"), ("work in silence", "ready", None)])
def test_only_a_calculation_that_does_nothing_counts_as_hanging(project, run, lane, monkeypatch, end, state, code):
    monkeypatch.setenv("FIELD_CALCULATION", end)
    monkeypatch.setenv("FIELD_SECONDS", "7")
    monkeypatch.setattr(field_jobs, "HANG_SECONDS", 3)
    monkeypatch.setattr(field_jobs, "IDLE_PROCESSOR_SECONDS", 0.05)  # So that a busy machine proves the same.
    result = run()
    assert lane.run_once()
    found = state_of(project, result)
    assert (found["state"], found["code"]) == (state, code)


# Too little memory


@pytest.fixture
def small_room(monkeypatch):
    """The stand-in finds 400 MiB too much to plan with, and half of it fine."""
    monkeypatch.setattr(field_jobs, "memory_limit", lambda: 400 * field_jobs.MIB)
    monkeypatch.setenv("FIELD_ENOUGH_BYTES", str(300 * field_jobs.MIB))


@pytest.mark.parametrize("death", ["MemoryError", "memory", "killed"])
def test_a_calculation_without_enough_memory_plans_with_half_of_it(project, run, lane, runs, limit, small_room, tmp_path, monkeypatch, death):
    monkeypatch.setenv("FIELD_CALCULATION", f"full room: {death}")
    monkeypatch.setenv("FIELD_SECONDS", "1.5")
    limit(100)
    result = run()
    leave_record(project, result, tmp_path / "left")
    assert lane.run_once()
    state = state_of(project, result)
    assert (state["state"], state["summary"]["room"][1], runs()) == ("ready", 200 * field_jobs.MIB, 0)
    assert state["elapsed_s"] >= 1.5 and state["summary"]["left"] < 98.5, "one time limit for both tries"
    assert field_store._row(project, NAME, result)["attempts"] == 1


@pytest.mark.parametrize("death", ["MemoryError", "memory", "killed"])
def test_it_is_too_large_only_if_half_the_memory_is_not_enough_either(project, run, lane, small_room, monkeypatch, death):
    monkeypatch.setenv("FIELD_CALCULATION", f"full room: {death}")
    monkeypatch.setenv("FIELD_LESS_ROOM", death)
    result = run()
    assert lane.run_once() and not lane.run_once()
    assert (state_of(project, result)["state"], state_of(project, result)["code"]) == ("failed", "TOO_LARGE")


def test_stop_and_progress_go_on_in_the_second_try(project, run, lane, small_room, tmp_path, monkeypatch):
    monkeypatch.setenv("FIELD_CALCULATION", "full room: killed")
    monkeypatch.setenv("FIELD_LESS_ROOM", "hang")
    monkeypatch.setenv("FIELD_SECONDS", "1")
    monkeypatch.setenv("FIELD_SECOND_TRY", str(tmp_path / "second"))
    looks, is_wanted = [], field_store.is_wanted
    monkeypatch.setattr(field_store, "is_wanted", lambda *arguments: looks.append(1) or is_wanted(*arguments))
    result = run()
    thread = begin(lane)
    wait_for((tmp_path / "second").exists)
    seen = len(looks)
    wait_for(lambda: len(looks) > seen + 3)  # By then the lane has read the 0.4 that the second try reported last.
    assert state_of(project, result)["progress"] == 0.6, "it never goes back"
    field_store.stop(project, NAME, result, None)
    thread.join(20)
    assert not thread.is_alive() and state_of(project, result)["code"] == "STOPPED"
    assert not list(field_store.folder(project, NAME).glob(".work-*"))


def test_a_second_try_that_needs_a_new_simulation_keeps_the_time_that_was_spent(project, run, lane, runs, limit, tmp_path, monkeypatch):
    monkeypatch.setattr(field_jobs, "memory_limit", lambda: 1400 * field_jobs.MIB)
    monkeypatch.setenv("FIELD_KILL", "after .raw")
    monkeypatch.setenv("FIELD_KILL_ONCE", str(tmp_path / "killed"))
    monkeypatch.setenv("FIELD_THIN_SECONDS", "1.5")
    limit(100)
    result = run()
    leave_record(project, result, tmp_path / "left", rows=1_000_000)
    assert lane.run_once()
    state = state_of(project, result)
    assert (state["state"], runs()) == ("ready", 1)
    assert state["elapsed_s"] >= 1.5 and state["summary"]["left"] < 98.5


@pytest.mark.parametrize(("value", "text"), [(0.05, "0.05"), (0.0602954, "0.061"), (0.25, "0.25"), (0.691, "0.7"), (1.0, "1"), (2.0, "2"), (0.999, "1")])
def test_the_loss_of_a_thinned_record_is_rounded_up(value, text):
    assert field_jobs._at_most(value) == text


# Stop


def family_of(lane) -> set[int]:
    return field_jobs._family(lane.child.pid, field_jobs._processes())


@pytest.mark.parametrize("stage", ["recording", "filling", "calculating"])
def test_stop_frees_the_lane_and_leaves_nothing(project, run, lane, kicad, monkeypatch, stage):
    monkeypatch.setenv("FIELD_CALCULATION", {"recording": "slow record", "calculating": "hang"}.get(stage, "ready"))
    if stage == "filling":
        kicad.write_text("#!/bin/sh\nexec sleep 600\n")
    result = run()
    thread = begin(lane)
    try:
        shown = "recording" if stage == "recording" else "calculating"
        wait_for(lambda: state_of(project, result)["state"] == shown and lane.child)
        processes = wait_for(lambda: len(found := family_of(lane)) >= (1 if stage == "calculating" else 2) and found)
        state = field_store.stop(project, NAME, result, "somebody")
        assert (state["state"], state["code"], state["limit_s"]) == ("none", "STOPPED", None)
        thread.join(30)
        assert not thread.is_alive()
        assert not [pid for pid in processes if is_running(pid)]
    finally:
        if thread.is_alive():
            lane.stop()
            thread.join(30)
    assert not field_store.held(project, field_store.FIELD_LOCK)
    assert not list(field_store.folder(project, NAME).glob(".work-*"))
    assert not lane.run_once(), "nothing starts it again"
    assert state_of(project, result)["code"] == "STOPPED"
    monkeypatch.delenv("FIELD_CALCULATION")
    kicad.write_text(FILLING_KICAD)
    assert field_store.start(project, NAME, result, {})["state"] == "waiting"
    assert lane.run_once()
    assert state_of(project, result)["state"] == "ready"


def test_stop_ends_what_waits_and_changes_nothing_that_has_ended(project, run, lane):
    result = run()
    assert field_store.stop(project, NAME, result, None)["code"] == "STOPPED"
    assert not lane.run_once()
    field_store.start(project, NAME, result, {})
    assert lane.run_once()
    before = state_of(project, result)
    assert field_store.stop(project, NAME, result, None) == before
    with pytest.raises(FileNotFoundError):
        field_store.stop(project, NAME, "0" * 64, None)


def test_stop_frees_the_lane_of_a_child_that_has_closed_its_output(project, run, lane, monkeypatch, tmp_path):
    script, closed = tmp_path / "child.py", tmp_path / "closed"
    script.write_text(f"import os, sys, time\nsys.stdin.read()\nos.close(1)\nopen({str(closed)!r} + '.tmp', 'w').close()\n"
                      f"os.replace({str(closed)!r} + '.tmp', {str(closed)!r})\ntime.sleep(60)\n")
    monkeypatch.setattr(field_jobs.FieldLane, "command", (sys.executable, str(script)))
    monkeypatch.setattr(field_jobs, "EXIT_SECONDS", 60)
    result = run()
    thread = begin(lane)
    try:
        wait_for(closed.exists)
        field_store.stop(project, NAME, result, None)
        thread.join(30)
        assert not thread.is_alive()
        assert state_of(project, result)["code"] == "STOPPED" and lane.child.poll() is not None
    finally:
        if thread.is_alive():
            lane.stop()
            thread.join(30)


@pytest.mark.parametrize("end", ["stopped", "given up"])
def test_a_killed_worker_leaves_no_folder_for_ever(project, run, lane, end):
    result = run()
    if end == "given up":
        field_store.update(project, NAME, field_store._row(project, NAME, result), attempts=field_jobs.MAX_ATTEMPTS - 1)
    worker = subprocess.Popen([sys.executable, "-c", WORKER, str(project.root), CHILD[1]], env={**os.environ, "FIELD_CALCULATION": "hang"})
    folders = field_store.folder(project, NAME)
    try:
        wait_for(lambda: state_of(project, result)["state"] == "calculating" and list(folders.glob(".work-*")))
        assert not lane.run_once()
        assert list(folders.glob(".work-*")), "a living calculation keeps its folder"
    finally:
        worker.kill()
        worker.wait()
    wait_for(lambda: not field_store.held(project, field_store.FIELD_LOCK))
    if end == "stopped":
        field_store.stop(project, NAME, result, None)
    lane.run_once()
    assert state_of(project, result)["code"] == {"stopped": "STOPPED", "given up": "STOPPED_TWICE"}[end]
    assert not list(folders.glob(".work-*"))


# Earlier fields


def shown(store, result) -> tuple:
    state = state_of(store, result)
    return ({key: state[key] for key in ("state", "options", "summary", "limit_s", "elapsed_s", "progress")},
            field_store.data(store, NAME, result), field_store.trace(store, NAME, result, "i:J1.1"))


@pytest.mark.parametrize(("end", "code"), [("stop while waiting", "STOPPED"), ("stop", "STOPPED"), ("crash", "CRASHED"), ("refuse", "NOT_CALCULABLE"),
                                           ("replaced", "STOPPED"), ("worker killed", "STOPPED")])
def test_the_fields_from_before_come_back_when_no_new_ones_come(project, run, lane, monkeypatch, end, code):
    result = run()
    assert lane.run_once()
    before = shown(project, result)
    assert state_of(project, result)["code"] is None
    assert field_store.start(project, NAME, result, MOVED)["summary"] is None
    with monkeypatch.context() as patch:
        patch.setattr(field_store, "MAX_BYTES", 1)
        field_store.prune(project, NAME)
    if end in ("crash", "refuse"):
        monkeypatch.setenv("FIELD_CALCULATION", end)
        assert lane.run_once()
    elif end == "stop":
        monkeypatch.setenv("FIELD_CALCULATION", "hang")
        thread = begin(lane)
        wait_for(lambda: field_store.traces(project, NAME, result)["traces"])
        assert field_store.trace(project, NAME, result, "i:J1.1") != before[2]
        with pytest.raises(FileNotFoundError):
            field_store.data(project, NAME, result)
        with monkeypatch.context() as patch:
            patch.setattr(field_store, "MAX_BYTES", 1)
            field_store.prune(project, NAME)
        field_store.stop(project, NAME, result, None)
        thread.join(30)
    elif end == "worker killed":
        worker = subprocess.Popen([sys.executable, "-c", WORKER, str(project.root), CHILD[1]], env={**os.environ, "FIELD_CALCULATION": "hang"})
        try:
            wait_for(lambda: state_of(project, result)["state"] == "calculating")
        finally:
            worker.kill()
            worker.wait()
        wait_for(lambda: not field_store.held(project, field_store.FIELD_LOCK))
        assert state_of(project, result)["code"] == "INTERRUPTED"
        field_store.stop(project, NAME, result, None)
    elif end == "replaced":
        run()
        assert state_of(project, result)["state"] == "waiting"
        field_store.stop(project, NAME, result, None)
    else:
        field_store.stop(project, NAME, result, None)
    assert state_of(project, result)["code"] == code
    assert shown(project, result) == before
    field_store.prune(project, NAME)
    assert shown(project, result) == before
    assert field_store.query(project, NAME, "SELECT * FROM earlier") == []


def test_fields_that_end_while_others_are_asked_for_are_not_lost(project, run, lane, monkeypatch, tmp_path):
    monkeypatch.setenv("FIELD_GATE", str(tmp_path / "gate"))
    result = run()
    thread = begin(lane)
    wait_for(lambda: state_of(project, result)["state"] == "calculating")
    transaction = field_store.transaction

    @contextmanager
    def after_the_others(*arguments):
        """As if they were published in the last moment before this request can write."""
        monkeypatch.setattr(field_store, "transaction", transaction)
        (tmp_path / "gate").touch()
        thread.join(30)
        assert field_store._row(project, NAME, result)["state"] == "ready"
        with transaction(*arguments) as db:
            yield db

    monkeypatch.setattr(field_store, "transaction", lambda *arguments: (
        after_the_others if threading.current_thread() is threading.main_thread() else transaction)(*arguments))
    assert field_store.start(project, NAME, result, {"mesh_mm": 0.4})["state"] == "waiting"
    field_store.stop(project, NAME, result, None)
    state = state_of(project, result)
    assert (state["state"], state["options"]) == ("ready", {}) and field_store.data(project, NAME, result)


def test_an_error_while_files_are_removed_costs_no_fields(project, run, lane, monkeypatch):
    result = run()
    assert lane.run_once()
    field_store.start(project, NAME, result, {"mesh_mm": 0.4})

    def fails(*_):
        raise OSError("the disk")

    with monkeypatch.context() as patch:
        patch.setattr(field_store, "prune", fails)
        assert lane.run_once()
    state = state_of(project, result)
    assert (state["state"], state["code"], state["options"]) == ("ready", None, {"mesh_mm": 0.4})
    field_store.prune(project, NAME)
    assert field_store.data(project, NAME, result)


def test_a_thinner_record_leaves_the_traces_of_the_earlier_fields(project, run, lane, monkeypatch, tmp_path):
    result = run()
    leave_record(project, result, tmp_path / "left")
    assert lane.run_once()
    before, name = shown(project, result), field_store._row(project, NAME, result)["traces"]
    raw, proof = field_store.record_paths(project, NAME, result)
    spare = field_calculation.left_record(tmp_path / "left", text="fewer currents")
    for source, target in zip(("record.raw", "record.json"), (raw, proof), strict=True):
        (spare / source).replace(target)
    monkeypatch.setenv("FIELD_CALCULATION", "hang")
    field_store.start(project, NAME, result, {"mesh_mm": 0.4})
    thread = begin(lane)
    wait_for(lambda: field_store._row(project, NAME, result)["traces"] != name)
    assert field_store.traces(project, NAME, result)["traces"]
    field_store.prune(project, NAME)
    field_store.stop(project, NAME, result, None)
    thread.join(30)
    assert field_store._row(project, NAME, result)["traces"] == name
    assert shown(project, result) == before


class Page:
    """What a page reads over HTTP to show one result."""

    def __init__(self, store, result):
        self._client = TestClient(create_app(store, None), base_url="http://localhost", raise_server_exceptions=False)
        self._result = result

    def get(self, rest: str, **query):
        return self._client.get(url(self._result, rest), params=query)

    def state(self) -> dict:
        return self.get("/fields").json()

    def shown(self, data_id: str) -> list[bytes]:
        """Picture, list of traces, one trace and impedance of these fields."""
        answers = [self.get("/fields/data", data_id=data_id), self.get("/traces", data_id=data_id),
                   self.get("/traces/i:J1.1", data_id=data_id), self.get("/impedance", net="V5", data_id=data_id)]
        assert [answer.status_code for answer in answers] == [200] * 4
        return [answer.content for answer in answers]

    def refuses(self, data_id: str) -> bool:
        answers = [self.get("/fields/data", data_id=data_id), self.get("/traces", data_id=data_id), self.get("/traces/i:J1.1", data_id=data_id),
                   self.get("/impedance", net="V5", data_id=data_id), self._client.post(url(self._result, "/impedance"), params={"net": "V5", "data_id": data_id})]
        return {answer.status_code for answer in answers} == {404}

    def ask_impedance(self, data_id: str) -> dict:
        return self._client.post(url(self._result, "/impedance"), params={"net": "V5", "data_id": data_id}).json()


OTHERS = {**MOVED, "stack": FOUR_LAYERS, "max_seconds": 1800}


@pytest.fixture
def replaced(project, run, lane, monkeypatch, tmp_path):
    """A result with fields for which others are asked: its page, what it showed, and what the state should name as earlier."""
    result = run()
    assert lane.run_once() and field_jobs.ImpedanceLane(project, kisi).run_once()
    page = Page(project, result)
    ready = page.state()
    assert ready["earlier"] is None
    before = page.shown(ready["data_id"])
    assert b"88.0" in before[3]
    monkeypatch.setenv("FIELD_RECORD_GATE", str(tmp_path / "record"))
    monkeypatch.setenv("FIELD_GATE", str(tmp_path / "field"))
    for path in field_store.record_paths(project, NAME, result):
        path.unlink()
    field_store.start(project, NAME, result, OTHERS)
    earlier = {key: ready[key] for key in ("data_id", "options", "summary", "limit_s")}

    def names_the_earlier(state_name: str) -> bool:
        state = page.state()
        assert state["data_id"] is None and state["earlier"] == earlier
        field_store.prune(project, NAME)
        assert page.shown(earlier["data_id"]) == before
        assert page.get("/fields/data").status_code == 404, "without an id only the ready ones"
        return state["state"] == state_name

    return SimpleNamespace(result=result, page=page, before=before, data_id=earlier["data_id"], names_the_earlier=names_the_earlier)


def test_the_earlier_fields_can_be_shown_until_the_new_ones_are_there(project, lane, replaced, tmp_path):
    page, names_the_earlier = replaced.page, replaced.names_the_earlier
    assert names_the_earlier("waiting")
    thread = begin(lane)
    wait_for(lambda: names_the_earlier("recording"))
    (tmp_path / "record").touch()
    wait_for(lambda: names_the_earlier("calculating") and page.get("/traces").json()["traces"])
    assert page.get("/traces/i:J1.1").content != replaced.before[2], "without an id those of the new calculation"
    asked = page.ask_impedance(replaced.data_id)
    assert (asked["state"], asked["segments"]) == ("waiting", [{"net": "V5", "ohm": 88.0}])
    stack, = field_store.query(project, NAME, "SELECT stack FROM impedance WHERE net = 'V5'")
    assert json.loads(stack["stack"]) != FOUR_LAYERS
    (tmp_path / "field").touch()
    thread.join(30)
    state = page.state()
    assert (state["state"], state["earlier"]) == ("ready", None) and state["data_id"] != replaced.data_id
    assert page.refuses(replaced.data_id)


def trace_files(store) -> set[str]:
    return {path.name for path in field_store.folder(store, NAME).glob("*.traces")}


@pytest.mark.parametrize("end", ["Stop", "the earlier options", "put back behind another", "child killed", "left behind"])
def test_the_traces_of_a_calculation_that_was_given_up_go_with_it(project, run, lane, replaced, monkeypatch, tmp_path, end):
    before = trace_files(project)
    (tmp_path / "record").touch()
    thread = begin(lane)
    wait_for(lambda: len(trace_files(project)) == 2)
    if end == "put back behind another":
        run()
        lane.stop()
    elif end == "child killed":
        first = lane.child
        os.kill(first.pid, signal.SIGKILL)
        wait_for(lambda: lane.child is not first)
        os.kill(lane.child.pid, signal.SIGKILL)
    elif end == "the earlier options":
        field_store.start(project, NAME, replaced.result, {})
    else:
        if end == "left behind":
            monkeypatch.setattr(field_store, "_tidy", lambda *_: None)  # As if this process had ended just before it.
        field_store.stop(project, NAME, replaced.result, None)
    thread.join(30)
    if end == "put back behind another":
        assert replaced.names_the_earlier("waiting")
        field_store.stop(project, NAME, replaced.result, None)
    if end == "left behind":
        assert len(trace_files(project)) == 2
        assert not field_jobs.FieldLane(project).run_once(), "the look once a minute, which a new worker takes at once"
    assert trace_files(project) == before
    assert replaced.page.shown(replaced.data_id) == replaced.before


@pytest.mark.parametrize("end", ["Stop", "worker killed", "child killed", "replaced by other options", "another bench"])
def test_the_earlier_fields_have_the_same_id_all_the_way(project, run, lane, replaced, monkeypatch, end):
    page, names_the_earlier = replaced.page, replaced.names_the_earlier
    if end == "worker killed":
        worker = subprocess.Popen([sys.executable, "-c", WORKER, str(project.root), CHILD[1]])
        wait_for(lambda: names_the_earlier("recording"))
        worker.kill()
        worker.wait()
        wait_for(lambda: names_the_earlier("waiting"))
        field_store.stop(project, NAME, replaced.result, None)
    elif end == "replaced by other options":
        field_store.start(project, NAME, replaced.result, {"mesh_mm": 0.4})
        assert names_the_earlier("waiting")
        thread = begin(lane)
        wait_for(lambda: names_the_earlier("recording"))
        field_store.start(project, NAME, replaced.result, OTHERS)
        assert names_the_earlier("waiting")
        thread.join(30)
        field_store.stop(project, NAME, replaced.result, None)
    elif end == "another bench":
        run(bench="ripple")
        assert names_the_earlier("waiting")
        field_store.stop(project, NAME, replaced.result, None)
    else:
        thread = begin(lane)
        wait_for(lambda: names_the_earlier("recording") and lane.child.poll() is None)
        if end == "Stop":
            field_store.stop(project, NAME, replaced.result, None)
        else:
            os.kill(lane.child.pid, signal.SIGKILL)
        thread.join(30)
    state = page.state()
    assert (state["state"], state["data_id"], state["earlier"]) == ("ready", replaced.data_id, None)
    assert page.shown(replaced.data_id) == replaced.before


def test_earlier_fields_of_another_method_are_not_named(project, replaced, monkeypatch):
    monkeypatch.setattr(field_store, "_field_methods", lambda: "record-2 fields-1 ngspice-47")
    assert replaced.page.state()["earlier"] is None
    assert replaced.page.refuses(replaced.data_id)


def test_the_state_reads_the_request_and_the_earlier_fields_at_one_moment(project, replaced, monkeypatch):
    """Two reads could name fields that were given back or replaced in between."""
    reads, read = [], field_store._read
    monkeypatch.setattr(field_store, "_read", lambda directory, statement, *values: reads.append(statement) or read(directory, statement, *values))
    monkeypatch.setattr(field_store, "_ahead", lambda *_: 0)
    assert replaced.page.state()["earlier"]
    assert len(reads) == 1


def test_the_list_of_results_says_why_there_are_no_fields(project, run, lane):
    result = run()
    field_store.stop(project, NAME, result, None)
    listed, = field_store.with_states(project, NAME, lab_results.list_results(project, NAME))
    assert (listed["fields"], listed["fields_code"]) == ("none", "STOPPED")
    field_store.start(project, NAME, result, {})
    assert lane.run_once()
    listed, = field_store.with_states(project, NAME, lab_results.list_results(project, NAME))
    assert (listed["fields"], listed["fields_code"]) == ("ready", None)


def test_data_can_be_asked_for_by_the_state_that_named_it(project, run, lane):
    result = run()
    assert state_of(project, result)["data_id"] is None
    assert lane.run_once()
    first = state_of(project, result)["data_id"]
    assert field_store.data(project, NAME, result, first) == field_store.data(project, NAME, result)
    field_store.start(project, NAME, result, MOVED)
    assert lane.run_once()
    second = state_of(project, result)["data_id"]
    assert first != second and field_store.data(project, NAME, result, second)
    with pytest.raises(FileNotFoundError):
        field_store.data(project, NAME, result, first)


@pytest.mark.parametrize("read", [
    lambda store, result: field_store.data(store, NAME, result), lambda store, result: field_store.trace(store, NAME, result, "i:J1.1"),
    lambda store, result: field_store.traces(store, NAME, result)["traces"]])
def test_a_file_that_is_replaced_while_it_is_opened_is_chosen_again(project, run, lane, monkeypatch, read):
    result = run()
    assert lane.run_once()
    field_store.start(project, NAME, result, MOVED)
    old = field_store._row(project, NAME, result), field_store.query(project, NAME, "SELECT * FROM earlier")[0]
    assert lane.run_once()
    real, stale = field_store._row, [{**old[0], **old[1], "state": "ready"}]
    expected = read(project, result)
    monkeypatch.setattr(field_store, "_row", lambda *arguments: stale.pop() if stale else real(*arguments))
    assert read(project, result) == expected and not stale


def test_impedance_reads_one_state_of_its_result(project, run, lane, monkeypatch):
    result = run()
    assert lane.run_once()
    ready, real = field_store._row(project, NAME, result), field_store._row
    field_store.start(project, NAME, result, MOVED)
    assert field_jobs.ImpedanceLane(project, kisi).run_once()
    rows = [ready]
    monkeypatch.setattr(field_store, "_standing", lambda _store, _name, _entry, row: (row["state"], None))
    monkeypatch.setattr(field_store, "_row", lambda *arguments: rows.pop() if rows else real(*arguments))
    assert field_store.impedance(project, NAME, result, "V5")["state"] == "ready"


@pytest.mark.parametrize("named", [True, False])
def test_no_impedance_is_asked_for_fields_that_were_just_replaced(project, lane, replaced, monkeypatch, tmp_path, named):
    for gate in ("record", "field"):
        (tmp_path / gate).touch()
    if not named:
        field_store.stop(project, NAME, replaced.result, None)  # So that these fields are the ready ones.
    transaction = field_store.transaction

    @contextmanager
    def after_the_others(*arguments):
        monkeypatch.setattr(field_store, "transaction", transaction)
        if named:
            assert lane.run_once()
        else:
            field_store.start(project, NAME, replaced.result, OTHERS)
        with transaction(*arguments) as db:
            yield db

    monkeypatch.setattr(field_store, "transaction", after_the_others)
    with pytest.raises(field_store.NoSuchFields if named else field_store.FieldsNotReady):
        field_store.start_impedance(project, NAME, replaced.result, "V5", replaced.data_id if named else None)
    assert field_store.query(project, NAME, "SELECT * FROM impedance WHERE net = 'V5'") == []


def test_impedance_answers_for_the_fields_it_has_found(project, replaced, monkeypatch):
    found = field_store._fields_named

    def then_replaced(*arguments):
        row = found(*arguments)
        field_store.data_path(project, NAME, row).unlink()
        return row

    monkeypatch.setattr(field_store, "_fields_named", then_replaced)
    assert field_store.impedance(project, NAME, replaced.result, "V5", replaced.data_id)["state"] == "ready"


@pytest.mark.parametrize("end", ["Stop", "refuse", "the earlier options"])
def test_fields_that_come_back_are_not_removed_to_make_room(project, run, lane, monkeypatch, end):
    """They are older than those of the other result, and the project is over its budget."""
    result = run()
    assert lane.run_once()
    before = shown(project, result)
    run(bench="ripple")
    assert lane.run_once()
    field_store.start(project, NAME, result, MOVED)
    monkeypatch.setattr(field_store, "MAX_BYTES", 1)
    if end == "Stop":
        field_store.stop(project, NAME, result, None)
    elif end == "refuse":
        monkeypatch.setenv("FIELD_CALCULATION", end)
        assert lane.run_once()
    else:
        field_store.start(project, NAME, result, {})
    assert shown(project, result) == before


def test_going_back_to_the_options_of_the_earlier_fields_calculates_nothing(project, run, lane):
    result = run()
    assert lane.run_once()
    before = shown(project, result)
    field_store.start(project, NAME, result, MOVED)
    assert field_store.start(project, NAME, result, {})["code"] is None
    assert shown(project, result) == before
    assert not lane.run_once()


def test_new_fields_leave_nothing_of_the_earlier_ones(project, run, lane):
    result = run()
    assert lane.run_once()
    field_store.start(project, NAME, result, MOVED)
    assert lane.run_once()
    assert field_store.query(project, NAME, "SELECT * FROM earlier") == []
    names = sorted(path.suffix for path in field_store.folder(project, NAME).iterdir() if path.is_file())
    assert names == [".kicad_pcb", ".sqlite3", ".traces", ".trcf"]


PUBLISHING_WORKER = WORKER.replace("field_jobs.FieldLane(", """
import os, signal
place = os.replace
def replace(source, target):
    if sys.argv[3] == "after":
        place(source, target)
    if str(target).endswith(".trcf"):
        os.kill(os.getpid(), signal.SIGKILL)
    if sys.argv[3] == "before":
        place(source, target)
os.replace = replace
field_jobs.FieldLane(""")


@pytest.mark.parametrize("moment", ["before", "after"])
def test_a_worker_killed_while_it_publishes_never_shows_foreign_data(project, run, lane, moment):
    result = run()
    assert lane.run_once()
    before = shown(project, result)
    field_store.start(project, NAME, result, MOVED)
    worker = subprocess.run([sys.executable, "-c", PUBLISHING_WORKER, str(project.root), CHILD[1], moment], timeout=60, check=False)
    assert worker.returncode == -signal.SIGKILL
    wait_for(lambda: not field_store.held(project, field_store.FIELD_LOCK))
    assert state_of(project, result)["code"] == "INTERRUPTED"
    field_store.stop(project, NAME, result, None)
    assert shown(project, result) == before
    field_store.start(project, NAME, result, MOVED)
    assert lane.run_once()
    assert state_of(project, result)["state"] == "ready" and shown(project, result) != before


# Members and viewers


def test_members_and_viewers_see_the_limit_the_turn_and_the_end(hosted, monkeypatch, tmp_path):
    store, people, revision = hosted
    viewer, base = people["viewer"], f"/api/projects/{NAME}/lab"
    results = []
    for number, bench in enumerate(("load-step", "ripple")):
        results.append(lab_results.remember(store, NAME, revision, "page", json.dumps(report(number, bench=bench))))
    long, short = results
    change_summary(store, long, run_seconds=61)
    for result in results:
        assert people["editor"].post(f"{base}/results/{result}/fields", json={}).json()["state"] == "waiting"

    def seen(result, *keys) -> tuple:
        """What a member and a viewer read, which is the same."""
        found = [people[role].get(f"{base}/results/{result}/fields").json() for role in ("owner", "editor", "viewer")]
        assert found[0] == {**found[1], "elapsed_s": found[0]["elapsed_s"]} == {**found[2], "elapsed_s": found[0]["elapsed_s"]}
        return tuple(found[2][key] for key in keys)

    def at(progress: float) -> str | None:
        """The state once it has come so far, where the stand-ins wait. Before, it changes from one answer to the next."""
        found = state_of(store, long)
        return found["state"] if found["progress"] == progress else None

    numbers = "state", "limit_s", "project_limit_s", "ahead"
    assert (seen(long, *numbers), seen(short, *numbers)) == (("waiting", 600, 600, 0), ("waiting", 600, 600, 1))
    assert viewer.post(f"{base}/limit", json={"max_seconds": 1200}).status_code == 403
    assert people["stranger"].post(f"{base}/limit", json={"max_seconds": 1200}).status_code == 404
    assert people["editor"].post(f"{base}/limit", json={"max_seconds": 1200}).json() == {"max_seconds": 1200}
    assert seen(short, *numbers) == ("waiting", 1200, 1200, 1)

    monkeypatch.setenv("FIELD_CALCULATION", "hang")
    monkeypatch.setenv("FIELD_RECORD_GATE", str(tmp_path / "gate"))
    thread = begin(field_jobs.FieldLane(store))
    wait_for(lambda: at(0.42) == "recording")
    assert (seen(long, *numbers), seen(short, "ahead")) == (("recording", 1200, 1200, None), (1,))
    people["editor"].post(f"{base}/limit", json={"max_seconds": 1800})
    assert seen(long, *numbers) == ("recording", 1800, 1800, None)
    wait_for(lambda: field_store._row(store, NAME, long)["limit_s"] == 1800)
    (tmp_path / "gate").touch()
    wait_for(lambda: at(0.6) == "calculating")
    people["editor"].post(f"{base}/limit", json={"max_seconds": 2400})
    assert seen(long, *numbers) == ("calculating", 2400, 2400, None)
    wait_for(lambda: field_store._row(store, NAME, long)["limit_s"] == 2400)  # The calculation has it too.
    people["editor"].post(f"{base}/limit", json={"max_seconds": 60})
    assert seen(long, *numbers) == ("calculating", 2400, 60, None)

    stop = f"{base}/results/{long}/fields/stop"
    assert (viewer.post(stop).status_code, people["stranger"].post(stop).status_code) == (403, 404)
    assert people["editor"].post(stop).json()["code"] == "STOPPED"
    thread.join(30)
    assert seen(long, "state", "code", "limit_s", "ahead") == ("none", "STOPPED", None, None)


# Turns


@pytest.mark.parametrize(("share", "shown"), [(0.0, 0.0), (0.42, 0.42), (0.4209, 0.42), (0.9997, 0.999), (1.0, 0.999)])
def test_progress_is_complete_only_when_the_fields_are_there(share, shown):
    assert field_jobs.shown_share(share) == shown


def test_a_waiting_calculation_says_how_many_go_first(project, run, lane, monkeypatch, tmp_path):
    other = "other-project"
    design = {**project.inspect(NAME)["design"], "name": other}
    revision = project.save(design, None)["revision"]
    first = run()
    second = lab_results.remember(project, other, revision, "agent", json.dumps(report(500)))
    field_store.follow(project, other, second, design)
    assert (state_of(project, first)["ahead"], field_store.state(project, other, second)["ahead"]) == (0, 1)
    monkeypatch.setenv("FIELD_GATE", str(tmp_path / "gate"))
    thread = begin(lane)
    wait_for(lambda: state_of(project, first)["state"] == "calculating")
    assert state_of(project, first)["ahead"] is None
    third = run()
    field_store.update(project, NAME, field_store._row(project, NAME, first), requested=time.time() + 60)  # Asked for again by hand.
    assert (field_store.state(project, other, second)["ahead"], state_of(project, third)["ahead"]) == (1, 2)
    assert "go first: 2" in field_store.describe(project, NAME, third)["text"]
    (tmp_path / "gate").touch()
    thread.join(30)
    assert (field_store.state(project, other, second)["ahead"], state_of(project, third)["ahead"]) == (0, 1)


def test_only_the_same_bench_and_corner_takes_the_place_of_a_long_run(project, run):
    long = run()
    change_summary(project, long, run_seconds=61)
    short = run(bench="ripple")
    assert [state_of(project, result)["code"] for result in (long, short)] == ["QUEUED", "QUEUED"]
    newer = run(bench="ripple")
    assert [state_of(project, result)["code"] for result in (long, short, newer)] == ["QUEUED", "REPLACED", "QUEUED"]
    same = run()
    assert [state_of(project, result)["code"] for result in (long, newer, same)] == ["REPLACED", "REPLACED", "QUEUED"]


@pytest.mark.parametrize(("bench", "code"), [("ripple", "QUEUED"), ("load-step", "REPLACED")])
def test_a_long_run_that_is_put_back_keeps_its_place(project, run, lane, monkeypatch, bench, code):
    monkeypatch.setenv("FIELD_CALCULATION", "hang")
    long = run()
    change_summary(project, long, run_seconds=61)
    thread = threading.Thread(target=lane.work, daemon=True)
    thread.start()
    wait_for(lambda: state_of(project, long)["state"] == "calculating")
    newer = run(bench=bench)
    lane.stop()
    thread.join(30)
    assert [state_of(project, result)["code"] for result in (long, newer)] == [code, "QUEUED"]


def test_somebody_who_asks_for_the_state_costs_the_worker_no_turn(project, run, lane, monkeypatch):
    run()
    path = Path(project.root) / "locks" / field_store.FIELD_LOCK
    path.parent.mkdir(exist_ok=True)
    path.touch()
    with path.open() as reader:
        flock = fcntl.flock
        flock(reader, fcntl.LOCK_SH)
        contention = threading.Event()

        def release_after_contention(lock, operation):
            try:
                return flock(lock, operation)
            except BlockingIOError:
                contention.set()
                flock(reader, fcntl.LOCK_UN)
                raise

        monkeypatch.setattr(fcntl, "flock", release_after_contention)
        try:
            assert lane.run_once()
            assert contention.is_set()
        finally:
            flock(reader, fcntl.LOCK_UN)


def test_a_kicad_job_goes_before_a_long_run_too(project, run, lane):
    long = run()
    change_summary(project, long, run_seconds=61)
    Jobs(project).submit(NAME, project.revision, "checks")
    assert not lane.run_once()
    assert state_of(project, long)["state"] == "waiting"


# Databases of version 0.38


VERSION_0_38 = """
    CREATE TABLE fields (
        result TEXT PRIMARY KEY, revision TEXT, token TEXT, state TEXT, code TEXT, reason TEXT, options TEXT, key TEXT,
        progress REAL, requested REAL, started REAL, finished REAL, attempts INTEGER, summary TEXT);
    CREATE TABLE impedance (
        key TEXT, net TEXT, revision TEXT, stack TEXT, state TEXT, reason TEXT, payload TEXT, requested REAL,
        finished REAL, PRIMARY KEY (key, net));
    CREATE TABLE remembered (option TEXT PRIMARY KEY, value TEXT);
"""
_COLUMNS = ("result", "revision", "token", "state", "code", "reason", "options", "key", "progress", "requested", "started", "finished",
            "attempts", "summary")


def as_version_0_38(store, result) -> Path:
    """Give a finished calculation the tables and file names that version 0.38 left."""
    row = field_store._row(store, NAME, result)
    folder = field_store.folder(store, NAME)
    field_store.data_path(store, NAME, row).rename(folder / f"{result}.trcf")
    traces = field_store.traces_path(store, NAME, row)
    old_key = field_store.traces_key({**row, "record": None})
    (folder / f"{result}.traces").write_bytes(traces.read_bytes().replace(field_store.traces_key(row).encode(), old_key.encode()))
    if traces.name != f"{result}.traces":
        traces.unlink()
    database = folder / "fields.sqlite3"
    database.unlink()
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript(VERSION_0_38)
        db.execute(f"INSERT INTO fields ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' * len(_COLUMNS))})", [row[column] for column in _COLUMNS])
    return database


def test_a_database_of_version_0_38_keeps_its_ready_results(project, run, lane):
    result = run()
    assert lane.run_once()
    before = shown(project, result)
    as_version_0_38(project, result)
    assert state_of(project, result)["state"] == "ready" and shown(project, result) == before
    field_store.prune(project, NAME)
    assert shown(project, result) == before
    field_store.start(project, NAME, result, MOVED)
    field_store.stop(project, NAME, result, None)
    assert shown(project, result) == before
    field_store.start(project, NAME, result, MOVED)
    assert lane.run_once()
    assert state_of(project, result)["options"] == MOVED and shown(project, result) != before
    assert not (field_store.folder(project, NAME) / f"{result}.trcf").exists()


MIGRATE = """
import os, sys, time
from pathlib import Path
from tracecad import field_store
from tracecad.store import Store
store = Store(Path(sys.argv[1]))
ready, go = Path(sys.argv[2]), Path(sys.argv[4])
temporary = ready.with_suffix(".tmp")
temporary.write_text("ready")
os.replace(temporary, ready)
deadline = time.monotonic() + 60
while not go.exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("migration gate was not released")
    time.sleep(0.01)
for _ in range(20):
    rows = field_store.query(store, sys.argv[3], "SELECT * FROM fields")
print(len(rows), rows[0]["state"], rows[0]["limit_s"])
"""


def test_two_processes_that_open_an_old_database_at_once_change_it_once(project, run, lane, tmp_path):
    result = run()
    assert lane.run_once()
    for attempt in range(3):
        database = as_version_0_38(project, result)
        go = tmp_path / f"go-{attempt}"
        ready = [tmp_path / f"ready-{attempt}-{index}" for index in range(2)]
        both = []
        try:
            for marker in ready:
                both.append(subprocess.Popen([sys.executable, "-c", MIGRATE, str(project.root), str(marker), NAME, str(go)],
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
            deadline = time.monotonic() + 60
            while not all(marker.exists() for marker in ready):
                assert all(process.poll() is None for process in both), "migration child exited before readiness"
                assert time.monotonic() < deadline, "migration children did not become ready"
                time.sleep(0.01)
            temporary = go.with_suffix(".tmp")
            temporary.write_text("go")
            os.replace(temporary, go)
            assert [(process.communicate(timeout=60), process.returncode) for process in both] == [(("1 ready None\n", ""), 0)] * 2
        finally:
            for process in both:
                if process.poll() is None:
                    process.kill()
                process.communicate()
        with closing(sqlite3.connect(database)) as db:
            columns = [row[1] for row in db.execute("PRAGMA table_info(fields)")]
        assert columns == [*_COLUMNS, *field_store._ADDED["fields"]]
        with field_store.transaction(project, NAME) as db:
            row = field_store._row(project, NAME, result)
            db.execute("UPDATE fields SET traces = ? WHERE result = ?", (result, result))
        assert row["state"] == "ready"


def test_a_companion_digital_bench_is_refused_for_fields_of_its_pinned_suite(monkeypatch):
    from tracecad.sim import diagnostic_suite

    facts = field_store.Facts("0" * 64, True, None, frozenset(), True, frozenset(), frozenset(), frozenset(), frozenset())
    monkeypatch.setattr(field_store, "_facts_of", lambda *_: facts)
    suites = {"a" * 64: {"spec": {"testbenches": [{"id": "logic", "analysis": "digital"}]}}}
    monkeypatch.setattr(diagnostic_suite, "get_snapshot", lambda _store, _name, digest: suites[digest])
    entry = {"revision": "r", "status": "simulated", "waveform_sha256": "1" * 64, "settings": {"bench": "logic"},
             "diagnostic_suite_digest": "a" * 64}
    reason = field_store.refusal(None, "project", entry)
    assert reason is not None and reason.code == field_store.Code.DIGITAL_BENCH


def test_a_release_result_is_not_refused_when_its_companion_snapshot_is_missing(monkeypatch):
    from tracecad.sim import diagnostic_suite

    facts = field_store.Facts("0" * 64, True, None, frozenset(), True, frozenset(), frozenset(), frozenset(), frozenset())
    monkeypatch.setattr(field_store, "_facts_of", lambda *_: facts)

    def missing(*_):
        raise FileNotFoundError("snapshot")

    monkeypatch.setattr(diagnostic_suite, "get_snapshot", missing)
    entry = {"revision": "r", "status": "simulated", "waveform_sha256": "1" * 64, "settings": {"bench": "free"},
             "diagnostic_suite_digest": "b" * 64}
    assert field_store.refusal(None, "project", entry) is None


def test_a_damaged_companion_index_never_stops_a_release_result_from_its_fields(tmp_path, monkeypatch):
    """A release result never opens the companion index, so a corrupt one cannot refuse or break its fields."""
    from tracecad.sim import diagnostic_suite

    facts = field_store.Facts("0" * 64, True, None, frozenset(), True, frozenset(), frozenset(), frozenset(),
                              frozenset({"free", "dc"}))
    monkeypatch.setattr(field_store, "_facts_of", lambda *_: facts)
    root = tmp_path / "diagnostic-suites"
    root.mkdir()
    (root / "index.sqlite3").write_bytes(b"not a database" * 100)

    class Companion:
        def diagnostic_suites_dir(self, _name):
            return root

    release = {"revision": "r", "status": "simulated", "waveform_sha256": "1" * 64, "settings": {"bench": "free"},
               "purpose": "release"}
    unnamed = {"revision": "r", "status": "simulated", "waveform_sha256": "1" * 64, "settings": {"bench": "legacy"}}
    current = diagnostic_suite.current
    calls = []

    def checked_current(*args):
        calls.append(args)
        return current(*args)

    monkeypatch.setattr(diagnostic_suite, "current", checked_current)
    assert field_store.refusal(Companion(), "project", release) is None
    assert calls == []
    assert field_store.refusal(Companion(), "project", unnamed) is None
    assert len(calls) == 1


def test_reverse_order_submissions_resolve_handles_restart_and_isolate_placement(project, lane, monkeypatch):
    import anyio

    from tracecad import lab
    from tracecad.lab_runs import answers, running
    from tracecad.mcp_server import create_server

    runs = running.Runs(project, places=2)
    monkeypatch.setitem(lab_runs._runs, lab_runs._root(project), runs)
    server = create_server(project)
    entered_a = threading.Event()
    release_a = threading.Event()
    completed = []
    lock = threading.Lock()

    def call(tool, **args):
        result = anyio.run(server.call_tool, tool, args)
        return result[1] if isinstance(result, tuple) else json.loads(result[0].text)

    def analyze(_design, settings, *_args, **_kwargs):
        bench = settings["bench"]
        if bench == "case-a":
            entered_a.set()
            assert release_a.wait(10)
            payload = {**report(1, bench="case-a"), "settings": {"bench": "case-a", "corner": "corner-a"}}
        else:
            payload = {**report(2, bench="case-b"), "settings": {"bench": "case-b", "corner": "corner-b"}}
        with lock:
            completed.append(bench)
        return payload

    monkeypatch.setattr(lab, "_analyze", analyze)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(answers, "MAX_WAIT_SECONDS", 0.25)
            started_a = call("simulation_submit", name=NAME, revision=project.revision,
                             settings={"bench": "case-a", "corner": "corner-a"})
        assert started_a["status"] == "running"
        run_a_id = started_a["run"]["id"]
        assert entered_a.wait(5)

        finished_b = call("simulation_submit", name=NAME, revision=project.revision,
                          settings={"bench": "case-b", "corner": "corner-b"})
        handle_b = finished_b["lab_result"]
        sim_b = finished_b["id"]
        assert handle_b and handle_b != sim_b

        release_a.set()
        status_a = call("lab_run_status", name=NAME, run_id=run_a_id, wait_s=5)
        assert status_a["run"]["state"] == "done"
        finished_a = status_a["answer"]
        handle_a = finished_a["lab_result"]
        sim_a = finished_a["id"]
        assert handle_a and handle_a != sim_a and handle_a != handle_b
        assert completed == ["case-b", "case-a"]

        assert call("simulation_result", name=NAME, id=sim_a, revision=project.revision)["lab_result"] == handle_a
        assert call("simulation_result", name=NAME, id=sim_b, revision=project.revision)["lab_result"] == handle_b

        replaced_b = call("lab_fields", name=NAME, result=handle_b)
        assert (replaced_b["revision"], replaced_b["settings"], replaced_b["code"]) == (
            project.revision, {"bench": "case-b", "corner": "corner-b"}, "REPLACED")
        restarted_b = call("lab_fields_run", name=NAME, result=handle_b)
        assert restarted_b["state"] == "waiting"
        assert lane.run_once()
        assert lane.run_once()
        assert call("lab_fields", name=NAME, result=handle_b)["state"] == "ready"
        assert call("lab_fields", name=NAME, result=handle_a)["state"] == "ready"

        b_before = field_store.query(project, NAME, "SELECT token, state, options FROM fields WHERE result = ?", (handle_b,))[0]
        moved_a = call("lab_fields_run", name=NAME, result=handle_a, options=MOVED)
        assert moved_a["state"] == "waiting"
        b_after = field_store.query(project, NAME, "SELECT token, state, options FROM fields WHERE result = ?", (handle_b,))[0]
        assert b_after == b_before
        assert lane.run_once()

        fields_a = call("lab_fields", name=NAME, result=handle_a)
        fields_b = call("lab_fields", name=NAME, result=handle_b)
        assert (fields_a["state"], fields_a["revision"], fields_a["settings"]) == (
            "ready", project.revision, {"bench": "case-a", "corner": "corner-a"})
        assert (fields_b["state"], fields_b["revision"], fields_b["settings"]) == (
            "ready", project.revision, {"bench": "case-b", "corner": "corner-b"})
        assert fields_a["summary"]["placement"] == MOVED["placement"]
        assert fields_b["summary"]["placement"] == {"source:supply": ["J1", "1"]}
        assert field_store.data(project, NAME, handle_a) == f"TRCF {handle_a} {project.revision} with another connection".encode()
        assert field_store.data(project, NAME, handle_b) == f"TRCF {handle_b} {project.revision}".encode()
        assert json.loads(field_store.query(project, NAME, "SELECT options FROM fields WHERE result = ?", (handle_a,))[0]["options"]) == MOVED
        assert json.loads(field_store.query(project, NAME, "SELECT options FROM fields WHERE result = ?", (handle_b,))[0]["options"]) == {}
    finally:
        release_a.set()
        runs.release()
