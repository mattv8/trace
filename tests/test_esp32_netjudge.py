from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from tracecad import pintrace
from tracecad.esp32 import netjudge, netrun, suite, tap

SOURCE = Path(__file__).resolve().parent / "data" / "network_suite"
DRIVER = "d" * 64


@pytest.fixture
def loaded(tmp_path):
    return suite.load(SOURCE, tmp_path / "private")


def decoded(resets=None):
    if resets is None:
        resets = [pintrace.ResetEvent(t_ns=0, scope="app-cpu", cause="SW_CPU", injected_by="firmware")]
    trace = pintrace.PinTrace.model_validate({
        "schema": "trace.pin-trace/1", "time_base": "virtual_ns",
        "producer": {"backend": "test", "method": "emulated-system"}, "duration_ns": 100,
        "pins": [4], "initial": {"4": {"drive": "hiz", "pull": "none"}}, "events": [],
        "resets": resets, "audits": {}, "interventions": [], "circuit": None, "limitations": [],
    })
    return tap.Decoded(trace=trace, unmodelled=[], truncated=False, dropped_tail="")


def run(loaded, number, **changes):
    fields = {
        "rows": ({"kind": "start", "scenario": "hello", "suite_sha256": loaded.sha256,
                  "driver_sha256": DRIVER},
                 {"kind": "uart", "class": "greeting"}, {"kind": "end"}),
        "complete": True, "suite_sha256": loaded.sha256, "driver_sha256": DRIVER,
        "decoded": decoded(), "status": "ended", "actions": [], "ntp_silent": False,
        "observed": True, "launch_id": f"{number:012x}40008000000000000000",
        "capture_intact": True, "ap_handshake_ns": [10], "firmware_version": None,
        "end_ns": 100, "teardown_ok": True,
    }
    fields.update(changes)
    return netjudge.NetRun(**fields)


def checks(result):
    return {check.name: check for check in result.checks}


def test_all_common_and_suite_checks_pass(loaded):
    runs = [run(loaded, n) for n in range(3)]
    result = netjudge.evaluate(loaded, "hello", runs, driver_sha256=DRIVER)
    assert result.passed and result.runs == 3 and result.reproducibility == "outcome"
    assert [check.name for check in result.checks] == [
        "runs", "complete", "tap", "controls", "resets", "driver-identity", "ap-handshake", "greeted",
    ]
    assert all(check.status == "pass" for check in result.checks)
    assert result.pin_trace_sha256 == pintrace.digest(runs[0].decoded.trace)
    assert result.observations_sha256 is None and result.launch_ids is None


def test_fail_outranks_unknown_and_names_its_run(loaded):
    first = run(loaded, 1, observed=False)
    second = run(loaded, 2, rows=({"kind": "start", "scenario": "hello",
                                   "suite_sha256": loaded.sha256, "driver_sha256": DRIVER},))
    result = checks(netjudge.evaluate(loaded, "hello", [first, second, run(loaded, 3)], driver_sha256=DRIVER))
    assert result["greeted"].status == "fail"
    assert result["greeted"].detail.startswith("Run 2:")


def test_inadmissible_positive_judge_is_unknown(loaded):
    runs = [run(loaded, 1, capture_intact=None), run(loaded, 2), run(loaded, 3)]
    result = checks(netjudge.evaluate(loaded, "hello", runs, driver_sha256=DRIVER))
    assert result["tap"].status == "unknown"
    assert result["greeted"].status == "unknown"
    assert result["greeted"].detail.startswith("Run 1:")


@pytest.mark.parametrize(("change", "check", "status"), [
    ({"status": "timed-out"}, "complete", "fail"),
    ({"complete": False}, "complete", "fail"),
    ({"capture_intact": False}, "tap", "fail"),
    ({"decoded": None}, "tap", "fail"),
    ({"ap_handshake_ns": None}, "ap-handshake", "unknown"),
    ({"ap_handshake_ns": []}, "ap-handshake", "fail"),
    ({"ap_handshake_ns": [100]}, "ap-handshake", "fail"),
    ({"actions": [netrun.Action(n=1, action="stop-broker", exit=0)]}, "controls", "fail"),
])
def test_common_checks_reject_bad_run(loaded, change, check, status):
    result = checks(netjudge.evaluate(loaded, "hello", [run(loaded, 1, **change), run(loaded, 2),
                                                       run(loaded, 3)], driver_sha256=DRIVER))
    assert result[check].status == status


