"""Firmware runs as Lab runs: over HTTP, through agents' tools and on the command line."""

import asyncio
import base64
import json
import sqlite3
import sys
import threading
from pathlib import Path

import pytest
from firmware_lab_fakes import LONG, NAME, SECOND, local_project, pin_events
from lab_run_fakes import until
from mcp.server.fastmcp.exceptions import ToolError

from tracecad import cli, lab_runs
from tracecad.firmware import owners, presence, runs
from tracecad.firmware.ledger import Reader
from tracecad.firmware.live import session_check
from tracecad.firmware.models import LONGEST_NS
from tracecad.firmware.service import Lab
from tracecad.lab_runs import answers
from tracecad.mcp_server import create_server

UNKNOWN = "9" * 32


@pytest.fixture
def project(tmp_path):
    return local_project(tmp_path)


# Texts

def table(key: str) -> list:
    return json.loads((Path(__file__).parent / "lab_run_texts.json").read_text())[key]


@pytest.mark.parametrize(("value", "end", "text"), table("chip_time"))
def test_a_chip_time_is_always_in_seconds(value, end, text):
    assert str(runs.ChipTime(value, end)) == text


@pytest.mark.parametrize(("end", "text"), table("firmware_ended"))
def test_what_an_ended_run_says(end, text):
    reached = end.pop("reached", None)
    assert runs.ended_text(runs.End(**{"kind": "start", "has_begun": True, "seconds": 132.4, "max_seconds": 600, **end},
                                    reached=reached and runs.ChipTime(*reached))) == text


@pytest.mark.parametrize(("run", "text"), table("firmware_waiting"))
def test_what_a_waiting_run_says(run, text):
    assert runs.waiting_text({"mine": True, "started": None, "ahead": 0, **run}) == text


def test_every_ending_has_a_text_and_a_state():
    for code in runs.STATES:
        if code == runs.DONE:
            continue
        for kind in ("start", "live", "qualification", "experiment"):
            for has_begun in (True, False):
                assert runs.ended_text(runs.End(code, kind, has_begun, 10.0, runs.ChipTime(1, 10), 600.0)).endswith(".")


ERROR_TEXT = "The emulator stopped with an error. Start it again to retry."


def late_text(clock: str) -> str:
    return (f"It stopped after {clock}. A qualification run may take 2 minutes: start it again when less is running, "
            "or use less chip time.")


@pytest.mark.parametrize(("kind", "seconds", "detail", "text"), [
    ("qualification", 122, "worker execution failed", late_text("2:02")),
    ("qualification", 120, "worker execution failed", late_text("2:00")),
    ("qualification", 3 + 119, "worker execution failed", late_text("2:02")),  # Prepared for 3 s, and failed by itself.
    ("qualification", 119, "worker execution failed", ERROR_TEXT),
    ("qualification", 20, "worker execution failed", ERROR_TEXT),
    ("qualification", 122, "worker evaluation failed", ERROR_TEXT),
    ("qualification", 9000, "worker stopped before the run ended", ERROR_TEXT),  # As older versions left it.
    ("start", 122, "worker execution failed", ERROR_TEXT)])
@pytest.mark.parametrize("is_of_an_older_version", (False, True))
def test_a_qualification_that_failed_late_says_when_and_how_long_it_may_take(project, kind, seconds, detail, text, is_of_an_older_version):
    """Its record does not tell a timeout from another failure at that time, so the sentence claims neither."""
    ledger = project.ledger
    if kind == "start":
        run = project.post("start", end_ns=1200 * SECOND)["id"]
    else:
        run = ledger.enqueue(project.revision, "b" * 64, "U1", "functional", kind, "local",
                             work={"member": None, "source": "page", "max_seconds": None})["id"]
    ledger.claim("local", run)
    checks = [{"status": "error", "detail": detail}]
    ledger.finish(run, "error", checks, "")
    with sqlite3.connect(ledger.path) as db:
        db.execute("UPDATE runs SET claimed=1000, finished=1000+? WHERE id=?", (seconds, run))
        if is_of_an_older_version:
            db.execute("DELETE FROM work WHERE run_id=?", (run,))
    row = runs.found(project.store, NAME, runs.PREFIX + run)
    assert bool(row["firmware"]["work"]) != is_of_an_older_version
    assert runs.described(row, mine=True)["reason"] == {"code": "CRASHED", "text": text}
    assert (row["state"], ledger.get(run)["status"], ledger.get(run)["checks"]) == ("failed", "error", checks)


