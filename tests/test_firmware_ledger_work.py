"""Runs that anybody may stop or give more time, and how each of them ends."""

import base64
import itertools
import random
import sqlite3
import time

import pytest

from tracecad.firmware import ledger as module
from tracecad.firmware import records, work
from tracecad.firmware.ledger import Ledger, Reader
from tracecad.firmware.models import (
    LONGEST_NS,
    QUALIFICATION_NS,
    Scenario,
    check_evidence,
)
from tracecad.firmware.refusals import Refusal

REVISION = "a" * 32
DESIGN = "b" * 64
IMAGE = "c" * 64
ASKED = {"member": "ann", "source": "page", "max_seconds": 600.0}


@pytest.fixture
def ledger(tmp_path):
    result = Ledger(tmp_path)
    result.assign(REVISION, "U1", "esp32-mini-1-n4", IMAGE)
    result.save_scenario(REVISION, "U1", {"id": "s", "end_ns": 10})
    return result


def queue(ledger, kind="start", asked=ASKED, origin="local"):
    if kind in ("start", "live"):
        return ledger.enqueue_session(REVISION, DESIGN, "U1", {"id": kind, "end_ns": 10}, kind, origin, work=asked)["id"]
    return ledger.enqueue(REVISION, DESIGN, "U1", "s", kind, origin, work=asked)["id"]


def begin(ledger, kind="start", asked=ASKED):
    run_id = queue(ledger, kind, asked)
    assert ledger.claim("local", run_id)["id"] == run_id
    return run_id


def row(ledger, run_id):
    return Reader(ledger.root).followed(run_id)["work"]


def test_a_queued_run_says_who_asked_and_how_long_it_may_take(ledger):
    first, second = queue(ledger), queue(ledger, "experiment", None)
    queue(ledger, origin="hosted")
    waiting = ledger.queued("local")
    assert [run["id"] for run in waiting] == [first, second]
    assert {name: waiting[0]["work"][name] for name in ASKED} == ASKED
    assert waiting[0]["work"]["state"] == "waiting" and waiting[1]["work"] is None
    assert waiting[0]["scenario"]["end_ns"] == 10 and waiting[0]["submitted"] is not None
    with pytest.raises(ValueError):
        queue(ledger, asked={"stop_by": "ann"})


def test_claim_takes_exactly_the_run_that_is_named(ledger):
    first, second = queue(ledger), queue(ledger)
    assert ledger.claim("hosted", second) is None
    assert ledger.claim("local", second)["id"] == second
    assert ledger.claim("local", second) is None
    assert row(ledger, second)["state"] == "running"
    assert ledger.claim("local")["id"] == first


def test_claim_waits_for_a_locked_ledger_no_longer_than_it_may(ledger):
    run_id = queue(ledger)
    with ledger._db():
        began = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            ledger.claim("local", run_id, timeout=0.1)
        assert time.monotonic() - began < 10  # By itself it waits for 30 s.
    assert ledger.get(run_id)["status"] == "queued"
    assert ledger.claim("local", run_id, timeout=0.1)["id"] == run_id


def test_claim_by_name_never_begins_an_equal_qualification_beside_another(ledger):
    first, second = queue(ledger, "qualification"), queue(ledger, "qualification")
    assert ledger.claim("local", second)["id"] == second
    assert ledger.claim("local", first) is None
    ledger.finish(second, "pass", [], "engine")
    assert ledger.claim("local", first)["id"] == first


def test_exchange_writes_progress_and_brings_back_what_others_asked(ledger):
    run_id = queue(ledger)
    before = time.time()
    answer = ledger.exchange(run_id, state="waiting", waits_for="emulator", ahead=2)
    assert (answer["waits_for"], answer["ahead"], answer["stop_by"], answer["max_seconds"]) == ("emulator", 2, None, 600.0)
    assert answer["seen"] >= before
    ledger.claim("local", run_id)
    assert (row(ledger, run_id)["waits_for"], row(ledger, run_id)["ahead"]) == (None, 0)
    ledger.raise_open(900)
    assert ledger.ask_to_stop(run_id, "bob") and ledger.ask_to_stop(run_id, "ann")
    answer = ledger.exchange(run_id, seconds=3.5, reached_ns=7, max_seconds=60)
    assert (answer["seconds"], answer["reached_ns"], answer["max_seconds"], answer["stop_by"]) == (3.5, 7, 900, "bob")
    for wrong in ({"stop_by": None}, {"needs_seconds": 9}, {"ending": "DONE"}, {"state": "done"}):
        with pytest.raises(ValueError):
            ledger.exchange(run_id, **wrong)
    with pytest.raises(KeyError):
        ledger.exchange("missing", seconds=1)


