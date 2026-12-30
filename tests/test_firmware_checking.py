"""The checks of a long record are answered as models.evaluate answers them with everything at hand."""

import json
import os
import random
import subprocess
import sys
import threading
import time

import pytest

from tracecad.firmware import checking
from tracecad.firmware.ledger import QUALIFICATION_MAX_EVENTS, Ledger
from tracecad.firmware.models import Scenario, evaluate
from tracecad.firmware.recorder import SerialMatches

REVISION = "a" * 32


class Recorded:
    restarted = False
    inconclusive_feedback = False

    def __init__(self, scenario, serial=b""):
        self.serial_matches = SerialMatches(scenario.checks)
        self.serial_matches.feed(serial)


def random_case(draw):
    end_ns, start_ns = 60, draw.choice((0, 0, 7, 20))
    scenario = Scenario.model_validate({
        "id": "s", "end_ns": end_ns, "observe_from_ns": start_ns, "pulls": draw.choice(({}, {"5": 1})),
        "feedback": draw.choice(([], [{"output": 4, "input": 5, "delay_ns": 1, "inverted": False}])),
        "checks": [{"kind": kind, "gpio": gpio} | ({"min_ns": 2, "max_ns": 9} if kind == "pulse" else {})
                   for kind in ("pulse", "quiet", "level") for gpio in (4, 18)] + [{"kind": "serial", "contains": "ab"}]})
    events = []
    for at_ns in sorted(draw.choices(range(end_ns), k=draw.randrange(14))):
        kind = draw.choice(("gpio",) * 6 + ("feedback",) * 3 + ("input", "analog", "uart") + draw.choice((("reset", "unknown"), ())))
        event = {"at_ns": at_ns, "kind": kind}
        if kind in ("gpio", "feedback", "input"):
            event |= {"gpio": 5 if kind == "feedback" else draw.choice((4, 18, 19)),
                      "level": draw.choice((0, 1, 0, 1, 0, 1, 0, 1, "Z", "X"))}
        events.append(event)
    return scenario, events


def test_the_events_that_are_left_out_change_no_answer():
    draw, answers, left_out = random.Random(5), set(), 0
    for _ in range(6000):
        scenario, events = random_case(draw)
        kept = checking.relevant(scenario, iter(events))
        left_out += len(kept) < len(events)
        complete = evaluate(scenario, events, serial=b"ab")
        assert evaluate(scenario, kept, serial=b"ab") == complete, (scenario, events)
        answers |= {(check["kind"], check["status"]) for check in complete["checks"]}
    assert left_out > 300 and len(answers) >= 10


@pytest.fixture
def stored(tmp_path):
    """Stores events as those of a running run and returns its id."""
    ledger = Ledger(tmp_path)
    ledger.assign(REVISION, "U1", "target", "c" * 64)

    def store(events):
        run = ledger.enqueue_session(REVISION, "b" * 64, "U1", {"id": "s"}, "start", "local")
        ledger.claim("local", run["id"])
        for start in range(0, len(events), 5000):
            ledger.record(run["id"], events[start:start + 5000], b"")
        return run["id"]

    return store