def test_identity_compares_start_and_parsed_digests(loaded):
    altered = run(loaded, 1, suite_sha256="b" * 64)
    result = checks(netjudge.evaluate(loaded, "hello", [altered, run(loaded, 2), run(loaded, 3)],
                                     driver_sha256=DRIVER))
    assert result["driver-identity"].status == "fail"


def test_driver_mismatch_fails_even_when_parsed_digest_is_missing(loaded):
    row = {"kind": "start", "scenario": "hello", "suite_sha256": loaded.sha256, "driver_sha256": "e" * 64}
    altered = run(loaded, 1, driver_sha256=None, rows=(row,))
    result = checks(netjudge.evaluate(loaded, "hello", [altered, run(loaded, 2), run(loaded, 3)],
                                     driver_sha256=DRIVER))
    assert result["driver-identity"].status == "fail"


def test_conflicting_driver_starts_fail_without_expected_driver(loaded):
    row = {"kind": "start", "scenario": "hello", "suite_sha256": loaded.sha256, "driver_sha256": "e" * 64}
    altered = run(loaded, 1, driver_sha256="e" * 64, rows=(row,))
    result = checks(netjudge.evaluate(loaded, "hello", [altered, run(loaded, 2), run(loaded, 3)],
                                     driver_sha256=None))
    assert result["driver-identity"].status == "fail"


def test_duplicate_launch_identity_fails(loaded):
    result = checks(netjudge.evaluate(loaded, "hello", [run(loaded, 1), run(loaded, 1), run(loaded, 2)],
                                     driver_sha256=DRIVER))
    assert result["runs"].status == "fail"


def test_boot_episode_count_and_restart_groups(loaded):
    reset = pintrace.ResetEvent
    restart = decoded([
        reset(t_ns=0, scope="app-cpu", cause="SW_CPU", injected_by="firmware"),
        reset(t_ns=30, scope="pro-cpu", cause="SW_CPU", injected_by="firmware"),
        reset(t_ns=31, scope="app-cpu", cause="SW_CPU", injected_by="firmware"),
    ])
    result = checks(netjudge.evaluate(loaded, "hello", [run(loaded, 1, decoded=restart), run(loaded, 2),
                                                       run(loaded, 3)], driver_sha256=DRIVER))
    assert result["resets"].status == "fail"


def test_no_runs_and_no_first_trace(loaded):
    result = netjudge.evaluate(loaded, "hello", [], driver_sha256=DRIVER)
    assert not result.passed and result.pin_trace_sha256 is None
    assert checks(result)["runs"].status == "fail"


def test_planned_controls_require_matching_rows_and_success(loaded):
    scenario = loaded.scenario("hello").model_copy(update={"controls": ["stop-broker", "start-broker"]})
    loaded = replace(loaded, manifest=loaded.manifest.model_copy(update={"scenarios": [scenario]}))
    actions = [netrun.Action(n=1, action="stop-broker", exit=0),
               netrun.Action(n=2, action="start-broker", exit=0)]
    rows = (
        {"kind": "start", "scenario": "hello", "suite_sha256": loaded.sha256, "driver_sha256": DRIVER},
        {"kind": "uart", "class": "greeting"},
        *({"kind": "control", "n": item.n, "action": item.action, "phase": phase}
          for item in actions for phase in ("requested", "done")),
        {"kind": "end"},
    )
    runs = [run(loaded, n, actions=actions, rows=rows) for n in range(3)]
    assert checks(netjudge.evaluate(loaded, "hello", runs, driver_sha256=DRIVER))["controls"].status == "pass"
    for broken in (
        runs[0].model_copy(update={"rows": rows[:-2] + rows[-1:]}),
        runs[0].model_copy(update={"actions": [actions[0], actions[1].model_copy(update={"exit": 1})]}),
        runs[0].model_copy(update={"actions": list(reversed(actions))}),
    ):
        assert checks(netjudge.evaluate(loaded, "hello", [broken, *runs[1:]],
                                        driver_sha256=DRIVER))["controls"].status == "fail"


