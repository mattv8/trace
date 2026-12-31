"""Lab runs of one process: every state and reason, what is written when, and what stays."""

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from lab_run_fakes import (
    NAME,
    REPORT,
    Solver,
    ordered,
    row_of,
    runs_with,
    saved_project,
    until,
)
from lab_submit import run_report

from tracecad import cli, engine, field_store, lab, lab_results, lab_runs
from tracecad.lab_runs import answers, ending, rows, running, texts, turns
from tracecad.lab_runs.run import Run
from tracecad.lab_runs.running import IdTaken
from tracecad.sim.allowance import Broken, Ended, Reached
from tracecad.store import Store

HELPS = texts.HELPS


@pytest.fixture
def store(tmp_path):
    return saved_project(tmp_path)


@pytest.fixture
def quick(monkeypatch):
    """A run gets its row and reads what others ask for almost at once."""
    monkeypatch.setattr(running, "ROW_AFTER_SECONDS", 0.05)
    monkeypatch.setattr(running, "WATCH_SECONDS", 0.02)
    monkeypatch.setattr(running, "EXCHANGE_SECONDS", 0.05)


@pytest.fixture
def short_turns(monkeypatch):
    monkeypatch.setattr(turns, "LONG_SECONDS", 0.2)


def folder(store) -> Path:
    return rows.folder(store, NAME)


def shown(runs, run) -> dict:
    return answers.described(runs.find(NAME, run.id))


def text_of(runs, run) -> tuple[str, str, str]:
    seen = shown(runs, run)
    return seen["state"], seen["reason"]["code"], seen["reason"]["text"]


def test_a_short_run_leaves_only_its_result(store):
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    solver.finish()
    run.finished.result(5)
    assert run.report == {**REPORT, "revision": store.revision}
    assert [entry["id"] for entry in lab_results.list_results(store, NAME)] == [run.result]
    until(lambda: not folder(store).exists())
    assert shown(runs, run)["state"] == "done", "this process still knows it"
    assert runs.listed(NAME) == []


def test_bulk_order_stores_result_in_bulk_budget(store):
    import sqlite3
    from dataclasses import replace

    runs, solver = runs_with(store), Solver()
    run = runs.start(replace(ordered(store, solver), bulk=True))
    solver.finish()
    run.finished.result(5)
    with sqlite3.connect(lab_results._path(store, NAME)) as db:
        assert db.execute("SELECT bulk FROM results WHERE id = ?", (run.result,)).fetchone() == (1,)


def test_short_bulk_run_publishes_row_before_result_callback(store):
    from dataclasses import replace

    runs, solver = runs_with(store), Solver()
    observed = []
    order = ordered(store, solver)

    def on_result(report, result):
        observed.append((row_of(store, run), result))

    order = replace(order, id="bulk-short", bulk=True, on_result=on_result)
    run = runs.start(order)
    solver.finish()
    run.finished.result(5)
    row, result = observed[0]
    assert result == run.result
    assert row["result"] == result


def test_bulk_run_does_not_simulate_if_row_cannot_be_published(store, monkeypatch):
    from dataclasses import replace

    runs, solver = runs_with(store), Solver()

    def fail(_run):
        raise OSError("cannot publish")

    monkeypatch.setattr(runs, "keep_row", fail)
    run = runs.start(replace(ordered(store, solver), bulk=True))
    solver.finish()
    run.finished.result(5)
    assert run.state == "failed"
    assert not solver.has_begun.is_set()


def test_bulk_run_stopped_during_row_publication_does_not_simulate(store, monkeypatch):
    from dataclasses import replace

    runs, solver = runs_with(store), Solver()
    keep_row = runs.keep_row

    def stop_before_publishing(run):
        runs.stop(NAME, run.id)
        keep_row(run)

    monkeypatch.setattr(runs, "keep_row", stop_before_publishing)
    run = runs.start(replace(ordered(store, solver), bulk=True))
    solver.finish()
    run.finished.result(5)
    assert run.state == "stopped"
    assert not solver.has_begun.is_set()


def test_a_run_gets_a_row_after_a_second_of_work_and_says_how_far_it_is(store):
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    solver.share = 0.42
    time.sleep(0.6)
    assert row_of(store, run) is None
    row = until(lambda: row_of(store, run))
    assert 1.0 <= row["seconds"] < 1.6
    until(lambda: row_of(store, run)["seconds"] >= 2)
    seen = shown(runs, run)
    assert (seen["state"], seen["progress"], seen["max_seconds"], seen["own_limit"]) == ("running", 0.42, 600.0, False)
    assert seen["reached"] == {"axis": "s", "value": pytest.approx(0.0042), "end": 0.01}
    assert (seen["mine"], seen["by"], seen["needs_seconds"], seen["ended"], seen["result"]) == (True, None, None, None, None)
    solver.finish()
    run.finished.result(5)
    row = until(lambda: row_of(store, run)["state"] == "done" and row_of(store, run))
    assert row["result"] == run.result and row["reason"] is None
    until(lambda: not any(path.is_dir() for path in folder(store).iterdir()))


def test_the_estimate_waits_until_there_is_enough_to_go_by():
    place = Reached("s", 0.0042, 0.01, 0.42)
    assert texts.needs_seconds(place, 4.9) is None
    assert texts.needs_seconds(Reached("s", 0.00019, 0.01, 0.019), 100) is None
    assert texts.needs_seconds(place, 132.4) == 316
    assert texts.needs_seconds(Reached("Hz", 10, 1000, 0.5), 10) == 20
    assert texts.needs_seconds(Reached("V", 0, 0, 1.0), 10) == 10


def test_a_waiting_run_has_a_row_at_once_and_goes_next(store):
    runs = runs_with(store)
    solvers = [Solver() for _ in range(3)]
    first, second, third = (runs.start(ordered(store, solver)) for solver in solvers)
    assert [row_of(store, run)["ahead"] for run in (second, third)] == [0, 1]
    seen = shown(runs, third)
    assert (seen["state"], seen["ahead"], seen["started"], seen["seconds"], seen["progress"]) == ("waiting", 1, None, 0.0, None)
    solvers[0].finish()
    assert solvers[1].has_begun.wait(5)
    assert shown(runs, third)["ahead"] == 0
    assert [row["id"] for row in runs.listed(NAME)][:2] == [third.id, second.id]
    for solver in solvers:
        solver.finish()
    for run in (first, second, third):
        run.finished.result(5)
        assert run.state == "done"


def test_stop_before_it_started(store):
    runs, solver, never = runs_with(store), Solver(), Solver()
    runs.start(ordered(store, solver))
    waiting = runs.start(ordered(store, never))
    runs.stop(NAME, waiting.id)
    assert text_of(runs, waiting) == ("stopped", "STOPPED", "Stopped before it started.")
    assert row_of(store, waiting)["state"] == "stopped"
    solver.finish()
    time.sleep(0.1)
    assert not never.has_begun.is_set()


@pytest.mark.parametrize("while_", ["solving", "evaluating"])
def test_stop_while_it_works(store, quick, while_):
    runs, solver = runs_with(store), Solver()
    solver.share = 0.42
    if while_ == "evaluating":
        solver.evaluate()
    run = runs.start(ordered(store, solver))
    until(lambda: row_of(store, run) and solver.ticks > 2)
    runs.stop(NAME, run.id)
    run.finished.result(1)
    place = "4.2 of 10 ms" if while_ == "solving" else "10.0 of 10 ms"
    assert text_of(runs, run) == ("stopped", "STOPPED", f"Stopped at {place}, after 0:00. There is no result.")
    assert lab_results.list_results(store, NAME) == []
    runs.stop(NAME, run.id)
    assert shown(runs, run)["state"] == "stopped", "a second Stop changes nothing"


