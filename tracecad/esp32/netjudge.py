"""Common evaluation of a network suite's runs."""

import re
from collections import Counter
from collections.abc import Callable, Sequence

from pydantic import ConfigDict

from tracecad import evidence, pintrace
from tracecad.engine import Record
from tracecad.esp32 import netrun, suite, tap


class NetRun(Record):
    model_config = ConfigDict(extra="forbid", strict=True, arbitrary_types_allowed=True, frozen=True)

    rows: tuple
    complete: bool
    suite_sha256: str | None
    driver_sha256: str | None
    decoded: tap.Decoded | None
    status: str
    actions: list[netrun.Action]
    ntp_silent: bool
    observed: bool
    launch_id: str
    capture_intact: bool | None
    ap_handshake_ns: list[int] | None
    firmware_version: str | None
    end_ns: int
    teardown_ok: bool | None


OUTCOME_DETAILS: dict[str, str] = {
    "exited": "The emulator or the driver exited without completing the run.",
    "timed-out": "The launch reached its wall-clock limit before its bound.",
    "unresolved": "The launch's containers could not be identified, so nothing was supervised or read.",
    "identity-mismatch": "A container's image or the emulator's command could not be verified or did not match what was launched.",
    "efuse-changed": "The eFuse image changed during the run.",
    "malformed-handshake": "The emulator's report of access point handshakes had a malformed line.",
}

LAUNCH_ID = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")
INADMISSIBLE = "A run was not admissible for this scenario."
Verdict = tuple[str, str]
OTHER_CPU = {"pro-cpu": "app-cpu", "app-cpu": "pro-cpu"}


def _combine(name: str, verdicts: Sequence[Verdict]) -> evidence.Check:
    if not verdicts:
        return evidence.Check(name=name, status="unknown", detail="No runs were available.")
    for status in ("fail", "unknown"):
        for index, (actual, detail) in enumerate(verdicts, 1):
            if actual == status:
                return evidence.Check(name=name, status=status, detail=f"Run {index}: {detail}"[:300])
    return evidence.Check(name=name, status="pass", detail=f"All runs passed: {verdicts[0][1]}"[:300])


def _runs(runs: Sequence[NetRun]) -> evidence.Check:
    ids = [run.launch_id for run in runs]
    if any(not LAUNCH_ID.fullmatch(identity) for identity in ids):
        detail = "A launch identity is not a UUIDv4 in 32 lowercase hex digits."
    elif len(set(ids)) != len(ids):
        detail = "A launch identity repeats."
    elif len(ids) < 3:
        detail = "At least three runs are required."
    else:
        return evidence.Check(name="runs", status="pass", detail="Every run has its own launch identity.")
    return evidence.Check(name="runs", status="fail", detail=detail)


def _complete(run: NetRun) -> Verdict:
    if run.status != "ended":
        return "fail", OUTCOME_DETAILS.get(run.status, "The launch did not complete.")
    if not run.observed:
        return "fail", "the observation file was not observed"
    if not run.complete:
        return "fail", "the observation file has no end line"
    if run.teardown_ok is False:
        return "fail", "the emulator's teardown or the capture's close failed"
    if run.teardown_ok is None:
        return "unknown", "the teardown is not attested"
    return "pass", "ended, complete, and torn down"


def _tap(run: NetRun) -> Verdict:
    if run.capture_intact is False:
        return "fail", "the capture's integrity check failed"
    if run.capture_intact is None:
        return "unknown", "the capture's integrity is not attested"
    if run.decoded is None:
        return "fail", "the pin tap could not be decoded"
    if run.decoded.trace.duration_ns != run.end_ns:
        return "fail", "the pin tap was decoded at another bound than the launch's"
    if run.decoded.truncated or run.decoded.dropped_tail:
        return "fail", "the pin tap is truncated"
    if run.decoded.unmodelled:
        return "fail", "the pin tap has an unmodelled write"
    return "pass", "the pin tap is complete at the launch's bound"


def _controls(run: NetRun, scenario: suite.SuiteScenario) -> Verdict:
    if not run.observed:
        return "unknown", "the observation file is missing"
    if [(action.action, action.n) for action in run.actions] != [
        (action, number) for number, action in enumerate(scenario.controls, 1)
    ]:
        return "fail", f"the performed control actions are not the plan of {scenario.id}"
    if len(run.actions) > netrun.MAX_CONTROL_ACTIONS:
        return "fail", f"more than {netrun.MAX_CONTROL_ACTIONS} control actions"
    observed = [(row.get("n"), row.get("action"), row.get("phase")) for row in run.rows
                if row.get("kind") == "control"]
    expected = [item for action in run.actions for item in (
        (action.n, action.action, "requested"), (action.n, action.action, "done"))]
    if observed != expected:
        return "fail", "the control lines differ from the performed actions, in order"
    if any(action.exit != 0 for action in run.actions):
        return "fail", "a control action exited non-zero"
    return "pass", "every control action was requested, performed and done, in order"