# What a run says of itself

def test_a_recording_from_its_start_to_its_end(project):
    run = project.post("start", end_ns=1200 * SECOND)["id"]
    seen = project.seen(run)
    assert seen["id"] == f"fw-{run}"
    assert (seen["state"], seen["waits_for"], seen["started"], seen["progress"], seen["reached"]) == ("waiting", None, None, None, None)
    assert (seen["source"], seen["mine"], seen["max_seconds"], seen["own_limit"]) == ("page", True, 600.0, False)
    assert seen["firmware"] == {"run": run, "ref": "U1", "kind": "start", "scenario": "power-on", "end_ns": 1200 * SECOND,
                                "status": "queued", "events": 0}
    project.ledger.exchange(run, state="waiting", waits_for="emulator", ahead=2)
    seen = project.seen(run)
    assert (seen["waits_for"], seen["ahead"]) == ("emulator", 2), "once a worker has looked at it"
    project.work(run, events=pin_events(5))
    seen = project.seen(run)
    assert (seen["state"], seen["waits_for"], seen["seconds"], seen["needs_seconds"]) == ("running", None, 132.4, 386)
    assert seen["reached"] == {"axis": "s", "value": 412.0, "end": 1200.0} and seen["progress"] == pytest.approx(412 / 1200)
    assert seen["firmware"]["events"] == 5
    project.ledger.exchange(run, state="waiting", waits_for="turn", ahead=1)
    seen = project.seen(run)
    assert (seen["state"], seen["waits_for"], seen["ahead"]) == ("waiting", "turn", 1) and seen["started"]
    project.ledger.exchange(run, state="running", waits_for=None, ahead=0, reached_ns=1200 * SECOND)
    assert project.seen(run)["progress"] == 1, "it is being checked"
    project.end(run)
    seen = project.seen(run)
    assert (seen["state"], seen["reason"]) == ("done", None) and seen["ended"]
    assert project.listed() == [], "a run that ended by itself has its place among the records"


@pytest.mark.parametrize(("code", "state"), [("LIMIT", "limit"), ("STORAGE", "memory"), ("UNATTENDED", "stopped")])
def test_a_run_that_ended_early_stays_in_the_list_with_its_reason(project, code, state):
    run = project.post("start", end_ns=1200 * SECOND)["id"]
    project.work(run, seconds=600)
    project.end(run, code)
    [seen] = project.listed()
    assert (seen["state"], seen["reason"]["code"]) == (state, code)
    for answer in ("capabilities", "history"):
        endings = project.client.get(f"{project.firmware}/{answer}").json()["endings"]
        assert endings == ({run: code} if answer == "capabilities" else {})


def test_a_live_view_never_shows_the_end_of_its_axis(project):
    run = project.post("live")["id"]
    assert project.ledger.get(run)["scenario"]["end_ns"] == LONGEST_NS
    project.work(run, seconds=252, reached_s=252)
    seen = project.seen(run)
    assert (seen["progress"], seen["needs_seconds"], seen["reached"]) == (None, None, {"axis": "s", "value": 252.0, "end": None})
    project.ledger.exchange(run, seconds=600)
    project.end(run, "LIMIT")
    assert project.seen(run)["reason"]["text"] == "Switched off after 10:00 by the time limit. Its record is kept."


def test_a_qualification_has_no_limit_and_no_progress(project):
    run = project.post("run", scenario_id="functional")["id"]
    project.ledger.claim("local", run)
    project.ledger.exchange(run, reached_ns=3 * SECOND, seconds=99.0)
    seen = project.seen(run)
    assert (seen["state"], seen["max_seconds"], seen["progress"], seen["reached"], seen["needs_seconds"]) == ("running", None, None, None, None)
    assert 0 <= seen["seconds"] < 5, "the clock on the wall"


