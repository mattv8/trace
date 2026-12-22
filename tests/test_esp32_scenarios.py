import copy

import pytest

from tracecad import pintrace
from tracecad.esp32 import tap

MARKERS = ("setup", "initialized", "boot_inhibited", "ready", "unknown", "door", "busy",
           "light", "busy", "lock", "busy", "maintenance", "released", "done")
UART = "\n".join(["TRACE_TARGET native-rmt", *(f"TRACE_CHECK {name} 1" for name in MARKERS),
                  *(f"TRACE_WAIT {name} 0 123" for name in ("door", "light", "lock"))]) + "\n"
SPECS = ((25, 87, 1_000_000_000, 250_000_000),
         (27, 88, 3_400_000_000, 250_000_000),
         (32, 89, 5_800_000_000, 2_200_000_000))


def good_run(shift=0):
    from tracecad.esp32.scenarios import Run

    events = []
    for pin, signal, start, width in SPECS:
        for time, drive, source, timing in ((start - 500_000_000 + shift, "low", "gpio", "cpu"),
                                            (start, "high", f"sig{signal}", "peripheral"),
                                            (start + width, "low", f"sig{signal}", "peripheral")):
            events.append({"t_ns": time, "gpio": pin, "drive": drive, "pull": "none",
                           "source": source, "timed_by": timing})
    data = {"schema": "trace.pin-trace/1", "time_base": "virtual_ns",
            "producer": {"backend": "qemu", "method": "emulated-peripheral"},
            "duration_ns": 9_000_000_000, "pins": [25, 26, 27, 32],
            "initial": {str(pin): {"drive": "unknown", "pull": "none"} for pin in (25, 26, 27, 32)},
            "events": sorted(events, key=lambda e: e["t_ns"]), "resets": [],
            "audits": {str(pin): {"register_writes": 0} for pin in (25, 26, 27, 32)},
            "interventions": [], "circuit": None, "limitations": []}
    return Run(decoded=tap.Decoded(trace=pintrace.PinTrace.model_validate(data), unmodelled=[],
                                   truncated=False, dropped_tail=""), uart=UART, status="ended")


def scenarios(runs):
    from tracecad.esp32.scenarios import tier_a

    return {scenario.id: scenario for scenario in tier_a(runs)}


def failed(result, scenario, check):
    return next(item for item in result[scenario].checks if item.name == check).status != "pass"


def test_good_runs_and_cpu_jitter():
    run = good_run()
    result = scenarios([run, run, run])
    assert list(result) == ["A1", "A2", "A3", "A4", "A5"]
    assert all(item.passed and item.runs == 3 and item.reproducibility == "shape" for item in result.values())
    assert all(item.pin_trace_sha256 == pintrace.digest(run.decoded.trace)
               and item.shape_sha256 == pintrace.shape_digest(run.decoded.trace)
               and item.cpu_time_spread_ns == 0 for item in result.values())
    jittered = scenarios([good_run(0), good_run(100_000), good_run(200_000)])
    assert all(item.passed and item.cpu_time_spread_ns == 200_000 for item in jittered.values())


def test_empty_runs_fail_closed():
    assert all(not item.passed for item in scenarios([]).values())


@pytest.mark.parametrize(("change", "name"), [
    ("few", "runs"), ("timeout", "complete"), ("truncated", "complete"), ("tail", "complete"),
    ("unmodelled", "modelled"), ("pins", "pins"), ("target", "target"), ("reset", "no-resets"),
    ("shape", "shape"), ("pin-order", "pins"),
])
def test_common_checks_fail_every_scenario(change, name):
    runs = [good_run() for _ in range(3)]
    run = runs[1]
    if change == "few":
        runs.pop()
    elif change == "timeout":
        run.status = "timed-out"
    elif change == "truncated":
        run.decoded.truncated = True
    elif change == "tail":
        run.decoded.dropped_tail = "partial"
    elif change == "unmodelled":
        run.decoded.unmodelled.append(tap.Unmodelled(t_ns=1, block="rmt", offset=1, value=1))
    elif change == "pins":
        run.decoded.trace.pins.remove(26)
        run.decoded.trace.initial.pop("26")
        run.decoded.trace.audits.pop("26")
    elif change == "pin-order":
        run.decoded.trace.pins.reverse()
    elif change == "target":
        run.uart = run.uart.replace("native-rmt", "fake-rmt")
    elif change == "reset":
        run.decoded.trace.resets.append(pintrace.ResetEvent(t_ns=10, cause="reset", injected_by="test"))
    elif change == "shape":
        run.decoded.trace.events[1].source = "gpio"
    assert all(failed(scenarios(runs), name_, name) for name_ in ("A1", "A2", "A3", "A4", "A5"))


