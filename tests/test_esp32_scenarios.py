import copy

import pytest
from esp32_fixtures import SPECS, UART, good_run  # noqa: F401 - SPECS is re-exported for test_esp32_accept

from tracecad import pintrace
from tracecad.esp32 import tap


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
    ("unmodelled", "modelled"), ("pins", "pins"), ("target", "target"), ("reset", "boot-resets-only"),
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
        run.decoded.trace.resets.append(pintrace.ResetEvent(t_ns=10, cause="reset", scope="digital", injected_by="test"))
    elif change == "shape":
        run.decoded.trace.events[1].source = "gpio"
    assert all(failed(scenarios(runs), name_, name) for name_ in ("A1", "A2", "A3", "A4", "A5"))


@pytest.mark.parametrize(("change", "passes"), [
    ("boot-only", True),
    ("none", False),
    ("digital", False),
    ("app-cpu-after-config", False),
    ("pro-cpu", False),
    ("injected-by-test", False),
    ("two-boots", False),
])
def test_boot_resets_only_requires_the_single_app_cpu_boot_reset(change, passes):
    run = good_run()
    resets = run.decoded.trace.resets
    if change == "none":
        resets.clear()
    elif change == "digital":
        resets[0].scope = "digital"
    elif change == "app-cpu-after-config":
        resets[0].t_ns = 1_500_000_000
    elif change == "pro-cpu":
        resets[0].scope = "pro-cpu"
    elif change == "injected-by-test":
        resets[0].injected_by = "test"
    elif change == "two-boots":
        resets.append(pintrace.ResetEvent(t_ns=100_000_000, cause="SW_CPU", scope="app-cpu", injected_by="firmware"))
    result = scenarios([run, run, run])
    assert all(item.passed is passes for item in result.values())
    if not passes:
        assert failed(result, "A1", "boot-resets-only")


def _boot_check(run):
    return next(item for item in scenarios([run, run, run])["A1"].checks if item.name == "boot-resets-only")


def _without_relay_events(run):
    run.decoded.trace.events = [event for event in run.decoded.trace.events if event.gpio not in (25, 27, 32)]


def test_write_before_reset_fails_with_no_relay_events():
    run = good_run()
    _without_relay_events(run)
    run.decoded.first_writes = {"25": 100_000_000}
    assert _boot_check(run).status == "fail"


def test_recorded_write_before_reset_fails_though_events_come_later():
    # Only the recorded write time, not the later relay event, can fail this run.
    run = good_run()
    run.decoded.first_writes = {"25": 100_000_000}
    assert _boot_check(run).status == "fail"


def test_no_relay_configuration_at_all_fails_the_boot_check():
    run = good_run()
    _without_relay_events(run)
    run.decoded.first_writes = {}
    assert _boot_check(run).status == "fail"


def test_reset_at_the_first_write_time_fails():
    run = good_run()
    run.decoded.first_writes = {"25": 363_811_176}
    assert _boot_check(run).status == "fail"


def test_configured_pad_without_a_recorded_write_time_is_unknown():
    run = good_run()
    run.decoded.trace.audits["25"].register_writes = 1
    run.decoded.first_writes = {}
    assert _boot_check(run).status == "unknown"


def test_boot_resets_detail_names_what_was_found():
    run = good_run()
    run.decoded.trace.resets[0].scope = "digital"
    check_ = next(item for item in scenarios([run, run, run])["A1"].checks if item.name == "boot-resets-only")
    assert check_.status == "fail"
    assert "digital" in check_.detail and "363811176" in check_.detail
    assert "GPIO25, 27 or 32" in check_.detail


def test_boot_reset_detail_names_single_pad_without_conjunction():
    from tracecad.esp32.scenarios import _boot_resets

    run = good_run()
    run.decoded.trace.resets[0].scope = "digital"
    check_ = _boot_resets([run], (25,))
    assert check_.status == "fail"
    assert "on GPIO25 (" in check_.detail


