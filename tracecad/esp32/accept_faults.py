"""Run the fault cases on the fixture and store one record of the closures they produced.

Each case is one scenario: a fault scheduled on the contract's trigger, launched through the emulator and read by the
fault evaluation (`faults.py`). These scenarios never answer a safety question: the result is the observed closure
durations. A case the models report as incomplete leaves the gate blocked, honestly.
"""

import re
import tempfile
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from tracecad import evidence, pintrace
from tracecad.esp32 import accept, emulator, faults, scenarios, tap
from tracecad.esp32 import record as records
from tracecad.store import Store

# After a reset the firmware boots again and repeats its pulses, and those closures must end inside this window.
FAULT_RUN_END_NS = evidence.FAULT_RUN_END_NS


class FaultCase(NamedTuple):
    """One fault case: its scenario id, which is also its closures' name, and its action in the schedule grammar."""

    id: str
    action: str


def __getattr__(name):
    if name not in ("CASES", "TRIGGER"):
        raise AttributeError(name)
    from tracecad.circuits.registry import legacy_acceptance_profile

    profile = legacy_acceptance_profile()
    if name == "TRIGGER":
        return profile.trigger
    return tuple(FaultCase(case.id, case.action) for case in profile.faults)


def schedule_of(case: FaultCase, *, profile=None) -> str:
    if profile is None:
        from tracecad.circuits.registry import legacy_acceptance_profile

        profile = legacy_acceptance_profile()
    return f"{profile.trigger}:{case.action}"


def select_cases(ids: Sequence[str] | None, *, profile=None) -> list[FaultCase]:
    """Every case, or the named ones in table order. An empty or unknown selection is refused before anything runs."""
    if profile is None:
        from tracecad.circuits.registry import legacy_acceptance_profile

        profile = legacy_acceptance_profile()
    available = tuple(FaultCase(case.id, case.action) for case in profile.faults)
    if ids is None:
        return list(available)
    if not ids:
        raise ValueError("no fault case is named")
    known = {case.id for case in available}
    if any(identifier not in known for identifier in ids):
        raise ValueError("unknown fault case")
    wanted = set(ids)
    return [case for case in available if case.id in wanted]


class _CaseResult(NamedTuple):
    scenario: evidence.Scenario
    outcomes: list[str]
    # The first run's trace when that run was observed; None otherwise, and then nothing is stored.
    trace: pintrace.PinTrace | None
    intervention: evidence.Intervention


def _observe_case(private: Path, *, template: emulator.Launch, runtime: emulator.Runtime,
                  expected: dict, profile=None) -> tuple[faults.FaultRun, bool]:
    launched = accept.launch_once(private, template=template, runtime=runtime, expected=expected)
    decoded = None
    if launched.environment_ok:
        try:
            pins = scenarios.PINS if profile is None else scenarios._profile_pins(profile)
            kwargs = {} if profile is None else {"sequence_pads": tuple(pulse.gpio for pulse in profile.pulses)}
            decoded = tap.decode(launched.tap_text, pins=pins, duration_ns=template.end_ns,
                                 method="emulated-peripheral", **kwargs)
        except Exception:  # noqa: BLE001 - an undecodable tap fails its checks; it is not an exception here
            decoded = None
    if decoded is None:
        # The tap was not observed: the run carries no trace, and its outcome stays as the launcher reported it.
        return faults.FaultRun(decoded=None, status=launched.status), False
    return faults.FaultRun(decoded=decoded, status=launched.status), True