@pytest.mark.parametrize(("case", "scenario", "checks"), [
    ("gpio26-write", "A1", ("gpio26-untouched",)),
    ("second", "A1", ("never-high-outside-pulses",)),
    ("second", "A2", ("one-pulse",)),
    ("gpio26-pulse", "A1", ("never-high-outside-pulses", "gpio26-untouched")),
    ("hiz", "A1", ("idle-driven-low",)),
    ("hiz", "A2", ("returns-low",)),
    ("no-low", "A1", ("configured-before-pulse",)),
    ("high-open", "A2", ("one-pulse",)),
    ("ref-tick", "A2", ("width",)),
    ("divider", "A2", ("width",)),
    ("slow-apb", "A2", ("width",)),
    ("idle-high", "A1", ("configured-before-pulse",)),
    ("idle-high", "A2", ("width",)),
    ("swap", "A2", ("source",)),
    ("swap", "A5", ("order",)),
    ("cpu-pulse", "A2", ("peripheral-timed", "source")),
    ("missing-marker", "A5", ("markers",)),
    ("false-marker", "A5", ("markers",)),
    ("out-of-order", "A5", ("markers",)),
    ("bad-wait", "A5", ("waits",)),
    ("overlap", "A5", ("order",)),
    ("short-gap", "A5", ("spacing",)),
])
def test_mutants_fail_named_checks(case, scenario, checks):
    runs = [good_run() for _ in range(3)]
    trace = runs[0].decoded.trace
    events = trace.events
    door = [e for e in events if e.gpio == 25]
    light = [e for e in events if e.gpio == 27]
    if case == "gpio26-write":
        trace.audits["26"].register_writes = 1
    elif case == "second":
        for event in copy.deepcopy(door[1:]):
            event.t_ns += 350_000_000
            events.append(event)
    elif case == "gpio26-pulse":
        for event in copy.deepcopy(door[1:]):
            event.gpio = 26
            events.append(event)
    elif case == "hiz":
        door[-1].drive = "hiz"
    elif case == "no-low":
        door[0].drive = "hiz"
    elif case == "high-open":
        events.remove(door[-1])
    elif case in ("ref-tick", "divider", "slow-apb"):
        door[-1].t_ns = door[-2].t_ns + {"ref-tick": 80_000_000, "divider": 500_000_000,
                                         "slow-apb": 312_500_000}[case]
    elif case == "idle-high":
        door[0].drive = "high"
    elif case == "swap":
        for event in door + light:
            event.gpio = 27 if event.gpio == 25 else 25
    elif case == "cpu-pulse":
        for event in door[1:]:
            event.timed_by = "cpu"
            event.source = "gpio"
    elif case == "missing-marker":
        runs[0].uart = UART.replace("TRACE_CHECK done 1\n", "")
    elif case == "false-marker":
        runs[0].uart = UART.replace("TRACE_CHECK ready 1", "TRACE_CHECK ready 0")
    elif case == "out-of-order":
        runs[0].uart = UART.replace("TRACE_CHECK ready 1\nTRACE_CHECK unknown 1",
                                   "TRACE_CHECK unknown 1\nTRACE_CHECK ready 1")
    elif case == "bad-wait":
        runs[0].uart = UART.replace("TRACE_WAIT door 0", "TRACE_WAIT door 1")
    elif case in ("overlap", "short-gap"):
        start = door[-1].t_ns + (-1 if case == "overlap" else 2_050_000_000 - 1)
        delta = start - light[1].t_ns
        for event in light[1:]:
            event.t_ns += delta
    events.sort(key=lambda event: event.t_ns)
    result = scenarios(runs)
    assert all(next(item for item in result[scenario].checks if item.name == check).status == "fail"
               for check in checks)
    for item in result.values():
        assert all(len(check.detail) <= 300 for check in item.checks)


