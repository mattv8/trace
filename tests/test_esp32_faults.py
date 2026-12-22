import copy
from collections import UserList

import pytest
from esp32_fixtures import good_run

from tracecad import pintrace


@pytest.mark.parametrize("text", [
    "", "t=0:stall=pro", "t=60000000000:stall=app", "gpio0=H+0:stall=both",
    "gpio39=H#16+60000000000:reset=dig", "t=1:reset=mwdt0-sys",
    "t=1:reset=mwdt1-sys", "t=1:reset=mwdt0-cpu", "t=1:reset=mwdt1-cpu",
    "t=1:reset=rtcwdt-sys", "t=1:reset=rtcwdt-rtc",
    "t=1:en-low=1", "t=1:en-low=10000000000", "t=1:brownout",
    "t=1:poke=gpio.out.0=0", "t=1:poke=gpio.enable.39=1",
    "t=1:poke=gpio.out_sel.39=511", "t=1:poke=rmt.idle_level.7=1",
    "t=1:poke=rmt.idle_enable.0=0", "t=1:poke=rmt.end_marker.7=0",
    "gpio25=H#2+1:ap=on", "gpio25=H+0:ap=off",
    ";".join(["t=1:brownout"] * 8),
])
def test_schedule_round_trip(text):
    from tracecad.esp32.faults import encode, parse

    values = parse(text)
    assert encode(values) == text
    assert parse(encode(values)) == values


@pytest.mark.parametrize("text", [
    "t=00:brownout", "t=01:brownout", "t=60000000001:brownout", "t=-1:brownout",
    "gpio00=H+0:brownout", "gpio40=H+0:brownout", "gpio25=H#1+0:brownout",
    "gpio25=H#0+0:brownout", "gpio25=H#17+0:brownout", "gpio25=h+0:brownout",
    "gpio25=H+60000000001:brownout", "t=0:en-low=0", "t=0:en-low=10000000001",
    "t=0:STALL=pro", "t=0:stall=PRO", "t=0:reset=bad", "t=0:ap=OFF",
    "t=0:poke=gpio.out.40=0", "t=0:poke=gpio.out.1=2",
    "t=0:poke=gpio.out_sel.1=512", "t=0:poke=rmt.idle_level.8=0",
    "t=0:poke=rmt.idle_enable.1=2", "t=0:poke=rmt.end_marker.1=1",
    "t=0:poke=other.0=0", "t=0:brownout,", "t=0:brownout ", "'t=0:brownout'",
    "t=0:brownout;", ";".join(["t=0:brownout"] * 9),
])
def test_schedule_rejects_invalid_or_noncanonical(text):
    from tracecad.esp32.faults import parse

    with pytest.raises(ValueError):
        parse(text)


def test_encode_revalidates_mutated_fault_and_rejects_too_many_entries():
    from tracecad.esp32.faults import encode, parse

    fault = parse("gpio25=H+1:poke=gpio.out.25=0")[0]
    fault.action.value = 2
    with pytest.raises(ValueError):
        encode([fault])
    with pytest.raises(ValueError):
        encode(parse("t=0:brownout") * 9)


def test_encode_accepts_valid_sequence_not_only_list():
    from tracecad.esp32.faults import encode, parse

    assert encode(UserList(parse("t=0:brownout"))) == "t=0:brownout"


def test_intervention_declares_steering():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import intervention, parse

    fault = parse("gpio25=H+1:poke=gpio.out.25=0")[0]
    mark = tap.FaultMark(index=0, t_ns=123, events_before=0, events_inside=0,
                         resets=[], writes=[tap.FaultWrite(gpio=25, field="out")])
    on = intervention(fault, 0, image_sha256="a" * 64, mark=mark)
    off = intervention(fault, 0, image_sha256="a" * 64, mark=None)
    assert on.id == "fault-0-poke" and on.kind == "guest-state" and on.count == 1
    assert on.confirmed_by == "tap W GPIO25 out" and on.image_sha256 == "a" * 64
    assert off.count == 0 and off.confirmed_by is None
    assert intervention(parse("t=0:brownout")[0], 1, image_sha256="a" * 64, mark=mark).kind == "environment"