def test_a_run_of_an_older_version_is_followed_too(project):
    run = project.post("start")["id"]
    with project.ledger._db() as db:
        db.execute("DELETE FROM work")
    seen = project.seen(run)
    assert (seen["state"], seen["max_seconds"], seen["source"]) == ("waiting", None, "page")
    assert project.client.get(f"{project.firmware}/runs/{run}").json()["work"] is None


@pytest.mark.parametrize(("detail", "elapsed_ms", "state", "code", "text"), [
    ("stopped", 12_400, "stopped", "STOPPED", "Switched off after 0:12."),
    ("stopped", None, "stopped", "STOPPED", "Switched off before it started."),
    ("unattended", 31_000, "stopped", "UNATTENDED", runs.UNATTENDED),
    ("limit", 60_000, "limit", "LIMIT", "Switched off after 1:00 by the time limit. Its record is kept."),
    ("pin-limit", 5_000, "memory", "OUTPUT", "Switched off: the firmware did more than the Lab can record."),
    ("output-limit", 5_000, "memory", "OUTPUT", "Switched off: the firmware printed more than 1 MiB."),
])
def test_a_live_view_of_an_older_version_says_how_it_ended(project, main, detail, elapsed_ms, state, code, text):
    run, checks = project.post("live")["id"], [session_check(detail, elapsed_ms)]
    project.ledger.claim("local", run)
    project.ledger.finish(run, "unknown", checks, "emulator:test")
    with project.ledger._db() as db:
        db.execute("DELETE FROM work")
        before = tuple(db.execute("SELECT * FROM runs").fetchone())
    seen = project.seen(run)
    assert (seen["state"], seen["reason"]) == (state, {"code": code, "text": text})
    if elapsed_ms is not None:
        assert seen["seconds"] == elapsed_ms / 1000
    exit_code, _, errors = main("firmware", NAME, "status", run)
    assert exit_code == 1 and text in errors
    answer = call(create_server(project.store), "lab_run_status", run_id=f"fw-{run}")
    assert (answer["run"]["state"], answer["answer"]["checks"]) == (state, checks)
    with project.ledger._db() as db:
        assert tuple(db.execute("SELECT * FROM runs").fetchone()) == before


def test_an_unknown_check_of_an_older_recording_is_no_early_end(project):
    run = project.post("start")["id"]
    project.ledger.claim("local", run)
    project.ledger.finish(run, "unknown", [session_check("stopped", 5)], "emulator:test")
    with project.ledger._db() as db:
        db.execute("DELETE FROM work")
    assert (project.seen(run)["state"], project.seen(run)["reason"]) == ("done", None)


def test_a_circuit_run_with_the_same_digits_stays_apart(project):
    run = project.post("start")["id"]
    assert project.client.get(f"{project.lab}/runs/{run}").status_code == 404
    listing = project.client.get(f"{project.lab}/runs").json()
    assert listing["runs"] == [] and [entry["id"] for entry in listing["firmware"]] == [f"fw-{run}"]
    for wrong in (f"fw-{UNKNOWN}", "fw-", f"fw-{run}0", f"FW-{run}", f"fw-fw-{run}"):
        assert project.client.get(f"{project.lab}/runs/{wrong}").status_code == 404
        assert project.client.post(f"{project.lab}/runs/{wrong}/stop").status_code == 404
        assert project.client.post(f"{project.lab}/limit", json={"max_seconds": 900, "run": wrong}).status_code == 404
    assert lab_runs.limit(project.store, NAME) == 600.0


def test_a_project_without_firmware_gets_an_empty_list_and_no_ledger(tmp_path):
    from lab_run_fakes import saved_project

    store = saved_project(tmp_path)
    listing = answers.listing(store, "led-circuit", with_private=False)
    assert (listing["firmware"], listing["places"]) == ([], 0)
    lab_runs.set_limit(store, "led-circuit", 900)
    assert not list(Path(store.root).rglob("ledger.sqlite3"))


def test_the_list_says_how_many_emulators_there_are(project):
    lease = presence.Lease(project.store.root, "local", places=3)
    lease.hold()
    assert project.client.get(f"{project.lab}/runs").json()["places"] == 3
    lease.release()
    assert project.client.get(f"{project.lab}/runs").json()["places"] == 0


# Start