def test_a_long_run_gives_way_and_can_be_stopped_while_paused(store, quick, short_turns):
    runs, solver, other_solver = runs_with(store), Solver(), Solver()
    solver.share = 0.42
    run = runs.start(ordered(store, solver))
    other_solver.evaluate()  # Hold the place even if another turn elapses before we check the clock.
    other = runs.start(ordered(store, other_solver))
    assert other_solver.has_begun.wait(5)
    paused = shown(runs, run)
    assert (paused["state"], paused["progress"]) == ("waiting", 0.42) and paused["started"]
    until(lambda: (row_of(store, run) or {}).get("state") == "waiting")
    elapsed = shown(runs, other)["seconds"]
    until(lambda: shown(runs, other)["seconds"] > elapsed + turns.LONG_SECONDS)
    assert shown(runs, run)["seconds"] == paused["seconds"], "the clock stands"
    runs.stop(NAME, run.id)
    run.finished.result(1)
    assert text_of(runs, run)[0] == "stopped"
    other_solver.finish()
    other.finished.result(5)
    assert other.state == "done"


def test_a_run_that_was_stopped_while_paused_gets_no_place_any_more(store, quick, short_turns, monkeypatch):
    runs, solver, short = runs_with(store), Solver(), Solver()
    write_end = runs._write_end

    def while_a_place_becomes_free(ended):
        if ended is run and not other.finished.done():
            short.finish()
            other.finished.result(5)
            until(lambda: not runs._turns._working and not runs._turns._storing or run.is_open)
        write_end(ended)

    run = runs.start(ordered(store, solver))
    time.sleep(0.25)
    other = runs.start(ordered(store, short))
    assert short.has_begun.wait(5)
    until(lambda: row_of(store, run)["state"] == "waiting")
    monkeypatch.setattr(runs, "_write_end", while_a_place_becomes_free)
    runs.stop(NAME, run.id)
    run.finished.result(5)
    until(lambda: not runs.is_working)
    assert run.state == row_of(store, run)["state"] == "stopped"


def test_a_paused_run_goes_on_when_the_place_is_free(store, short_turns):
    runs, solver, short = runs_with(store), Solver(), Solver()
    run = runs.start(ordered(store, solver))
    time.sleep(0.25)
    runs.start(ordered(store, short))
    assert short.has_begun.wait(5)
    short.finish()
    until(lambda: run.state == "running")
    solver.finish()
    run.finished.result(5)
    assert run.state == "done"


def test_an_evaluation_keeps_its_place(store, short_turns):
    runs, solver = runs_with(store), Solver()
    solver.evaluate()
    run = runs.start(ordered(store, solver))
    waiting = runs.start(ordered(store, Solver()))
    time.sleep(0.5)
    assert (run.state, waiting.state) == ("running", "waiting")
    solver.finish()
    until(lambda: waiting.state == "running")
    runs.stop(NAME, waiting.id)


def test_only_one_large_digital_bench_has_begun(store):
    runs = runs_with(store, places=2)
    first, second = Solver(), Solver()
    first.share = second.share = 0.5
    one = runs.start(ordered(store, first, is_digital=True))
    until(lambda: first.ticks > 2)
    two = runs.start(ordered(store, second, is_digital=True))
    until(lambda: two.state == "waiting" and second.ticks > 2)
    assert one.state == "running"
    first.finish()
    until(lambda: two.state == "running")
    second.finish()
    two.finished.result(5)


def test_stop_while_the_result_is_stored_changes_nothing(store, quick, monkeypatch):
    runs, solver = runs_with(store), Solver()
    remember = lab_results.remember

    def stopped_meanwhile(*arguments, **options):
        runs.stop(NAME, run.id)
        rows.ask_to_stop(store, NAME, run.id, "somebody")
        time.sleep(0.2)
        assert runs.find(NAME, run.id)["state"] == "running"
        return remember(*arguments, **options)

    monkeypatch.setattr(lab_results, "remember", stopped_meanwhile)
    run = runs.start(ordered(store, solver))
    until(lambda: row_of(store, run))
    solver.finish()
    run.finished.result(5)
    assert shown(runs, run)["state"] == "done"
    assert run.result in lab_results.ids(store, NAME)


def test_a_row_that_goes_while_the_result_is_stored_takes_no_result_away(store, quick, monkeypatch):
    runs, solver = runs_with(store), Solver()
    remember = lab_results.remember

    def without_row(*arguments, **options):
        with rows.existing(store, NAME) as db:
            db.execute("DELETE FROM runs")
        time.sleep(0.3)
        return remember(*arguments, **options)

    monkeypatch.setattr(lab_results, "remember", without_row)
    run = runs.start(ordered(store, solver))
    until(lambda: row_of(store, run))
    solver.finish()
    run.finished.result(5)
    assert (run.state, run.reason) == ("done", None) and run.result in lab_results.ids(store, NAME)


def test_the_time_limit_ends_a_run(store, quick):
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    solver.share = 0.42
    until(lambda: row_of(store, run) and solver.ticks > 2)
    run.clock._before = 600
    run.finished.result(1)
    assert text_of(runs, run) == ("limit", "LIMIT", "The 10 minute limit ended it at 4.2 of 10 ms. The whole run needs about 25 minutes.")
    agents = answers.for_agents(shown(runs, run))
    assert agents["reason"]["text"].endswith("about 25 minutes. Start it again with max_seconds=1800.")
    assert row_of(store, run)["state"] == "limit"


def test_the_time_limit_ends_no_evaluation(store):
    runs, solver = runs_with(store), Solver()
    solver.evaluate()
    run = runs.start(ordered(store, solver))
    run.clock._before = 1e6
    time.sleep(0.1)
    solver.finish()
    run.finished.result(5)
    assert run.state == "done"


def test_a_limit_without_a_place_says_that_the_need_is_unknown(store):
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    run.clock._before = 600
    run.finished.result(1)
    assert text_of(runs, run)[2] == "The 10 minute limit ended it. How long the whole run takes is unknown."


@pytest.mark.parametrize("with_run", [False, True])
def test_the_limit_can_be_raised_in_time(store, with_run):
    runs, solver, own = runs_with(store, places=2), Solver(), Solver()
    run = runs.start(ordered(store, solver))
    with_own_limit = runs.start(ordered(store, own, max_seconds=700.0))
    assert lab_runs.set_limit(store, NAME, 1800, run.id if with_run else None) == 1800.0
    run.clock._before = 1000
    time.sleep(0.1)
    assert run.state == "running" and run.max_seconds == 1800.0
    assert with_own_limit.max_seconds == 700.0
    assert lab_runs.limit(store, NAME) == 1800.0
    run.clock._before = 1801
    run.finished.result(1)
    assert run.state == "limit"
    own.finish()


def test_a_run_with_its_own_limit_gets_more_only_by_name(store):
    runs = runs_with(store)
    run = runs.start(ordered(store, Solver(), max_seconds=20.0))
    assert shown(runs, run)["own_limit"] and run.max_seconds == 20.0
    assert lab_runs.set_limit(store, NAME, 60, run.id) == 600.0, "the project has more already"
    assert run.max_seconds == 60.0
    assert lab_runs.set_limit(store, NAME, 30) == 30.0, "without a run it becomes exactly this"
    assert (run.max_seconds, lab_runs.limit(store, NAME)) == (60.0, 30.0)
    runs.stop(NAME, run.id)