def test_a_run_of_an_older_version_gets_its_row_from_the_worker(ledger):
    run_id = queue(ledger, asked=None)
    assert ledger.exchange(run_id, max_seconds=600)["max_seconds"] == 600
    assert ledger.exchange(run_id, max_seconds=10)["max_seconds"] == 600


def test_every_order_of_stop_more_time_and_the_end(ledger):
    steps = {
        "stop": lambda run_id: ledger.ask_to_stop(run_id, "ann"),
        "raise": lambda run_id: ledger.raise_open(1200, run_id),
        "limit": lambda run_id: ledger.settle(run_id, "LIMIT", 600),
        "done": lambda run_id: ledger.settle(run_id, "DONE", 600),
    }
    for order in itertools.permutations(steps):
        run_id = begin(ledger)
        ended = None
        for number, step in enumerate(order):
            answer = steps[step](run_id)
            earlier = order[:number]
            if step in ("limit", "done"):
                if ended is None and "stop" in earlier:
                    ended = "STOPPED"
                elif ended is None and step == "done":
                    ended = "DONE"
                elif ended is None and "raise" not in earlier:
                    ended = "LIMIT"
                assert answer == ended, order
        assert row(ledger, run_id)["ending"] == ended, order
        ledger.finish(run_id, "unknown", [], "engine")
        assert row(ledger, run_id)["state"] == work.STATES[ended]


def test_a_crash_is_a_crash_also_after_stop(ledger):
    run_id = begin(ledger)
    assert ledger.ask_to_stop(run_id, "ann") is True
    assert ledger.settle(run_id, "CRASHED", 1) == "CRASHED"
    with pytest.raises(ValueError):
        ledger.settle(run_id, "TIRED", 1)


@pytest.mark.parametrize(("kind", "status", "checks"), [
    ("start", "unknown", [{"kind": "session", "status": "unknown", "detail": "stopped"}]),
    ("live", "unknown", [{"kind": "session", "status": "unknown", "detail": "stopped"}]),
    ("experiment", "unknown", [{"kind": "session", "status": "unknown", "detail": "stopped"}]),
    ("qualification", "error", [{"status": "error", "detail": "stopped before the run ended"}]),
])
@pytest.mark.parametrize("asked", [ASKED, None])
def test_stop_ends_a_run_that_waits_in_one_step(ledger, kind, status, checks, asked):
    run_id = queue(ledger, kind, asked and {**asked, "max_seconds": None if kind == "qualification" else 600.0})
    assert ledger.ask_to_stop(run_id, "ann") is False
    run = ledger.get(run_id)
    assert (run["status"], run["checks"]) == (status, checks)
    ended = row(ledger, run_id)
    assert (ended["ending"], ended["state"], ended["stop_by"], ended["seconds"]) == ("STOPPED", "stopped", "ann", 0)
    assert ledger.claim("local", run_id) is None
    assert ledger.ask_to_stop(run_id, "bob") is False
    assert row(ledger, run_id)["stop_by"] == "ann"
    assert Reader(ledger.root).endings([run_id, "missing"]) == ledger.endings([run_id]) == {run_id: "STOPPED"}


def test_stop_changes_nothing_once_the_run_is_done(ledger):
    run_id = begin(ledger)
    ledger.settle(run_id, "DONE", 5)
    assert ledger.ask_to_stop(run_id, "ann") is False
    ledger.finish(run_id, "pass", [], "engine")
    assert row(ledger, run_id)["stop_by"] is None
    assert ledger.endings([run_id]) == {}


def test_more_time_reaches_open_runs_only_and_never_lowers(ledger):
    first, second, evidence = begin(ledger), queue(ledger), queue(ledger, "qualification", {**ASKED, "max_seconds": None})
    ended = begin(ledger)
    ledger.settle(ended, "DONE", 1)
    ledger.finish(ended, "pass", [], "engine")
    ledger.raise_open(900)
    ledger.raise_open(1200, second)
    ledger.raise_open(30)
    assert [row(ledger, run_id)["max_seconds"] for run_id in (first, second, evidence, ended)] == [900, 1200, None, 600]


def test_a_worker_that_is_gone_leaves_interrupted_runs(ledger):
    kept, gone, stopped = begin(ledger), begin(ledger), begin(ledger)
    ledger.ask_to_stop(stopped, "ann")
    ledger.expire({kept})
    assert [ledger.get(run_id)["status"] for run_id in (kept, gone, stopped)] == ["running", "error", "unknown"]
    assert ledger.endings([kept, gone, stopped]) == {gone: "INTERRUPTED", stopped: "STOPPED"}
    assert ledger.get(gone)["checks"][0]["detail"] == "worker stopped before the run ended"