def test_the_chip_time_is_chosen_per_run(project):
    assert project.post("start")["scenario"]["end_ns"] == 10 * SECOND
    assert project.post("start", end_ns=LONGEST_NS)["scenario"]["end_ns"] == LONGEST_NS
    for wrong in (0, -1, LONGEST_NS + 1, 1.5, "10", True, None):
        assert project.ask("start", end_ns=wrong).status_code == 400
    assert project.ask("live", end_ns=SECOND).status_code == 400


def test_a_long_scenario_runs_as_an_experiment_only(project):
    response = project.ask("run", scenario_id="long-soak")
    assert response.status_code == 400
    assert response.json() == {"code": "too-long-to-qualify",
                               "detail": "Qualification runs last at most 60 s of chip time. Run this scenario as an experiment."}
    first = project.post("run", scenario_id="long-soak", kind="experiment")
    assert first["scenario"]["end_ns"] == LONG["end_ns"] and first["kind"] == "experiment" and "injectable" in first
    again = project.post("run", scenario_id="long-soak", kind="experiment", source_run=first["id"])
    assert (again["digest"], again["image"]) == (first["digest"], first["image"])
    assert project.ask("run", scenario_id="functional", source_run=first["id"]).status_code == 400, "evidence repeats nothing"


def test_a_recording_and_a_live_view_go_side_by_side(project):
    project.post("start")
    project.post("live")
    project.post("start")
    assert project.ask("live").json()["code"] == "already-on"


def test_the_limits_of_a_device_are_named(project):
    project.client.post(f"{project.lab}/limit", json={"max_seconds": 1800})
    limits = project.client.get(f"{project.firmware}/capabilities").json()["limits"]
    assert limits == {"start_ns": 10 * SECOND, "longest_ns": LONGEST_NS, "qualification_ns": 60 * SECOND, "live_seconds": 1800.0,
                      "serial_bytes": 65536}


# More time

def test_more_time_for_all_runs_or_for_one(project):
    first, second = (project.post("start", end_ns=1200 * SECOND)["id"] for _ in range(2))
    evidence = project.post("run", scenario_id="functional")["id"]

    def limits():
        return [project.seen(run)["max_seconds"] for run in (first, second, evidence)]

    def ask(**body):
        response = project.client.post(f"{project.lab}/limit", json=body)
        assert response.status_code == 200, response.text
        return response.json()["max_seconds"]

    assert limits() == [600.0, 600.0, None]
    assert ask(max_seconds=1200) == 1200.0 and limits() == [1200.0, 1200.0, None]
    assert ask(max_seconds=300) == 300.0 and limits() == [1200.0, 1200.0, None], "what runs now never gets less"
    assert ask(max_seconds=900, run=f"fw-{first}") == 900.0 and limits() == [1200.0, 1200.0, None]
    assert ask(max_seconds=1800, run=f"fw-{first}", raise_only=True) == 1800.0 and limits() == [1800.0, 1800.0, None]
    assert project.seen(project.post("start")["id"])["max_seconds"] == 1800.0


def test_raised_and_lowered_between_two_looks_of_the_worker_keeps_the_raise(project):
    run = project.post("start", end_ns=1200 * SECOND)["id"]
    project.work(run, seconds=601)
    for seconds in (1800, 60):
        project.client.post(f"{project.lab}/limit", json={"max_seconds": seconds})
    assert project.ledger.settle(run, "LIMIT", 601.0) is None, "the run goes on"
    assert project.seen(run)["state"] == "running" and lab_runs.limit(project.store, NAME) == 60.0


def test_a_limit_raised_while_a_run_is_being_started_counts_for_it(project, monkeypatch):
    """Between the look at the number of the project and the row of the run somebody raises it."""
    limit = lab_runs.limit

    def raised_after_the_look(store, name):
        seconds = limit(store, name)
        monkeypatch.setattr(lab_runs, "limit", limit)
        lab_runs.set_limit(store, name, 1800)
        return seconds

    monkeypatch.setattr(lab_runs, "limit", raised_after_the_look)
    assert project.seen(project.post("start")["id"])["max_seconds"] == 1800.0


# Stop

@pytest.mark.parametrize("operation", [("start", {}), ("live", {}), ("run", {"scenario_id": "functional"}),
                                       ("run", {"scenario_id": "long-soak", "kind": "experiment"})])
