"""Recordings, experiments and live views: what their allowance ends, and what is kept of them."""

import base64
import hashlib
import sqlite3
import sys
import threading
import time

import pytest
from esp32_fixtures import initial_pads
from firmware_fakes import Alone, FakeBackend, run_one
from test_firmware_runner import RunnerStore, prepared_runner, write_clock, write_trace

from tracecad.firmware import allowance as allowances
from tracecad.firmware import checking, execution, owners, runner, worker
from tracecad.firmware.ledger import QUALIFICATION_MAX_EVENTS, Ledger, Reader
from tracecad.firmware.live import LiveStore
from tracecad.firmware.models import LONGEST_NS, Scenario
from tracecad.firmware.qualification import digest
from tracecad.firmware.records import MAX_SERIAL_BYTES
from tracecad.firmware.service import ledger_for
from tracecad.sim.allowance import Ended

EDGE = "P {at} 27 {level} N gpio p\n"


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(runner, "PUMP_SECONDS", 0)
    monkeypatch.setattr(allowances, "EXCHANGE_SECONDS", 0.02)


def prepared(tmp_path, kind="live", end_ns=None):
    store = RunnerStore(tmp_path)
    ledger = ledger_for(store, "test")
    flash = b"x" * (4 * 1024 * 1024)
    image = hashlib.sha256(flash).hexdigest()
    (ledger.root / "images").mkdir()
    (ledger.root / "images" / image).write_bytes(flash)
    ledger.assign(store.revision, "U1", "esp32-mini-1-n4", image)
    scenario = ({"id": "power-on", "end_ns": end_ns or 100} if kind == "start" else
                {"id": "live", "end_ns": LONGEST_NS, "pulls": {"32": 1}})
    scenario = Scenario.model_validate(scenario).model_dump(mode="json", exclude_none=True)
    run = ledger.enqueue_session(store.revision, digest(store.design), "U1", scenario, kind, "local")
    if kind == "live":
        LiveStore(ledger.root).create(run["id"])
    return store, ledger, run["id"]


def test_analog_seed_is_not_acknowledged_and_live_updates_are():
    from unittest.mock import Mock

    from tracecad.firmware.runner import _Inputs

    scenario = Scenario.model_validate({"id": "live", "end_ns": 100, "pulls": {"32": 1},
                                        "analog": [{"at_ns": 0, "gpio": 33, "mv": 200}]})
    ledger = Mock()
    inputs = _Inputs(ledger, {"id": "r", "kind": "live", "target": "esp32-mini-1-n4"}, scenario)
    inputs.check([{"kind": "analog", "pin": 33, "mv": 200, "at_ns": 0}])
    assert not inputs.has_begun
    inputs.check([{"kind": "input", "gpio": 32, "level": 1, "at_ns": 0}])
    assert inputs.has_begun
    ledger.acknowledge.assert_not_called()
    inputs.check([{"kind": "analog", "pin": 33, "mv": 400, "at_ns": 5}])
    ledger.acknowledge.assert_called_once_with("r", 33, mv=400)


def test_live_commands_allow_analog_seed_net_but_reject_digital_owned_net():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from tracecad.firmware.runner import _UsersRun

    scenario = Scenario.model_validate({"id": "live", "end_ns": 100, "pulls": {"32": 1},
                                        "analog": [{"at_ns": 0, "gpio": 33, "mv": 200}]})
    run = SimpleNamespace(id="r", _live=object(), scenario=scenario,
                          mcu={"pins": {"32": "button", "33": "analog", "34": "button"}},
                          ledger=Mock(), _driven_nets=lambda: {"analog"})
    run.ledger.commands.return_value = [{"gpio": 33, "mv": 300}, {"gpio": 32, "level": 1}]
    assert _UsersRun._commands(run) == [b"A 33 300\n", b"I 32 1\n"]
    run.ledger.commands.return_value = [{"gpio": 34, "mv": 300}]
    with pytest.raises(ValueError, match="invalid interactive GPIO"):
        _UsersRun._commands(run)
    run._live = None
    run.ledger.commands.return_value = [{"gpio": 33, "mv": 300}]
    with pytest.raises(ValueError, match="invalid interactive GPIO"):
        _UsersRun._commands(run)


def test_interleaved_live_inputs_acknowledge_in_fifo_order(tmp_path):
    from types import SimpleNamespace

    from tracecad.firmware.refusals import Refusal
    from tracecad.firmware.runner import _Inputs, _UsersRun

    _, ledger, run_id = prepared(tmp_path)
    ledger.claim("local")
    scenario = Scenario.model_validate({
        "id": "live", "end_ns": 100, "pulls": {"27": 1},
        "analog": [{"at_ns": 0, "gpio": 32, "mv": 200}, {"at_ns": 0, "gpio": 33, "mv": 300}],
    })
    pins = {"25": "d1", "26": "d2", "27": "pull", "32": "a1", "33": "a2", "34": "a1"}
    inputs = _Inputs(ledger, {"id": run_id, "kind": "live", "target": "esp32-mini-1-n4"}, scenario)
    inputs.check([
        {"kind": "analog", "pin": 32, "mv": 200, "at_ns": 0},
        {"kind": "input", "gpio": 27, "level": 1, "at_ns": 0},
        {"kind": "analog", "pin": 33, "mv": 300, "at_ns": 0},
    ])
    assert inputs.has_begun
    ledger.inject(run_id, 25, 1, pins=pins)
    ledger.inject(run_id, 32, mv=400, pins=pins)
    with pytest.raises(Refusal):
        ledger.inject(run_id, 34, 1, pins=pins)
    ledger.inject(run_id, 26, 0, pins=pins)
    ledger.inject(run_id, 33, mv=500, pins=pins)
    runner = SimpleNamespace(id=run_id, ledger=ledger, scenario=scenario, mcu={"pins": pins},
                             _live=object(), _driven_nets=lambda: {"a1", "a2"})
    assert _UsersRun._commands(runner) == [b"I 25 1\n", b"A 32 400\n", b"I 26 0\n", b"A 33 500\n"]
    inputs.check([
        {"kind": "input", "gpio": 25, "level": 1, "at_ns": 1},
        {"kind": "analog", "pin": 32, "mv": 400, "at_ns": 2},
        {"kind": "input", "gpio": 26, "level": 0, "at_ns": 3},
        {"kind": "analog", "pin": 33, "mv": 500, "at_ns": 4},
    ])
    with sqlite3.connect(ledger.path) as db:
        assert db.execute("SELECT count(*) FROM commands WHERE run_id=?", (run_id,)).fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM command_faults WHERE run_id=?", (run_id,)).fetchone()[0] == 0