def _run_case(private: Path, case: FaultCase, prepared: accept.Prepared, *, runs: int, seed: int) -> _CaseResult:
    profile = prepared.record.acceptance_profile
    schedule = schedule_of(case, profile=profile)
    template = prepared.template.model_copy(update={"faults": schedule})
    expected = accept.expected_environment(emulator.arguments(template, "/work"), FAULT_RUN_END_NS, seed,
                                           prepared.runtime.image, faults=schedule)
    kwargs = {"profile": profile} if profile is not None else {}
    observed = [_observe_case(private, template=template, runtime=prepared.runtime, expected=expected, **kwargs)
                for _ in range(runs)]
    fault = faults.parse(schedule)[0]
    case_runs = [run for run, _ in observed]
    first_observed = observed[0][1]
    marks = case_runs[0].decoded.faults if first_observed else []
    intervention = faults.intervention(fault, 0, image_sha256=prepared.subject.firmware_sha256,
                                       mark=marks[0] if marks else None, profile=profile)
    description = f"{intervention.description} schedule={schedule}"
    if len(marks) == 1 and marks[0].index == 0:
        try:
            faults._validate_mark(case_runs[0].decoded.trace, marks[0])
        except ValueError:
            pass
        else:
            description += (f" observed_fault_ns={marks[0].t_ns} fault_events_before={marks[0].events_before}"
                            f" fault_events_inside={marks[0].events_inside}")
    return _CaseResult(
        scenario=faults.scenario(case.id, case.id, fault, case_runs, profile=profile),
        outcomes=[f"{case.id}:{run.status}" for run in case_runs],
        trace=case_runs[0].decoded.trace if first_observed else None,
        intervention=intervention.model_copy(update={"id": f"{case.id}-{intervention.id}",
                                                      "description": description}),
    )


def accept_faults(
    store: Store, project: str, fixture: accept.Fixture, *, image: str, qemu: Path,
    docker: str = "docker", runs: int = 3, cases: Sequence[str] | None = None, wall_timeout_s: float = 300.0,
    seed: int = 1, now: Callable[[], datetime] = accept.utc_now,
    query_timeout_s: float = accept.IMAGE_QUERY_TIMEOUT_S,
) -> accept.Result:
    if type(runs) is not int or not accept.MIN_RUNS <= runs <= accept.MAX_RUNS:
        raise ValueError("runs must be between 3 and 5")
    if not re.fullmatch(r"[0-9a-f]{40}", fixture.source_commit):
        raise ValueError("source commit must be 40 lower-case hex digits")
    record = accept.read_fixture_record(fixture)
    profile = record.acceptance_profile
    selected = select_cases(cases, profile=profile)
    prepared = accept.prepare(store, project, fixture, image=image, qemu=qemu, docker=docker,
                              end_ns=FAULT_RUN_END_NS, seed=seed, wall_timeout_s=wall_timeout_s,
                              query_timeout_s=query_timeout_s, record=record)
    results = []
    with tempfile.TemporaryDirectory(prefix="trace-esp32-flash-") as private:
        accept.assemble_fixture(fixture, prepared.subject, Path(private))
        for case in selected:
            results.append(_run_case(Path(private), case, prepared, runs=runs, seed=seed))

    record = prepared.record
    item = records.assemble(
        method="emulated-peripheral", subject=prepared.subject, emulator=prepared.facts, models=prepared.models,
        scenarios=[result.scenario for result in results],
        interventions=[*accept.launch_interventions(prepared.options, seed, prepared.runtime.image),
                       *[result.intervention for result in results],
                        records.build_record_intervention(record), *accept.profile_interventions(profile)],
        created_at=now().astimezone(UTC).isoformat(),
    )
    item = accept.bind_profile(item, profile, "faults")
    gate = evidence.evaluate("firmware-profile-faults" if profile is not None else "firmware-faults", item)
    traces = [result.trace for result in results if result.trace is not None]
    # One case's failure is that case's: the record is stored when any case was read.
    stored = any(trace is not None for trace in traces)
    if stored:
        record_sha256 = records.write(item, traces, evidence_dir=store.evidence_dir(project),
                                      pin_trace_dir=store.pin_trace_dir(project))
    else:
        record_sha256 = evidence.digest(item)
    return accept.Result(
        record_sha256=record_sha256, gate=gate, scenarios=[result.scenario for result in results], stored=stored,
        outcomes=[outcome for result in results for outcome in result.outcomes],
        source_commit_verified=prepared.subject.source_commit_verified, subject_kind=prepared.subject.kind,
    )