@pytest.mark.parametrize("through", ["lab", "firmware"])
def test_every_kind_of_run_can_be_stopped_before_it_started(project, operation, through):
    path, body = operation
    run = project.post(path, **body)["id"]
    if through == "lab":
        assert project.client.post(f"{project.lab}/runs/fw-{run}/stop").json()["run"]["state"] == "stopped"
    else:
        assert project.client.post(f"{project.firmware}/stop", json={"run_id": run}).json() == {"stopping": False}
    seen = project.seen(run)
    assert (seen["state"], seen["reason"]["code"]) == ("stopped", "STOPPED")
    assert seen["reason"]["text"] == ("Switched off before it started." if path == "live" else "Stopped before it started.")
    assert project.client.post(f"{project.firmware}/stop", json={"run_id": run}).json() == {"stopping": False}, "a second Stop is no error"


def test_the_worker_ends_a_run_that_works(project, monkeypatch):
    monkeypatch.setattr(answers, "STOP_WAIT_SECONDS", 5)
    run = project.post("start", end_ns=1200 * SECOND)["id"]
    project.work(run)

    def worker():
        until(lambda: project.ledger.exchange(run)["stop_by"])
        project.end(run, "STOPPED")

    thread = threading.Thread(target=worker)
    thread.start()
    stopped = project.client.post(f"{project.lab}/runs/fw-{run}/stop").json()["run"]
    thread.join()
    assert stopped["state"] == "stopped"
    assert stopped["reason"]["text"] == ("Stopped at 412 of 1200 s of chip time, after 2:12. What it recorded until then is kept. "
                                         "It is not a complete run.")


def test_a_live_view_that_works_is_stopping(project):
    run = project.post("live")["id"]
    project.ledger.claim("local", run)
    assert project.client.post(f"{project.firmware}/stop", json={"run_id": run}).json() == {"stopping": True}
    assert project.client.get(f"{project.firmware}/runs/{run}/live").json()["phase"] == "stopping"


# The record

def test_a_long_record_is_read_in_pages_while_it_grows(project):
    run = project.post("start", end_ns=1200 * SECOND)["id"]
    events = pin_events(5000)
    project.work(run, events=events, serial=b"0123456789" * 30_000)
    base = f"{project.firmware}/runs/{run}"

    def get(path):
        response = project.client.get(f"{base}/{path}")
        assert response.status_code == 200, response.text
        return response.json()

    page = get(f"trace?from_ns={100 * SECOND}&limit=2")
    assert page["events"] == events[2499:2501] and page["state"] == events[2496:2497] + events[2498:2499]
    assert get(f"trace?after={page['next']}&limit=2")["events"] == events[2501:2503]
    assert "state" not in get("trace")
    marks = get(f"marks?from_ns=0&to_ns={200 * SECOND}")
    assert marks["events"] == 5000 and [mark["seq"] for mark in marks["marks"]] == [4096]
    assert get("serial")["truncated"] and get("serial")["bytes"] == 300_000
    part = get("serial?after=299990&limit=262144")
    assert (base64.b64decode(part["data"]), part["next"], part["more"], part["bytes"]) == (b"0123456789", 300_000, False, 300_000)
    for wrong in ("trace?from_ns=-1", f"trace?from_ns={LONGEST_NS + 1}", "marks?from_ns=x", "marks?from_ns=5&to_ns=4", "serial?after=0&limit=0",
                  "serial?after=0&limit=262145", "serial?after=300001", f"serial?after={LONGEST_NS}", f"serial?after={2**63 - 1}",
                  f"trace?after={2**63 - 1}"):
        assert project.client.get(f"{base}/{wrong}").status_code == 400, wrong


# Agents

def call(server, tool, **arguments):
    result = asyncio.run(server.call_tool(tool, {"name": NAME, **arguments}))
    return result[1] if isinstance(result, tuple) else json.loads(result[0].text)