def test_a_lower_limit_never_shortens_what_runs(store):
    runs = runs_with(store, places=1)
    run, waiting = runs.start(ordered(store, Solver())), runs.start(ordered(store, Solver()))
    lab_runs.set_limit(store, NAME, 10)
    assert run.max_seconds == waiting.max_seconds == 600.0
    assert row_of(store, waiting)["max_seconds"] == 600.0
    third = runs.start(ordered(store, Solver()))
    assert third.max_seconds == 10.0
    for each in (third, waiting, run):
        runs.stop(NAME, each.id)


@pytest.mark.parametrize("wrong", [9.9, 0, -1, float("nan"), float("inf"), "600", True, None, [], 10**400])
def test_impossible_limits_are_refused_by_name(store, wrong):
    with pytest.raises(lab_runs.InvalidLimit, match="^max_seconds: must be a number of seconds, at least 10$"):
        lab_runs.set_limit(store, NAME, wrong)
    assert not folder(store).exists()


def test_the_limit_has_no_upper_bound_and_is_never_waited_for(store):
    assert lab_runs.set_limit(store, NAME, 1e300) == 1e300
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    assert run.max_seconds == 1e300
    solver.finish()
    run.finished.result(5)
    assert run.state == "done"


def test_reading_the_limit_creates_nothing(store):
    assert lab_runs.limit(store, NAME) == 600.0
    assert not folder(store).exists()


@pytest.mark.parametrize(("failure", "expected"), [
    (Ended("MEMORY", Reached("s", 0.0079, 0.01, 0.79)), ("memory", "MEMORY", f"Its samples filled the memory at 7.9 of 10 ms. {HELPS}")),
    (Ended("MEMORY", needed_samples=14_600_000, room_samples=5_200_000), (
        "memory", "MEMORY", f"It would record at least 14.6 million samples, and there is memory for 5.2 million. {HELPS}")),
    (Ended("DISK", Reached("s", 0.0079, 0.01, 0.79)), (
        "memory", "DISK", "The disk of the server is nearly full, so it was ended at 7.9 of 10 ms.")),
    (OSError(28, "No space left on device"), ("memory", "DISK", "The disk of the server is nearly full, so it was ended.")),
    (OSError(5, "Input/output error"), ("failed", "CRASHED", "The simulation stopped with an internal error. Start it again to retry.")),
    (ValueError("voltage: too high"), ("failed", "INVALID", "voltage: too high")),
    (Broken("helper"), ("failed", "CRASHED", "The simulation stopped with an internal error. Start it again to retry.")),
    (KeyError("x"), ("failed", "CRASHED", "The simulation stopped with an internal error. Start it again to retry.")),
])
def test_other_ends_say_why(store, quick, failure, expected):
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    until(lambda: row_of(store, run))
    solver.failure = failure
    run.finished.result(2)
    assert text_of(runs, run) == expected
    assert row_of(store, run)["state"] == expected[0]
    assert lab_results.list_results(store, NAME) == []
    assert [row["id"] for row in runs.listed(NAME)] == [run.id]


def test_a_built_in_circuit_stops_at_once_and_what_it_finds_is_dropped(store):
    runs = runs_with(store)
    solver = Solver()
    run = runs.start(ordered(store, lambda: solver.done.wait(5) and REPORT, profile="garage", max_seconds=None))
    waiting = runs.start(ordered(store, Solver()))
    seen = shown(runs, run)
    assert (seen["max_seconds"], seen["progress"], seen["own_limit"], seen["profile"]) == (None, None, False, "garage")
    runs.stop(NAME, run.id)
    assert text_of(runs, run) == ("stopped", "STOPPED", "Stopped after 0:00. There is no result.")
    time.sleep(0.05)
    assert waiting.state == "waiting", "its solver still works in its place"
    solver.finish()
    until(lambda: waiting.state == "running")
    assert lab_results.list_results(store, NAME) == []
    runs.stop(NAME, waiting.id)


def test_wrong_settings_of_a_built_in_circuit_name_the_field(store):
    order = lab.order(store, NAME, lab.Run(revision=store.revision, settings={"voltage": 99}))
    runs = runs_with(store)
    run = runs.start(order)
    run.finished.result(5)
    assert text_of(runs, run) == ("failed", "INVALID", "voltage: Input should be less than or equal to 12")


def test_a_report_that_is_too_large_is_offered_for_a_day(store, quick, monkeypatch):
    monkeypatch.setattr(lab_results, "MAX_REPORT", 50)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    until(lambda: row_of(store, run))
    solver.finish()
    run.finished.result(5)
    assert text_of(runs, run) == ("done", "NOT_STORED", "Its report is larger than the 8 MiB that a stored result may have.")
    row = runs.find(NAME, run.id)
    assert row["result"] is None and 86390 < row["report_until"] - time.time() <= 86400
    fresh = running.Runs(store)
    assert fresh.report(NAME, fresh.find(NAME, run.id)) == run.report, "another process reads it too"
    with rows.existing(store, NAME) as db:
        db.execute("UPDATE runs SET ended = ended - 90000, report_until = report_until - 90000")
    assert runs.listed(NAME) == []
    later = runs.start(ordered(store, Solver()))
    until(lambda: row_of(store, later))
    assert not (folder(store) / runs.owner / run.id).exists(), "the next row clears away what nobody can ask for"
    runs.stop(NAME, later.id)


def test_a_report_is_there_from_the_moment_in_which_its_run_is_done(store, monkeypatch):
    monkeypatch.setattr(lab_results, "MAX_REPORT", 50)
    write, seen = ending.write_report, []
    reader = running.Runs(store)

    def watched(*arguments):
        write(*arguments)
        row = reader.find(NAME, run.id)
        seen.append((row["state"], reader.report(NAME, row)))

    monkeypatch.setattr(ending, "write_report", watched)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    runs.keep_row(run)
    solver.finish()
    run.finished.result(5)
    assert seen == [("running", None)]
    row = reader.find(NAME, run.id)
    assert row["state"] == "done"
    assert reader.report(NAME, row) == run.report


def test_only_the_report_of_a_run_stays_beside_its_row(store, quick, monkeypatch):
    monkeypatch.setattr(lab_results, "MAX_REPORT", 50)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    until(lambda: row_of(store, run))
    (solver.allowance.directory / "record.raw").write_bytes(b"x" * 1000)
    (solver.allowance.directory / "solver-1").mkdir()
    solver.finish()
    run.finished.result(5)
    until(lambda: [path.name for path in solver.allowance.directory.iterdir()] == ["report.json"])


def test_a_start_leaves_the_reports_of_dead_processes_that_are_still_offered(store, quick, monkeypatch):
    monkeypatch.setattr(lab_results, "MAX_REPORT", 50)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    until(lambda: row_of(store, run))
    solver.finish()
    run.finished.result(5)
    home = folder(store) / runs.owner
    runs.release()
    fresh = running.Runs(store)
    assert fresh.owner and home.is_dir()
    assert fresh.report(NAME, fresh.find(NAME, run.id)) == run.report
    with rows.existing(store, NAME) as db:
        db.execute("UPDATE runs SET report_until = 1")
    ending.tidy(store, lambda *_: None)
    assert not home.exists()


@pytest.mark.parametrize(("failure", "text"), [
    (sqlite3.OperationalError("database is locked"), "The database was busy for a minute, so the result was not stored."),
    (sqlite3.OperationalError("database or disk is full"), "The disk of the server is full, so the result was not stored."),
    (OSError(28, "No space left on device"), "The disk of the server is full, so the result was not stored."),
    (sqlite3.OperationalError("disk I/O error"), "Its result could not be stored."),
    (OSError("other"), "Its result could not be stored."),
])
def test_a_result_that_cannot_be_stored(store, quick, monkeypatch, failure, text):
    monkeypatch.setattr(running, "STORE_SECONDS", 0.2)
    monkeypatch.setattr(running, "STORE_AGAIN_SECONDS", 0.05)
    tries = []

    def fail(*_, **__):
        tries.append(1)
        raise failure

    monkeypatch.setattr(lab_results, "remember", fail)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    until(lambda: row_of(store, run))
    solver.finish()
    run.finished.result(5)
    assert text_of(runs, run) == ("done", "NOT_STORED", text)
    assert (len(tries) > 2) == isinstance(failure, sqlite3.OperationalError)
    assert row_of(store, run)["result"] is None
    assert runs.report(NAME, runs.find(NAME, run.id)) == run.report