@pytest.mark.parametrize("leave", [
    lambda ledger, run_id: ledger.abandon(run_id), lambda ledger, _run_id: ledger.expire(set()),
    lambda ledger, run_id: ledger.finish(run_id, "error", [{"status": "error", "detail": "worker recording failed"}], "engine")])
@pytest.mark.parametrize("code", ["STOPPED", "LIMIT", "UNATTENDED", "STORAGE", "DISK", "MEMORY", "OUTPUT"])
def test_an_end_that_was_decided_counts_also_when_the_worker_dies(ledger, leave, code):
    run_id = begin(ledger, "experiment")
    ledger.inject(run_id, 2, 1)
    assert ledger.settle(run_id, code, 600.5) == code
    leave(ledger, run_id)
    run = ledger.get(run_id)
    assert (run["status"], run["checks"]) == (
        "unknown", [{"kind": "session", "status": "unknown", "detail": code.lower(), "elapsed_ms": 600_500}])
    assert "1 input" in row(ledger, run_id)["reason"]
    with ledger._read() as db:
        assert db.execute("SELECT count(*) FROM commands").fetchone()[0] == 0


def test_a_stop_that_the_worker_never_carried_out_ends_a_run_as_stopped(ledger):
    run_id, evidence = begin(ledger), begin(ledger, "qualification")
    for asked in (run_id, evidence):
        ledger.ask_to_stop(asked, "ann")
        ledger.abandon(asked)
    assert [(ledger.get(asked)["status"], ledger.get(asked)["checks"][0]["detail"]) for asked in (run_id, evidence)] == [
        ("unknown", "stopped"), ("error", "stopped before the run ended")]


def test_a_crash_and_a_wrong_echo_stay_errors(ledger):
    crashed, lost, echoed = begin(ledger), begin(ledger), begin(ledger, "experiment")
    ledger.settle(crashed, "CRASHED", 1)
    with pytest.raises(ValueError):
        ledger.acknowledge(echoed, 2, 1)
    ledger.settle(echoed, "LIMIT", 600)
    ledger.expire(set())
    assert [ledger.get(run_id)["status"] for run_id in (crashed, lost, echoed)] == ["error"] * 3
    assert ledger.get(lost)["checks"][0]["detail"] == module.WORKER_GONE


def test_an_unknown_target_refuses_interactive_input(ledger):
    ledger.assign(REVISION, "U1", "target", IMAGE)
    run_id = begin(ledger, "experiment")

    with pytest.raises(ValueError, match="run is not a running experiment"):
        ledger.inject(run_id, 2, 1)


def test_a_queued_run_waits_as_long_as_a_worker_sees_it(ledger, monkeypatch):
    seen, unseen = queue(ledger, origin="hosted"), queue(ledger, origin="hosted")
    later = time.time() + 90_000
    monkeypatch.setattr(work.time, "time", lambda: later)
    ledger.exchange(seen, waits_for="emulator")
    ledger.expire_queued(86_400, now=later)
    assert [ledger.get(run_id)["status"] for run_id in (seen, unseen)] == ["queued", "error"]
    assert row(ledger, unseen)["reason"] == module.UNTAKEN


def test_a_worker_that_dies_before_it_stored_the_result_leaves_no_run_that_is_done(ledger):
    for end in (ledger.abandon, lambda _run_id: ledger.expire(set())):
        gone, stopped, limited = begin(ledger), begin(ledger), begin(ledger)
        ledger.ask_to_stop(stopped, "ann")
        for run_id, code in ((gone, "DONE"), (stopped, "DONE"), (limited, "LIMIT")):
            ledger.settle(run_id, code, 600)
        for run_id in (gone, stopped, limited):
            end(run_id)
        assert ledger.endings([gone, stopped, limited]) == {gone: "INTERRUPTED", stopped: "STOPPED", limited: "LIMIT"}
        assert (row(ledger, gone)["state"], row(ledger, gone)["seconds"]) == ("interrupted", 600)
        assert {run["id"] for run in Reader(ledger.root).open_and_recent()} >= {gone, stopped, limited}


def test_a_result_that_could_not_be_stored_leaves_no_run_that_is_done(ledger):
    failed, stopped = begin(ledger), begin(ledger)
    ledger.ask_to_stop(stopped, "ann")
    for run_id in (failed, stopped):
        ledger.settle(run_id, "DONE", 1)
        ledger.finish(run_id, "error", [{"status": "error", "detail": "worker recording failed"}], "engine")
    assert ledger.endings([failed, stopped]) == {failed: "CRASHED", stopped: "STOPPED"}