@pytest.mark.parametrize("hosted", [False, True])
def test_an_agent_records_follows_and_reads(project, monkeypatch, hosted):
    monkeypatch.setattr(presence, "available", lambda *_: True)
    project.origin = "hosted" if hosted else "local"
    server = create_server(project.store, hosted=hosted)
    started = call(server, "firmware_record", expected=project.revision, ref="U1", end_ns=1200 * SECOND)
    run, followed = started["id"], f"fw-{started['id']}"
    assert followed in started["next_step"] and "lab_limit gives it more time" in started["next_step"]
    assert [entry["id"] for entry in call(server, "lab_run_status")["firmware"]] == [followed]
    text = "Tür zu\n".encode() * 3
    project.work(run, events=pin_events(5), serial=text)
    seen = call(server, "lab_run_status", run_id=followed, wait_s=0)
    assert (seen["run"]["state"], seen["run"]["source"]) == ("running", "agent") and "next_step" in seen
    assert call(server, "lab_limit", max_seconds=1800, run_id=followed) == {"max_seconds": 1800.0}
    assert call(server, "firmware_status", run_id=followed)["work"]["max_seconds"] == 1800.0
    assert call(server, "firmware_trace", run_id=run, from_ns=100_000_000)["events"] == pin_events(5)[2:]
    assert printed(server, followed, 4)[0] == text.decode()
    project.end(run)
    done = call(server, "lab_run_status", run_id=followed, wait_s=0)
    assert done["run"]["state"] == "done" and done["answer"]["events"] == 5 and run in done["answer"]["next_step"]


@pytest.mark.parametrize(("kind", "has_limit"), [("qualification", False), ("experiment", True)])
def test_an_agent_is_told_of_more_time_only_where_there_is_a_limit(project, kind, has_limit):
    started = call(create_server(project.store), "firmware_run", expected=project.revision, ref="U1", scenario_id="functional", kind=kind)
    assert ("lab_limit" in started["next_step"]) == has_limit == (project.seen(started["id"])["max_seconds"] is not None)
    assert f"fw-{started['id']}" in started["next_step"] and "lab_run_stop ends it" in started["next_step"]


def printed(server, run: str, limit: int, after: int = 0) -> tuple[str, int]:
    """Everything from there on, as an agent reads it, and where to go on."""
    text = ""
    while True:
        page = call(server, "firmware_serial", run_id=run, after=after, limit=limit)
        assert page["next"] > after or not page["more"]
        text, after = text + page["text"], page["next"]
        if not page["more"]:
            return text, after


@pytest.mark.parametrize("limit", [4, 5, 7, 65536])
def test_no_character_is_lost_in_small_pages_or_at_the_growing_end(project, limit):
    server, text = create_server(project.store), "a🙂é€🙂\n"
    data = text.encode()
    run = project.post("start")["id"]
    project.work(run)
    read, after = "", 0
    for byte in data:
        project.ledger.record(run, [], bytes([byte]))
        piece, after = printed(server, run, limit, after)
        read += piece
    assert (read, after) == (text, len(data))
    project.ledger.record(run, [], "🙂".encode()[:3])
    assert printed(server, run, limit, after) == ("", after), "its last byte may still come"
    project.end(run)
    assert printed(server, run, limit, after) == ("\N{REPLACEMENT CHARACTER}", after + 3)
    assert printed(server, run, limit) == (text + "\N{REPLACEMENT CHARACTER}", after + 3)


def test_an_end_between_two_reads_loses_no_character(project, monkeypatch):
    """The run is open when an agent asks, and prints the rest of a character and ends before the page is read."""
    server, run = create_server(project.store), project.post("start")["id"]
    project.work(run, serial="🙂".encode()[:2])
    is_open = Lab.is_open

    def ends_right_after(lab, name, run_id):
        was_open = is_open(lab, name, run_id)
        if was_open:
            project.ledger.record(run, [], "🙂".encode()[2:3])
            project.end(run)
        return was_open

    monkeypatch.setattr(Lab, "is_open", ends_right_after)
    assert call(server, "firmware_serial", run_id=run, after=0)["next"] == 0
    assert call(server, "firmware_serial", run_id=run, after=0)["next"] == 3


@pytest.mark.parametrize(("tool", "argument", "least", "most"), [
    ("firmware_record", "end_ns", 1, LONGEST_NS), ("firmware_trace", "after", 0, LONGEST_NS), ("firmware_trace", "limit", 1, 512),
    ("firmware_trace", "from_ns", 0, LONGEST_NS), ("firmware_serial", "after", 0, LONGEST_NS), ("firmware_serial", "limit", 4, 262144)])