def test_storage_counts_shared_image_once(monkeypatch):
    from types import SimpleNamespace

    from tracecad.firmware import allowance

    monkeypatch.setattr(allowance, "FIRMWARE_BUDGET_BYTES", 121)
    usage = {"one": (10, {(1, 2): 100}), "two": (10, {(1, 2): 100})}
    storage = allowance.Storage(SimpleNamespace(run_id="run"), lambda: ("one", "two"), usage.__getitem__)

    assert not storage._is_full()
    monkeypatch.setattr(allowance, "FIRMWARE_BUDGET_BYTES", 120)
    assert storage._is_full()


def trace(root, serial=b"private marker", *, clock_ns=50, lab="I 0 32 1\n"):
    (root.path / "tap.txt").write_text("trace-tap 1\n" + initial_pads(g27="H N") + "R 0 f 1 1\n")
    (root.path / "lab.events").write_text("trace-lab 1\n" + lab)
    (root.path / "uart.log").write_bytes(serial)
    write_clock(root, clock_ns)


def until_ended(allowance, pump=list):
    """What a back end does while its emulator works."""
    until = time.monotonic() + 10
    while time.monotonic() < until:
        allowance.tick(None, can_pause=True)
        assert isinstance(pump(), list)
        time.sleep(0.005)
    raise AssertionError("nobody ended the run")


def check(ledger, run_id, reason):
    result = ledger.get(run_id)
    assert result["status"] == "unknown"
    row, = result["checks"]
    assert (row["kind"], row["status"], row["detail"]) == ("session", "unknown", reason)
    assert row["elapsed_ms"] >= 0
    return row


def ending(ledger, run_id):
    return Reader(ledger.root).followed(run_id)["work"]["ending"]


def test_only_users_runs_get_an_allowance(tmp_path):
    store, ledger, run = prepared(tmp_path / "start", "start")

    def start(root, image, end_ns, pump, *_):
        trace(root, b"start", lab="")
        return "engine"

    backend = FakeBackend(start)
    assert run_one(store, "test", "local", backend)
    result = ledger.get(run)
    assert (result["status"], result["checks"], result["engine"]) == ("unknown", [], "engine")
    assert ledger.serial(run)["text"] == "start"
    assert ending(ledger, run) == "DONE"
    options, = backend.options
    assert set(options) == {"allowance"}
    store, ledger, run = prepared_runner(tmp_path / "qualification", "qualification")
    backend = FakeBackend(lambda root, *args: (write_trace(root), "engine")[1])
    assert run_one(store, "test", "local", backend)
    assert backend.options == [{}]
    assert ledger.get(run["id"])["status"] == "pass"


def test_stop_keeps_whole_lines_and_the_output_stays_private(tmp_path, caplog):
    store, ledger, run = prepared(tmp_path)

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root)
        pump()
        ledger.ask_to_stop(run, "B")
        try:
            until_ended(allowance, pump)
        finally:
            with (root.path / "tap.txt").open("a") as output:
                output.write(EDGE.format(at=60, level="L") + "P 7")
            with (root.path / "lab.events").open("a") as output:
                output.write("I 7")
            write_clock(root, 70)

    backend = FakeBackend(execute)
    assert run_one(store, "test", "local", backend)
    options, = backend.options
    assert options["realtime"] is True and options["allowance"] is not None
    check(ledger, run, "stopped")
    assert ledger.serial(run)["text"] == "private marker"
    assert ledger.trace(run)["events"][-1] == {"at_ns": 60, "kind": "gpio", "gpio": 27, "level": 0}
    work = Reader(ledger.root).followed(run)["work"]
    assert work["reached_ns"] == 70
    # What is read and written after the end takes none of its time.
    assert ledger.get(run)["checks"][0]["elapsed_ms"] == int(work["seconds"] * 1000)
    session = LiveStore(ledger.root).session(run)
    assert session["began"] is not None and session["ended"] is not None and session["reason"] == "stopped"
    for shown in (caplog.text, str(ledger.get(run)), str(ledger.trace(run))):
        assert "private marker" not in shown


@pytest.mark.parametrize("files", ["none", "empty", "without pulls"])
def test_stop_reaches_a_live_view_that_has_not_begun(tmp_path, files):
    store, ledger, run = prepared(tmp_path)

    def execute(root, image, end_ns, pump, *_, allowance):
        if files == "empty":
            for name in execution.OUTPUTS:
                (root.path / name).write_bytes(b"")
        elif files == "without pulls":
            trace(root, lab="", clock_ns=0)
        pump()
        ledger.ask_to_stop(run, "B")
        until_ended(allowance, pump)

    assert run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "stopped")
    assert LiveStore(ledger.root).session(run)["began"] is None


def test_a_run_that_was_stopped_in_the_queue_is_never_staged(tmp_path):
    store, ledger, run = prepared(tmp_path)
    assert ledger.ask_to_stop(run, "B") is False
    backend = FakeBackend()
    assert run_one(store, "test", "local", backend) is False
    assert backend.options == []
    assert ledger.get(run)["checks"][0]["detail"] == "stopped"