def test_a_look_at_the_queue_keeps_all_that_wait(ledger, monkeypatch):
    waiting, old, ended, running = queue(ledger), queue(ledger, asked=None), queue(ledger), begin(ledger)
    ledger.ask_to_stop(ended, "ann")
    before = {run_id: row(ledger, run_id) for run_id in (ended, running)}
    monkeypatch.setattr(work.time, "time", lambda: 5e9)
    ledger.mark_seen([waiting, old, ended, running, "missing"])
    ledger.mark_seen([])
    assert [row(ledger, run_id)["seen"] for run_id in (waiting, old)] == [5e9, 5e9]
    assert {run_id: row(ledger, run_id) for run_id in before} == before
    assert row(ledger, old)["max_seconds"] is None and row(ledger, waiting)["max_seconds"] == 600
    with ledger._read() as db:
        assert db.execute("SELECT count(*) FROM work WHERE run_id='missing'").fetchone()[0] == 0


def test_progress_written_too_late_changes_no_ended_run(ledger):
    run_id = queue(ledger)
    ledger.ask_to_stop(run_id, "ann")
    before = row(ledger, run_id)
    assert ledger.exchange(run_id, state="waiting", waits_for="emulator", ahead=3) == before == row(ledger, run_id)


def test_inputs_that_had_not_arrived_are_no_fault_of_a_run_that_was_ended(ledger):
    for code, status in (("LIMIT", "unknown"), ("DONE", "error")):
        run_id = begin(ledger, "experiment")
        ledger.inject(run_id, 2, 1)
        ledger.inject(run_id, 2, 0)
        assert ledger.settle(run_id, code, 600) == code
        ledger.finish(run_id, "unknown", [], "engine")
        assert ledger.get(run_id)["status"] == status
        assert ("2 inputs" in (row(ledger, run_id)["reason"] or "")) is (code == "LIMIT")


@pytest.mark.parametrize("asked", [ASKED, None])
def test_no_input_is_taken_once_the_emulator_has_ended(ledger, asked):
    checked, unseen, ended = (begin(ledger, "experiment", asked) for _ in range(3))
    ledger.inject(unseen, 2, 1)
    ledger.finish(ended, "pass", [], "engine")
    with pytest.raises(ValueError) as refused:
        ledger.inject(ended, 2, 1)
    for run_id in (checked, unseen):
        ledger.end_inputs(run_id)
        with pytest.raises(ValueError, match=f"^{refused.value}$"):
            ledger.inject(run_id, 2, 0)
    assert ledger.ask_to_stop(checked, "ann") is True
    assert ledger.commands(unseen) == [{"gpio": 2, "level": 1}]
    for run_id in (checked, unseen):
        ledger.finish(run_id, "pass", [], "engine")
    assert [ledger.get(run_id)["status"] for run_id in (checked, unseen)] == ["pass", "error"]
    with pytest.raises(KeyError):
        ledger.end_inputs("missing")


def test_the_books_count_work_and_no_waiting(ledger):
    run_id = begin(ledger)
    ledger.settle(run_id, "DONE", 12.5)
    ledger.finish(run_id, "pass", [], "engine")
    assert ledger.usage(run_id)["duration_ms"] == 12500


def test_lists_name_open_runs_and_recent_ones_that_did_not_end_by_themselves(ledger, monkeypatch):
    oldest = begin(ledger)
    done = begin(ledger)
    ledger.settle(done, "DONE", 1)
    ledger.finish(done, "pass", [], "engine")
    stopped = []
    for _ in range(module.MAX_ENDED + 1):
        stopped.append(queue(ledger))
        ledger.ask_to_stop(stopped[-1], "ann")
    listed = [run["id"] for run in Reader(ledger.root).open_and_recent()]
    assert listed == [*reversed(stopped[1:]), oldest]
    monkeypatch.setattr(module, "MAX_SESSIONS", 1000)
    for _ in range(100):
        ledger.ask_to_stop(queue(ledger), "ann")
    recent = [run["id"] for run in ledger.recent(REVISION)]
    assert len(recent) == 101 and recent[-1] == oldest
    later = time.time() + module.KEPT_SECONDS + 1
    monkeypatch.setattr(module.time, "time", lambda: later)
    assert [run["id"] for run in Reader(ledger.root).open_and_recent()] == [oldest]