@pytest.mark.parametrize(("write", "status"), [
    ("W 1 18 hold-clear\nR 2 2 1 12\nW 3 18 out\n", "pass"),
    ("W 1 18 rtcio\nR 2 2 1 12\nW 3 18 out\n", "fail"),
    ("W 1 18 hold-clear\nW 1 18 out\nR 2 2 1 12\n", "fail"),
    ("W 1 18 hold-clear\nR 2 2 1 12\nW 2 18 out\n", "fail"),
    ("W 1 18 hold-clear\nR 2 2 1 12\n", "fail"),
])
def test_boot_reset_with_decoded_hold_clear(write, status):
    from esp32_fixtures import initial_pads

    from tracecad.esp32.scenarios import Run, _boot_resets

    text = "trace-tap 1\n" + initial_pads() + "R 0 f 1 1\n" + write
    decoded = tap.decode(text, pins=[18], duration_ns=100, method="emulated-peripheral")
    check_ = _boot_resets([Run(decoded=decoded, uart="", status="ended")], (18,))
    assert check_.status == status


def test_hold_clear_only_on_one_output_does_not_hide_other_setup():
    from esp32_fixtures import initial_pads

    from tracecad.esp32.scenarios import Run, _boot_resets

    text = ("trace-tap 1\n" + initial_pads() + "R 0 f 1 1\nW 1 18 hold-clear\n"
            "R 2 2 1 12\nW 3 19 out\n")
    decoded = tap.decode(text, pins=[18, 19], duration_ns=100, method="emulated-peripheral")
    assert _boot_resets([Run(decoded=decoded, uart="", status="ended")], (18, 19)).status == "pass"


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
    assert failed(result, "A2", "source")
    assert failed(result, "A2", "peripheral-timed") is (edge == "falling")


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


def test_public_common_observation_checks_match_tier_a():
    from tracecad.esp32.scenarios import common_observation_checks, tier_a

    runs = [good_run() for _ in range(3)]
    checks, digest, shape, spread = common_observation_checks(runs)
    result = tier_a(runs)[0]
    names = {check.name for check in checks}
    assert [check.model_dump() for check in checks] == [
        check.model_dump() for check in result.checks if check.name in names
    ]
    assert (digest, shape, spread) == (result.pin_trace_sha256, result.shape_sha256, result.cpu_time_spread_ns)


PULSE_SCENARIOS = (("A2", 25), ("A3", 27), ("A4", 32))


def _pulse_edges(run, gpio):
    """The opening and closing events of the single pulse on a pin."""
    trace = run.decoded.trace
    events = [event for event in trace.events if event.gpio == gpio]
    return events[1], events[2]


def _resort(run):
    run.decoded.trace.events.sort(key=lambda event: event.t_ns)


def test_realistic_good_run_passes_all_scenarios():
    runs = [good_run() for _ in range(3)]
    result = scenarios(runs)
    assert list(result) == ["A1", "A2", "A3", "A4", "A5"]
    assert all(item.passed for item in result.values()), {
        key: [check for check in item.checks if check.status != "pass"] for key, item in result.items()}


@pytest.mark.parametrize(("scenario", "gpio"), PULSE_SCENARIOS)
def test_peripheral_opening_edge_is_not_forbidden(scenario, gpio):
    runs = [good_run() for _ in range(3)]
    for run in runs:
        opening, closing = _pulse_edges(run, gpio)
        opening.timed_by = "peripheral"
        assert closing.timed_by == "peripheral"
    assert scenarios(runs)[scenario].passed


@pytest.mark.parametrize("opening", ["cpu", "peripheral"])
@pytest.mark.parametrize(("scenario", "gpio"), PULSE_SCENARIOS)
def test_cpu_closing_edge_fails_peripheral_timed_and_width(opening, scenario, gpio):
    runs = [good_run() for _ in range(3)]
    for run in runs:
        start, end = _pulse_edges(run, gpio)
        start.timed_by = opening
        end.timed_by, end.source, end.t_ns = "cpu", "gpio", end.t_ns - 100_000_000
        _resort(run)
    result = scenarios(runs)
    assert failed(result, scenario, "peripheral-timed")
    assert failed(result, scenario, "width")