def test_stop_before_the_end_wins_over_a_complete_record(tmp_path):
    """It came while the emulator ended or the rest was read."""
    store, ledger, run = prepared(tmp_path, "start")

    def execute(root, image, end_ns, pump, *_):
        trace(root, lab="")
        ledger.ask_to_stop(run, "B")
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "stopped")
    assert ledger.trace(run)["events"]


def test_stop_ends_the_checks_which_run_without_an_emulator(tmp_path, monkeypatch):
    store, ledger, run = prepared(tmp_path, "start")
    turnstile = Alone()
    given_back = []

    def endless(_root, run_id, _scenario, _recorder, tick):
        given_back.append(turnstile.given_back)
        ledger.ask_to_stop(run_id, "B")
        while True:
            tick()
            time.sleep(0.005)

    monkeypatch.setattr(checking, "check", endless)
    assert run_one(store, "test", "local", FakeBackend(lambda root, *_: trace(root, lab="") or "engine"), turnstile)
    assert given_back == [1]
    check(ledger, run, "stopped")


def test_neither_time_nor_storage_ends_a_run_whose_emulator_has_ended(tmp_path, monkeypatch):
    store, ledger, run = prepared(tmp_path, "start")
    ended = []
    ledger.exchange(run, max_seconds=0.2)
    monkeypatch.setattr(allowances.RunAllowance, "_gets_saved_limit", lambda self: False)

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root, lab="")
        allowance.accepted()
        assert allowance.tick(None, can_pause=True)
        time.sleep(0.1)
        allowance.emulator_ended()
        ended.append(allowance)
        time.sleep(0.2)
        return "engine"

    def slow(_root, _run_id, scenario, _recorder, tick):
        ended[0].end("STORAGE")
        until = time.monotonic() + 0.3
        while time.monotonic() < until:
            tick()
            time.sleep(0.005)
        return {"status": "unknown", "checks": []}

    monkeypatch.setattr(checking, "check", slow)
    assert run_one(store, "test", "local", FakeBackend(execute))
    work = Reader(ledger.root).followed(run)["work"]
    assert work["ending"] == "DONE"
    assert 0.1 <= work["seconds"] < 0.3


@pytest.mark.parametrize("saved", ["higher", "lower", "unreadable"])
def test_the_saved_limit_of_the_project_counts_before_a_run_ends_at_its_own(tmp_path, monkeypatch, saved):
    """The server saved a higher number and died before it gave it to the run."""
    store, ledger, run = prepared(tmp_path, "start")
    limits = iter([0.1])

    def limit(_store, _name):
        first = next(limits, None)
        if first is None and saved == "unreadable":
            raise sqlite3.OperationalError("locked")
        return first or {"higher": 600.0, "lower": 0.05}[saved]

    monkeypatch.setattr(runner.lab_runs, "limit", limit)

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root, lab="")
        allowance.accepted()
        until = time.monotonic() + (0.5 if saved == "higher" else 10)
        while time.monotonic() < until:
            allowance.tick(None, can_pause=True)
            time.sleep(0.005)
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    work = Reader(ledger.root).followed(run)["work"]
    assert (work["ending"], work["max_seconds"]) == (("DONE", 600.0) if saved == "higher" else ("LIMIT", 0.1))


@pytest.mark.parametrize("kind", ["start", "live"])
def test_time_counts_from_the_moment_an_emulator_has_accepted_the_run(tmp_path, kind):
    store, ledger, run = prepared(tmp_path, kind)

    def execute(root, image, end_ns, pump, *_, allowance):
        assert allowance.tick(None, can_pause=False)
        time.sleep(0.3)
        assert allowance.tick(None, can_pause=False)
        assert allowance.seconds() == 0
        allowance.accepted()  # Before any chip time is known.
        time.sleep(0.05)
        assert allowance.seconds() >= 0.05
        raise Ended("MEMORY")

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert 50 <= check(ledger, run, "memory")["elapsed_ms"]


@pytest.mark.parametrize("starts", [False, True])
def test_the_limit_is_decided_only_once_it_is_known_that_a_local_emulator_started(tmp_path, monkeypatch, starts):
    monkeypatch.setattr(runner.lab_runs, "limit", lambda *_: 0.1)
    store, ledger, run = prepared(tmp_path, "start")

    def execute(root, image, end_ns, pump, *_, allowance):
        allowance.launched()
        time.sleep(0.3)
        assert allowance.seconds() >= 0.3
        assert allowance.ending is None
        with pytest.raises(Ended, match="LIMIT"):
            allowance.tick(None, can_pause=True)
        assert allowance.ending is None
        if not starts:
            raise ValueError("the container did not start")
        raise Ended("LIMIT")

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert (ending(ledger, run), ledger.get(run)["status"]) == (("LIMIT", "unknown") if starts else ("CRASHED", "error"))


def test_a_local_emulator_that_shows_its_start_ends_at_the_limit_like_any_other(tmp_path, monkeypatch):
    monkeypatch.setattr(runner.lab_runs, "limit", lambda *_: 0.2)
    store, ledger, run = prepared(tmp_path, "start")

    def execute(root, image, end_ns, pump, *_, allowance):
        allowance.launched()
        assert allowance.tick(None, can_pause=True)
        time.sleep(0.05)
        assert not allowance.works  # No command goes to a container that may not exist.
        allowance.accepted()
        assert allowance.works and allowance.seconds() >= 0.05
        until_ended(allowance)

    assert run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "limit")