@pytest.mark.parametrize("scenario", [
    {"end_ns": QUALIFICATION_NS + 1},
    {"end_ns": LONGEST_NS, "observe_from_ns": QUALIFICATION_NS + 1},
    {"inputs": [{"at_ns": QUALIFICATION_NS + 1, "gpio": 4, "level": 1}]},
    {"analog": [{"at_ns": QUALIFICATION_NS + 1, "gpio": 34, "mv": 1}]},
    {"feedback": [{"output": 4, "input": 5, "delay_ns": QUALIFICATION_NS + 1, "inverted": False}]},
    {"checks": [{"kind": "pulse", "gpio": 4, "min_ns": QUALIFICATION_NS + 1}]},
    {"checks": [{"kind": "pulse", "gpio": 4, "max_ns": QUALIFICATION_NS + 1}]},
])
def test_a_scenario_too_long_for_evidence_runs_only_as_an_experiment(ledger, scenario):
    model = Scenario.model_validate({"id": "long", "end_ns": LONGEST_NS, **scenario})
    stored = {"id": "long", "end_ns": 10, **scenario}  # Every field refuses alone.
    for value in (model, stored):
        with pytest.raises(Refusal, match="as an experiment") as refused:
            check_evidence(value)
        assert refused.value.code == "too-long-to-qualify"
    ledger.save_scenario(REVISION, "U1", stored)
    with pytest.raises(Refusal, match="at most 60 s"):
        ledger.enqueue(REVISION, DESIGN, "U1", "long", "qualification", "local")
    ledger.enqueue(REVISION, DESIGN, "U1", "long", "experiment", "local")


def test_the_longest_evidence_is_accepted():
    check_evidence(Scenario(id="s", end_ns=QUALIFICATION_NS, observe_from_ns=QUALIFICATION_NS - 1))


# Records

def levels_at(events, at_ns):
    """The state as the contract says it, from the complete list."""
    last = {}
    for number, event in enumerate(events):
        if event["at_ns"] >= at_ns:
            break
        if event["kind"] in ("gpio", "input", "feedback", "analog", "reset"):
            last[event["kind"], event.get("gpio", event.get("pin"))] = number
    return [events[number] for number in sorted(last.values())]


def long_record(size, seed=4):
    draw = random.Random(seed)
    at_ns, events = 0, []
    while len(events) < size:
        if len(events) == size // 2:
            events += [{"at_ns": at_ns, "kind": "gpio", "gpio": 4, "level": number % 2} for number in range(5000)]
        at_ns += draw.randrange(3)
        kind = draw.choice(("gpio", "gpio", "input", "feedback", "analog", "reset", "uart", "unknown"))
        event = {"at_ns": at_ns, "kind": kind}
        if kind in ("gpio", "input", "feedback"):
            event |= {"gpio": draw.choice((4, 5, 18)), "level": draw.choice((0, 1, "Z", "X"))}
        elif kind == "analog":
            event |= {"pin": 34, "mv": draw.randrange(3300)}
        else:
            event["detail"] = "x"
        events.append(event)
    return events


def store(ledger, run_id, events, size=777):
    for start in range(0, len(events), size):
        ledger.record(run_id, events[start:start + size], b"")


def test_every_page_and_seek_equals_the_whole_list(ledger):
    run_id, events = begin(ledger), long_record(14_000)
    store(ledger, run_id, events)
    found, after = [], 0
    while (page := ledger.trace(run_id, after))["events"]:
        found += page["events"]
        after = page["next"]
    assert found == events and page["more"] is False
    end = events[-1]["at_ns"]
    tied = next(event["at_ns"] for event, later in zip(events, events[4999:], strict=False) if event["at_ns"] == later["at_ns"])
    marked = [mark["at_ns"] for mark in ledger.marks(run_id, 0, end)["marks"]]
    for at_ns in {0, 1, tied, tied + 1, end, end + 9, *marked, *(mark + 1 for mark in marked), *random.Random(1).sample(range(end), 40)}:
        first = next((number for number, event in enumerate(events) if event["at_ns"] >= at_ns), len(events))
        answer = ledger.seek(run_id, at_ns, 100)
        assert answer == {"state": levels_at(events, at_ns), "events": events[first:first + 100],
                          "next": min(first + 100, len(events)), "more": first + 100 < len(events)}
    assert Reader(ledger.root).levels(run_id) == {
        event["gpio"]: event["level"] for event in events if event["kind"] == "gpio"}
    with ledger._db() as db:
        db.execute("DELETE FROM marks")
    assert ledger.seek(run_id, tied, 3)["state"] == levels_at(events, tied)


def test_places_that_no_record_has_are_refused(ledger):
    run_id = begin(ledger)
    store(ledger, run_id, long_record(6000))
    assert ledger.seek(run_id, LONGEST_NS)["events"] == [] == ledger.marks(run_id, LONGEST_NS, LONGEST_NS)["marks"][1:]
    assert ledger.trace(run_id, LONGEST_NS)["events"] == []
    for beyond in (-1, LONGEST_NS + 1, 2**63 - 1, 2**70, 1.0, True):
        for ask in (ledger.trace, ledger.seek, lambda run_id, at_ns: ledger.marks(run_id, 0, at_ns), Reader(ledger.root).events):
            with pytest.raises(ValueError):
                ask(run_id, beyond)


