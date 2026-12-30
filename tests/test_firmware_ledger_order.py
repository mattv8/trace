"""What people and agents hear of a recording whose events are not in the order of time, and of an input that comes too late."""

import json
import sys

import anyio
import pytest
from firmware_lab_fakes import NAME, SECOND, local_project

from tracecad import cli
from tracecad.firmware.ledger import NOT_IN_ORDER, Capacity
from tracecad.firmware.service import Lab
from tracecad.mcp_server import create_server

EVENTS = [{"at_ns": 6 * SECOND, "kind": "gpio", "gpio": 32, "level": 1},
          {"at_ns": 4 * SECOND, "kind": "input", "gpio": 33, "level": 0}]


@pytest.fixture
def project(tmp_path):
    return local_project(tmp_path)


@pytest.fixture
def qualification(project):
    run_id = project.ledger.enqueue(project.revision, "b" * 64, "U1", "functional", "qualification", "local")["id"]
    project.ledger.claim("local", run_id)
    project.ledger.append(run_id, EVENTS)
    project.ledger.finish(run_id, "pass", [], "engine")
    return run_id


def test_the_page_and_agents_are_told_how_to_read_it(project, qualification):
    for path in (f"trace?from_ns={5 * SECOND}", "marks"):
        response = project.client.get(f"{project.firmware}/runs/{qualification}/{path}")
        assert response.status_code == 400
        assert response.json() == {"detail": NOT_IN_ORDER, "code": "not-in-order"}
    with pytest.raises(Exception, match="from the start with") as refused:
        anyio.run(create_server(project.store).call_tool, "firmware_trace",
                  {"name": NAME, "run_id": qualification, "from_ns": 5 * SECOND})
    assert NOT_IN_ORDER in str(refused.value)


def test_the_command_line_reads_it_from_the_start(project, qualification, monkeypatch, capsys):
    monkeypatch.setenv("TRACE_HOME", str(project.store.root))

    def trace(*more):
        monkeypatch.setattr(sys, "argv", ["tracecad", "firmware", NAME, "trace", qualification, *more])
        try:
            cli.main()
        except SystemExit as end:
            return end.code, capsys.readouterr()
        return 0, capsys.readouterr()

    code, shown = trace()
    assert not code and [json.loads(line) for line in shown.out.splitlines()] == EVENTS
    code, shown = trace("--from", "5")
    assert code and shown.out == "" and NOT_IN_ORDER in shown.err


def test_a_qualification_in_the_order_of_time_is_read_from_any_time(project):
    run_id = project.ledger.enqueue(project.revision, "b" * 64, "U1", "functional", "qualification", "local")["id"]
    project.ledger.claim("local", run_id)
    in_order = EVENTS[::-1]
    project.ledger.record(run_id, in_order, b"", capacity=Capacity(10, 1000))
    project.ledger.finish(run_id, "pass", [], "engine")
    assert project.ledger.seek(run_id, from_ns=5 * SECOND) == {
        "state": in_order[:1], "events": in_order[1:], "next": 2, "more": False}
    assert project.ledger.marks(run_id, 0, 5 * SECOND) == {"marks": [], "events": 1}
    for path in (f"trace?from_ns={5 * SECOND}", "marks"):
        assert project.client.get(f"{project.firmware}/runs/{run_id}/{path}").status_code == 200


def test_a_recording_without_a_pin_in_it_is_in_order(project):
    project.post("scenario", scenario={"id": "free", "end_ns": 6 * SECOND, "checks": [{"kind": "serial", "contains": "READY"}]})
    run_id = project.post("run", kind="experiment", scenario_id="free")["id"]
    project.ledger.claim("local", run_id)
    note = {"at_ns": 3, "kind": "uart", "detail": "1 bytes (untimed)"}
    project.ledger.record(run_id, [note], b"x")
    assert project.ledger.seek(run_id, from_ns=2)["events"] == [note]


def test_an_input_during_the_checks_is_refused_like_one_after_the_end(project):
    ledger, answers = project.ledger, []

    def drive(run_id):
        return project.client.post(f"{project.firmware}/inject", json={
            "expected": project.revision, "run_id": run_id, "gpio": 32, "level": 1})

    project.post("scenario", scenario={"id": "free", "end_ns": 6 * SECOND, "checks": [{"kind": "serial", "contains": "READY"}]})
    for close in (ledger.end_inputs, lambda run_id: ledger.finish(run_id, "pass", [], "engine")):
        run_id = project.post("run", kind="experiment", scenario_id="free")["id"]
        project.work(run_id)
        assert drive(run_id).json() == {"queued": True}
        close(run_id)
        with pytest.raises(ValueError, match="^run is not a running experiment$"):
            Lab(project.store, "local").inject(NAME, project.revision, run_id, 32, 1)
        response = drive(run_id)
        answers.append((response.status_code, response.json()))
    assert answers[0] == answers[1] == (400, {"detail": "Invalid request"})