def test_a_paused_run_whose_start_shows_late_stays_paused(tmp_path):
    store, ledger, run = prepared(tmp_path, "start")
    turnstile = Alone()

    def execute(root, image, end_ns, pump, *_, allowance):
        allowance.launched()
        turnstile.waits_for = "turn"
        assert not allowance.tick(None, can_pause=True)
        allowance.stands_still()
        before = allowance.seconds()
        allowance.accepted()
        time.sleep(0.05)
        assert not allowance.works and allowance.seconds() == before
        raise Ended("MEMORY")

    assert run_one(store, "test", "local", FakeBackend(execute), turnstile)
    check(ledger, run, "memory")


def test_stop_ends_a_run_whose_local_emulator_has_not_started(tmp_path):
    store, ledger, run = prepared(tmp_path, "start")

    def execute(root, image, end_ns, pump, *_, allowance):
        allowance.launched()
        ledger.ask_to_stop(run, "ann")
        until_ended(allowance)

    assert run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "stopped")


@pytest.mark.parametrize("code", ["MEMORY", "OUTPUT"])
def test_what_the_back_end_ends_is_kept_too(tmp_path, code):
    store, ledger, run = prepared(tmp_path)

    def execute(root, image, end_ns, pump, *_):
        trace(root)
        raise Ended(code)

    assert run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, code.lower())
    assert ending(ledger, run) == code
    assert ledger.trace(run)["events"] and ledger.serial(run)["bytes"]


def test_a_clean_up_that_fails_after_stop_does_not_change_the_end(tmp_path):
    store, ledger, run = prepared(tmp_path)

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root)
        pump()
        ledger.ask_to_stop(run, "B")
        with pytest.raises(Ended):
            until_ended(allowance, pump)
        raise ValueError("QEMU cleanup not confirmed")

    assert run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "stopped")


def test_an_error_keeps_the_record_and_leaves_the_session_open(tmp_path):
    store, ledger, run = prepared(tmp_path)

    def fail(root, image, end_ns, pump, *_):
        trace(root)
        pump()
        raise ValueError("private")

    assert run_one(store, "test", "local", FakeBackend(fail))
    result = ledger.get(run)
    assert (result["status"], result["checks"]) == ("error", [{"status": "error", "detail": "worker execution failed"}])
    assert ending(ledger, run) == "CRASHED"
    assert ledger.trace(run)["events"]
    assert LiveStore(ledger.root).session(run)["ended"] is None


def test_an_old_image_says_what_to_do(tmp_path):
    store, ledger, run = prepared(tmp_path, "start")

    def execute(*_):
        raise execution.OldImage

    assert run_one(store, "test", "local", FakeBackend(execute))
    work = Reader(ledger.root).followed(run)["work"]
    assert work["reason"] == "This emulator image is older than Trace. Build it again."


def test_an_input_that_was_never_applied_does_not_hide_why_the_run_failed(tmp_path):
    store, ledger, run = prepared(tmp_path)

    def execute(root, image, end_ns, pump, *_):
        trace(root)
        pump()
        ledger.inject(run, 32, 1)
        raise ValueError("QEMU output limit exceeded")

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ending(ledger, run) == "CRASHED"
    assert Reader(ledger.root).followed(run)["work"]["reason"] == (
        "An output file of QEMU exceeded its size limit. 1 input had not arrived by then.")


def test_the_last_words_of_a_long_output_are_kept(tmp_path):
    store, ledger, run = prepared(tmp_path, "start")
    printed = b"x" * (2 * MAX_SERIAL_BYTES)

    def execute(root, image, end_ns, pump, *_):
        trace(root, printed, lab="")
        pump()
        with (root.path / "uart.log").open("ab") as output:
            output.write(b"panic")
        raise ValueError("QEMU exited unsuccessfully")

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ending(ledger, run) == "CRASHED"
    page = ledger.serial(run, len(printed))
    assert (base64.b64decode(page["data"]), page["bytes"]) == (b"panic", len(printed) + 5)


def test_time_goes_on_until_a_pause_is_confirmed(tmp_path):
    store, _, _ = prepared(tmp_path, "start")
    turnstile = Alone()

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root, lab="")
        allowance.accepted()
        turnstile.waits_for = "turn"
        assert not allowance.tick(None, can_pause=True)
        asked = allowance.seconds()
        time.sleep(0.05)
        assert not allowance.tick(None, can_pause=True)
        assert allowance.seconds() >= asked + 0.05
        allowance.stands_still()
        assert turnstile.has_stood_still
        confirmed = allowance.seconds()
        time.sleep(0.05)
        assert not allowance.tick(None, can_pause=True)
        assert allowance.seconds() == confirmed
        turnstile.waits_for = None
        assert allowance.tick(None, can_pause=True)
        time.sleep(0.05)
        assert allowance.seconds() >= confirmed + 0.05
        return "engine"

    backend = FakeBackend(execute)
    assert run_one(store, "test", "local", backend, turnstile)
    ledger = ledger_for(store, "test")
    assert ledger.recent(store.revision)[0]["status"] == "unknown"


def test_commands_wait_in_the_ledger_while_the_run_stands_still(tmp_path):
    store, ledger, run = prepared(tmp_path)
    turnstile = Alone()

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root)
        allowance.accepted()
        assert allowance.tick(None, can_pause=True)
        assert pump() == []
        turnstile.waits_for = "turn"
        assert not allowance.tick(None, can_pause=True)
        ledger.inject(run, 32, 0)
        assert pump() == []
        turnstile.waits_for = None
        assert allowance.tick(None, can_pause=True)
        assert pump() == [b"I 32 0\n"]
        with (root.path / "lab.events").open("a") as output:
            output.write("I 60 32 0\n")
        write_clock(root, 70)
        assert pump() == []
        ledger.inject(run, 32, 1)
        ledger.ask_to_stop(run, "B")
        until_ended(allowance)

    assert run_one(store, "test", "local", FakeBackend(execute), turnstile)
    check(ledger, run, "stopped")
    assert Reader(ledger.root).followed(run)["work"]["reason"] == "1 input had not arrived by then."