def _event(time, gpio, drive):
    return pintrace.PinEvent(t_ns=time, gpio=gpio, drive=drive, pull="none", source="gpio", timed_by="cpu")


def _trace(events, duration=100):
    trace = good_run().decoded.trace
    trace.duration_ns = duration
    trace.initial = {str(pin): pintrace.PinState(drive="low", pull="none") for pin in (25, 26, 27, 32)}
    trace.events = sorted(events, key=lambda event: event.t_ns)
    return trace


@pytest.mark.parametrize(("events", "expected"), [
    ([_event(10, 25, "high"), _event(80, 25, "low")], [(25, 70, 90)]),
    ([_event(10, 25, "high"), _event(40, 25, "hiz")], [(25, 30, 90)]),
    ([_event(10, 25, "high"), _event(40, 25, "unknown")], [(25, None, 90)]),
    ([_event(10, 25, "high"), _event(40, 25, "unknown"), _event(80, 25, "low")], [(25, 70, 90)]),
    ([_event(10, 25, "high"), _event(40, 25, "unknown"),
      _event(60, 25, "high"), _event(80, 25, "low")], [(25, 70, 90)]),
    ([_event(10, 25, "high")], [(25, None, 90)]),
    ([_event(10, 25, "high"), _event(40, 27, "high"), _event(80, 25, "low"),
      _event(90, 27, "low")], [(25, 70, 90), (27, 50, 60)]),
    ([_event(5, 27, "high"), _event(10, 25, "high"),
      _event(80, 25, "low"), _event(90, 27, "low")], [(25, 70, 90), (27, 85, 95)]),
    ([_event(10, 25, "high"), _event(40, 27, "high"), _event(40, 27, "low"),
      _event(80, 25, "low")], [(25, 70, 90), (27, 0, 60)]),
])
def test_closures_are_conservative(events, expected):
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import closures

    trace = _trace(events)
    mark = tap.FaultMark(index=0, t_ns=30, events_before=sum(e.t_ns < 30 for e in trace.events),
                         events_inside=0, resets=[])
    found = closures(trace, name="fault", trigger_gpio=25, mark=mark)
    assert [(item.gpio, item.closure_ns, item.window_ns) for item in found] == expected
    assert all(item.fault == "fault" for item in found)


def test_trigger_pad_not_closed_raises():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import closures

    with pytest.raises(ValueError):
        closures(_trace([_event(10, 25, "high"), _event(20, 25, "low")]),
                 name="fault", trigger_gpio=25,
                 mark=tap.FaultMark(index=0, t_ns=30, events_before=2, events_inside=0, resets=[]))


def test_trigger_pad_unknown_at_fault_keeps_open_closure():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import closures

    trace = _trace([_event(10, 25, "high"), _event(20, 25, "unknown"), _event(80, 25, "low")])
    mark = tap.FaultMark(index=0, t_ns=30, events_before=2, events_inside=0, resets=[])
    assert closures(trace, name="fault", trigger_gpio=25, mark=mark)[0].closure_ns == 70


def _fault_run():
    return _marked_run()


def test_fault_scenario_good_runs():
    from tracecad.esp32.faults import parse, scenario

    result = scenario("A6", "stall", parse("gpio25=H+100000000:stall=pro")[0],
                      [_fault_run() for _ in range(3)])
    assert result.passed, result.checks
    assert result.id == "A6" and result.reproducibility == "shape" and result.runs == 3
    assert [(item.gpio, item.closure_ns) for item in result.closures] == [
        (25, 250_000_000), (27, 250_000_000), (32, 2_200_000_000)]