def test_a_full_disk_is_named_whatever_the_database_says(store, monkeypatch):
    monkeypatch.setattr(running.shutil, "disk_usage", lambda _: SimpleNamespace(free=4096))
    runs = runs_with(store)
    assert runs._why_not_stored(sqlite3.OperationalError("disk I/O error")) == texts.DISK_FULL
    assert runs._why_not_stored(sqlite3.OperationalError("database is locked")) == texts.DATABASE_BUSY


def test_a_database_that_is_busy_for_a_moment_costs_nothing(store, monkeypatch):
    monkeypatch.setattr(running, "STORE_AGAIN_SECONDS", 0.05)
    remember, tries = lab_results.remember, []

    def busy_at_first(*arguments, **options):
        tries.append(1)
        if len(tries) < 3:
            raise sqlite3.OperationalError("database is locked")
        return remember(*arguments, **options)

    monkeypatch.setattr(lab_results, "remember", busy_at_first)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    solver.finish()
    run.finished.result(5)
    assert run.reason is None and run.result in lab_results.ids(store, NAME)


def test_an_end_that_could_not_be_written_is_written_later(store, quick, monkeypatch):
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    until(lambda: row_of(store, run))
    write = rows.write
    with monkeypatch.context() as patch:
        def busy(*_):
            raise sqlite3.OperationalError("database is locked")

        patch.setattr(rows, "write", busy)
        runs.stop(NAME, run.id)
        run.finished.result(1)
        assert runs.find(NAME, run.id)["state"] == "stopped", "this process knows better than the row"
        assert row_of(store, run)["state"] == "running"
    assert rows.write is write
    until(lambda: row_of(store, run)["state"] == "stopped")


def test_an_open_row_that_its_owner_does_not_know_is_ended(store, quick):
    runs = runs_with(store, places=2)
    run = runs.start(ordered(store, Solver()))
    row = until(lambda: row_of(store, run))
    rows.insert(store, NAME, {**row, "id": "f" * 32})
    until(lambda: rows.read(store, NAME, "id = ?", ("f" * 32,))[0]["state"] == "failed")
    assert run.is_open
    runs.stop(NAME, run.id)


@pytest.mark.parametrize("gone", ["project", "row"])
def test_what_is_gone_does_not_come_back(store, quick, gone):
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    until(lambda: row_of(store, run))
    project = folder(store).parent
    if gone == "project":
        shutil.rmtree(project)
    else:
        with rows.existing(store, NAME) as db:
            db.execute("DELETE FROM runs")
    run.finished.result(5)
    assert run.state == "stopped"
    time.sleep(0.2)
    assert not project.exists() if gone == "project" else rows.read(store, NAME) == []


def test_a_project_that_goes_while_the_result_is_stored_stays_gone(store):
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    until(solver.has_begun.is_set)
    shutil.rmtree(folder(store).parent)
    solver.finish()
    run.finished.result(5)
    time.sleep(0.1)
    assert not folder(store).parent.exists()


def test_storing_a_result_brings_no_project_back(store, monkeypatch):
    path = lab_results._path

    def project_goes(*arguments):
        found = path(*arguments)
        shutil.rmtree(folder(store).parent, ignore_errors=True)
        return found

    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    monkeypatch.setattr(lab_results, "_path", project_goes)
    solver.finish()
    run.finished.result(5)
    until(lambda: not runs.is_working)
    assert run.reason["code"] == "NOT_STORED" and not folder(store).parent.exists()


def test_a_run_that_gets_no_thread_ends_and_gives_its_place_back(store, quick, monkeypatch):
    runs = runs_with(store)
    start = running.threading.Thread.start

    def refuse(thread):
        if thread.name.startswith("lab-run-"):
            raise RuntimeError("can't start new thread")
        start(thread)

    with monkeypatch.context() as patch:
        patch.setattr(running.threading.Thread, "start", refuse)
        run = runs.start(ordered(store, Solver()))
        run.finished.result(5)
    assert text_of(runs, run)[:2] == ("failed", "CRASHED")
    solver = Solver()
    following = runs.start(ordered(store, solver))
    solver.finish()
    following.finished.result(5)
    assert following.state == "done"


def test_a_result_that_waits_for_the_database_holds_no_place(store, monkeypatch):
    """Meanwhile the run is neither done nor without a result."""
    may_store = threading.Event()
    remember = lab_results.remember

    def later(*arguments, **options):
        assert may_store.wait(5)
        return remember(*arguments, **options)

    monkeypatch.setattr(lab_results, "remember", later)
    runs, solver, other = runs_with(store), Solver(), Solver()
    run = runs.start(ordered(store, solver))
    following = runs.start(ordered(store, other))
    solver.finish()
    assert other.has_begun.wait(5)
    seen = shown(runs, run)
    assert (seen["state"], seen["reason"], seen["ended"]) == ("running", None, None)
    may_store.set()
    run.finished.result(5)
    assert run.reason is None and run.result in lab_results.ids(store, NAME)
    runs.stop(NAME, following.id)


def test_waiting_for_the_database_is_no_work(store, monkeypatch):
    remember = lab_results.remember

    def slowly(*arguments, **options):
        time.sleep(0.5)
        assert options["run_seconds"] < 0.4
        return remember(*arguments, **options)

    monkeypatch.setattr(lab_results, "remember", slowly)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    solver.finish()
    run.finished.result(5)
    assert run.reason is None and run.clock.seconds() < 0.4


def test_twenty_wait_and_the_next_is_refused(store):
    runs = runs_with(store)
    working = runs.start(ordered(store, Solver()))
    waiting = [runs.start(ordered(store, Solver())) for _ in range(20)]
    text = "20 simulations of this project are waiting already. Stop some of them, or start this one later."
    with pytest.raises(rows.TooManyWaiting, match=text):
        runs.start(ordered(store, Solver()))
    assert len(runs.listed(NAME)) == 21
    runs.stop(NAME, waiting[0].id)
    again = runs.start(ordered(store, Solver()))
    for run in (*waiting[1:], again, working):
        runs.stop(NAME, run.id)


def test_an_id_starts_one_run_only(store):
    runs, solver = runs_with(store), Solver()
    first = runs.start(ordered(store, solver, id="a" * 32))
    assert first.id == "a" * 32
    assert runs.start(ordered(store, Solver(), id="a" * 32)) is None
    for other in ({"settings": {"bench": "c"}}, {"max_seconds": 30.0}):
        with pytest.raises(IdTaken):
            runs.start(ordered(store, Solver(), id="a" * 32, **other))
    solver.finish()
    first.finished.result(5)
    assert runs.start(ordered(store, Solver(), id="a" * 32)) is None, "also after its end, without a row"
    assert runs.find(NAME, "a" * 32)["result"] == first.result