def test_an_input_that_nobody_asked_for_is_an_error(tmp_path):
    store, ledger, run = prepared(tmp_path)

    def execute(root, image, end_ns, pump, *_):
        trace(root, lab="I 0 32 1\nI 20 32 0\n")
        pump()

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(run)["status"] == "error"


@pytest.mark.parametrize("record", ["P {at} 27 L N gpio p\n", "R {at} 1 3 0\n", "U {at} gpio 0 0\n"])
def test_a_record_has_no_fixed_size(tmp_path, record):
    count = 12_000
    store, ledger, run = prepared(tmp_path, "start", end_ns=count + 10)

    def execute(root, image, end_ns, pump, *_):
        trace(root, b"x" * (9 * 1024 * 1024), lab="")
        with (root.path / "tap.txt").open("a") as output:
            output.writelines(record.format(at=at) for at in range(1, count + 1))
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    followed = Reader(ledger.root).followed(run)
    assert (followed["status"], followed["work"]["ending"], followed["work"]["reached_ns"]) == ("unknown", "DONE", count + 10)
    assert followed["events"] > count
    assert ledger.serial(run)["bytes"] == 9 * 1024 * 1024


def test_nothing_follows_a_batch_that_the_disk_had_no_room_for(tmp_path, monkeypatch):
    store, ledger, run = prepared(tmp_path, "start")

    def execute(root, image, end_ns, pump, *_):
        trace(root, lab="", clock_ns=10)
        pump()
        monkeypatch.setattr(allowances, "SMALL_RECORD_BYTES", 1)
        monkeypatch.setattr(allowances, "DISK_RESERVE_BYTES", 1 << 62)
        with (root.path / "tap.txt").open("a") as output:
            output.write(EDGE.format(at=20, level="L"))
        write_clock(root, 30)
        try:
            pump()
        finally:
            monkeypatch.setattr(allowances, "DISK_RESERVE_BYTES", 0)
            with (root.path / "tap.txt").open("a") as output:
                output.write(EDGE.format(at=40, level="H"))
            write_clock(root, 50)

    assert run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "disk")
    followed = Reader(ledger.root).followed(run)
    assert followed["work"]["reached_ns"] == 10
    assert all(event["at_ns"] < 10 for event in ledger.trace(run)["events"])


def test_output_that_leaves_nothing_to_record_does_not_fill_the_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "DISK_LOOK_SECONDS", 0)
    monkeypatch.setattr(allowances, "DISK_RESERVE_BYTES", 1 << 62)
    store, ledger, run = prepared(tmp_path, "start")

    def execute(root, image, end_ns, pump, *_):
        trace(root, lab="", clock_ns=10)
        pump()
        monkeypatch.setattr(allowances, "SMALL_RECORD_BYTES", 5000)
        assert pump() == []
        with (root.path / "tap.txt").open("a") as output:
            output.write("P 20 5 L N gpio p\n" * 500)  # The pin is not on the board.
        write_clock(root, 30)
        pump()

    assert run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "disk")


@pytest.mark.parametrize("ledger_works", [True, False])
def test_an_input_during_the_checks_is_refused_and_changes_no_result(tmp_path, monkeypatch, caplog, ledger_works):
    store, ledger, item = prepared_runner(tmp_path, "experiment")

    def checks(_root, run_id, *_):
        if ledger_works:
            with pytest.raises(ValueError, match="experiment"):
                ledger.inject(run_id, 32, 1)
        return {"status": "pass", "checks": []}

    def fail(*_):
        raise sqlite3.OperationalError("private")

    if not ledger_works:
        monkeypatch.setattr(Ledger, "end_inputs", fail)
    monkeypatch.setattr(checking, "check", checks)
    assert run_one(store, "test", "local", FakeBackend(lambda root, *_: write_trace(root) or "engine"))
    assert ledger.get(item["id"])["status"] == "pass"
    assert ("OperationalError" in caplog.text) != ledger_works