@pytest.mark.parametrize(("change", "check"), [
    ("few", "runs"), ("timeout", "complete"), ("truncated", "complete"),
    ("unmodelled", "modelled"), ("shape", "shape"), ("no-fired", "fired"),
    ("twice", "fired"), ("no-reset", "action-observed"), ("different", "closures-equal"),
    ("not-high", "trigger-pad-high"),
])
def test_fault_scenario_fails_named_check(change, check):
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import parse, scenario

    runs = [_fault_run() for _ in range(3)]
    fault = parse("gpio25=H+100000000:reset=dig" if change == "no-reset"
                  else "gpio25=H+100000000:stall=pro")[0]
    if change == "few":
        runs.pop()
    elif change == "timeout":
        runs[0].status = "timed-out"
    elif change == "truncated":
        runs[0].decoded.truncated = True
    elif change == "unmodelled":
        runs[0].decoded.unmodelled.append(tap.Unmodelled(t_ns=1, block="x", offset=0, value=0))
    elif change == "shape":
        runs[0].decoded.trace.events[1].source = "different"
    elif change == "no-fired":
        runs[0].decoded.faults = []
    elif change == "twice":
        runs[0].decoded.faults *= 2
    elif change == "different":
        [event for event in runs[0].decoded.trace.events if event.gpio == 25][-1].t_ns += 1
    elif change == "not-high":
        runs[0].decoded.faults[0].t_ns = 200_000_000
        runs[0].decoded.faults[0].events_before = 0
    result = scenario("A6", "fault", fault, runs)
    assert not result.passed
    assert next(item for item in result.checks if item.name == check).status != "pass"


def test_scenario_rejects_time_trigger():
    from tracecad.esp32.faults import parse, scenario

    with pytest.raises(ValueError):
        scenario("A6", "fault", parse("t=1:stall=pro")[0], [_fault_run() for _ in range(3)])


def test_reset_action_needs_a_reset_recorded_inside_the_pair():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import parse, scenario

    fault = parse("gpio25=H+100000000:reset=dig")[0]
    record = tap.FaultReset(mask=1, pro_cause="SW", app_cause="SW")
    absent = scenario("A7", "reset", fault, [_marked_run() for _ in range(3)])
    present = scenario("A7", "reset", fault, [_marked_run(resets=[record]) for _ in range(3)])
    assert next(item for item in absent.checks if item.name == "action-observed").status == "fail"
    assert present.passed, present.checks


@pytest.mark.parametrize(("resets", "injected_by", "passes"), [
    ([(100, "POWERON")], "test", True),
    ([(100, "POWERON")], "firmware", True),
    ([(100, "SW")], "test", False),
    ([(99, "POWERON")], "test", False),
    ([(101, "POWERON")], "test", False),
    ([(100, "POWERON"), (100, "POWERON")], "test", False),
    ([(100, "POWERON"), (100, "SW")], "test", False),
    ([], "test", False),
])
def test_en_low_needs_exactly_one_power_on_reset_at_hold(resets, injected_by, passes):
    from tracecad.esp32.faults import parse, scenario

    fault = parse("gpio25=H+100000000:en-low=100")[0]
    runs = [_marked_run(inside=[_event(1_100_000_000, 25, "low")]) for _ in range(3)]
    for run in runs:
        for offset, cause in resets:
            run.decoded.trace.resets.append(
                pintrace.ResetEvent(t_ns=1_100_000_000 + offset, cause=cause, scope="power-on", injected_by=injected_by))
    result = scenario("A7", "en-low", fault, runs)
    status = next(item for item in result.checks if item.name == "action-observed").status
    assert (status == "pass") is passes


def test_empty_and_malformed_runs_do_not_raise():
    from tracecad.esp32.faults import parse, scenario

    fault = parse("gpio25=H+1:stall=pro")[0]
    result = scenario("A6", "fault", fault, [])
    assert not result.passed and result.closures == []
    run = _fault_run()
    run.decoded.trace.events[0].t_ns = "invalid"
    result = scenario("A6", "fault", fault, [run, run, run])
    assert not result.passed