def test_a_private_design_leaves_no_result_and_its_report_stays_in_memory(store, quick):
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver, is_private=True))
    until(lambda: row_of(store, run))
    with pytest.raises(FileNotFoundError):
        answers.public_row(store, NAME, run.id)
    assert answers.listing(store, NAME, with_private=False)["runs"] == []
    assert len(answers.listing(store, NAME, with_private=True)["runs"]) == 1
    solver.finish()
    run.finished.result(5)
    row = runs.find(NAME, run.id)
    assert runs.report(NAME, row) == run.report
    assert running.Runs(store).report(NAME, row) is None
    assert lab_results.list_results(store, NAME) == []
    until(lambda: not any(path.is_dir() for path in folder(store).iterdir())), "nothing of it stays on the disk"


def test_lists_shorten_the_points_of_a_generator_and_the_single_answer_does_not(store):
    runs = runs_with(store)
    settings = {"bench": "b", "gen_wave": "points", "gen_points": "0,0;1e-3,5"}
    run = runs.start(ordered(store, Solver(), settings=settings))
    listed = answers.listing(store, NAME, with_private=False)["runs"][0]["settings"]
    assert listed["gen_points_count"] == 2 and "gen_points" not in listed
    assert shown(runs, run)["settings"] == settings
    runs.stop(NAME, run.id)


def test_a_list_holds_twenty_ended_runs_of_the_last_day(store):
    runs = runs_with(store)
    run = runs.start(ordered(store, Solver()))
    row = {**runs.row(run), "state": "stopped", "ended": time.time()}
    for index in range(25):
        rows.insert(store, NAME, {**row, "id": f"{index:032x}", "created": row["created"] - 1 - index})
    rows.insert(store, NAME, {**row, "id": "e" * 32, "created": row["created"] + 1, "state": "done", "result": "a" * 64})
    listed = [entry["id"] for entry in runs.listed(NAME)]
    assert listed == [run.id, *(f"{index:032x}" for index in range(20))], "a stored result is in the other list"
    runs.stop(NAME, run.id)


def test_a_finished_run_hands_over_its_files_and_asks_for_fields_in_order(store, quick, monkeypatch):
    seen = []
    runs, solver = runs_with(store), Solver()
    remember = lab_results.remember

    def watched_remember(*arguments, **options):
        seen.append(("remember", row_of(store, run)["result"] is not None))
        assert options["run_seconds"] > 0
        return remember(*arguments, **options)

    monkeypatch.setattr(lab_results, "remember", watched_remember)
    monkeypatch.setattr(field_store, "keep_record", lambda _store, _name, result, files: seen.append(
        ("record", files.is_dir(), result in lab_results.ids(store, NAME))))
    monkeypatch.setattr(field_store, "follow", lambda _store, _name, result, _design: seen.append(("follow", row_of(store, run)["state"])))
    run = runs.start(ordered(store, solver))
    until(lambda: row_of(store, run))
    solver.finish()
    run.finished.result(5)
    assert seen == [("remember", True), ("record", True, True), ("follow", "running")]
    assert row_of(store, run)["state"] == "done"


def test_nothing_after_the_result_can_lose_it(store, monkeypatch):
    def fail(*_):
        raise RuntimeError("fields")

    monkeypatch.setattr(field_store, "keep_record", fail)
    monkeypatch.setattr(field_store, "follow", fail)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    solver.finish()
    run.finished.result(5)
    assert run.state == "done" and run.result in lab_results.ids(store, NAME)


def test_a_thread_that_breaks_after_the_result_was_stored_still_says_done(store, monkeypatch):
    def fail(*_):
        raise MemoryError

    monkeypatch.setattr(ending, "submit", fail)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver, kind=ending.SUBMISSION))
    solver.finish()
    run.finished.result(5)
    assert (run.state, run.reason) == ("done", None) and run.result in lab_results.ids(store, NAME)


def test_results_of_long_runs_leave_last_and_the_newest_never(store, monkeypatch):
    monkeypatch.setattr(lab_results, "MAX_RESULTS", 50)

    def add(number, seconds):
        return lab_results.remember(store, NAME, store.revision, "page", json.dumps({"x": [number]}), run_seconds=seconds)

    long = add(0, 61.0)
    exactly = add(1, 60.0)
    for number in range(2, 51):
        add(number, 0.2)
    kept = lab_results.ids(store, NAME)
    assert long in kept and exactly not in kept and len(kept) == 50
    others = [add(number, 100.0) for number in range(100, 149)]
    newest = add(200, 0.1)
    kept = lab_results.ids(store, NAME)
    assert newest in kept and len(kept) == 50 and set(others) <= kept


def test_ended_texts_and_durations_follow_the_shared_table():
    table = json.loads((Path(__file__).parent / "lab_run_texts.json").read_text())
    for key, write in (("about", texts.about_text), ("minutes", texts.minutes_text), ("limit", texts.limit_name), ("clock", texts.clock_text)):
        for value, text in table[key]:
            assert write(value) == text, (key, value)
    for needed, present, following in table["next_limit"]:
        assert texts.next_limit(needed, present) == following, (needed, present)
    for reached, share, text in table["reached"]:
        assert texts.reached_text(Reached(**reached, share=share)) == text, reached


needs_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


@pytest.fixture
def routed(tmp_path, monkeypatch):
    def generate(design, destination, earlier_no_connects=()):
        (destination / "design.json").write_text(json.dumps(design))
        (destination / "board.kicad_pcb").write_text("(kicad_pcb (segment (start 1 1) (end 9 1)))")
        for name in ("board.kicad_pro", "board.kicad_sch"):
            (destination / name).write_text(name)
        return []

    monkeypatch.setattr(engine, "generate", generate)
    store = Store(tmp_path / "routed")
    design = json.loads((Path(__file__).parents[1] / "examples/interconnect/plane-feed/design.json").read_text())
    design["name"] = "plane-feed"
    store.revision = store.save(design, None)["revision"]
    return store


@needs_ngspice
def test_a_real_run_on_a_routed_board_hands_its_currents_to_the_fields(routed):
    settings = {"bench": "load-step"}
    expected = lab._analyze(routed.inspect("plane-feed")["design"], settings)
    report = run_report(routed, "plane-feed", routed.revision, settings)
    assert json.dumps(report, sort_keys=True) == json.dumps({**expected, "revision": routed.revision}, sort_keys=True)
    result = lab_results.list_results(routed, "plane-feed")[0]["id"]
    records = field_store.folder(routed, "plane-feed") / "records"
    assert {path.name for path in records.iterdir()} == {f"{result}.raw", f"{result}.json"}
    assert json.loads((records / f"{result}.json").read_text())["waveform_sha256"] == report["waveform_sha256"]
    assert field_store.state(routed, "plane-feed", result)["state"] == "waiting"
    until(lambda: not rows.folder(routed, "plane-feed").exists())


@pytest.fixture
def stop_fields(routed, monkeypatch, capsys):
    """`tracecad fields --stop` for a stored result; returns its exit code and what it printed."""
    monkeypatch.setattr(field_store, "_field_methods", lambda: "record-1 fields-1 ngspice-47")
    body = json.dumps({**REPORT, "settings": {"bench": "load-step"}, "waveform_sha256": "0" * 64})
    result = lab_results.remember(routed, "plane-feed", routed.revision, "page", body)

    def main() -> tuple[int, str, str]:
        monkeypatch.setenv("TRACE_HOME", str(routed.root))
        monkeypatch.setattr(sys, "argv", ["tracecad", "fields", "plane-feed", "--result", result, "--stop"])
        code = 0
        try:
            cli.main()
        except SystemExit as end:
            code = end.code
        return code, *capsys.readouterr()

    return result, main


def test_the_command_line_stops_a_field_calculation(routed, stop_fields):
    result, main = stop_fields
    assert field_store.start(routed, "plane-feed", result, {})["state"] == "waiting"
    code, output, errors = main()
    assert (code, output, errors) == (0, "The calculation was stopped.\n", "")
    assert field_store.state(routed, "plane-feed", result)["code"] == "STOPPED"
    nothing = f"No field calculation of result {result[:12]} is waiting or running.\n"
    assert main() == (0, nothing, ""), "a second Stop has nothing to do"