def test_input_and_feedback_on_one_pin_are_two_lanes(ledger):
    run_id = begin(ledger)
    pull, feedback = ({"at_ns": at_ns, "kind": kind, "gpio": 5, "level": 1} for at_ns, kind in ((0, "input"), (3, "feedback")))
    ledger.record(run_id, [pull, feedback, *({"at_ns": 5, "kind": "uart"} for _ in range(4094))], b"")
    assert ledger.seek(run_id, 5)["state"] == [pull, feedback] == ledger.marks(run_id, 0, 9)["marks"][0]["state"]
    with ledger._read() as db:
        assert [event for _, event in sorted(work.levels_of(work.row_of(db, run_id)).values())] == [pull, feedback]


@pytest.mark.parametrize("kind", ["qualification", "start"])
def test_a_record_out_of_the_order_of_time_is_read_from_the_start_only(ledger, kind):
    run_id = begin(ledger, kind, {"max_seconds": None} if kind == "qualification" else None)
    events = [{"at_ns": 6, "kind": "gpio", "gpio": 4, "level": 1}, {"at_ns": 4, "kind": "input", "gpio": 5, "level": 0}]
    ledger.append(run_id, events)
    for ask in (lambda: ledger.seek(run_id, 5), lambda: ledger.marks(run_id, 0, 5)):
        with pytest.raises(Refusal, match='from the start with "after"') as refused:
            ask()
        assert refused.value.code == "not-in-order"
    assert ledger.trace(run_id)["events"] == ledger.seek(run_id, 0)["events"] == events
    ledger.exchange(run_id, seconds=1)  # A row that came later puts nothing in order.
    with pytest.raises(Refusal):
        ledger.seek(run_id, 5)


def test_marks_are_whole_and_count_the_events_between_two_times(ledger):
    run_id, events = begin(ledger), long_record(14_000)
    store(ledger, run_id, events)
    end = events[-1]["at_ns"]
    whole = ledger.marks(run_id, 0, end)
    assert whole["events"] == len(events)
    assert [mark["seq"] for mark in whole["marks"]] == list(range(4096, len(events) + 1, 4096))
    for mark in whole["marks"]:
        assert mark["at_ns"] == events[mark["seq"] - 1]["at_ns"]
        last = {}
        for event in mark["state"]:
            assert event in events[:mark["seq"]]
            last[event["kind"] == "gpio", event.get("gpio", event.get("pin"))] = event
        assert last
    second = whole["marks"][1]
    part = ledger.marks(run_id, second["at_ns"] + 1, end)
    assert part["marks"][0] == next(mark for mark in reversed(whole["marks"]) if mark["at_ns"] <= second["at_ns"] + 1)
    assert part["events"] == sum(event["at_ns"] > second["at_ns"] for event in events)
    thinned = ledger.marks(run_id, 0, end, 2)["marks"]
    assert thinned == [whole["marks"][0], whole["marks"][-1]]
    assert len(ledger.marks(run_id, 0, end, 1)["marks"]) == 1


def test_serial_output_is_kept_whole_and_read_in_pages(ledger):
    run_id, draw = begin(ledger), random.Random(2)
    sent = b""
    for _ in range(60):
        piece = draw.randbytes(draw.choice((1, 80, 3000, 70_000)))
        sent += piece
        ledger.record(run_id, [], piece)
    assert ledger.serial(run_id) == {"text": sent[:65536].decode(errors="replace"), "bytes": len(sent), "truncated": True}
    found, after = b"", 0
    while True:
        page = ledger.serial(run_id, after, 10_007)
        found += base64.b64decode(page["data"])
        assert page["next"] - after <= 10_007 and page["next"] == len(found)
        after = page["next"]
        assert page["bytes"] == len(sent)
        if not page["more"]:
            break
    assert found == sent and after == len(sent)
    assert ledger.serial(run_id, len(sent)) == {"data": "", "next": len(sent), "more": False, "bytes": len(sent)}
    for after, limit in ((-1, 1), (len(sent) + 1, 1), (2**63 - 1, 1), (2**70, 1), (0, 0), (0, 262_145), (True, 1)):
        with pytest.raises(ValueError):
            ledger.serial(run_id, after, limit)
    ledger.finish(run_id, "unknown", [], "engine")
    with ledger._read() as db:
        assert tuple(db.execute("SELECT content,bytes FROM serial").fetchone()) == (sent[:65536], len(sent))


def test_short_output_does_not_leave_a_row_per_word(ledger):
    run_id = begin(ledger)
    for _ in range(1000):
        ledger.record(run_id, [], b"tick\n")
    with ledger._read() as db:
        assert db.execute("SELECT count(*) FROM serial_parts").fetchone()[0] <= 2
    assert ledger.serial(run_id)["bytes"] == 5000