def _marked_run(*, before=(), inside=(), after=(), writes=(), resets=()):
    """A good run with a fault mark at 1.1 s; events at that time are split by position."""
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import FaultRun

    base = good_run()
    trace = base.decoded.trace
    mark_time = 1_100_000_000
    trace.events.extend(copy.deepcopy([*before, *inside, *after]))
    trace.events.sort(key=lambda event: event.t_ns)
    events_before = sum(event.t_ns < mark_time for event in trace.events) + len(before)
    for record in resets:
        trace.resets.append(pintrace.ResetEvent(t_ns=mark_time, cause=record.pro_cause, scope="digital", injected_by="test"))
    base.decoded.faults = [tap.FaultMark(index=0, t_ns=mark_time, events_before=events_before,
                                         events_inside=len(inside), resets=list(resets), writes=list(writes))]
    return FaultRun(decoded=base.decoded, status="ended")


@pytest.mark.parametrize(("before", "inside", "after", "expected"), [
    # the fault begins before the same-timestamp reopen: it interrupts the first closure
    ([], [_event(1_100_000_000, 25, "low"), _event(1_100_000_000, 25, "high")],
     [_event(1_100_000_005, 25, "low")], [100_000_000, 5]),
    # the fault begins after the same-timestamp reopen: the closure in progress is the 5 ns one
    ([_event(1_100_000_000, 25, "low"), _event(1_100_000_000, 25, "high")], [],
     [_event(1_100_000_005, 25, "low")], [5]),
    # the fault begins before a same-timestamp low: the 100 ms closure is interrupted
    ([], [_event(1_100_000_000, 25, "low")], [], [100_000_000]),
])
def test_fault_time_ordering_with_same_timestamp_pad_events(before, inside, after, expected):
    from tracecad.esp32.faults import parse, scenario

    runs = [_marked_run(before=before, inside=inside, after=after) for _ in range(3)]
    result = scenario("A6", "fault", parse("gpio25=H+100000000:stall=pro")[0], runs)
    assert result.passed, result.checks
    assert [row.closure_ns for row in result.closures if row.gpio == 25] == expected


def test_trigger_rise_at_fault_time_opens_the_trigger_closure():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import closures

    trace = _trace([_event(30, 25, "high"), _event(80, 25, "low")])
    mark = tap.FaultMark(index=0, t_ns=30, events_before=1, events_inside=0, resets=[])
    found = closures(trace, name="fault", trigger_gpio=25, mark=mark)
    assert [(item.gpio, item.closure_ns, item.window_ns) for item in found] == [(25, 50, 70)]


@pytest.mark.parametrize("text", ["gpio25=H#2+100000000:stall=pro", "gpio25=H+99999999:stall=pro"])
def test_declared_trigger_must_match_actual_edge_and_offset(text):
    from tracecad.esp32.faults import parse, scenario

    result = scenario("A6", "fault", parse(text)[0], [_marked_run() for _ in range(3)])
    assert next(check for check in result.checks if check.name == "trigger").status == "fail"


def test_poke_requires_observed_matching_write_and_confirmation():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import intervention, parse, scenario

    fault = parse("gpio25=H+100000000:poke=gpio.out.25=0")[0]
    runs = [_marked_run() for _ in range(3)]
    result = scenario("A9", "poke", fault, runs)
    assert next(check for check in result.checks if check.name == "action-observed").status == "fail"
    declaration = intervention(fault, 0, image_sha256="a" * 64, mark=runs[0].decoded.faults[0])
    assert declaration.count == 1 and declaration.confirmed_by is None
    for run in runs:
        run.decoded.faults[0].writes.append(tap.FaultWrite(gpio=25, field="out"))
    result = scenario("A9", "poke", fault, runs)
    assert result.passed, result.checks
    assert "25" in intervention(fault, 0, image_sha256="a" * 64,
                                mark=runs[0].decoded.faults[0]).confirmed_by