@pytest.mark.parametrize(("left", "expected"), [
    ({"state": "ready"}, (0, "The calculation was stopped. The earlier fields are back.\n", "")),
    ({"state": "ready", "code": None, "reason": None}, (0, "The calculation had already ended.\n", "")),
    ({"state": "waiting", "code": None, "reason": None}, (1, "", "It has not stopped yet.\n")),
])
def test_stopping_fields_succeeds_unless_a_calculation_goes_on(routed, stop_fields, monkeypatch, left, expected):
    """Also if earlier fields come back or it ends by itself in the same moment, but not if somebody starts it again."""
    result, main = stop_fields
    field_store.start(routed, "plane-feed", result, {})
    stop = field_store.stop
    monkeypatch.setattr(field_store, "stop", lambda *arguments: {**stop(*arguments), **left})
    assert main() == expected


def test_stopping_fields_fails_while_the_database_is_busy(routed, stop_fields, monkeypatch):
    result, main = stop_fields
    field_store.start(routed, "plane-feed", result, {})

    def busy(*_):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(field_store, "stop", busy)
    assert main() == (1, "", "The database of this project is busy. Try again in a moment.\n")


def solvers_of_this_process() -> list[str]:
    listing = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True, check=True).stdout
    processes = [line.split(None, 2) for line in listing.splitlines()]
    family = {str(os.getpid())}
    for _ in range(4):
        family |= {pid for pid, parent, _ in processes if parent in family}
    return [pid for pid, _, name in processes if pid in family and "ngspice" in name]


@needs_ngspice
def test_a_real_solver_is_gone_when_its_run_was_stopped(routed):
    design = routed.inspect("plane-feed")["design"]
    bench = design["simulation_spec"]["testbenches"][0]
    long = {**bench, "id": "long", "duration_s": bench["duration_s"] * 400, "assertions": [], "corners": []}
    design["simulation_spec"]["testbenches"].append({key: value for key, value in long.items() if value != []})
    routed.revision = routed.save(design, routed.revision)["revision"]
    runs = runs_with(routed)
    run = runs.start(lab.order(routed, "plane-feed", lab.Run(revision=routed.revision, settings={"bench": "long"})))
    until(lambda: run.reached and 0 < run.reached.share < 1)
    directory = rows.folder(routed, "plane-feed")
    solvers = until(solvers_of_this_process)
    began = time.monotonic()
    runs.stop("plane-feed", run.id)
    run.finished.result(3)
    assert time.monotonic() - began < 2 and run.state == "stopped"
    alive = subprocess.run(["ps", "-o", "pid=", "-p", ",".join(solvers)], capture_output=True, text=True, check=False).stdout.split()
    assert alive == []
    until(lambda: not directory.exists() or not any(path.is_dir() for path in directory.iterdir()))


def locked(database: Path) -> sqlite3.Connection:
    holder = sqlite3.connect(database, isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN EXCLUSIVE")
    return holder


def test_a_result_is_stored_even_if_the_fields_of_removed_ones_cannot_be_pruned(store, monkeypatch):
    def full(*_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(field_store, "prune", full)
    monkeypatch.setattr(lab_results, "MAX_RESULTS", 1)
    lab_results.remember(store, NAME, store.revision, "page", '{"x":[1]}')
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    solver.finish()
    run.finished.result(5)
    assert (run.state, run.reason) == ("done", None)
    assert lab_results.ids(store, NAME) == {run.result}


@pytest.mark.parametrize("is_stored", [True, False])
def test_a_run_is_settled_later_if_the_results_cannot_be_read_now(store, monkeypatch, is_stored):
    monkeypatch.setattr(sqlite3, "connect", quickly_busy(sqlite3.connect))
    result = lab_results.remember(store, NAME, store.revision, "page", '{"x":[1]}')
    runs = runs_with(store)
    row = {**runs.row(Run(ordered(store, Solver()), None, 600.0)), "owner": "0" * 32, "home": "0" * 32, "state": "running",
           "started": 1.0, "result": result if is_stored else "f" * 64}
    rows.insert(store, NAME, row)
    holder = locked(lab_results._path(store, NAME))
    assert runs.find(NAME, row["id"])["state"] == "running", "not decided while the results cannot be read"
    holder.execute("ROLLBACK")
    settled = runs.find(NAME, row["id"])
    assert (settled["state"], settled["result"]) == (("done", result) if is_stored else ("interrupted", None))


@pytest.mark.parametrize("is_stored", [True, False])
def test_a_row_whose_settler_failed_half_way_is_settled_by_the_next_reader(store, monkeypatch, is_stored):
    result = lab_results.remember(store, NAME, store.revision, "page", '{"x":[1]}')
    runs = runs_with(store)
    row = {**runs.row(Run(ordered(store, Solver()), None, 600.0)), "owner": "0" * 32, "home": "0" * 32, "state": "running",
           "started": 1.0, "result": result if is_stored else None}
    rows.insert(store, NAME, row)
    write = rows.write

    def fails_at_the_end(*arguments):
        if "state" in arguments[4]:
            raise sqlite3.OperationalError("database or disk is full")
        return write(*arguments)

    with monkeypatch.context() as patch:
        patch.setattr(rows, "write", fails_at_the_end)
        assert runs.find(NAME, row["id"])["state"] == "running"
    settled = runs.find(NAME, row["id"])
    assert (settled["state"], settled["result"]) == (("done", result) if is_stored else ("interrupted", None))


def quickly_busy(connect):
    return lambda *arguments, timeout=5, **options: connect(*arguments, timeout=min(timeout, 0.1), **options)


def test_a_full_disk_is_named_also_if_the_submission_cannot_be_written_either(store, monkeypatch):
    from tracecad.sim import tools

    def full(*_, **__):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tools, "_persist", full)
    monkeypatch.setattr(lab_results, "remember", full)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver, kind=ending.SUBMISSION))
    solver.finish()
    run.finished.result(5)
    assert text_of(runs, run) == ("done", "NOT_STORED", texts.DISK_FULL)
    answer = answers.answer(store, NAME, runs.find(NAME, run.id), hosted=False)
    assert answer["id"] is None and answer["lab_result"] is None and "report=true" in answer["note"]
    assert answers.answer(store, NAME, runs.find(NAME, run.id), hosted=False, with_report=True) == run.report


def test_a_submission_that_cannot_be_written_says_so_and_keeps_the_result(store, monkeypatch):
    from tracecad.sim import tools

    def full(*_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tools, "_persist", full)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver, kind=ending.SUBMISSION))
    solver.finish()
    run.finished.result(5)
    answer = answers.answer(store, NAME, runs.find(NAME, run.id), hosted=False)
    assert answer["id"] is None and answer["lab_result"] == run.result in lab_results.ids(store, NAME)
    assert answer["note"] == "The summary for simulation_result and simulation_compare could not be written. The Lab result is stored."


def without_a_watcher(monkeypatch):
    monkeypatch.setattr(running, "WATCH_SECONDS", 60)


def test_a_stop_of_another_process_that_came_first_wins_over_the_result(store, monkeypatch):
    without_a_watcher(monkeypatch)
    runs, elsewhere, solver = runs_with(store), running.Runs(store), Solver()
    run = runs.start(ordered(store, solver))
    runs.keep_row(run)
    elsewhere.stop(NAME, run.id, "maria")
    solver.finish()
    run.finished.result(5)
    row = row_of(store, run)
    assert (row["state"], row["stop_by"], row["result"]) == ("stopped", "maria", None)
    assert lab_results.ids(store, NAME) == set() and run.report_until is None