def test_new_output_does_not_look_through_the_old(ledger):
    run_id, steps = begin(ledger), []
    for parts in (10, 1000):
        ledger.record(run_id, [], b"x" * records.SERIAL_PART_BYTES)
        with ledger._db() as db:
            db.executemany("INSERT INTO serial_parts VALUES (?,?,?)", [
                (run_id, records.serial_bytes(db, run_id) + part * 5000, b"x" * 5000) for part in range(parts)])
            count = itertools.count()
            db.set_progress_handler(lambda count=count: next(count) and None, 1)
            records.add_serial(db, run_id, b"x" * 5000)
            db.set_progress_handler(None, 1)
        steps.append(next(count))
    assert steps[1] < steps[0] * 1.5


def test_only_a_running_run_takes_a_batch_and_batches_are_bounded(ledger):
    run_id = queue(ledger)
    with pytest.raises(ValueError, match="not running"):
        ledger.record(run_id, [], b"x")
    ledger.claim("local", run_id)
    event = {"at_ns": 0, "kind": "uart"}
    ledger.record(run_id, [event] * records.MAX_BATCH_EVENTS, b"")
    with pytest.raises(ValueError, match="batch"):
        ledger.record(run_id, [event] * (records.MAX_BATCH_EVENTS + 1), b"")