def test_intervention_description_uses_plain_words():
    from tracecad.esp32.faults import intervention, parse

    fault = parse("gpio25=H+100000000:poke=gpio.out.25=0")[0]
    description = intervention(fault, 0, image_sha256="a" * 64, mark=None).description
    assert "GPIO 25" in description and "output" in description
    assert "gpio.out.25" not in description and "gpio25=H" not in description


def test_unrelated_later_reset_cannot_prove_reset_action():
    from tracecad.esp32.faults import parse, scenario

    runs = [_marked_run() for _ in range(3)]
    for run in runs:
        run.decoded.trace.resets.append(pintrace.ResetEvent(t_ns=1_100_000_001, cause="reset", scope="digital", injected_by="test"))
    result = scenario("A7", "reset", parse("gpio25=H+100000000:reset=dig")[0], runs)
    assert next(check for check in result.checks if check.name == "action-observed").status == "fail"


def test_encode_takes_one_bounded_snapshot():
    from collections.abc import Sequence

    from tracecad.esp32.faults import encode, parse

    fault = parse("t=0:brownout")[0]

    class Dishonest(Sequence):
        def __len__(self):
            return 1

        def __getitem__(self, index):
            if index < 9:
                return fault
            raise IndexError

    with pytest.raises(ValueError):
        encode(Dishonest())


def test_encode_does_not_repeat_sequence_traversal():
    from collections.abc import Sequence

    from tracecad.esp32.faults import encode, parse

    valid = parse("t=0:brownout")[0]

    class Changes(Sequence):
        traversals = 0

        def __len__(self):
            return 1

        def __getitem__(self, index):
            raise IndexError

        def __iter__(self):
            self.traversals += 1
            return iter([valid] if self.traversals == 1 else [","])

    source = Changes()
    assert encode(source) == "t=0:brownout"
    assert source.traversals == 1


def test_second_high_occurrence_triggers_at_exact_offset():
    from tracecad.esp32.faults import parse, scenario

    runs = [_marked_run() for _ in range(3)]
    for run in runs:
        trace = run.decoded.trace
        trace.events.extend([_event(1_020_000_000, 25, "low"), _event(1_050_000_000, 25, "high")])
        trace.events.sort(key=lambda event: event.t_ns)
        run.decoded.faults[0].events_before += 2
    result = scenario("A6", "fault", parse("gpio25=H#2+50000000:stall=pro")[0], runs)
    assert next(check for check in result.checks if check.name == "trigger").status == "pass"
    assert result.passed, result.checks
    assert result.closures[0].closure_ns == 200_000_000


def test_malformed_fault_is_reported_not_raised():
    from tracecad.esp32.faults import parse, scenario

    fault = parse("gpio25=H+100000000:stall=pro")[0]
    del fault.trigger
    result = scenario("A6", "fault", fault, [_marked_run() for _ in range(3)])
    assert next(check for check in result.checks if check.name == "fault").status == "fail"


def test_stderr_fired_interface_is_removed():
    from tracecad.esp32 import faults

    assert not hasattr(faults, "fired")
    assert "stderr" not in faults.FaultRun.model_fields


@pytest.mark.parametrize(("action", "write", "accepted"), [
    ("poke=gpio.enable.25=0", (25, "enable"), True),
    ("poke=gpio.enable.25=0", (25, "out"), False),
    ("poke=gpio.enable.25=0", (27, "enable"), False),
    ("poke=rmt.idle_level.0=1", (27, "rmt"), True),
    ("poke=rmt.idle_level.0=1", (27, "out"), False),
])
def test_action_evidence_matches_poke_target(action, write, accepted):
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import parse, scenario

    runs = [_marked_run(writes=[tap.FaultWrite(gpio=write[0], field=write[1])]) for _ in range(3)]
    result = scenario("A9", "poke", parse(f"gpio25=H+100000000:{action}")[0], runs)
    assert (next(item for item in result.checks if item.name == "action-observed").status == "pass") is accepted