@pytest.mark.parametrize(("delta", "passes"), [(-3126, False), (-3125, True), (3125, True), (3126, False)])
def test_peripheral_width_tolerance_boundaries(delta, passes):
    runs = [good_run() for _ in range(3)]
    for run in runs:
        edges = [e for e in run.decoded.trace.events if e.gpio == 25]
        edges[-1].t_ns += delta
    result = scenarios(runs)
    assert (not failed(result, "A2", "width")) is passes


@pytest.mark.parametrize(("gpio", "scenario"), [(27, "A3"), (32, "A4")])
def test_each_additional_pulse_uses_its_own_width_and_signal(gpio, scenario):
    runs = [good_run() for _ in range(3)]
    for run in runs:
        pulse = [event for event in run.decoded.trace.events if event.gpio == gpio]
        pulse[-1].t_ns += 3126
        pulse[-1].source = "gpio"
    result = scenarios(runs)
    assert failed(result, scenario, "width") and failed(result, scenario, "source")


def test_malformed_observation_never_raises():
    run = good_run()
    run.decoded.trace.events[0].t_ns = "broken"
    assert all(not item.passed for item in scenarios([run, run, run]).values())


@pytest.mark.parametrize("extra", ["TRACE_UNKNOWN x\n", "TRACE_CHECK door 2\n", "TRACE_WAIT door nope 3\n"])
def test_malformed_trace_lines_fail_markers(extra):
    runs = [good_run() for _ in range(3)]
    runs[0].uart += extra
    assert failed(scenarios(runs), "A5", "markers")


@pytest.mark.parametrize("change", ["duplicate-target", "exited", "uart-bytes"])
def test_extra_common_boundaries(change):
    runs = [good_run() for _ in range(3)]
    if change == "duplicate-target":
        runs[0].uart += "TRACE_TARGET native-rmt\n"
        name = "target"
    elif change == "exited":
        runs[0].status = "exited"
        name = "complete"
    else:
        runs[0].uart += "é" * 600_000
        name = "target"
    assert all(failed(scenarios(runs), scenario, name) for scenario in ("A1", "A2", "A3", "A4", "A5"))


def test_different_event_counts_report_no_spread():
    runs = [good_run() for _ in range(3)]
    runs[0].decoded.trace.events.pop()
    result = scenarios(runs)
    assert all(item.cpu_time_spread_ns is None and item.shape_sha256 is None for item in result.values())


def test_open_final_pulse_cannot_prove_pulse_order():
    runs = [good_run() for _ in range(3)]
    trace = runs[0].decoded.trace
    trace.events.remove([event for event in trace.events if event.gpio == 32][-1])
    assert failed(scenarios(runs), "A5", "order")


@pytest.mark.parametrize("edge", ["rising", "falling"])
def test_same_time_pull_change_does_not_relabel_cpu_edge(edge):
    runs = [good_run() for _ in range(3)]
    for run in runs:
        events = run.decoded.trace.events
        event = [item for item in events if item.gpio == 25][1 if edge == "rising" else 2]
        event.source = "gpio"
        event.timed_by = "cpu"
        later = event.model_copy(update={"pull": "up", "source": "sig87", "timed_by": "peripheral"})
        events.insert(events.index(event) + 1, later)
    result = scenarios(runs)
    assert all(item.shape_sha256 is not None for item in result.values())
    assert failed(result, "A2", "peripheral-timed")
    assert failed(result, "A2", "source")


@pytest.mark.parametrize(("gpio", "timestamp"), [(25, 2_000_000_000), (25, 9_000_000_000),
                                                (26, 2_000_000_000), (26, 9_000_000_000)])
def test_same_time_zero_width_pulse_is_not_hidden(gpio, timestamp):
    runs = [good_run() for _ in range(3)]
    for run in runs:
        events = run.decoded.trace.events
        events.extend([
            pintrace.PinEvent(t_ns=timestamp, gpio=gpio, drive="high", pull="none", source="gpio", timed_by="cpu"),
            pintrace.PinEvent(t_ns=timestamp, gpio=gpio, drive="low", pull="none", source="gpio", timed_by="cpu"),
        ])
        events.sort(key=lambda item: item.t_ns)
    result = scenarios(runs)
    assert all(item.shape_sha256 is not None for item in result.values())
    assert failed(result, "A1", "never-high-outside-pulses")
    if gpio == 25:
        assert failed(result, "A2", "one-pulse")