def test_a_long_record_leaves_the_lists_at_once_and_its_rows_in_steps(ledger, monkeypatch):
    run_id, events = begin(ledger), long_record(14_000)
    store(ledger, run_id, events)
    ledger.record(run_id, [], b"x" * 6_000_000)
    ledger.settle(run_id, "DONE", 1)
    ledger.finish(run_id, "pass", [], "engine")
    with ledger._db() as db:
        ledger._delete_run(db, run_id)
    with pytest.raises(KeyError):
        ledger.get(run_id)
    steps, gaps = 0, []
    monkeypatch.setattr(module.time, "sleep", gaps.append)
    while ledger.purge(5000):
        steps += 1
        with ledger._read() as db:
            left = db.execute("SELECT count(*) FROM events").fetchone()[0]
        assert left == max(0, len(events) - 5000 * steps)
    assert steps == len(gaps) == 2  # Others write in between.
    with ledger._read() as db:
        for table in ("events", "serial_parts", "marks", "work"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    assert ledger.purge() is False


def test_reclaim_counts_long_records_and_what_removed_runs_left(ledger):
    runs = []
    for _ in range(3):
        runs.append(begin(ledger))
        store(ledger, runs[-1], long_record(12_000), 5000)
        ledger.finish(runs[-1], "pass", [], "engine")
    before = ledger.retained_bytes()
    assert ledger.reclaim(REVISION, 100_000_000) == 0
    assert ledger.retained_bytes() == before
    freed = ledger.reclaim(REVISION, 1)
    assert freed == before - ledger.retained_bytes() > 0
    assert [run["id"] for run in ledger.recent(REVISION)] == [runs[2], runs[1]]
    with ledger._db() as db:
        ledger._delete_run(db, runs[1])
    # Nobody waits until the pieces are gone, and nobody pays for them meanwhile.
    promised, room = ledger.retained_bytes(), ledger.path.stat().st_size
    assert promised < before - freed
    has_more = True
    while has_more:
        has_more = ledger.purge()
        assert ledger.retained_bytes() <= promised
    with ledger._read() as db:
        assert ledger._database_bytes(db) == ledger.retained_bytes() < room // 2
    assert ledger.get(runs[2])


# Older ledgers

def without_work(root):
    with sqlite3.connect(root / "ledger.sqlite3") as db:
        for table in ("work", "serial_parts", "marks"):
            db.execute(f"DROP TABLE {table}")


def test_a_reader_answers_for_a_ledger_that_never_had_work(ledger):
    waiting, run_id = queue(ledger, asked=None), queue(ledger, asked=None)
    ledger.claim("local", run_id)
    ledger.append(run_id, [{"at_ns": 0, "kind": "gpio", "gpio": 4, "level": 1}])
    without_work(ledger.root)
    before = ledger.path.read_bytes()
    reader = Reader(ledger.root)
    followed = reader.followed(run_id)
    assert (followed["events"], followed["work"], followed["status"]) == (1, None, "running")
    assert [run["id"] for run in reader.open_and_recent()] == [run_id, waiting]
    assert reader.endings([run_id]) == {} and reader.levels(run_id) == {4: 1}
    assert ledger.path.read_bytes() == before


OLD_LEDGER = f"""
    CREATE TABLE assignments (revision TEXT NOT NULL, ref TEXT NOT NULL, target TEXT NOT NULL, image TEXT NOT NULL, PRIMARY KEY(revision, ref));
    CREATE TABLE uploads (revision TEXT NOT NULL, ref TEXT NOT NULL, image TEXT NOT NULL, uploaded REAL NOT NULL, from_revision TEXT, PRIMARY KEY(revision, ref));
    CREATE TABLE scenarios (revision TEXT NOT NULL, ref TEXT NOT NULL, id TEXT NOT NULL, digest TEXT NOT NULL, scenario TEXT NOT NULL, PRIMARY KEY(revision, ref, id));
    CREATE TABLE runs (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, revision TEXT NOT NULL, design_sha256 TEXT NOT NULL, ref TEXT NOT NULL,
        target TEXT NOT NULL, image TEXT NOT NULL, scenario TEXT NOT NULL, digest TEXT NOT NULL, kind TEXT NOT NULL, origin TEXT NOT NULL,
        status TEXT NOT NULL, checks TEXT NOT NULL, engine TEXT NOT NULL, claimed REAL, circuit_sha256 TEXT, finished REAL,
        trace_bytes INTEGER NOT NULL DEFAULT 0, submitted REAL);
    CREATE TABLE events (run_id TEXT NOT NULL, seq INTEGER NOT NULL, event TEXT NOT NULL, PRIMARY KEY(run_id, seq));
    CREATE TABLE serial (run_id TEXT PRIMARY KEY, content BLOB NOT NULL, bytes INTEGER NOT NULL);
    CREATE TABLE commands (seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, command TEXT NOT NULL, dispatched INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE exceptions (seq INTEGER PRIMARY KEY AUTOINCREMENT, revision TEXT NOT NULL, record TEXT NOT NULL);
    CREATE TABLE run_transitions (seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, transition TEXT NOT NULL);
    CREATE TABLE command_faults (run_id TEXT PRIMARY KEY);
    INSERT INTO assignments VALUES ('{REVISION}', 'U1', 'target', '{IMAGE}');
    INSERT INTO scenarios VALUES ('{REVISION}', 'U1', 's', 'digest', '{{"end_ns":10,"id":"s"}}');
    INSERT INTO runs VALUES (1, 'passed', '{REVISION}', '{DESIGN}', 'U1', 'target', '{IMAGE}', '{{"end_ns":10,"id":"s"}}', 'digest', 'qualification',
        'hosted', 'pass', '[{{"status":"pass"}}]', 'engine', 100.0, NULL, 102.5, 40, 99.0);
    INSERT INTO runs VALUES (2, 'recorded', '{REVISION}', '{DESIGN}', 'U1', 'target', '{IMAGE}', '{{"end_ns":10,"id":"s"}}', 'digest', 'start',
        'hosted', 'error', '[]', 'engine', 100.0, NULL, 101.0, 40, 99.0);
    INSERT INTO run_transitions VALUES (1, 'passed', 'start'), (2, 'passed', 'finish');
    INSERT INTO events VALUES ('passed', 1, '{{"at_ns":3,"gpio":4,"kind":"gpio","level":1}}'), ('passed', 2, '{{"at_ns":5,"gpio":4,"kind":"gpio","level":0}}');
    INSERT INTO serial VALUES ('passed', CAST('READY' AS BLOB), 70000);
"""


def test_a_ledger_of_the_version_before_opens_with_the_same_evidence(tmp_path):
    with sqlite3.connect(tmp_path / "ledger.sqlite3") as db:
        db.executescript(OLD_LEDGER)
    ledger = Ledger(tmp_path)
    run = {"seq": 1, "id": "passed", "revision": REVISION, "design_sha256": DESIGN, "ref": "U1", "target": "target",
           "image": IMAGE, "scenario": {"end_ns": 10, "id": "s"}, "digest": "digest", "kind": "qualification",
           "origin": "hosted", "status": "pass", "checks": [{"status": "pass"}], "engine": "engine", "circuit_sha256": None}
    assert ledger.snapshot(REVISION) == {
        "assignments": {"U1": {"target": "target", "image": IMAGE}},
        "scenarios": {"U1": {"s": {"digest": "digest", "scenario": {"end_ns": 10, "id": "s"}}}},
        "runs": [run], "history": [{**run, "started_order": 1, "finished_order": 2}], "exceptions": []}
    assert ledger.usage("passed") == {"status": "pass", "started_at": 100, "finished_at": 102, "duration_ms": 2500}
    assert ledger.serial("passed") == {"text": "READY", "bytes": 70000, "truncated": True}
    assert ledger.serial("passed", 2) == {"data": base64.b64encode(b"ADY").decode(), "next": 5, "more": False, "bytes": 70000}
    followed = Reader(tmp_path).followed("recorded")
    assert (followed["work"], followed["events"], ledger.endings(["recorded"])) == (None, 0, {})
    assert ledger.snapshot(REVISION)["runs"] == [run]  # Nothing of the above has left a trace in the evidence.