@pytest.mark.parametrize("text", ["gpio25=H+-1:stall=pro", "t=1:poke=gpio.out.1=-1",
                                  "t=١:brownout", "t=1:brownout\x00", "t=" + "9" * 5000 + ":brownout"])
def test_unsafe_numeric_and_nul_grammar_is_rejected(text):
    from tracecad.esp32.faults import parse

    with pytest.raises(ValueError):
        parse(text)


def _closure_rows(found):
    return [(item.fault, item.gpio, item.closure_ns, item.window_ns) for item in found]


def test_closure_in_progress_at_fault_on_other_watched_pad_is_listed():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import closures

    trace = _trace([_event(5, 27, "high"), _event(10, 25, "high"), _event(80, 25, "low")])
    mark = tap.FaultMark(index=0, t_ns=30, events_before=2, events_inside=0, resets=[])
    found = closures(trace, name="fault", trigger_gpio=25, mark=mark)
    assert _closure_rows(found) == [("fault", 25, 70, 90), ("fault", 27, None, 95)]


def test_pad_unknown_after_fault_starts_a_suffixed_possible_closure():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import closures

    trace = _trace([_event(10, 25, "high"), _event(40, 27, "unknown"),
                    _event(80, 25, "low"), _event(90, 27, "low")])
    mark = tap.FaultMark(index=0, t_ns=30, events_before=1, events_inside=0, resets=[])
    found = closures(trace, name="fault", trigger_gpio=25, mark=mark)
    assert _closure_rows(found) == [("fault", 25, 70, 90), ("fault (pad state unknown)", 27, 50, 60)]


def test_possible_closure_with_no_later_low_is_null():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import closures

    trace = _trace([_event(10, 25, "high"), _event(40, 27, "unknown"), _event(80, 25, "low")])
    mark = tap.FaultMark(index=0, t_ns=30, events_before=1, events_inside=0, resets=[])
    found = closures(trace, name="fault", trigger_gpio=25, mark=mark)
    assert _closure_rows(found)[1] == ("fault (pad state unknown)", 27, None, 60)


def test_unknown_then_high_then_low_is_one_suffixed_closure():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import closures

    trace = _trace([_event(10, 25, "high"), _event(40, 27, "unknown"), _event(50, 27, "high"),
                    _event(80, 25, "low"), _event(90, 27, "low")])
    mark = tap.FaultMark(index=0, t_ns=30, events_before=1, events_inside=0, resets=[])
    found = closures(trace, name="fault", trigger_gpio=25, mark=mark)
    assert [row for row in _closure_rows(found) if row[1] == 27] == [("fault (pad state unknown)", 27, 50, 60)]


def test_unknown_before_fault_starts_nothing():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import closures

    trace = _trace([_event(10, 25, "high"), _event(20, 27, "unknown"), _event(80, 25, "low")])
    mark = tap.FaultMark(index=0, t_ns=30, events_before=2, events_inside=0, resets=[])
    found = closures(trace, name="fault", trigger_gpio=25, mark=mark)
    assert _closure_rows(found) == [("fault", 25, 70, 90)]


def test_intervention_for_another_entry_declares_no_action():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import intervention, parse

    fault = parse("gpio25=H+1:poke=gpio.out.25=0")[0]
    mark = tap.FaultMark(index=1, t_ns=123, events_before=0, events_inside=0,
                         writes=[tap.FaultWrite(gpio=25, field="out")])
    declared = intervention(fault, 0, image_sha256="a" * 64, mark=mark)
    assert declared.count == 0 and declared.confirmed_by is None


def test_en_low_with_empty_pair_is_not_proven_by_later_reset():
    from tracecad.esp32.faults import parse, scenario

    fault = parse("gpio25=H+100000000:en-low=100")[0]
    runs = [_marked_run() for _ in range(3)]
    for run in runs:
        run.decoded.trace.resets.append(pintrace.ResetEvent(t_ns=1_100_000_100, cause="POWERON", scope="power-on", injected_by="test"))
    result = scenario("A7", "en-low", fault, runs)
    assert next(item for item in result.checks if item.name == "action-observed").status == "fail"