def test_a_stop_of_another_process_that_came_second_changes_nothing(store, monkeypatch):
    without_a_watcher(monkeypatch)
    runs, elsewhere, solver = runs_with(store), running.Runs(store), Solver()
    claim, asked = rows.claim, []

    def then_stop(*arguments):
        found = claim(*arguments)
        elsewhere.stop(NAME, run.id, "maria")
        asked.append(row_of(store, run)["stop_by"])
        return found

    monkeypatch.setattr(rows, "claim", then_stop)
    run = runs.start(ordered(store, solver))
    runs.keep_row(run)
    solver.finish()
    run.finished.result(5)
    row = row_of(store, run)
    assert asked == [None] and (row["state"], row["stop_by"]) == ("done", None) and row["result"] in lab_results.ids(store, NAME)


@pytest.mark.parametrize("kind", ["private", "too large"])
def test_a_stop_that_came_first_also_wins_over_a_report_that_is_not_stored(store, monkeypatch, kind):
    without_a_watcher(monkeypatch)
    if kind == "too large":
        monkeypatch.setattr(lab_results, "MAX_REPORT", 50)
    runs, elsewhere, solver = runs_with(store), running.Runs(store), Solver()
    run = runs.start(ordered(store, solver, is_private=kind == "private"))
    runs.keep_row(run)
    elsewhere.stop(NAME, run.id)
    solver.finish()
    run.finished.result(5)
    assert row_of(store, run)["state"] == run.state == "stopped"


def test_runs_that_are_being_stored_count_as_begun(store, monkeypatch):
    may_store = threading.Event()
    remember = lab_results.remember

    def later(*arguments, **options):
        assert may_store.wait(20)
        return remember(*arguments, **options)

    monkeypatch.setattr(lab_results, "remember", later)
    runs, solver = runs_with(store), Solver()
    solver.finish()
    begun = [runs.start(ordered(store, solver)) for _ in range(turns.MAX_BEGUN)]
    until(lambda: all(run.result for run in begun))
    waiting = runs.start(ordered(store, solver))
    time.sleep(0.1)
    assert waiting.started is None and all(run.is_open for run in begun)
    may_store.set()
    waiting.finished.result(10)
    assert all(run.finished.result(5) is None and run.reason is None for run in (*begun, waiting))


@pytest.mark.parametrize("step", ["keep_record", "follow"])
def test_handing_over_the_fields_is_tried_again(store, quick, monkeypatch, step):
    monkeypatch.setattr(running, "STORE_AGAIN_SECONDS", 0.01)
    seen = []

    def busy_twice(_store, _name, _result, given):
        seen.append(solver.allowance.directory.is_dir() and run.is_open)
        if len(seen) < 3:
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(field_store, step, busy_twice)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    until(lambda: row_of(store, run))
    solver.finish()
    run.finished.result(5)
    assert seen == [True, True, True] and (run.state, run.reason) == ("done", None)


def test_fields_that_cannot_be_handed_over_are_named_in_the_log(store, monkeypatch, caplog):
    monkeypatch.setattr(running, "STORE_AGAIN_SECONDS", 0.01)
    monkeypatch.setattr(running, "STORE_SECONDS", 0.05)

    def busy(*_):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(field_store, "keep_record", busy)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    solver.finish()
    run.finished.result(5)
    assert (run.state, run.reason) == ("done", None) and run.result in lab_results.ids(store, NAME)
    assert f"Lab result {run.result}: its fields were not handed over (record): OperationalError" in caplog.text


def abandoned(store, runs, **values) -> dict:
    """The open row of a process that is gone, with a folder that has a file."""
    row = {**runs.row(Run(ordered(store, Solver()), None, 600.0)), "owner": "0" * 32, "home": "0" * 32, "state": "running", "started": 1.0, **values}
    rows.insert(store, NAME, row)
    directory = folder(store) / row["home"] / row["id"]
    directory.mkdir(parents=True)
    (directory / "record.raw").write_text("1")
    return row


def test_a_reader_that_settles_a_run_does_not_wait_for_the_fields_and_keeps_its_files_until_then(store, monkeypatch):
    result = lab_results.remember(store, NAME, store.revision, "page", '{"x":[1]}')
    runs = runs_with(store)
    row = abandoned(store, runs, result=result)
    file = folder(store) / row["home"] / row["id"] / "record.raw"

    def busy(*_):
        raise sqlite3.OperationalError("database is locked")

    taken = []
    with monkeypatch.context() as patch:
        patch.setattr(field_store, "keep_record", busy)
        assert runs.find(NAME, row["id"])["state"] == "running" and file.is_file()
    with monkeypatch.context() as patch:
        patch.setattr(field_store, "keep_record", lambda *arguments: taken.append((arguments[3] / "record.raw").read_text()))
        assert runs.find(NAME, row["id"])["state"] == "done"
    assert taken == ["1"] and not file.parent.parent.exists()


def test_a_run_is_settled_without_its_fields_after_a_minute(store, monkeypatch):
    result = lab_results.remember(store, NAME, store.revision, "page", '{"x":[1]}')
    runs = runs_with(store)
    row = abandoned(store, runs, result=result)

    def busy(*_):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(field_store, "keep_record", busy)
    monkeypatch.setattr(running, "STORE_SECONDS", 0.0)
    assert runs.find(NAME, row["id"])["state"] == "done"


def test_settling_keeps_a_report_that_is_still_offered(store):
    runs = runs_with(store)
    offered = abandoned(store, runs, state="done", ended=time.time(), report_until=time.time() + 60)
    row = abandoned(store, runs)
    assert runs.find(NAME, row["id"])["state"] == "interrupted"
    assert [path.name for path in (folder(store) / row["home"]).iterdir()] == [offered["id"]]


def test_a_run_that_its_own_process_lost_leaves_no_files_either(store):
    runs = runs_with(store)
    row = abandoned(store, runs, owner=runs.owner, home=runs.owner)
    assert runs.find(NAME, row["id"])["state"] == "failed"
    assert not (folder(store) / runs.owner / row["id"]).exists()


def test_the_report_of_a_run_brings_no_project_back(store, monkeypatch):
    monkeypatch.setattr(lab_results, "MAX_REPORT", 50)
    write = ending.write_report

    def project_goes(*arguments):
        shutil.rmtree(folder(store).parent)
        write(*arguments)

    monkeypatch.setattr(ending, "write_report", project_goes)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    runs.keep_row(run)
    solver.finish()
    run.finished.result(5)
    until(lambda: not runs.is_working)
    assert not folder(store).parent.exists()


@pytest.mark.parametrize("with_report", [False, True])
def test_a_run_whose_result_has_left_the_list_says_so(store, monkeypatch, with_report):
    monkeypatch.setattr(lab_results, "MAX_RESULTS", 1)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver))
    solver.finish()
    run.finished.result(5)
    lab_results.remember(store, NAME, store.revision, "page", '{"x":[7]}')
    answer = answers.answer(store, NAME, runs.find(NAME, run.id), hosted=True, with_report=with_report)
    assert answer == {"id": None, "revision": store.revision, "note": answers.REMOVED}