def _resets(run: NetRun, boots: int) -> Verdict:
    if not run.observed:
        return "unknown", "the observation file is missing"
    if run.decoded is None:
        return "unknown", "no pin tap"
    resets = run.decoded.trace.resets
    short = "fail" if run.complete else "unknown"
    if not resets:
        return short, "the tap shows no reset"
    shape = [(reset.scope, reset.cause, reset.injected_by) for reset in resets]
    boot = ("app-cpu", "SW_CPU", "firmware")
    if any(reset.injected_by != "firmware" for reset in resets):
        return "fail", "a reset was injected rather than produced by the firmware"
    if shape[0] != boot:
        return "fail", f"the first reset is {shape[0]}; the boot is {boot}"
    position = 1
    for _ in range(1, boots):
        start = position
        if position == len(shape):
            return short, "no restart group after the boot"
        # The CPU that calls the restart resets the other one first and itself last, so either CPU may come first.
        first = shape[position][0]
        if first not in OTHER_CPU:
            return "fail", f"the restart starts with {shape[position]}, expected a CPU reset"
        while position < len(shape) and shape[position][0] == first:
            position += 1
        if any(cause != "SW_CPU" for _, cause, _ in shape[start:position + 1]):
            return "fail", "a restart reset does not have cause SW_CPU"
        if position == len(shape):
            return short, f"no {OTHER_CPU[first]} reset completes the restart"
        if shape[position][0] != OTHER_CPU[first]:
            return "fail", f"after the restart group the reset is {shape[position]}, expected {OTHER_CPU[first]}"
        position += 1
    if position != len(shape):
        return "fail", f"unexpected resets {shape[position:]}"
    return "pass", "the tap shows the boot and the required restart group, all produced by the firmware"


def _handshake(run: NetRun) -> Verdict:
    if run.ap_handshake_ns is None:
        return "unknown", "the emulator's handshake report was not supplied"
    if not run.ap_handshake_ns:
        return "fail", "the emulator announced no handshake completion"
    if run.decoded is None:
        return "unknown", "no pin tap"
    resets = run.decoded.trace.resets
    if not resets:
        return "unknown", "the tap has no reset to anchor the handshake on"
    if any(resets[-1].t_ns < moment < run.end_ns for moment in run.ap_handshake_ns):
        return "pass", "a handshake completed after the last reset and within the bound"
    return "fail", "no handshake completed after the last reset and within the bound"


def _identity(run: NetRun, loaded: suite.Suite, driver_sha256: str | None) -> Verdict:
    start = run.rows[0] if run.rows and run.rows[0].get("kind") == "start" else None
    if start is None:
        return "unknown", "a run has no start line"
    if (start.get("suite_sha256") != loaded.sha256 or
            (run.suite_sha256 is not None and run.suite_sha256 != loaded.sha256)):
        return "fail", "a start line names another suite"
    if driver_sha256 is not None and (
        start.get("driver_sha256") != driver_sha256 or
        (run.driver_sha256 is not None and run.driver_sha256 != driver_sha256)
    ):
        return "fail", "a start line names another driver"
    if driver_sha256 is None or run.driver_sha256 is None:
        return "unknown", "No driver hash was given."
    if run.suite_sha256 is None:
        return "unknown", "a run has no suite hash"
    return "pass", "every start line names this driver"


def _admissible(run: NetRun, loaded: suite.Suite, scenario: suite.SuiteScenario,
                driver_sha256: str | None, repeated: set[str]) -> bool:
    if run.decoded is not None and run.decoded.faults:
        return False
    if not run.observed or run.launch_id in repeated or not LAUNCH_ID.fullmatch(run.launch_id):
        return False
    return all(verdict[0] == "pass" for verdict in (
        _complete(run), _tap(run), _controls(run, scenario), _identity(run, loaded, driver_sha256)))


def evaluate(loaded: suite.Suite, scenario_id: str, runs: Sequence[NetRun], *,
             driver_sha256: str | None) -> evidence.Scenario:
    scenario = loaded.scenario(scenario_id)
    counts = Counter(run.launch_id for run in runs)
    repeated = {identity for identity, count in counts.items() if count > 1}
    admissible = [_admissible(run, loaded, scenario, driver_sha256, repeated) for run in runs]
    named_driver = driver_sha256 or next(
        (run.rows[0].get("driver_sha256") for run in runs if run.rows and run.rows[0].get("kind") == "start"
         and isinstance(run.rows[0].get("driver_sha256"), str)), None)

    def identity(run: NetRun) -> Verdict:
        status, detail = _identity(run, loaded, named_driver)
        return ("unknown", "No driver hash was given.") if driver_sha256 is None and status == "pass" else (status, detail)

    judges: list[tuple[str, Callable[[NetRun], Verdict]]] = [
        ("complete", _complete), ("tap", _tap), ("controls", lambda run: _controls(run, scenario)),
        ("resets", lambda run: _resets(run, scenario.boots)),
        ("driver-identity", identity), ("ap-handshake", _handshake),
    ]
    common = [_runs(runs), *(_combine(name, [judge(run) for run in runs]) for name, judge in judges)]
    if not all(admissible):
        common = [evidence.Check(name=check.name, status="unknown", detail=INADMISSIBLE)
                  if check.status == "pass" else check for check in common]
    results = []
    for run, allowed in zip(runs, admissible, strict=True):
        context = suite.Run(scenario_id, run.rows, run.decoded, run.end_ns, run.ntp_silent,
                            tuple((action.action, action.exit) for action in run.actions), run.firmware_version)
        verdicts = loaded.judge(scenario_id, context)
        results.append([(check.status if allowed or check.status == "fail" else "unknown",
                         check.detail if allowed or check.status != "pass" else INADMISSIBLE)
                        for check in verdicts])
    own = [_combine(name, [result[index] for result in results]) for index, name in enumerate(scenario.checks)]
    checks = [*common, *own]
    trace_digest = pintrace.digest(runs[0].decoded.trace) if runs and runs[0].decoded is not None else None
    return evidence.Scenario(id=scenario_id, passed=all(check.status == "pass" for check in checks),
                             checks=checks, runs=len(runs), reproducibility="outcome", pin_trace_sha256=trace_digest)