def test_whole_numbers_of_agents_are_as_strict_as_those_of_the_page(project, tool, argument, least, most):
    server, run = create_server(project.store), project.post("start")["id"]
    others = {"expected": project.revision, "ref": "U1"} if tool == "firmware_record" else {"run_id": run}
    for wrong in (True, False, least - 1, most + 1, 2**63 - 1, 10.0, 4.5, "10"):
        with pytest.raises(ToolError, match=argument):
            call(server, tool, **others, **{argument: wrong})
    assert len(project.listed()) == 1
    for right in (least, most):
        if argument != "after" or right == least:
            call(server, tool, **others, **{argument: right})


@pytest.mark.parametrize("prefix", ["", "fw-"])
def test_an_agent_repeats_a_run_by_either_id(project, prefix):
    server = create_server(project.store)
    asked = {"expected": project.revision, "ref": "U1", "kind": "experiment"}
    first = call(server, "firmware_run", scenario_id="functional", **asked)["id"]
    again = call(server, "firmware_run", scenario_id="functional", source_run=prefix + first, **asked)["id"]
    assert again != first and len(project.listed()) == 2
    with pytest.raises(ToolError, match="run not found"):
        call(server, "firmware_run", scenario_id="functional", source_run=prefix + UNKNOWN, **asked)
    with pytest.raises(ToolError, match="run not found"):
        call(server, "firmware_run", scenario_id="functional", source_run="", **asked)


def test_an_agent_whose_run_met_the_limit_is_told_what_to_do(project):
    server = create_server(project.store)
    run = call(server, "firmware_record", expected=project.revision, ref="U1", end_ns=1200 * SECOND)["id"]
    project.work(run, seconds=600)
    project.end(run, "LIMIT")
    seen = call(server, "lab_run_status", run_id=f"fw-{run}")
    assert seen["run"]["reason"]["text"].endswith("Raise the limit with lab_limit(max_seconds=2700), then start it again.")
    assert "answer" in seen, "its record is there to read"


def test_an_agent_stops_a_firmware_run(project):
    server = create_server(project.store)
    run = call(server, "firmware_run", expected=project.revision, ref="U1", scenario_id="long-soak", kind="experiment")["id"]
    assert call(server, "lab_run_stop", run_id=f"fw-{run}")["run"]["state"] == "stopped"


# The command line

@pytest.fixture
def main(project, monkeypatch, capsysbinary):
    monkeypatch.setenv("TRACE_HOME", str(project.store.root))
    monkeypatch.setattr("tracecad.firmware.command.LOOK_SECONDS", 0.05)

    def run(*arguments) -> tuple[int, bytes, str]:
        monkeypatch.setattr(sys, "argv", ["tracecad", *arguments])
        code = 0
        try:
            cli.main()
        except SystemExit as end:
            code = end.code
        output, errors = capsysbinary.readouterr()
        return code, output, errors.decode()

    return run


def in_background(step) -> threading.Thread:
    thread = threading.Thread(target=step)
    thread.start()
    return thread


def only_run(project) -> str:
    return until(lambda: (project.listed() or [None])[0])["firmware"]["run"]