def test_an_input_while_the_emulator_is_cleared_away_is_refused_and_changes_no_result(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")
    monkeypatch.setattr(checking, "check", lambda *_: {"status": "pass", "checks": []})
    order, asked = [], []
    end_inputs = Ledger.end_inputs

    def execute(root, image, end_ns, pump, *_, allowance):
        allowance.accepted()
        write_trace(root)

        def ending(self, run_id):
            pump()  # It has heard of the end before, so it takes no command any more.
            order.append("inputs")
            end_inputs(self, run_id)

        monkeypatch.setattr(Ledger, "end_inputs", ending)
        monkeypatch.setattr(Ledger, "commands", lambda *_: asked.append(1) or [])
        allowance.emulator_ended()
        order.append("clean-up")
        with pytest.raises(ValueError, match="experiment"):
            ledger.inject(item["id"], 32, 1)
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == "pass"
    assert order == ["inputs", "clean-up"] and not asked


def test_the_end_of_the_inputs_does_not_wait_for_a_pump_that_is_reading(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")
    monkeypatch.setattr(checking, "check", lambda *_: {"status": "pass", "checks": []})
    commands, end_inputs = Ledger.commands, Ledger.end_inputs
    pumping, may_go_on, closed = threading.Event(), threading.Event(), threading.Event()

    def held(self, run_id):
        pumping.set()
        assert may_go_on.wait(10)
        return commands(self, run_id)

    def execute(root, image, end_ns, pump, *_, allowance):
        allowance.accepted()
        write_trace(root)
        pump_thread = threading.Thread(target=pump, daemon=True)
        pump_thread.start()
        assert pumping.wait(10)
        end = threading.Thread(target=allowance.emulator_ended, daemon=True)
        end.start()
        try:
            assert closed.wait(5)
            with pytest.raises(ValueError, match="experiment"):
                ledger.inject(item["id"], 32, 1)
            assert end.is_alive()  # What the pump still reads belongs to the record.
        finally:
            may_go_on.set()
        end.join()
        pump_thread.join()
        return "engine"

    monkeypatch.setattr(Ledger, "commands", held)
    monkeypatch.setattr(Ledger, "end_inputs", lambda self, run_id: (end_inputs(self, run_id), closed.set()))
    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == "pass"


@pytest.mark.parametrize(("says_its_end", "failures"), [(True, 1), (True, 2), (False, 1)])
def test_inputs_are_ended_before_the_checks_although_that_failed_before(tmp_path, monkeypatch, says_its_end, failures):
    store, ledger, item = prepared_runner(tmp_path, "experiment")
    end_inputs, tries = Ledger.end_inputs, []

    def fail_at_first(self, run_id):
        tries.append(run_id)
        if len(tries) <= failures:
            raise sqlite3.OperationalError("private")
        end_inputs(self, run_id)

    def execute(root, image, end_ns, pump, *_, allowance):
        allowance.accepted()
        write_trace(root)
        if says_its_end:
            allowance.emulator_ended()
        return "engine"

    def checks(_root, run_id, *_):
        with pytest.raises(ValueError, match="experiment"):
            ledger.inject(run_id, 32, 1)
        return {"status": "pass", "checks": []}

    monkeypatch.setattr(Ledger, "end_inputs", fail_at_first)
    monkeypatch.setattr(checking, "check", checks)
    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == "pass"
    assert len(tries) == failures + 1


def test_an_input_that_was_taken_while_the_chip_ran_and_never_seen_stays_an_error(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")
    monkeypatch.setattr(checking, "check", lambda *_: {"status": "pass", "checks": []})

    def execute(root, image, end_ns, pump, *_, allowance):
        allowance.accepted()
        write_trace(root)
        ledger.inject(item["id"], 32, 1)
        allowance.emulator_ended()
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(item["id"])["status"] == "error"


@pytest.mark.parametrize(("failure", "end"), [("disk", ("unknown", "DISK")), ("ledger", ("error", "CRASHED")), ("decoder", ("error", "CRASHED"))])
def test_a_run_with_a_lost_batch_is_never_done(tmp_path, monkeypatch, failure, end):
    """The emulator ended before its back end heard that the last reading had failed."""
    store, ledger, run = prepared(tmp_path, "start")
    checked = []
    monkeypatch.setattr(checking, "check", lambda *_: checked.append(1) or {"status": "pass", "checks": []})

    def full(*_):
        raise sqlite3.OperationalError("disk is full")

    def execute(root, image, end_ns, pump, *_):
        trace(root, lab="", clock_ns=10)
        pump()
        with (root.path / "tap.txt").open("a") as output:
            output.write("nonsense\n" if failure == "decoder" else EDGE.format(at=20, level="L"))
        write_clock(root, 100)
        with monkeypatch.context() as patch:
            if failure == "disk":
                patch.setattr(allowances, "SMALL_RECORD_BYTES", 1)
                patch.setattr(allowances, "DISK_RESERVE_BYTES", 1 << 62)
            elif failure == "ledger":
                patch.setattr(Ledger, "record", full)
            with pytest.raises((Ended, sqlite3.OperationalError, ValueError)):
                pump()
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert (ledger.get(run)["status"], ending(ledger, run)) == end
    assert not checked


def test_the_limit_does_not_end_a_run_whose_emulator_ended_meanwhile(tmp_path, monkeypatch):
    monkeypatch.setattr(runner.lab_runs, "limit", lambda *_: 0.1)
    store, ledger, run = prepared(tmp_path, "start")
    looks = []

    def slow_look(allowance):
        looks.append(1)
        allowance.emulator_ended()
        return False

    monkeypatch.setattr(allowances.RunAllowance, "_gets_saved_limit", slow_look)

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root, lab="")
        allowance.accepted()
        until = time.monotonic() + 10
        while not looks:
            assert time.monotonic() < until
            time.sleep(0.005)
        time.sleep(0.1)
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ending(ledger, run) == "DONE"


def test_clearing_away_a_stopped_emulator_takes_no_time_of_the_run(tmp_path):
    store, ledger, run = prepared(tmp_path, "start")
    at_end = []

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root, lab="")
        allowance.accepted()
        ledger.ask_to_stop(run, "B")
        try:
            until_ended(allowance)
        finally:
            at_end.append(allowance.seconds())
            time.sleep(0.1)

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert Reader(ledger.root).followed(run)["work"]["seconds"] == pytest.approx(at_end[0], abs=1e-3)


def test_a_run_that_gets_more_time_without_an_emulator_ends_as_an_error(tmp_path):
    store, ledger, run = prepared(tmp_path, "start")

    def execute(root, image, end_ns, pump, *_):
        trace(root, lab="")
        raise Ended("LIMIT")

    assert run_one(store, "test", "local", FakeBackend(execute))
    result = ledger.get(run)
    assert (result["status"], ending(ledger, run)) == ("error", "CRASHED")
    assert result["checks"] == [{"status": "error", "detail": "worker execution failed"}]


def test_an_early_end_keeps_what_accepted_the_run(tmp_path):
    store, ledger, run = prepared(tmp_path)

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root)
        allowance.accepted("emulator:abc")
        ledger.ask_to_stop(run, "B")
        until_ended(allowance, pump)

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(run)["engine"] == "emulator:abc"


def test_a_run_that_waits_for_its_checks_holds_no_flash(tmp_path, monkeypatch):
    store, _, _ = prepared(tmp_path, "start")
    flash = b"y" * (4 * 1024 * 1024)
    monkeypatch.setattr(runner, "read_image", lambda *_: flash)
    before, meanwhile = sys.getrefcount(flash), []
    monkeypatch.setattr(checking, "check", lambda *_: meanwhile.append(sys.getrefcount(flash)) or {"status": "unknown", "checks": []})
    assert run_one(store, "test", "local", FakeBackend(lambda root, *_: trace(root, lab="") or "engine"))
    assert meanwhile == [before]