@pytest.mark.parametrize(("scenario", "gpio"), PULSE_SCENARIOS)
def test_pulse_made_only_by_gpio_writes_fails_source_and_peripheral_timed(scenario, gpio):
    runs = [good_run() for _ in range(3)]
    for run in runs:
        for edge in _pulse_edges(run, gpio):
            edge.source, edge.timed_by = "gpio", "cpu"
    result = scenarios(runs)
    assert failed(result, scenario, "source")
    assert failed(result, scenario, "peripheral-timed")


@pytest.mark.parametrize(("scenario", "gpio"), PULSE_SCENARIOS)
def test_pulse_opened_by_gpio_write_and_closed_by_rmt_timer_fails_source(scenario, gpio):
    runs = [good_run() for _ in range(3)]
    for run in runs:
        opening, _ = _pulse_edges(run, gpio)
        opening.source, opening.timed_by = "gpio", "cpu"
    assert failed(scenarios(runs), scenario, "source")


def test_moving_rising_edges_with_identical_widths_keep_equal_shapes():
    runs = [good_run(0), good_run(50_000), good_run(120_000)]
    result = scenarios(runs)
    assert all(result[key].passed for key in ("A2", "A3", "A4"))
    assert result["A2"].shape_sha256 is not None
    assert result["A2"].cpu_time_spread_ns == 120_000


@pytest.mark.parametrize(("scenario", "gpio"), PULSE_SCENARIOS)
def test_source_switch_mid_pulse_fails_uninterrupted(scenario, gpio):
    runs = [good_run() for _ in range(3)]
    for run in runs:
        opening, _ = _pulse_edges(run, gpio)
        interior = opening.model_copy(update={"source": "gpio", "timed_by": "cpu",
                                              "t_ns": opening.t_ns + 1_000_000})
        back = opening.model_copy(update={"t_ns": opening.t_ns + 2_000_000, "timed_by": "peripheral"})
        run.decoded.trace.events.extend([interior, back])
        _resort(run)
    result = scenarios(runs)
    assert failed(result, scenario, "uninterrupted")
    assert not result[scenario].passed


def test_realistic_pulse_has_no_interior_event():
    runs = [good_run() for _ in range(3)]
    for run in runs:
        for scenario, gpio in PULSE_SCENARIOS:
            opening, closing = _pulse_edges(run, gpio)
            pad = [event for event in run.decoded.trace.events if event.gpio == gpio]
            assert pad.index(closing) == pad.index(opening) + 1
    assert all(scenarios(runs)[scenario].passed for scenario, _ in PULSE_SCENARIOS)


@pytest.mark.parametrize(("scenario", "gpio"), PULSE_SCENARIOS)
def test_peripheral_timed_detail_names_the_closing_edge(scenario, gpio):
    runs = [good_run() for _ in range(3)]
    for run in runs:
        _, closing = _pulse_edges(run, gpio)
        closing.timed_by, closing.source = "cpu", "gpio"
        closing.t_ns -= 100_000_000
        _resort(run)
    check = next(item for item in scenarios(runs)[scenario].checks if item.name == "peripheral-timed")
    assert check.status == "fail"
    assert "closing edge" in check.detail and "peripheral-timed" in check.detail
def test_custom_profile_exposes_observation_independent_checks():
    from pathlib import Path

    from tracecad.esp32 import scenarios
    from tracecad.esp32.acceptance_profile import parse_profile

    profile = parse_profile(Path("firmware/esp32_profile_example/acceptance.json").read_bytes())
    expected = scenarios.pulse_checks(profile)
    results = scenarios.tier_a([], profile=profile)
    assert list(expected) == [scenario.id for scenario in results]
    assert all(expected[scenario.id] == tuple(check.name for check in scenario.checks) for scenario in results)
    assert all(not scenario.passed for scenario in results)


