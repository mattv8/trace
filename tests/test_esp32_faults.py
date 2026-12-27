import copy
from collections import UserList
from pathlib import Path

import pytest
from esp32_fixtures import good_run

from tracecad import pintrace


@pytest.mark.parametrize("text", [
    "", "t=1:stall=pro", "t=60000000000:stall=app", "gpio0=H+0:stall=both",
    "gpio39=H#16+60000000000:reset=dig", "t=1:reset=mwdt0-sys",
    "t=1:reset=mwdt1-sys", "t=1:reset=mwdt0-cpu", "t=1:reset=mwdt1-cpu",
    "t=1:reset=rtcwdt-sys", "t=1:reset=rtcwdt-rtc",
    "t=1:reset=poweron", "t=1:brownout",
    "t=1:poke=gpio.out.0=0", "t=1:poke=gpio.enable.39=1",
    "t=1:poke=gpio.out_sel.39=511", "t=1:poke=rmt.idle_level.7=1",
    "t=1:poke=rmt.idle_enable.0=0", "t=1:poke=rmt.end_marker.7=0",
])
def test_schedule_round_trip(text):
    from tracecad.esp32.faults import encode, parse

    values = parse(text)
    assert encode(values) == text
    assert parse(encode(values)) == values


@pytest.mark.parametrize("text", [
    "t=00:brownout", "t=01:brownout", "t=900000000001:brownout", "t=-1:brownout",
    "gpio00=H+0:brownout", "gpio40=H+0:brownout", "gpio25=H#1+0:brownout",
    "gpio25=H#0+0:brownout", "gpio25=H#17+0:brownout", "gpio25=h+0:brownout",
    "gpio25=H+900000000001:brownout",
    "t=0:STALL=pro", "t=0:stall=PRO", "t=0:reset=bad", "t=0:ap=OFF",
    "t=0:poke=gpio.out.40=0", "t=0:poke=gpio.out.1=2",
    "t=0:poke=gpio.out_sel.1=512", "t=0:poke=rmt.idle_level.8=0",
    "t=0:poke=rmt.idle_enable.1=2", "t=0:poke=rmt.end_marker.1=1",
    "t=0:poke=other.0=0", "t=0:brownout,", "t=0:brownout ", "'t=0:brownout'",
    "t=0:brownout;", ";".join(["t=0:brownout"] * 9),
    "t=1:brownout;t=2:brownout", "t=0:brownout;t=0:stall=pro",
    "gpio25=H#2+1:ap=on", "gpio25=H+0:ap=off", "t=0:ap=on", "t=0:ap=off",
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
        encode(parse("t=1:brownout") * 9)


def test_encode_refuses_a_list_of_two_faults():
    from tracecad.esp32.faults import encode, parse

    first, second = parse("t=1:brownout")[0], parse("t=2:brownout")[0]
    with pytest.raises(ValueError):
        encode([first, second])


def test_encode_accepts_valid_sequence_not_only_list():
    from tracecad.esp32.faults import encode, parse

    assert encode(UserList(parse("t=1:brownout"))) == "t=1:brownout"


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
    assert intervention(parse("t=1:brownout")[0], 1, image_sha256="a" * 64, mark=mark).kind == "environment"


def test_profile_rmt_confirmation_requires_the_declared_channel_pad():
    from tracecad.circuits.registry import legacy_acceptance_profile
    from tracecad.esp32 import faults, tap

    profile = legacy_acceptance_profile()
    fault = faults.parse("gpio25=H+1:poke=rmt.idle_level.0=1")[0]
    mark = tap.FaultMark(index=0, t_ns=123, events_before=0, events_inside=0,
                         resets=[], writes=[tap.FaultWrite(gpio=27, field="rmt", source="sig87")])
    intervention = faults.intervention(fault, 0, image_sha256="a" * 64, mark=mark, profile=profile)
    assert intervention.confirmed_by is None


def _event(time, gpio, drive):
    return pintrace.PinEvent(t_ns=time, gpio=gpio, drive=drive, pull="none", source="gpio", timed_by="cpu")


def _trace(events, duration=100):
    trace = good_run().decoded.trace
    trace.duration_ns = duration
    trace.initial = {str(pin): pintrace.PinState(drive="low", pull="none") for pin in (25, 26, 27, 32)}
    trace.events = sorted(events, key=lambda event: event.t_ns)
    return trace


def test_closures_watch_profile_pins():
    from tracecad.esp32 import faults, tap

    trace = _trace([_event(10, 25, "high"), _event(30, 26, "high"), _event(40, 26, "low")])
    mark = tap.FaultMark(index=0, t_ns=20, events_before=1, events_inside=0)
    rows = faults.closures(trace, name="custom", trigger_gpio=25, mark=mark, watched_pins=(25, 26))
    assert [row.gpio for row in rows] == [25, 26]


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


def test_fault_scenario_uses_profile_closure_pins():
    from tracecad.circuits.registry import legacy_acceptance_profile
    from tracecad.esp32.faults import parse, scenario

    legacy = legacy_acceptance_profile()
    profile = legacy.model_copy(update={"pulses": legacy.pulses[:2]})
    result = scenario("custom", "stall", parse("gpio25=H+100000000:stall=pro")[0],
                      [_fault_run() for _ in range(3)], profile=profile)
    assert [item.gpio for item in result.closures] == [25, 27]


@pytest.mark.parametrize(("change", "check"), [
    ("few", "runs"), ("timeout", "complete"), ("truncated", "complete"),
    ("unmodelled", "modelled"), ("shape", "shape"), ("no-fired", "fired"),
    ("twice", "fired"), ("no-reset", "action-observed"), ("closure", "closures-agree"),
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
    elif change == "closure":
        # The pad of GPIO 27 is absent from the first run: its closure is missing there.
        runs[0].decoded.trace.events = [event for event in runs[0].decoded.trace.events if event.gpio != 27]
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


# The decoded record each reset kind produces: (mask, PRO cause, APP cause). None: that CPU keeps
# its previous cause, which is not checked.
EXPECTED_RESETS = {
    "dig": (0x7, "SW", "SW"),
    "mwdt0-sys": (0x7, "TG0WDT_SYS", "TG0WDT_SYS"),
    "mwdt1-sys": (0x7, "TG1WDT_SYS", "TG1WDT_SYS"),
    "mwdt0-cpu": (0x1, "TGWDT_CPU", None),
    "mwdt1-cpu": (0x2, None, "TGWDT_CPU"),
    "rtcwdt-sys": (0x7, "RTCWDT_SYS", "RTCWDT_SYS"),
    "rtcwdt-rtc": (0xF, "RTCWDT_RTC", "RTCWDT_RTC"),
    "poweron": (0xF, "POWERON", "POWERON"),
}
KEPT_CAUSE = "POWERON"


def _reset_record(kind):
    from tracecad.esp32 import tap

    mask, pro_cause, app_cause = EXPECTED_RESETS[kind]
    return tap.FaultReset(mask=mask, pro_cause=pro_cause or KEPT_CAUSE, app_cause=app_cause or KEPT_CAUSE)


def _status(result, name):
    return next(item for item in result.checks if item.name == name).status


@pytest.mark.parametrize("kind", list(EXPECTED_RESETS))
def test_reset_kind_is_confirmed_by_its_own_record(kind):
    from tracecad.esp32.faults import parse, scenario

    fault = parse(f"gpio25=H+100000000:reset={kind}")[0]
    result = scenario("A7", "reset", fault, [_marked_run(resets=[_reset_record(kind)]) for _ in range(3)])
    assert _status(result, "action-observed") == "pass", result.checks


@pytest.mark.parametrize(("requested", "actual"), [
    (requested, actual) for requested in EXPECTED_RESETS for actual in EXPECTED_RESETS if requested != actual
])
def test_reset_of_another_kind_inside_the_pair_is_refused(requested, actual):
    from tracecad.esp32.faults import parse, scenario

    fault = parse(f"gpio25=H+100000000:reset={requested}")[0]
    result = scenario("A7", "reset", fault, [_marked_run(resets=[_reset_record(actual)]) for _ in range(3)])
    assert _status(result, "action-observed") == "fail"


def test_two_resets_inside_the_pair_are_refused():
    from tracecad.esp32.faults import parse, scenario

    fault = parse("gpio25=H+100000000:reset=dig")[0]
    runs = [_marked_run(resets=[_reset_record("dig"), _reset_record("dig")]) for _ in range(3)]
    assert _status(scenario("A7", "reset", fault, runs), "action-observed") == "fail"


@pytest.mark.parametrize(("inside", "expected"), [
    ((), "fail"),
    ((_event(1_100_000_000, 25, "hiz").model_copy(update={"source": "reset-pad"}),), "pass"),
])
def test_profile_digital_reset_requires_trigger_pad_reset_observation(inside, expected):
    from tracecad.circuits.registry import legacy_acceptance_profile
    from tracecad.esp32.faults import parse, scenario

    fault = parse("gpio25=H+100000000:reset=dig")[0]
    runs = [_marked_run(inside=inside, resets=[_reset_record("dig")]) for _ in range(3)]
    result = scenario("reset", "reset", fault, runs, profile=legacy_acceptance_profile())
    assert _status(result, "action-observed") == expected


def test_profile_digital_reset_requires_every_high_pulse_pad_to_reset():
    from tracecad.circuits.registry import legacy_acceptance_profile
    from tracecad.esp32.faults import parse, scenario

    fault = parse("gpio25=H+100000000:reset=dig")[0]
    runs = [_marked_run(before=[_event(1_100_000_000, 27, "high")],
                        inside=[_event(1_100_000_000, 25, "hiz").model_copy(update={"source": "reset-pad"})],
                        resets=[_reset_record("dig")])
            for _ in range(3)]
    assert _status(scenario("reset", "reset", fault, runs, profile=legacy_acceptance_profile()),
                   "action-observed") == "fail"


@pytest.mark.parametrize(("pad_state", "expected"), [
    ("X N iomux0", "fail"),
    ("Z N reset-pad", "pass"),
    ("Z X reset-oe", "pass"),
    ("X X hold", "pass"),
])
def test_decoded_profile_reset_requires_reset_provenance(pad_state, expected):
    from tracecad.esp32 import faults, tap
    from tracecad.esp32.acceptance_profile import parse_profile

    profile = parse_profile((Path(__file__).resolve().parents[1]
                             / "firmware/esp32_profile_example/acceptance.json").read_bytes())
    lines = ["trace-tap 1", *(f"P 0 {pin} X N none c" for pin in range(40)), "R 0 f 1 1",
             "P 1000000000 18 H N sig89 p", "F 1050000000 0 begin", "R 1050000000 7 3 3",
             f"P 1050000000 18 {pad_state} c", "F 1050000000 0 end", "P 1100000000 18 L N gpio c"]
    decoded = tap.decode("\n".join(lines) + "\n", pins=(18, 19, 33), duration_ns=9_000_000_000,
                         method="emulated-peripheral", sequence_pads=(18, 19))
    run = faults.FaultRun(decoded=decoded, status="ended")
    result = faults.scenario("reset", "reset", faults.parse(f"{profile.trigger}:reset=dig")[0],
                             [run, run, run], profile=profile)
    assert _status(result, "action-observed") == expected


def test_right_reset_outside_the_pair_is_refused():
    from tracecad.esp32.faults import parse, scenario

    runs = [_marked_run() for _ in range(3)]
    for run in runs:
        run.decoded.trace.resets.append(
            pintrace.ResetEvent(t_ns=1_100_000_000, cause="SW", scope="digital", injected_by="firmware"))
    fault = parse("gpio25=H+100000000:reset=dig")[0]
    assert _status(scenario("A7", "reset", fault, runs), "action-observed") == "fail"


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
    base.decoded.sequence = ["F0 begin", "F0 end"]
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


@pytest.mark.parametrize("text", ["gpio25=H#2+100000000:stall=pro", "gpio25=H+99999991:stall=pro"])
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

    fault = parse("t=1:brownout")[0]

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

    valid = parse("t=1:brownout")[0]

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
    assert encode(source) == "t=1:brownout"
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
    # A pulse generator write confirms channel 0 only from a pad routed to channel 0's signal (sig87) at the pair.
    ("poke=rmt.idle_level.0=1", (27, "rmt", "sig87"), True),
    ("poke=rmt.idle_level.0=1", (27, "rmt", "sig88"), False),
    ("poke=rmt.idle_level.0=1", (27, "rmt", None), False),
    ("poke=rmt.idle_level.0=1", (27, "out", "sig87"), False),
])
def test_action_evidence_matches_poke_target(action, write, accepted):
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import parse, scenario

    fault_write = tap.FaultWrite(gpio=write[0], field=write[1], source=write[2] if len(write) > 2 else None)
    runs = [_marked_run(writes=[fault_write]) for _ in range(3)]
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


def test_pad_unknown_from_the_start_starts_no_possible_closure():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import closures

    trace = _trace([_event(10, 25, "high"), _event(40, 27, "unknown"), _event(50, 27, "unknown"),
                    _event(80, 25, "low")])
    trace.initial["27"] = pintrace.PinState(drive="unknown", pull="none")
    mark = tap.FaultMark(index=0, t_ns=30, events_before=1, events_inside=0, resets=[])
    found = closures(trace, name="fault", trigger_gpio=25, mark=mark)
    assert _closure_rows(found) == [("fault", 25, 70, 90)]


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


@pytest.mark.parametrize("trigger_text", ["gpio25=H+20:stall=pro", "t=30:stall=pro"])
@pytest.mark.parametrize(("fired_ns", "message"), [
    (30, None),
    (37, None),
    (38, "fired 8 ns after its deadline of 30 ns"),
    (29, "fired -1 ns after its deadline of 30 ns"),
])
def test_fired_time_is_the_deadline_up_to_seven_ns_late(trigger_text, fired_ns, message):
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import _check_fire_time, parse

    trigger = parse(trigger_text)[0].trigger
    trace = _trace([_event(10, 25, "high"), _event(80, 25, "low")])
    mark = tap.FaultMark(index=0, t_ns=fired_ns, events_before=1, events_inside=0, resets=[])
    if message is None:
        _check_fire_time(trigger, trace, mark)
    else:
        with pytest.raises(ValueError, match=message):
            _check_fire_time(trigger, trace, mark)


@pytest.mark.parametrize(("late", "passes"), [(7, True), (8, False)])
def test_scenario_trigger_check_applies_the_lateness_window(late, passes):
    from tracecad.esp32.faults import parse, scenario

    runs = [_marked_run() for _ in range(3)]
    for run in runs:
        run.decoded.faults[0].t_ns += late
    result = scenario("A6", "fault", parse("gpio25=H+100000000:stall=pro")[0], runs)
    assert (_status(result, "trigger") == "pass") is passes


@pytest.mark.parametrize("text", ["t=0:brownout", "t=900000000000:brownout"])
def test_timed_trigger_at_zero_or_at_the_run_bound_is_refused(text):
    from tracecad.esp32.faults import parse

    with pytest.raises(ValueError):
        parse(text)


@pytest.mark.parametrize("text", ["t=1:brownout", "t=899999999999:brownout"])
def test_timed_trigger_inside_the_run_bound_is_accepted(text):
    from tracecad.esp32.faults import encode, parse

    assert encode(parse(text)) == text


# ---- closures-agree: the closure lists agree in order, pin, name and whether they ended; times are not compared -------

def _closure(fault="A6", gpio=25, closure_ns=10, window_ns=90):
    from tracecad import evidence

    return evidence.Closure(fault=fault, gpio=gpio, closure_ns=closure_ns, window_ns=window_ns)


FIRST_CLOSURES = [_closure(gpio=25), _closure(gpio=27, closure_ns=None, window_ns=50)]


@pytest.mark.parametrize("other", [
    FIRST_CLOSURES[:1],
    [_closure(gpio=25), _closure(gpio=32, closure_ns=None, window_ns=50)],
    [_closure(gpio=25), _closure(fault="A6 (pad state unknown)", gpio=27, closure_ns=None, window_ns=50)],
    [_closure(gpio=25), _closure(gpio=27, closure_ns=5, window_ns=50)],
    [FIRST_CLOSURES[1], FIRST_CLOSURES[0]],
])
def test_closures_agree_fails_on_a_missing_pin_name_ended_state_or_order(other):
    from tracecad.esp32.faults import closures_agree

    assert closures_agree([FIRST_CLOSURES, other]) is False


@pytest.mark.parametrize("other", [
    [_closure(gpio=25, closure_ns=11), _closure(gpio=27, closure_ns=None, window_ns=50)],
    [_closure(gpio=25, window_ns=91), _closure(gpio=27, closure_ns=None, window_ns=51)],
    [_closure(gpio=25, closure_ns=12, window_ns=93), _closure(gpio=27, closure_ns=None, window_ns=60)],
])
def test_closures_agree_passes_when_only_the_times_differ(other):
    from tracecad.esp32.faults import closures_agree

    assert closures_agree([FIRST_CLOSURES, other]) is True


def test_closures_agree_fails_when_a_run_gave_no_closure_list():
    from tracecad.esp32.faults import closures_agree

    assert closures_agree([FIRST_CLOSURES, None]) is False


def test_the_scenario_names_the_agreement_check_and_stores_the_first_runs_closures(tmp_path):
    from tracecad.esp32 import faults

    runs = [_fault_run() for _ in range(3)]
    runs[1].decoded.trace.events = [event if event.gpio != 25 else event.model_copy(update={"t_ns": event.t_ns + 1})
                                    for event in runs[1].decoded.trace.events]
    result = faults.scenario("A6", "fault", faults.parse("gpio25=H+100000000:stall=pro")[0], runs)
    names = [item.name for item in result.checks]
    assert "closures-agree" in names and "closures-equal" not in names
    assert next(item for item in result.checks if item.name == "closures-agree").status == "pass"
    assert result.closures == faults.closures(runs[0].decoded.trace, name="fault", trigger_gpio=25,
                                              mark=runs[0].decoded.faults[0])


# Reduced copies of two cases from the emulator's captures (three launches each). The pad records of pads outside the
# decoder's watched set are removed; the decoded traces, marks and resets are identical to the captures (checked when
# the copies were made).
REDUCED_DATA = Path(__file__).resolve().parent / "data" / "esp32_faults"


def _reduced_runs(case):
    from tracecad.esp32 import faults, scenarios, tap

    return [faults.FaultRun(
        decoded=tap.decode((REDUCED_DATA / f"{case}-{number}.tap.txt").read_text(encoding="utf-8"),
                           pins=scenarios.PINS, duration_ns=20_000_000_000, method="emulated-peripheral"),
        status="ended") for number in range(3)]


def _verdict(result, name):
    return next(item.status for item in result.checks if item.name == name)


def test_a_case_that_differs_only_in_when_passes_shape_and_closures_agree():
    from tracecad.esp32 import faults

    result = faults.scenario("A6-pro", "A6-pro", faults.parse("gpio25=H+125000000:stall=pro")[0],
                             _reduced_runs("A6-pro"))
    assert _verdict(result, "shape") == "pass" and _verdict(result, "closures-agree") == "pass"
    assert result.passed, [item for item in result.checks if item.status != "pass"]


def test_a_case_that_differs_in_what_happened_fails_shape_and_does_not_pass():
    from tracecad.esp32 import faults

    result = faults.scenario("A6-app", "A6-app", faults.parse("gpio25=H+125000000:stall=app")[0],
                             _reduced_runs("A6-app"))
    assert _verdict(result, "shape") == "fail"
    assert _verdict(result, "closures-agree") == "pass"
    assert not result.passed


# ---- reset=poweron: the whole chip through the enable pin, one reset kind like the others. Its record is the power-on
# scope with cause POWERON for both CPUs, inside its pair. ---------------------

def test_the_retired_en_low_action_is_refused_and_names_its_replacement():
    from tracecad.esp32.faults import parse

    with pytest.raises(ValueError, match="reset=poweron"):
        parse("gpio25=H+100000000:en-low=100")


def test_a_poweron_pair_with_another_cause_is_refused():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import parse, scenario

    fault = parse("gpio25=H+100000000:reset=poweron")[0]
    odd = tap.FaultReset(mask=0xF, pro_cause="SW", app_cause="POWERON")
    result = scenario("A7", "reset", fault, [_marked_run(resets=[odd]) for _ in range(3)])
    assert _status(result, "action-observed") == "fail"


def test_a_poweron_reset_is_an_environment_intervention():
    from tracecad.esp32 import tap
    from tracecad.esp32.faults import intervention, parse

    fault = parse("t=1:reset=poweron")[0]
    mark = tap.FaultMark(index=0, t_ns=1, events_before=0, events_inside=0,
                         resets=[tap.FaultReset(mask=0xF, pro_cause="POWERON", app_cause="POWERON")])
    declared = intervention(fault, 0, image_sha256="a" * 64, mark=mark)
    assert declared.kind == "environment" and declared.id == "fault-0-reset"


# ---- taps edited by hand, each to exercise one rule (tests/data/esp32_faults/hand_edited) ------------------------------

HAND_EDITED_DATA = REDUCED_DATA / "hand_edited"


def hand_edited_run(name):
    from tracecad.esp32 import faults, scenarios, tap

    text = (HAND_EDITED_DATA / f"{name}.tap").read_text(encoding="utf-8")
    return faults.FaultRun(decoded=tap.decode(text, pins=scenarios.PINS, duration_ns=20_000_000_000,
                                              method="emulated-peripheral"), status="ended")


def hand_edited_check(result, name):
    return next((item.status for item in result.checks if item.name == name), "absent")


# The runs must agree in the order of what happened, which shape does not see.

def test_the_decoder_keeps_the_fault_boundaries_resets_and_relay_changes_in_tap_order():
    assert hand_edited_run("reset-then-low").decoded.sequence == [
        "P25 high", "F0 begin", "R f POWERON POWERON", "P25 low", "F0 end", "P25 low"]


@pytest.mark.parametrize(("runs", "expected"), [
    (["firmware-reset-then-low", "firmware-reset-then-low", "firmware-reset-then-low"], "pass"),
    (["low-then-firmware-reset", "firmware-reset-then-low", "firmware-reset-then-low"], "fail"),
    (["fault-end-then-low", "reset-then-low", "reset-then-low"], "fail"),
])
def test_sequence_fails_when_a_reset_or_release_changes_side_of_the_pair(runs, expected):
    from tracecad.esp32 import faults

    result = faults.scenario("A6-pro", "A6-pro", faults.parse("gpio25=H+125000000:stall=pro")[0],
                             [hand_edited_run(name) for name in runs])
    assert hand_edited_check(result, "sequence") == expected


def test_a_reset_moved_one_ns_in_one_run_does_not_pass_the_repeatability_checks_together():
    from tracecad.esp32 import faults

    result = faults.scenario("A6-pro", "A6-pro", faults.parse("gpio25=H+125000000:stall=pro")[0],
                             [hand_edited_run("low-then-firmware-reset"), hand_edited_run("firmware-reset-then-low"),
                              hand_edited_run("firmware-reset-then-low")])
    assert hand_edited_check(result, "sequence") == "fail" and not result.passed


# An action is confirmed by a record that belongs to it, and contradicted by one that does not.

def hand_edited_text(name):
    return (HAND_EDITED_DATA / f"{name}.tap").read_text(encoding="utf-8")


def run_from_text(text):
    from tracecad.esp32 import faults, scenarios, tap

    return faults.FaultRun(decoded=tap.decode(text, pins=scenarios.PINS, duration_ns=20_000_000_000,
                                              method="emulated-peripheral"), status="ended")


def test_a_reset_high_is_counted_before_the_firmware_high():
    from tracecad.esp32 import faults

    lines = ["trace-tap 1", *(f"P 0 {gpio} X N none c" for gpio in range(40)), "R 0 f 1 1",
             "R 1000000000 7 3 3", "P 1000000000 25 H N sig25 c",
             "P 1050000000 25 L N sig25 c", "P 1100000000 25 H N sig25 c",
             "F 1225000000 0 begin", "F 1225000000 0 end", "P 1300000000 25 L N sig25 c"]
    text = "\n".join(lines) + "\n"
    runs = [run_from_text(text) for _ in range(3)]
    result = faults.scenario("A6-pro", "A6-pro", faults.parse("gpio25=H+125000000:stall=pro")[0], runs)
    assert hand_edited_check(result, "trigger") == "fail"


def action_check(text, schedule, runs=3):
    from tracecad.esp32 import faults

    result = faults.scenario("A9", "A9", faults.parse(schedule)[0], [run_from_text(text) for _ in range(runs)])
    return next(item for item in result.checks if item.name == "action-observed")


RMT_SCHEDULE = "gpio25=H+125000000:poke=rmt.idle_level.0=1"


def test_an_rmt_write_on_a_pad_not_routed_to_the_channel_confirms_nothing():
    check = action_check(hand_edited_text("rmt-all-wrong-pad"), RMT_SCHEDULE)
    assert check.status == "fail"


def test_an_rmt_write_on_a_pad_routed_to_the_channel_signal_confirms_the_action():
    # The hand-edited tap with pad 25 on signal 87, the signal of RMT channel 0 (signals 87 to 89 are pads 25, 27, 32's).
    text = hand_edited_text("rmt-all-wrong-pad").replace("sig25", "sig87").replace("W 1125000000 26 rmt", "W 1125000000 25 rmt")
    assert action_check(text, RMT_SCHEDULE).status == "pass"


def test_a_stall_pair_holding_a_reset_fails_the_action_check():
    check = action_check(hand_edited_text("stall-pair-with-poweron"), "gpio25=H+125000000:stall=pro")
    assert check.status == "fail"


def test_a_brownout_pair_holding_a_reset_fails_the_action_check():
    text = hand_edited_text("stall-pair-with-poweron")
    assert action_check(text, "gpio25=H+125000000:brownout").status == "fail"


def test_an_rmt_pair_holding_a_reset_fails_even_with_a_routed_write():
    text = (hand_edited_text("rmt-all-wrong-pad").replace("sig25", "sig87").replace("W 1125000000 26 rmt", "W 1125000000 25 rmt")
            .replace("W 1125000000 25 rmt", "W 1125000000 25 rmt\nR 1125000000 f 1 1"))
    assert action_check(text, RMT_SCHEDULE).status == "fail"


def test_the_action_check_detail_says_what_the_pair_alone_shows():
    check = action_check(hand_edited_text("stall-pair-with-poweron"), "gpio25=H+125000000:stall=pro")
    assert "The pair alone shows" in check.detail


# A run that did not end publishes no closures; an incomplete tap with no observed write leaves `modelled` unknown.

def test_a_first_run_that_did_not_end_publishes_no_closure_rows():
    from tracecad.esp32 import faults

    timed_out = hand_edited_run("reset-then-low")
    timed_out = timed_out.model_copy(update={"status": "timed-out"})
    result = faults.scenario("A7-dig", "A7-dig", faults.parse("gpio25=H+125000000:reset=dig")[0],
                             [timed_out, hand_edited_run("reset-then-low"), hand_edited_run("reset-then-low")])
    assert result.closures == [] and not result.passed


def test_an_incomplete_tap_with_no_observed_write_leaves_modelled_unknown_not_passed():
    from tracecad.esp32 import faults

    text = hand_edited_text("reset-then-low")[:-1]  # the last line loses its line feed: the tap is incomplete
    runs = [run_from_text(text) for _ in range(3)]
    result = faults.scenario("A7-dig", "A7-dig", faults.parse("gpio25=H+125000000:reset=dig")[0], runs)
    assert hand_edited_check(result, "modelled") == "unknown"
    assert result.closures == [] and not result.passed


def test_an_observed_unmodelled_write_fails_modelled_even_in_an_incomplete_tap():
    from tracecad.esp32 import faults

    text = hand_edited_text("reset-then-low")[:-1] + "\nU 1200000001 rtc 10 1\nP 1200000002"
    result = faults.scenario("A7-dig", "A7-dig", faults.parse("gpio25=H+125000000:reset=dig")[0],
                             [run_from_text(text) for _ in range(3)])
    assert hand_edited_check(result, "modelled") == "fail"


def test_missing_fault_sequences_cannot_agree():
    from tracecad.esp32 import faults

    runs = [hand_edited_run(name) for name in (
        "firmware-reset-then-low", "low-then-firmware-reset", "firmware-reset-then-low")]
    for run in runs:
        run.decoded.sequence.clear()
    result = faults.scenario("A7-dig", "A7-dig", faults.parse("gpio25=H+125000000:reset=dig")[0], runs)
    assert hand_edited_check(result, "sequence") == "fail"


def test_blank_fault_name_is_not_usable():
    from tracecad.esp32 import faults

    assert not faults._usable_name(" ")


def test_fault_check_details_describe_open_state_and_first_run():
    from tracecad.esp32 import faults

    result = faults.scenario("A6-pro", "A6-pro", faults.parse("gpio25=H+100000000:stall=pro")[0],
                             [_marked_run() for _ in range(3)])
    details = {check.name: check.detail for check in result.checks}
    assert "open closure" in details["trigger-pad-high"]
    assert "unknown" in details["trigger-pad-high"]
    assert "the first run has" in details["closure-rows"]


# One case's failure is that case's. A run with no tap is an absent observation, not a fabricated trace.

def test_an_absent_tap_is_an_absent_observation_with_no_trace_digest():
    from tracecad.esp32 import faults

    absent = faults.FaultRun(decoded=None, status="exited")
    result = faults.scenario("A7-dig", "A7-dig", faults.parse("gpio25=H+125000000:reset=dig")[0],
                             [absent, hand_edited_run("reset-then-low"), hand_edited_run("reset-then-low")])
    assert result.pin_trace_sha256 is None and hand_edited_check(result, "trace-digest") == "fail"
    assert not result.passed and result.closures == []


# The window and the capacity. The allowance is 0 to 7 ns late; a pair at time zero or at the bound is refused.

@pytest.mark.parametrize(("tap_name", "passes"), [("late-1", True), ("late-8", False)])
def test_the_allowance_is_zero_to_seven_ns_late_and_nothing_else(tap_name, passes):
    from tracecad.esp32 import faults

    result = faults.scenario("A6-pro", "A6-pro", faults.parse("gpio25=H+125000000:stall=pro")[0],
                             [hand_edited_run(tap_name) for _ in range(3)])
    assert hand_edited_check(result, "trigger") == ("pass" if passes else "fail")


def test_a_pair_at_time_zero_is_refused_even_with_a_zero_offset():
    from tracecad.esp32 import faults

    text = hand_edited_text("reset-then-low")
    head = text.split("\nR 0 f 1 1\n", 1)[0]
    at_zero = head + "\nR 0 f 1 1\nP 0 25 H N sig25 c\nF 0 0 begin\nF 0 0 end\nP 1200000000 25 L N sig25 p\n"
    result = faults.scenario("A6-pro", "A6-pro", faults.parse("gpio25=H+0:stall=pro")[0],
                             [run_from_text(at_zero) for _ in range(3)])
    assert hand_edited_check(result, "trigger") == "fail" and not result.passed


def test_a_mark_at_the_bound_is_refused_when_it_arrives_as_a_decoded_object():
    from tracecad.esp32 import faults

    runs = [hand_edited_run("reset-then-low") for _ in range(3)]
    for run in runs:
        run.decoded.trace.duration_ns = 20_000_000_000
        mark = run.decoded.faults[0]
        mark.t_ns = 20_000_000_000
        mark.events_before = len(run.decoded.trace.events)
        mark.events_inside = 0
        mark.resets = []
    result = faults.scenario("A6-pro", "A6-pro", faults.parse("gpio25=H+19000000000:stall=pro")[0], runs)
    assert hand_edited_check(result, "fired") == "fail" and not result.passed


def test_more_closure_rows_than_a_record_may_hold_fail_the_case_and_publish_none():
    from tracecad.esp32 import faults

    result = faults.scenario("A6-pro", "A6-pro", faults.parse("gpio25=H+125000000:stall=pro")[0],
                             [hand_edited_run("closure-overflow") for _ in range(3)])
    assert hand_edited_check(result, "closure-rows") == "fail"
    assert result.closures == [] and not result.passed