def test_a_failure_is_written_before_somebody_may_take_the_run_for_abandoned(tmp_path, monkeypatch):
    store, ledger, run = prepared(tmp_path, "start")
    markers = []
    finish = Ledger.finish

    def finishing(self, *args, **kwargs):
        markers.append((ledger.root / ("trace-firmware-" + run)).exists())
        finish(self, *args, **kwargs)

    def fail(*_):
        raise ValueError("private")

    monkeypatch.setattr(Ledger, "finish", finishing)
    assert run_one(store, "test", "local", FakeBackend(fail))
    assert markers == [True]
    assert not (ledger.root / ("trace-firmware-" + run)).exists()


@pytest.mark.parametrize("kind", ["start", "live"])
def test_a_container_that_could_not_be_removed_keeps_its_marker(tmp_path, kind):
    store, ledger, run = prepared(tmp_path, kind)

    def fail(*_):
        raise execution.ContainerCleanupError("private")

    assert run_one(store, "test", "local", FakeBackend(fail))
    assert ledger.get(run)["status"] == "error"
    assert (ledger.root / ("trace-firmware-" + run)).exists()


@pytest.mark.parametrize("kind", ["start", "live"])
def test_a_stop_whose_container_could_not_be_removed_keeps_result_and_marker(tmp_path, monkeypatch, kind):
    store, ledger, run = prepared(tmp_path, kind)
    finish, finished = Ledger.finish, []
    monkeypatch.setattr(Ledger, "finish", lambda self, *args, **kwargs: (finished.append(args), finish(self, *args, **kwargs)))

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root, **({"lab": ""} if kind == "start" else {}))
        allowance.accepted("engine")
        ledger.ask_to_stop(run, "B")
        try:
            until_ended(allowance, pump)
        finally:
            raise execution.ContainerCleanupError("private")

    backend = FakeBackend(execute)
    assert run_one(store, "test", "local", backend)
    result = Reader(ledger.root).followed(run)
    check(ledger, run, "stopped")
    assert result["work"]["ending"] == "STOPPED" and len(finished) == 1
    assert ledger.get(run)["engine"] == "engine"
    if kind == "live":
        assert LiveStore(ledger.root).session(run)["reason"] == "stopped"
    marker = ledger.root / ("trace-firmware-" + run)
    assert marker.exists()
    worker._reap_project("test", ledger.root, backend.reap)
    assert backend.reaped == [run] and not marker.exists()
    assert Reader(ledger.root).followed(run) == result


@pytest.mark.parametrize("decided", [True, False])
def test_the_marker_of_a_container_that_is_still_there_outlives_a_ledger_that_fails(tmp_path, monkeypatch, caplog, decided):
    store, ledger, run = prepared(tmp_path, "start")
    finish = Ledger.finish

    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError("private")

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root, lab="")
        allowance.accepted("engine")
        if decided:
            ledger.ask_to_stop(run, "B")
            assert allowance.settle("STOPPED") == "STOPPED"
        monkeypatch.setattr(Ledger, "finish", fail)
        raise execution.ContainerCleanupError("private")

    backend = FakeBackend(execute)
    assert run_one(store, "test", "local", backend)
    monkeypatch.setattr(Ledger, "finish", finish)
    marker = ledger.root / ("trace-firmware-" + run)
    assert marker.exists() and ledger.get(run)["status"] == "running"
    assert "OperationalError" in caplog.text and "private" not in caplog.text
    worker._reap_project("test", ledger.root, backend.reap)
    assert backend.reaped == [run] and not marker.exists()
    assert ending(ledger, run) == ("STOPPED" if decided else "INTERRUPTED")


def test_a_qualification_whose_container_could_not_be_removed_keeps_its_marker(tmp_path):
    store, ledger, item = prepared_runner(tmp_path, "qualification")

    def fail(*_):
        raise execution.ContainerCleanupError("private")

    assert run_one(store, "test", "local", FakeBackend(fail))
    assert ledger.get(item["id"])["status"] == "error"
    assert (ledger.root / ("trace-firmware-" + item["id"])).exists()


def test_a_failed_clean_up_loses_nothing_that_the_chip_has_seen(tmp_path):
    store, ledger, run = prepared(tmp_path)

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root)
        allowance.accepted("engine")
        ledger.inject(run, 32, 0)
        assert pump() == [b"I 32 0\n"]
        with (root.path / "lab.events").open("a") as output:
            output.write("I 60 32 0\n")
        write_clock(root, 70)
        ledger.ask_to_stop(run, "B")
        assert allowance.settle("STOPPED") == "STOPPED"
        raise execution.ContainerCleanupError("private")

    assert run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "stopped")
    assert {"at_ns": 60, "kind": "input", "gpio": 32, "level": 0} in ledger.trace(run)["events"]
    assert Reader(ledger.root).followed(run)["work"]["reason"] is None
    assert (ledger.root / ("trace-firmware-" + run)).exists()


def test_a_container_that_goes_on_writing_does_not_hold_its_stopped_run(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "LAST_READING_SECONDS", 0.2)
    store, ledger, run = prepared(tmp_path, "start")

    def endless(_recorder, partial):
        while True:
            yield [], b"."

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root, lab="")
        allowance.accepted("engine")
        ledger.ask_to_stop(run, "B")
        assert allowance.settle("STOPPED") == "STOPPED"
        monkeypatch.setattr(runner.Recorder, "finish", endless)
        raise execution.ContainerCleanupError("private")

    result = []
    thread = threading.Thread(target=lambda: result.append(run_one(store, "test", "local", FakeBackend(execute))), daemon=True)
    thread.start()
    thread.join(10)
    assert result == [True]
    check(ledger, run, "stopped")