def test_a_process_of_its_own_gives_the_same_answer(tmp_path, stored):
    scenario = Scenario.model_validate({"id": "s", "end_ns": 10_000, "checks": [
        {"kind": "pulse", "gpio": 4, "min_ns": 2, "max_ns": 9}, {"kind": "serial", "contains": "READY"},
        {"kind": "serial", "excludes": "FAULT"}]})
    events = [{"at_ns": at_ns, "kind": "gpio", "gpio": 4, "level": at_ns // 5 % 2} for at_ns in range(0, 10_000, 5)]
    recorded = Recorded(scenario, b"it is READY now")
    run_id = stored(events)
    for restarted in (False, True):
        recorded.restarted = restarted
        ticks = []
        answer = checking.check(tmp_path, run_id, scenario, recorded, lambda ticks=ticks: ticks.append(1))
        assert answer == evaluate(scenario, events, serial=b"it is READY now", restarted=restarted)
        assert ticks
    assert answer["checks"][1]["status"] == "unknown"


def test_a_run_without_checks_needs_no_process(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", None)
    scenario = Scenario(id="s", end_ns=10)
    assert checking.check(tmp_path, "0" * 32, scenario, Recorded(scenario), None) == evaluate(scenario, [])


LEVEL = Scenario.model_validate({"id": "s", "end_ns": 10_000_000, "checks": [
    {"kind": "level", "gpio": 4}, {"kind": "serial", "contains": "READY"}]})


def test_stop_ends_the_process(tmp_path, stored, monkeypatch):
    started = []
    begin = subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: started.append(begin(*args, **kwargs)) or started[-1])

    def stop():
        if started:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        checking.check(tmp_path, stored([]), LEVEL, Recorded(LEVEL), stop)
    assert started[0].returncode is not None
    monkeypatch.undo()
    assert checking.check(tmp_path, stored([]), LEVEL, Recorded(LEVEL), lambda: None)["status"] == "unknown"


def test_only_one_process_works_at_a_time_and_those_that_wait_listen(tmp_path, stored):
    run_id, waited = stored([]), threading.Event()
    assert checking._one_at_a_time.acquire(blocking=False)
    try:
        waiting = threading.Thread(target=checking.check, args=(tmp_path, run_id, LEVEL, Recorded(LEVEL), waited.set))
        waiting.start()
        assert waited.wait(10)
        time.sleep(0.3)
        assert waiting.is_alive()
    finally:
        checking._one_at_a_time.release()
    waiting.join(30)
    assert not waiting.is_alive()


def test_a_process_that_fails_gives_no_answer(tmp_path, stored):
    with pytest.raises(ValueError, match="could not be answered"):
        checking.check(tmp_path, "0" * 32, LEVEL, Recorded(LEVEL), lambda: None)


def test_the_process_does_not_load_the_large_libraries():
    """On Linux they would take more memory than the events of a run."""
    script = ("import sys, tracecad.firmware.checking\n"
              "print([name for name in ('numpy', 'shapely', 'tracecad.engine', 'tracecad.esp32.tap') if name in sys.modules])")
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "[]"


def test_the_longest_qualification_fits_into_the_memory(tmp_path, stored):
    scenario = Scenario.model_validate({"id": "s", "end_ns": QUALIFICATION_MAX_EVENTS, "checks": [
        {"kind": "pulse", "gpio": 4, "min_ns": 1, "max_ns": 1}]})
    last_low_ns = QUALIFICATION_MAX_EVENTS - 2  # The last pulse has to end before the run does.
    run_id = stored([{"at_ns": at_ns, "kind": "gpio", "gpio": 4, "level": min(at_ns, last_low_ns) % 2}
                     for at_ns in range(QUALIFICATION_MAX_EVENTS)])
    answer = checking.check(tmp_path, run_id, scenario, Recorded(scenario), lambda: None)
    assert answer["status"] == "pass", answer


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux limits the memory of a process")
def test_more_events_than_memory_leave_the_checks_open(tmp_path, stored, monkeypatch):
    monkeypatch.setattr(checking, "MEMORY_BYTES", 48 * 1024 * 1024)
    run_id = stored([{"at_ns": at_ns, "kind": "gpio", "gpio": 4, "level": at_ns % 2} for at_ns in range(400_000)])
    answer = checking.check(tmp_path, run_id, LEVEL, Recorded(LEVEL, b"READY"), lambda: None)
    assert answer == {"status": "unknown", "checks": [
        {"kind": "level", "gpio": 4, "status": "unknown", "detail": checking.TOO_MANY},
        {"kind": "serial", "contains": "READY", "status": "unknown", "detail": checking.TOO_MANY}]}
    json.dumps(answer)


def test_the_process_that_the_kernel_ends_counts_as_out_of_memory(tmp_path, stored):
    def kill():
        for process in subprocess.run(["pgrep", "-P", str(os.getpid()), "-f", "firmware.checking"], capture_output=True,
                                      text=True, check=False).stdout.split():
            os.kill(int(process), 9)

    answer = checking.check(tmp_path, stored([]), LEVEL, Recorded(LEVEL), kill)
    assert {check["detail"] for check in answer["checks"]} == {checking.TOO_MANY}