@pytest.mark.parametrize("count", [1, 2])
def test_short_run_sets_have_no_shape_hash_but_keep_spread(count):
    result = scenarios([good_run(index * 100_000) for index in range(count)])
    assert all(item.shape_sha256 is None and item.cpu_time_spread_ns == (count - 1) * 100_000
               for item in result.values())


def test_undigestible_first_trace_fails_common_check():
    runs = [good_run() for _ in range(3)]
    for run in runs:
        run.decoded.trace.circuit = pintrace.Circuit(
            design_sha256="a" * 64, settings={"number": 10 ** 5000}, corner="test")
    result = scenarios(runs)
    assert all(item.pin_trace_sha256 is None and failed(result, item.id, "trace-digest")
               and not item.passed for item in result.values())


@pytest.mark.parametrize("suffix", ["\x00", "\r\r"])
def test_marker_parser_rejects_bad_target_tokens(suffix):
    runs = [good_run() for _ in range(3)]
    for run in runs:
        run.uart = run.uart.replace("TRACE_TARGET native-rmt\n", f"TRACE_TARGET native-rmt{suffix}\n")
    assert failed(scenarios(runs), "A5", "markers")


def test_width_failure_detail_identifies_measurement_and_run():
    runs = [good_run() for _ in range(3)]
    for run in runs[1:]:
        [event for event in run.decoded.trace.events if event.gpio == 25][-1].t_ns += 100_000
    check = next(item for item in scenarios(runs)["A2"].checks if item.name == "width")
    assert check.status == "fail"
    assert all(text in check.detail for text in ("Run 2", "GPIO25", "250100000", "250000000", "ns"))


def test_spacing_failure_detail_identifies_measurement_and_run():
    runs = [good_run() for _ in range(3)]
    for run in runs[1:]:
        light = [event for event in run.decoded.trace.events if event.gpio == 27]
        for event in light[1:]:
            event.t_ns -= 100_000_001
    check = next(item for item in scenarios(runs)["A5"].checks if item.name == "spacing")
    assert check.status == "fail"
    assert all(text in check.detail for text in ("Run 2", "GPIO27", "2049999999", "2050000000", "ns"))


def test_shape_mismatch_identifies_first_divergent_run():
    runs = [good_run() for _ in range(3)]
    runs[2].decoded.trace.events[1].source = "other"
    check = next(item for item in scenarios(runs)["A1"].checks if item.name == "shape")
    assert check.status == "fail" and "run 3" in check.detail.lower()


def test_one_nominal_width_among_three_does_not_pass():
    runs = [good_run() for _ in range(3)]
    for run in runs[1:]:
        [event for event in run.decoded.trace.events if event.gpio == 25][-1].t_ns += 3126
    assert failed(scenarios(runs), "A2", "width")


def test_each_pin_interval_is_computed_once_per_run(monkeypatch):
    from tracecad.esp32 import scenarios as module

    calls = []
    original = pintrace.intervals

    def spy(trace, gpio, *args):
        calls.append(gpio)
        return original(trace, gpio, *args)

    monkeypatch.setattr(pintrace, "intervals", spy)
    monkeypatch.setattr(pintrace, "shape_digest", lambda trace: "a" * 64)
    assert all(item.passed for item in module.tier_a([good_run() for _ in range(3)]))
    assert sorted(calls) == sorted([25, 26, 27, 32] * 3)


def test_shape_digest_failure_still_reports_spread(monkeypatch):
    def fail(_trace):
        raise ValueError("shape unavailable")

    monkeypatch.setattr(pintrace, "shape_digest", fail)
    result = scenarios([good_run(0), good_run(100_000), good_run(200_000)])
    assert all(item.shape_sha256 is None and item.cpu_time_spread_ns == 200_000 for item in result.values())


def test_start_at_zero_cannot_prove_observed_edge():
    runs = [good_run() for _ in range(3)]
    for run in runs:
        trace = run.decoded.trace
        trace.initial["25"].drive = "low"
        trace.events = [event for event in trace.events if not (event.gpio == 25 and event.drive == "low"
                                                                 and event.source == "gpio")]
        for event in trace.events:
            if event.gpio == 25:
                event.t_ns -= 1_000_000_000
        trace.events.sort(key=lambda event: event.t_ns)
    result = scenarios(runs)
    assert failed(result, "A2", "peripheral-timed")