@pytest.mark.parametrize(("scope", "passes"), [("power-on", True), ("digital", False), ("app-cpu", False)])
def test_en_low_release_must_be_a_power_on_scope(scope, passes):
    from tracecad.esp32.faults import parse, scenario

    fault = parse("gpio25=H+100000000:en-low=100")[0]
    runs = [_marked_run(inside=[_event(1_100_000_000, 25, "low")]) for _ in range(3)]
    for run in runs:
        run.decoded.trace.resets.append(
            pintrace.ResetEvent(t_ns=1_100_000_100, cause="POWERON", scope=scope, injected_by="test"))
    result = scenario("A7", "en-low", fault, runs)
    assert (next(item for item in result.checks if item.name == "action-observed").status == "pass") is passes


@pytest.mark.parametrize(("release", "passes"), [
    (_event(1_100_000_000, 25, "low"), True),
    (_event(1_100_000_000, 25, "hiz"), True),
    (_event(1_100_000_000, 25, "unknown"), False),
])
def test_en_low_release_of_trigger_pad_must_be_inside_pair(release, passes):
    from tracecad.esp32.faults import parse, scenario

    fault = parse("gpio25=H+100000000:en-low=100")[0]
    runs = [_marked_run(inside=[copy.deepcopy(release)]) for _ in range(3)]
    for run in runs:
        run.decoded.trace.resets.append(pintrace.ResetEvent(t_ns=1_100_000_100, cause="POWERON", scope="power-on", injected_by="test"))
    result = scenario("A7", "en-low", fault, runs)
    assert (next(item for item in result.checks if item.name == "action-observed").status == "pass") is passes


def test_pad_unknown_from_the_start_starts_no_possible_closure():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import closures

    trace = _trace([_event(10, 25, "high"), _event(40, 27, "unknown"), _event(50, 27, "unknown"),
                    _event(80, 25, "low")])
    trace.initial["27"] = pintrace.PinState(drive="unknown", pull="none")
    mark = tap.FaultMark(index=0, t_ns=30, events_before=1, events_inside=0, resets=[])
    found = closures(trace, name="fault", trigger_gpio=25, mark=mark)
    assert _closure_rows(found) == [("fault", 25, 70, 90)]


def test_en_low_requires_release_while_trigger_closure_is_open_through_unknown():
    from tracecad.esp32.faults import parse, scenario

    fault = parse("gpio25=H+100000000:en-low=100")[0]
    runs = [_marked_run() for _ in range(3)]
    for run in runs:
        trace = run.decoded.trace
        trace.events.append(_event(1_050_000_000, 25, "unknown"))
        trace.events.sort(key=lambda event: event.t_ns)
        run.decoded.faults[0].events_before += 1
        trace.resets.append(pintrace.ResetEvent(t_ns=1_100_000_100, cause="POWERON", scope="power-on", injected_by="test"))
    result = scenario("A7", "en-low", fault, runs)
    assert next(item for item in result.checks if item.name == "action-observed").status == "fail"


def test_fault_name_with_possible_suffix_is_rejected():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import closures, parse, scenario

    trace = _trace([_event(10, 25, "high"), _event(80, 25, "low")])
    mark = tap.FaultMark(index=0, t_ns=30, events_before=1, events_inside=0, resets=[])
    with pytest.raises(ValueError):
        closures(trace, name="fault (pad state unknown)", trigger_gpio=25, mark=mark)
    result = scenario("A6", "fault (pad state unknown)", parse("gpio25=H+100000000:stall=pro")[0],
                      [_fault_run() for _ in range(3)])
    assert not result.passed
    assert next(item for item in result.checks if item.name == "fault").status == "fail"