def test_recordings_are_paced_and_qualifications_are_not(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "PUMP_SECONDS", 0.05)
    durations = {}

    def twice(name, write):
        def execute(root, image, end_ns, pump, *_):
            write(root)
            pump()
            before = time.monotonic()
            pump()
            durations[name] = time.monotonic() - before
            return "engine"
        return FakeBackend(execute)

    store, _, _ = prepared(tmp_path / "start", "start")
    run_one(store, "test", "local", twice("start", lambda root: trace(root, lab="")))
    store, ledger, run = prepared_runner(tmp_path / "qualification", "qualification")
    run_one(store, "test", "local", twice("qualification", write_trace))
    assert ledger.get(run["id"])["status"] == "pass"
    assert durations["start"] >= 0.045 > durations["qualification"]


@pytest.mark.parametrize(("record", "count", "reason"), [
    ("P 1 27 L N gpio p\n", QUALIFICATION_MAX_EVENTS + 1, "event limit"),
    ("R 1 1 3 0\n", 1025, "reset limit"),
    ("U 1 gpio 0 0\n", 1025, "limit for unmodeled writes"),
])
def test_evidence_keeps_its_fixed_sizes(tmp_path, record, count, reason):
    store, ledger, run = prepared_runner(tmp_path, "qualification")

    def execute(root, image, end_ns, pump, *_):
        write_trace(root)
        with (root.path / "tap.txt").open("a") as output:
            output.write(record * count)
        pump()
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(run["id"])["status"] == "error"
    assert reason in Reader(ledger.root).followed(run["id"])["work"]["reason"]


@pytest.mark.parametrize("record", ["R 1 1 3 0\n", "U 1 gpio 0 0\n"])
def test_evidence_may_reach_its_fixed_sizes(tmp_path, record):
    store, ledger, run = prepared_runner(tmp_path, "qualification", [])

    def execute(root, image, end_ns, pump, *_):
        write_trace(root)
        with (root.path / "tap.txt").open("a") as output:
            output.write(record * 1024)
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ledger.get(run["id"])["status"] == "unknown"


def test_a_qualification_is_stopped_by_its_pump(tmp_path):
    store, ledger, run = prepared_runner(tmp_path, "qualification")

    def execute(root, image, end_ns, pump, *_):
        write_trace(root)
        ledger.ask_to_stop(run["id"], "B")
        until = time.monotonic() + 10
        while pump() is not execution.STOP:
            assert time.monotonic() < until
            time.sleep(0.005)
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    result = ledger.get(run["id"])
    assert (result["status"], result["checks"]) == ("error", [{"status": "error", "detail": "stopped before the run ended"}])


def test_a_stored_qualification_that_is_too_long_never_starts(tmp_path):
    store, ledger, run = prepared_runner(tmp_path, "qualification")
    with sqlite3.connect(ledger.path) as db:
        scenario = {**run["scenario"], "end_ns": 60_000_000_001}
        import json

        db.execute("UPDATE runs SET scenario=?, digest=?", (json.dumps(scenario), digest(scenario)))
    backend = FakeBackend()
    assert run_one(store, "test", "local", backend)
    assert backend.options == []
    assert ledger.get(run["id"])["checks"] == [{"status": "error", "detail": "worker validation failed"}]


def test_live_end_database_failure_is_best_effort(tmp_path, monkeypatch, caplog):
    store, ledger, run = prepared(tmp_path)

    def fail(*args):
        raise sqlite3.OperationalError("private database detail")

    def execute(root, image, end_ns, pump, *_, allowance):
        trace(root)
        ledger.ask_to_stop(run, "B")
        until_ended(allowance, pump)

    monkeypatch.setattr(LiveStore, "end", fail)
    assert run_one(store, "test", "local", FakeBackend(execute))
    check(ledger, run, "stopped")
    assert "OperationalError" in caplog.text and "private database detail" not in caplog.text


def test_a_batch_counts_for_the_storage_once_the_ledger_has_it(tmp_path, monkeypatch):
    """Or a look between the two would take the last batch for seen."""
    store, *_ = prepared(tmp_path, "start")
    at_commit = []
    record = Ledger.record

    def recording(self, *args):
        at_commit.append(sizes.copy())
        record(self, *args)

    sizes = []
    add = allowances.Storage.add
    monkeypatch.setattr(Ledger, "record", recording)
    monkeypatch.setattr(allowances.Storage, "add", lambda self, size: (sizes.append(size), add(self, size)))
    assert run_one(store, "test", "local", FakeBackend(lambda root, *_: trace(root, lab="") or "engine"))
    assert at_commit == [[]] and len(sizes) == 1 and sizes[0] > 0


def test_the_list_from_the_start_of_a_run_counts_if_it_is_lost_before_the_first_look(tmp_path, monkeypatch):
    monkeypatch.setattr(allowances, "STORAGE_SECONDS", 0.05)
    monkeypatch.setattr(allowances, "FIRMWARE_BUDGET_BYTES", 1)
    owners.write(tmp_path, "owner", ["test"])
    store, ledger, run = prepared(tmp_path, "start")

    def execute(root, image, end_ns, pump, *_, allowance):
        owners.write(tmp_path, "owner", [])
        trace(root, lab="")
        until_ended(allowance, pump)

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert ending(ledger, run) == "STORAGE"


def test_no_thread_of_a_run_is_left(tmp_path):
    store, _, run = prepared(tmp_path, "start")
    assert run_one(store, "test", "local", FakeBackend(lambda root, *_: trace(root, lab="") or "engine"))
    until = time.monotonic() + 10
    while any(run[:8] in thread.name for thread in threading.enumerate()):
        assert time.monotonic() < until
        time.sleep(0.01)