def test_the_command_line_records_and_reads(project, main):
    def worker():
        run = only_run(project)
        project.work(run, events=pin_events(600), serial=b"ready \xff\n" * 40_000)
        project.end(run)

    thread = in_background(worker)
    code, output, errors = main("firmware", NAME, "record", "U1", "--chip-seconds", "0.5")
    thread.join()
    run = json.loads(output)["run"]
    assert (code, run["state"], run["source"], run["firmware"]["end_ns"]) == (0, "done", "cli", SECOND // 2)
    assert f"Started {run['id']}" in errors and "No firmware worker" in errors
    code, output, _ = main("firmware", NAME, "trace", run["id"])
    assert code == 0 and [json.loads(line) for line in output.splitlines()] == pin_events(600)
    _, output, _ = main("firmware", NAME, "trace", run["id"], "--from", "20")
    assert [json.loads(line) for line in output.splitlines()] == pin_events(600)[499:]
    assert main("firmware", NAME, "serial", run["id"])[:2] == (0, b"ready \xff\n" * 40_000)


def test_the_command_line_starts_what_the_worker_of_the_store_takes(project, main, monkeypatch):
    """A server's worker that does not answer for a moment changes nothing about whose store this is."""
    monkeypatch.setattr("tracecad.firmware.command._follow", lambda *_: 0)
    assert main("firmware", NAME, "record", "U1")[0] == 0
    owners.expect_lists(project.store.root)
    code, output, errors = main("firmware", NAME, "record", "U1")
    assert (code, output) == (2, b"") and "does not answer. Nothing was started." in errors
    assert len(project.listed()) == 1
    lease = presence.Lease(project.store.root, "hosted")
    lease.hold()
    try:
        assert main("firmware", NAME, "record", "U1")[0] == 0
    finally:
        lease.release()
    assert {project.ledger.get(run["firmware"]["run"])["origin"] for run in project.listed()} == {"local", "hosted"}


def test_the_command_line_follows_raises_and_stops(project, main):
    run = project.post("start", end_ns=1200 * SECOND)["id"]
    project.work(run)
    assert json.loads(main("lab", NAME, "--runs")[1])["firmware"][0]["id"] == f"fw-{run}"
    assert main("lab", NAME, "--limit", "1800")[0] == 0 and project.seen(run)["max_seconds"] == 1800.0
    code, output, _ = main("firmware", NAME, "status", f"fw-{run}")
    assert (code, json.loads(output)["run"]["state"]) == (0, "running")

    def worker():
        until(lambda: project.ledger.exchange(run)["stop_by"])
        project.end(run, "STOPPED")

    thread = in_background(worker)
    assert main("lab", NAME, "--stop", f"fw-{run}")[0] == 0
    thread.join()
    code, output, errors = main("firmware", NAME, "status", run, "--wait")
    assert (code, json.loads(output)["run"]["state"]) == (1, "stopped") and errors.startswith("Stopped at 412 of 1200 s")


@pytest.mark.parametrize(("status", "code"), [("pass", 0), ("fail", 1)])
def test_the_command_line_says_whether_a_qualification_passed(project, main, status, code):
    def worker():
        run = only_run(project)
        project.ledger.claim("local", run)
        project.ledger.finish(run, status, [], "emulator:test")

    thread = in_background(worker)
    assert main("firmware", NAME, "run", "U1", "functional")[0] == code
    thread.join()


def test_leaving_the_command_line_leaves_the_run(project, main, monkeypatch):
    def leave(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr("tracecad.firmware.command.time.sleep", leave)
    code, _, errors = main("firmware", NAME, "record", "U1")
    [run] = project.listed()
    assert (code, run["state"]) == (130, "waiting") and f"status {run['id']} --wait" in errors


@pytest.mark.parametrize("arguments", [("record", "U1", "--chip-seconds", "0"), ("record", "U1", "--chip-seconds", "nan"),
                                       ("record", "U1", "--chip-seconds", "1e9"), ("record", "U1", "--chip-seconds", "1e300"),
                                       ("record", "U1", "--chip-seconds", "inf"), ("record", "U9"), ("run", "U1", "long-soak"),
                                       ("status", f"fw-{UNKNOWN}"), ("trace", UNKNOWN), ("serial", "x"), ("trace", UNKNOWN, "--from", "-1"),
                                       ("trace", UNKNOWN, "--from", "1e300")])
def test_the_command_line_names_what_is_wrong(project, main, arguments):
    code, output, errors = main("firmware", NAME, *arguments)
    assert (code, output) == (2, b"")
    options = [argument for argument in arguments if argument.startswith("--")]
    assert all(f"{option}: must be between" in errors for option in options)
    assert project.listed() == []


def test_the_worker_does_not_load_the_server(tmp_path):
    """The worker reads images through the service and names dropped inputs. It needs no accounts and no web server for that."""
    import subprocess

    script = "import sys, tracecad.firmware.service, tracecad.firmware.runs; print({'fastapi', 'psycopg'} & set(sys.modules))"
    assert subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True).stdout == "set()\n"


def test_reading_a_run_needs_no_writer(project):
    run = project.post("start")["id"]
    ledger = project.ledger
    with ledger._db():
        assert Reader(ledger.root).followed(run)["id"] == run
        assert project.listed()[0]["id"] == f"fw-{run}"