def test_legacy_profile_round_trips_with_repeated_busy_markers():
    from tracecad.circuits.registry import legacy_acceptance_profile
    from tracecad.esp32.acceptance_profile import parse_profile

    profile = legacy_acceptance_profile()
    assert profile.markers.count("busy") == 3
    assert parse_profile(profile.model_dump_json().encode()) == profile


def test_legacy_pins_are_read_from_registry_at_use(monkeypatch):
    from pathlib import Path

    from tracecad.circuits import registry
    from tracecad.esp32 import scenarios as module
    from tracecad.esp32.acceptance_profile import parse_profile

    profile = parse_profile(Path("firmware/esp32_profile_example/acceptance.json").read_bytes())
    monkeypatch.setattr(registry, "legacy_acceptance_profile", lambda: profile)
    assert module.PINS == (18, 19, 33)
    common, *_ = module.common_observation_checks([good_run()] * 3)
    assert next(check for check in common if check.name == "pins").status == "fail"


def test_custom_profile_accepts_its_pulses_and_rejects_wrong_contract():
    from pathlib import Path

    from tracecad.esp32 import scenarios as module
    from tracecad.esp32.acceptance_profile import parse_profile

    profile = parse_profile(Path("firmware/esp32_profile_example/acceptance.json").read_bytes())
    run = good_run()
    trace = run.decoded.trace
    trace.pins = [18, 19, 33]
    trace.initial = {str(pin): trace.initial["25"].model_copy() for pin in trace.pins}
    trace.audits = {str(pin): trace.audits["25"].model_copy() for pin in trace.pins}
    trace.events = [event for event in trace.events if event.gpio in (25, 27)]
    for event in trace.events:
        old_gpio = event.gpio
        event.gpio = {25: 18, 27: 19}[old_gpio]
        if event.source.startswith("sig"):
            event.source = {25: "sig89", 27: "sig90"}[old_gpio]
        if event.drive == "low" and event.timed_by == "peripheral":
            event.t_ns -= {25: 150_000_000, 27: 100_000_000}[old_gpio]
    run.uart = ("TRACE_TARGET native-rmt\nTRACE_CHECK ready 1\nTRACE_CHECK fan 1\n"
                "TRACE_CHECK pump 1\nTRACE_CHECK done 1\nTRACE_WAIT fan 0 123\nTRACE_WAIT pump 0 123\n")
    results = module.tier_a([run, run, run], profile=profile)
    assert all(result.passed for result in results)
    assert not all(result.passed for result in module.tier_a([run, run, run]))
    mutants = []
    wrong_wait = run.model_copy(deep=True)
    wrong_wait.uart = wrong_wait.uart.replace("TRACE_WAIT pump 0", "TRACE_WAIT pump 1")
    mutants.append((wrong_wait, "profile-sequence", "waits"))
    wrong_marker = run.model_copy(deep=True)
    wrong_marker.uart = wrong_marker.uart.replace("TRACE_CHECK done 1", "TRACE_CHECK done 0")
    mutants.append((wrong_marker, "profile-sequence", "markers"))
    wrong_signal = run.model_copy(deep=True)
    next(event for event in wrong_signal.decoded.trace.events if event.source == "sig89").source = "sig87"
    mutants.append((wrong_signal, "profile-pulse-fan", "source"))
    wrong_width = run.model_copy(deep=True)
    next(event for event in wrong_width.decoded.trace.events
         if event.gpio == 18 and event.timed_by == "peripheral").t_ns -= 10_000
    mutants.append((wrong_width, "profile-pulse-fan", "width"))
    touched = run.model_copy(deep=True)
    touched.decoded.trace.audits["33"].register_writes = 1
    mutants.append((touched, "profile-idle", "gpio33-untouched"))
    for mutant, scenario_id, check_name in mutants:
        results = module.tier_a([mutant, mutant, mutant], profile=profile)
        assert failed({result.id: result for result in results}, scenario_id, check_name)
