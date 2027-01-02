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
from tracecad.firmware.models import Scenario, evaluate, validate_scenario
from tracecad.firmware.recorder import SerialMatches

REVISION = "a" * 32


class Recorded:
    restarted = False
    inconclusive_feedback = False
    c6_evidence = None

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


@pytest.mark.parametrize("terminal, expected", [(99, "unknown"), (100, "pass")])
def test_checker_transfers_c6_application_and_terminal_evidence(tmp_path, stored, terminal, expected):
    scenario = Scenario(id="s", end_ns=100, checks=[{"kind": "level", "gpio": 3},
                                                   {"kind": "serial", "contains": "OK"}])
    recorded = Recorded(scenario, b"OK")
    recorded.c6_evidence = {"app_ns": 10, "terminal_ns": terminal}
    run_id = stored([{"at_ns": 20, "kind": "gpio", "gpio": 3, "level": 1}])
    result = checking.check(tmp_path, run_id, scenario, recorded, lambda: None)
    assert result["status"] == expected
    for check in result["checks"]:
        assert check["c6_evidence"] == recorded.c6_evidence
        assert "Wi-Fi" in check["limitations"]


@pytest.mark.parametrize("gpio, start, release, pull, expected", [
    (2, 120, None, False, "unknown"),
    (2, 120, 150, False, "unknown"),
    (2, 50, 150, False, "unknown"),
    (2, 5, None, True, "unknown"),
    (2, 100, None, True, "unknown"),
    (2, 50, 99, True, "pass"),
    (4, 120, None, False, "pass"),
])
def test_c6_input_route_must_be_modeled_through_observation(tmp_path, stored, gpio, start, release, pull, expected):
    scenario = Scenario(
        id="s", end_ns=1000, observe_from_ns=100,
        pulls={"2": 1} if pull else {}, inputs=[] if pull else [{"at_ns": 200, "gpio": 2, "level": 1}],
        checks=[{"kind": "level", "gpio": 3, "level": 0}, {"kind": "quiet", "gpio": 3},
                {"kind": "serial", "excludes": "ERROR"}],
    )
    events = [
        {"at_ns": 30, "kind": "gpio", "gpio": 3, "level": 0},
        {"at_ns": start, "kind": "gpio", "gpio": gpio, "level": "X", "boot": start < 10},
        {"at_ns": 0 if pull else 200, "kind": "input", "gpio": 2, "level": 1},
    ]
    if release is not None:
        events.append({"at_ns": release, "kind": "gpio", "gpio": gpio, "level": "Z"})
    recorded = Recorded(scenario, b"READY")
    recorded.c6_evidence = {"app_ns": 10, "terminal_ns": 1000}
    run_id = stored(sorted(events, key=lambda event: event["at_ns"]))
    result = checking.check(tmp_path, run_id, scenario, recorded, lambda: None)
    assert [check["status"] for check in result["checks"]] == [expected] * 3


def test_c6_unmodeled_input_preserves_observed_failures():
    scenario = Scenario(
        id="s", end_ns=1000, observe_from_ns=100, pulls={"2": 1},
        checks=[{"kind": "quiet", "gpio": 3}, {"kind": "serial", "excludes": "ERROR"},
                {"kind": "serial", "contains": "READY"}],
    )
    events = [
        {"at_ns": 30, "kind": "gpio", "gpio": 3, "level": 0},
        {"at_ns": 120, "kind": "gpio", "gpio": 2, "level": "X"},
        {"at_ns": 200, "kind": "gpio", "gpio": 3, "level": 1},
    ]
    result = evaluate(scenario, events, serial=b"ERROR\n", c6_evidence={"app_ns": 10, "terminal_ns": 1000})
    assert [check["status"] for check in result["checks"]] == ["fail", "fail", "unknown"]
    assert evaluate(scenario, events, serial=b"ERROR\n")["checks"][2]["status"] == "fail"


@pytest.mark.parametrize("unknown_at, rise, terminal, expected", [
    (None, 200, 1000, ["fail", "fail"]),
    (950, 200, 1000, ["fail", "fail"]),
    (50, 200, 1000, ["fail", "fail"]),
    (950, None, 1000, ["unknown", "unknown"]),
    (50, None, 1000, ["unknown", "unknown"]),
    (950, 200, None, ["unknown", "unknown"]),
    (950, 200, 999, ["unknown", "unknown"]),
])
def test_c6_unknown_input_cannot_hide_terminal_output_errors(unknown_at, rise, terminal, expected):
    scenario = Scenario(
        id="s", end_ns=1000, observe_from_ns=100, pulls={"2": 1},
        checks=[{"kind": "level", "gpio": 3, "level": 0},
                {"kind": "pulse", "gpio": 3, "level": 1, "max_ns": 100}],
    )
    validate_scenario(scenario, {"target": "esp32-c6-mini-1-n4", "pins": {"2": "in", "3": "out"}})
    events = [{"at_ns": 30, "kind": "gpio", "gpio": 3, "level": 0}]
    if rise is not None:
        events.append({"at_ns": rise, "kind": "gpio", "gpio": 3, "level": 1})
    if unknown_at is not None:
        events.append({"at_ns": unknown_at, "kind": "gpio", "gpio": 2, "level": "X"})
    kept = checking.relevant(scenario, iter(sorted(events, key=lambda event: event["at_ns"])), c6=True)
    result = evaluate(scenario, kept, c6_evidence={"app_ns": 10, "terminal_ns": terminal})
    assert [check["status"] for check in result["checks"]] == expected


def test_stm32_checker_formats_unknown_input_and_pull():
    scenario = Scenario(id="s", end_ns=100, checks=[{"kind": "level", "gpio": 5}],
                        pulls={"45": 1})
    events = [{"at_ns": 10, "kind": "gpio", "gpio": 45, "level": "X"}]
    result = evaluate(scenario, events, c6_evidence={"app_ns": 1, "terminal_ns": 100},
                      target="stm32f411ceu6")
    assert result["checks"][0]["detail"] == "Unmodeled STM32F4 input route: PC13"


def test_stm32_checker_reports_named_output_pull():
    scenario = Scenario(id="s", end_ns=100, checks=[{"kind": "level", "gpio": 5}])
    events = [{"at_ns": 10, "kind": "unknown", "gpio": 5, "reason": "undriven_pull", "pull": "U"}]
    result = evaluate(scenario, events, c6_evidence={"app_ns": 1, "terminal_ns": 100},
                      target="stm32f411ceu6")
    assert "PA5 uncertainty from undriven pull" in result["checks"][0]["detail"]


def test_stm32_target_crosses_checker_process(tmp_path, stored):
    scenario = Scenario(id="s", end_ns=100, checks=[{"kind": "level", "gpio": 45}])
    recorded = Recorded(scenario)
    recorded.target = "stm32f411ceu6"
    recorded.c6_evidence = {"app_ns": None, "terminal_ns": 100}
    result = checking.check(tmp_path, stored([]), scenario, recorded, lambda: None)
    assert result["checks"][0]["detail"] == "STM32F4 application execution was not observed"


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