def test_two_boots_accepts_firmware_restart_group(loaded):
    scenario = loaded.scenario("hello").model_copy(update={"boots": 2})
    loaded = replace(loaded, manifest=loaded.manifest.model_copy(update={"scenarios": [scenario]}))
    reset = pintrace.ResetEvent
    trace = decoded([
        reset(t_ns=0, scope="app-cpu", cause="SW_CPU", injected_by="firmware"),
        reset(t_ns=30, scope="pro-cpu", cause="SW_CPU", injected_by="firmware"),
        reset(t_ns=31, scope="app-cpu", cause="SW_CPU", injected_by="firmware"),
    ])
    runs = [run(loaded, n, decoded=trace, ap_handshake_ns=[40]) for n in range(3)]
    assert checks(netjudge.evaluate(loaded, "hello", runs, driver_sha256=DRIVER))["resets"].status == "pass"


@pytest.mark.parametrize(("moment", "status"), [(30, "fail"), (31, "fail"), (32, "pass")])
def test_handshake_must_follow_last_reset(loaded, moment, status):
    reset = pintrace.ResetEvent(t_ns=31, scope="app-cpu", cause="SW_CPU", injected_by="firmware")
    verdict = netjudge._handshake(run(loaded, 1, decoded=decoded([reset]), ap_handshake_ns=[moment]))
    assert verdict[0] == status


def test_first_missing_trace_is_not_replaced_by_later_run(loaded):
    result = netjudge.evaluate(loaded, "hello", [run(loaded, 1, decoded=None), run(loaded, 2), run(loaded, 3)],
                               driver_sha256=DRIVER)
    assert result.pin_trace_sha256 is None


def restarts(*scopes):
    return [pintrace.ResetEvent(t_ns=index, scope=scope, cause="SW_CPU", injected_by="firmware")
            for index, scope in enumerate(scopes)]


FROM_APP_CPU = ("pro-cpu", "pro-cpu", "app-cpu")
FROM_PRO_CPU = ("app-cpu", "app-cpu", "pro-cpu")


@pytest.mark.parametrize(("boots", "scopes", "status"), [
    (2, FROM_APP_CPU, "pass"), (2, FROM_PRO_CPU, "pass"),
    (3, FROM_APP_CPU + FROM_PRO_CPU, "pass"), (3, FROM_PRO_CPU + FROM_APP_CPU, "pass"),
    (3, FROM_APP_CPU, "fail"), (2, FROM_APP_CPU + FROM_PRO_CPU, "fail"),
    (2, ("app-cpu", "app-cpu"), "fail"), (2, ("pro-cpu", "pro-cpu"), "fail"),
    (2, ("app-cpu", "digital"), "fail"), (1, (), "pass"),
])
def test_a_restart_may_start_on_either_cpu(boots, scopes, status):
    verdict = netjudge._resets(SimpleNamespace(
        observed=True, complete=True, decoded=decoded(restarts("app-cpu", *scopes))), boots)
    assert verdict[0] == status


@pytest.mark.parametrize("scopes", [(), ("pro-cpu", "pro-cpu"), ("app-cpu",)])
def test_an_incomplete_run_leaves_a_missing_restart_unknown(scopes):
    verdict = netjudge._resets(SimpleNamespace(
        observed=True, complete=False, decoded=decoded(restarts("app-cpu", *scopes))), 2)
    assert verdict[0] == "unknown"


@pytest.mark.parametrize("scopes", [FROM_APP_CPU, FROM_PRO_CPU])
def test_the_reset_that_completes_a_restart_needs_its_cause(scopes):
    resets = restarts("app-cpu", *scopes)
    resets[-1] = resets[-1].model_copy(update={"cause": "TG0WDT_CPU"})
    verdict = netjudge._resets(SimpleNamespace(observed=True, complete=True, decoded=decoded(resets)), 2)
    assert verdict == ("fail", "a restart reset does not have cause SW_CPU")