def test_two_equal_requests_at_the_same_moment_are_one_run(store, monkeypatch):
    opened = []

    def slowly(*_):
        opened.append(1)
        time.sleep(0.2)

    monkeypatch.setattr(running, "open_usage", slowly)
    runs, together, found = runs_with(store), threading.Barrier(3), []

    def start(settings):
        together.wait()
        try:
            found.append(runs.start(ordered(store, Solver(), id="a" * 32, settings=settings)))
        except IdTaken:
            found.append("taken")

    threads = [threading.Thread(target=start, args=({"bench": "b"},)) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert found.count(None) == 2 and len(opened) == 1
    assert runs.find(NAME, "a" * 32)["state"] == "running"
    runs.stop(NAME, "a" * 32)


def test_the_same_id_in_two_projects_are_two_runs(store):
    other = saved_project(store.root, "other")
    runs, solver = runs_with(store), Solver()
    first = runs.start(ordered(store, solver, id="a" * 32))
    second = runs.start(ordered(other, solver, id="a" * 32, name="other", settings={"bench": "c"}))
    assert second is not None and runs.find("other", "a" * 32)["settings"] == '{"bench": "c"}'
    runs.stop("other", "a" * 32)
    second.finished.result(5)
    assert first.is_open and runs.find("other", "a" * 32)["state"] == "stopped"
    runs.stop(NAME, first.id)


@pytest.mark.parametrize("is_same", [True, False])
def test_a_run_whose_id_another_process_has_goes_quietly(store, monkeypatch, caplog, is_same):
    without_a_watcher(monkeypatch)
    closed = []
    monkeypatch.setattr(running, "open_usage", lambda *_: SimpleNamespace(job_id="job"))
    monkeypatch.setattr(running, "close_usage", lambda *_, succeeded: closed.append(succeeded))
    elsewhere, runs = running.Runs(store), runs_with(store)
    first = elsewhere.start(ordered(store, Solver(), id="a" * 32))
    second = ordered(store, Solver(), id="a" * 32, **({} if is_same else {"settings": {"bench": "c"}}))

    async def ask():
        waiting = asyncio.ensure_future(answers.start(store, lambda: second, time.monotonic() + 5))
        while not runs.owns(NAME, "a" * 32):
            await asyncio.sleep(0.01)
        elsewhere.keep_row(first)
        return await waiting

    if is_same:
        assert asyncio.run(ask()) == (None, "a" * 32)
    else:
        with pytest.raises(IdTaken):
            asyncio.run(ask())
    assert runs.find(NAME, "a" * 32)["owner"] == elsewhere.owner
    until(lambda: closed == [False])
    assert "Lab run" not in caplog.text and first.is_open
    elsewhere.stop(NAME, first.id)
    until(lambda: closed == [False, False])


@pytest.mark.parametrize("is_private", [True, False])
def test_the_log_quotes_no_private_model(store, caplog, is_private):
    runs, solver = runs_with(store), Solver()
    solver.failure = RuntimeError(".model secret D(Is=1e-14)")
    run = runs.start(ordered(store, solver, is_private=is_private))
    run.finished.result(5)
    until(lambda: not runs.is_working)
    assert text_of(runs, run)[:2] == ("failed", "CRASHED") and "RuntimeError" in caplog.text
    assert ("secret" in caplog.text) is not is_private


def test_a_reader_removes_what_has_expired(store):
    runs = runs_with(store)
    old = abandoned(store, runs, state="done", owner=runs.owner, home=runs.owner, ended=time.time() - rows.KEPT_SECONDS - 1, report_until=1.0)
    assert runs.listed(NAME) == []
    assert not (folder(store) / old["home"]).exists() and rows.read(store, NAME) == []


@pytest.mark.parametrize(("status", "succeeded"), [("simulated", True), ("unavailable", False)])
def test_the_books_say_of_a_settled_run_what_its_report_says(store, monkeypatch, status, succeeded):
    """Also at a start, where whatever nobody knows is closed as failed afterwards."""
    result = lab_results.remember(store, NAME, store.revision, "page", json.dumps({"status": status}))
    steps = []
    monkeypatch.setattr(running, "close_settled_usage", lambda _db, job, _seconds, *, succeeded: steps.append((job, succeeded)))
    monkeypatch.setattr(running, "close_abandoned_usage", lambda _db, living: steps.append(("others", living)))
    abandoned(store, runs_with(store), result=result, usage="job")
    abandoned(store, runs_with(store), result=result, usage="ended before", state="done", ended=time.time())
    runs = running.Runs(store)
    runs.identity_db = "unused"
    runs.settle_at_start()
    until(lambda: ("others", set()) in steps)
    before = steps[:steps.index(("others", set()))]
    assert set(before) == {("job", succeeded), ("ended before", succeeded)}


def general_store(tmp_path) -> Store:
    design = json.loads((Path(__file__).resolve().parents[1] / "examples/converters/lmr36510a-5v.json").read_text())
    store = Store(tmp_path)
    store.revision = store.save({**design, "name": NAME}, None)["revision"]
    return store


def companion(digest: str) -> dict:
    spec = {"testbenches": [{"id": "logic", "analysis": "digital"}], "requirements": {}}
    return {"revision": "r", "digest": digest, "spec": spec}


def test_inspect_lab_creates_no_companion_files_when_there_is_none(tmp_path, monkeypatch):
    from tracecad.sim import service

    store = general_store(tmp_path)
    seen = {}
    monkeypatch.setattr(service, "inspect_design", lambda design, **kwargs: seen.update(kwargs) or {"benches": []})
    lab.inspect_lab(store, NAME)
    assert seen == {"diagnostic_spec": None, "diagnostic_suite_digest": None}
    assert not store.diagnostic_suites_dir(NAME).exists()


def test_inspect_lab_lists_the_saved_companion_suite_with_both_purposes(tmp_path):
    from tracecad.sim import diagnostic_suite

    store = general_store(tmp_path)
    release_ids = {bench["id"] for bench in lab.inspect_lab(store, NAME)["benches"]}
    bench = {"id": "wide", "analysis": "op", "sources": [{"id": "supply", "kind": "dc", "net": "VIN24", "value": 24}],
             "probes": [{"id": "output", "kind": "voltage", "net": "OUT5"}]}
    saved = diagnostic_suite.apply(store, NAME, store.revision, {"testbenches": [bench], "requirements": {}})
    report = lab.inspect_lab(store, NAME)
    assert report["diagnostic_suite"]["digest"] == saved["digest"]
    purposes = {item["id"]: item["purpose"] for item in report["benches"]}
    assert {purposes[item] for item in release_ids} == {"release"}
    assert purposes["wide"] == "diagnostic"


def test_a_release_bench_is_wanted_before_a_companion_bench_of_the_same_id():
    release = {"testbenches": [{"id": "dc", "analysis": "op"}]}
    diagnostic = {"testbenches": [{"id": "dc", "analysis": "digital"}, {"id": "logic", "analysis": "digital"}]}
    assert lab._analysis_of(release, {}, diagnostic) == "op"
    assert lab._analysis_of({"testbenches": []}, {}, diagnostic) == "digital"
    assert lab._analysis_of({"testbenches": []}, {"bench": "logic"}, diagnostic) == "digital"


def test_an_order_runs_the_companion_suite_it_was_queued_with(tmp_path, monkeypatch):
    from tracecad.sim import diagnostic_suite

    store = general_store(tmp_path)
    queued = companion("a" * 64)
    monkeypatch.setattr(diagnostic_suite, "current", lambda *_: queued)
    monkeypatch.setattr(lab, "_can_have_fields", lambda *_: False)
    order = lab.order(store, NAME, lab.Run(revision=store.revision, settings={"bench": "logic"}))
    assert order.is_digital
    monkeypatch.setattr(diagnostic_suite, "current", lambda *_: companion("b" * 64))  # Edited while it waits.
    seen = {}
    monkeypatch.setattr(lab, "_analyze", lambda *args, **kwargs: seen.update(kwargs) or {"status": "simulated"})
    order.work(None)
    assert seen == {"diagnostic_spec": queued["spec"], "diagnostic_suite_digest": "a" * 64}
