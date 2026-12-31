"""The fault acceptance: one scenario per fault case, each launched through the real emulator path on the fixture."""

import hashlib

import pytest
from test_esp32_accept import (
    IMAGE,
    NOW,
    PROJECT,
    UART,
    build_world,
    esp32_board,
    install_profile_record,
    read_record,
    write_fixture_record,
)

from tracecad import cosim, evidence, lab_evidence, lab_stimulus
from tracecad.circuits.garage.firmware import (
    FAULT_CASES,
    FAULT_TRIGGER,
    RELAY_PINS,
    TRIGGER_PIN,
)
from tracecad.cli import example
from tracecad.esp32 import accept, accept_faults, emulator, faults


@pytest.fixture
def world(tmp_path):
    return build_world(tmp_path)


@pytest.fixture(scope="module")
def clean_fault_run(tmp_path_factory):
    root = tmp_path_factory.mktemp("clean-fault-run")
    runs_root = root / "runs-root"
    runs_root.mkdir()
    shared_world = build_world(root)
    clean_taps(shared_world)
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(accept.runs.RUNS_ENVIRONMENT, raising=False)
        patch.setattr(accept.runs, "RUNS_ROOT", runs_root)
        result = run_faults(shared_world)
    return shared_world, result, read_record(shared_world, result.record_sha256)

FAULT_END = 20_000_000_000
TRIGGER = "gpio25=H+125000000"
FIRE = 1_125_000_000
HIGH = 1_000_000_000
LOW = 1_200_000_000
EXPECTED_ACTIONS = {
    "A6-pro": "stall=pro", "A6-app": "stall=app", "A6-both": "stall=both",
    "A7-dig": "reset=dig", "A7-mwdt0-sys": "reset=mwdt0-sys", "A7-mwdt1-sys": "reset=mwdt1-sys",
    "A7-mwdt0-cpu": "reset=mwdt0-cpu", "A7-mwdt1-cpu": "reset=mwdt1-cpu", "A7-rtcwdt-sys": "reset=rtcwdt-sys",
    "A7-rtcwdt-rtc": "reset=rtcwdt-rtc", "A7-poweron": "reset=poweron", "A8": "brownout",
    "A9-gpio-out": "poke=gpio.out.25=0", "A9-gpio-enable": "poke=gpio.enable.25=0",
    "A9-gpio-out-sel": "poke=gpio.out_sel.25=256", "A9-idle-level": "poke=rmt.idle_level.0=1",
    "A9-end-marker": "poke=rmt.end_marker.0=0",
}
SCHEDULES = {case_id: f"{TRIGGER}:{action}" for case_id, action in EXPECTED_ACTIONS.items()}


def test_pro_reset_is_diagnostic_but_still_requires_complete_observations(clean_fault_run):
    _, _, record = clean_fault_run
    data = record.model_dump(mode="json", by_alias=True)
    scenario = next(item for item in data["scenarios"] if item["id"] == "A7-mwdt0-cpu")
    scenario["passed"] = False
    next(check for check in scenario["checks"] if check["name"] == "modelled")["status"] = "fail"
    result = evidence.evaluate("firmware-faults", data)
    assert result.passed, result.blockers
    assert result.diagnostic_cases == ["A7-mwdt0-cpu"]
    modelled = next(check for check in scenario["checks"] if check["name"] == "modelled")
    modelled["status"] = "unknown"
    assert not evidence.evaluate("firmware-faults", data).passed
    modelled["status"] = "fail"
    next(check for check in scenario["checks"] if check["name"] == "complete")["status"] = "fail"
    assert not evidence.evaluate("firmware-faults", data).passed
    next(check for check in scenario["checks"] if check["name"] == "complete")["status"] = "pass"
    other = next(item for item in data["scenarios"] if item["id"] == "A7-mwdt1-cpu")
    other["passed"] = False
    next(check for check in other["checks"] if check["name"] == "modelled")["status"] = "fail"
    assert not evidence.evaluate("firmware-faults", data).passed


def test_profile_cases_use_profile_trigger_and_actions():
    from tracecad.circuits.registry import legacy_acceptance_profile
    from tracecad.esp32.acceptance_profile import FaultCase

    profile = legacy_acceptance_profile().model_copy(update={
        "trigger_gpio": 27,
        "faults": (FaultCase(id="custom-reset", action="reset=dig"),),
    })
    case = accept_faults.select_cases(None, profile=profile)[0]
    assert case.id == "custom-reset"
    assert accept_faults.schedule_of(case, profile=profile) == f"{profile.trigger}:reset=dig"

# (mask, PRO cause, APP cause) as the tap reports each reset kind (tap.py's cause codes).
RESET_RECORDS = {"dig": (7, 3, 3), "mwdt0-sys": (7, 7, 7), "mwdt1-sys": (7, 8, 8), "mwdt0-cpu": (1, 11, 0),
                 "mwdt1-cpu": (2, 0, 11), "rtcwdt-sys": (7, 9, 9), "rtcwdt-rtc": (0xF, 16, 16), "poweron": (0xF, 1, 1)}


def fault_tap(action, *, unmodelled=False, second_pair=False):
    """A complete tap for one case: pad 25 rises at 1 s, the fault fires 125 ms later, and the pad falls at 1.2 s.

    With no action no pair is written at all."""
    # An RMT poke's pad is routed to channel 0's signal at the pair, so its overwrite is evidence.
    source = "sig87" if action is not None and action.startswith("poke=rmt") else "sig25"
    inside, timeline = [], [f"P {HIGH} 25 H N {source} c"]
    if unmodelled:
        timeline.append(f"U {HIGH + 1} iomux 10 1")
    if action is not None:
        kind, _, detail = action.partition("=")
        if kind == "reset":
            mask, pro, app = RESET_RECORDS[detail]
            inside.append(f"R {FIRE} {mask:x} {pro} {app}")
        elif kind == "poke":
            target = detail.rsplit("=", 1)[0].split(".")
            field = target[1] if target[0] == "gpio" else "rmt"
            inside.append(f"W {FIRE} 25 {field}")
        timeline.append(f"F {FIRE} 0 begin")
        timeline.extend(inside)
        timeline.append(f"F {FIRE} 0 end")
        if second_pair:
            timeline.extend([f"F {FIRE + 1} 1 begin", f"F {FIRE + 1} 1 end"])
    timeline.append(f"P {LOW} 25 L N {source} p")
    lines = ["trace-tap 1", *(f"P 0 {pin} X N none c" for pin in range(40)), "R 0 f 1 1", *timeline]
    return "\n".join(lines) + "\n"


def clean_taps(world):
    world.config["fault_texts"] = {schedule: {"tap": fault_tap(EXPECTED_ACTIONS[case_id]), "uart": UART,
                                              "completion": True}
                                   for case_id, schedule in SCHEDULES.items()}
    world.config["fault_variants"] = {}
    world.write_config()


def run_faults(world, *, cases=None, runs=3, wall_timeout_s=30.0, project=PROJECT):
    world.write_config()
    return accept_faults.accept_faults(
        world.store, project, world.fixture, image=IMAGE, qemu=world.qemu, docker=str(world.docker),
        runs=runs, cases=cases, wall_timeout_s=wall_timeout_s, query_timeout_s=30.0, now=lambda: NOW,
    )


def test_fault_runtime_binds_profile_and_uses_profile_schedule(world):
    from tracecad.circuits.registry import legacy_acceptance_profile
    from tracecad.esp32.acceptance_profile import FaultCase as ProfileFault

    legacy = legacy_acceptance_profile()
    profile = legacy.model_copy(update={"faults": (ProfileFault(id="custom", action="stall=pro"),)})
    clean_taps(world)
    install_profile_record(world, profile)
    result = run_faults(world)
    record = read_record(world, result.record_sha256)
    assert result.gate.gate == "firmware-profile-faults"
    assert result.gate.passed, result.gate.blockers
    assert record.acceptance_profile == profile
    assert record.acceptance_kind == "faults"
    assert record.subject.controller_sources_sha256 == {
        name: hashlib.sha256((world.fixture.sources / name).read_bytes()).hexdigest() for name in profile.sources
    }
    build = next(item.description for item in record.interventions if item.id == "build-record")
    assert profile.sha256 in build
    assert hashlib.sha256((world.build / "build.json").read_bytes()).hexdigest() in build
    assert [scenario.id for scenario in record.scenarios] == ["custom"]
    assert any(f"schedule={profile.trigger}:stall=pro" in item.description for item in record.interventions)
    assert any(item.id == item.kind == "acceptance-profile" and item.image_sha256 == profile.sha256
               for item in record.interventions)


def test_fault_cases_are_selected_once_before_image_inspection(world, monkeypatch):
    clean_taps(world)
    select_cases = accept_faults.select_cases
    calls = []

    def select_once(*args, **kwargs):
        calls.append(len(world.calls()))
        return select_cases(*args, **kwargs)

    monkeypatch.setattr(accept_faults, "select_cases", select_once)
    run_faults(world, cases=["A6-pro"])
    assert calls == [0]


def test_all_fault_cases_at_closure_capacity_are_stored(world, monkeypatch):
    """Store 17 cases at the row cap, five runs, long fault names and times through the run's end."""
    from test_esp32_accept import HASH, IMAGE_ID

    monkeypatch.setattr(accept, "image_identifier", lambda *args: IMAGE_ID)
    monkeypatch.setattr(accept, "emulator_binary_hash", lambda *args: HASH)

    def launch(private, *, template, runtime, expected):
        case = next(case for case, schedule in SCHEDULES.items() if template.faults == schedule)
        text = fault_tap(EXPECTED_ACTIONS[case]).replace("P 0 27 X N none c", "P 0 27 L N none c")
        text = text.replace("P 0 32 X N none c", "P 0 32 L N none c")
        text = text.replace(f"P {HIGH} 25 H", "P 0 25 H")
        text = text.replace(str(FIRE), str(125_000_000)).replace(str(LOW), str(200_000_000))
        timestamp = 200_000_000
        for index in range(85):
            duration = 1_000_000_000 if index < 11 else 100_000_000
            text += "".join(f"P {timestamp + 1} {pin} X N gpio c\n" for pin in (25, 27, 32))
            timestamp += duration
            text += "".join(f"P {timestamp} {pin} L N gpio c\n" for pin in (25, 27, 32))
        return accept.Launched("ended", True, text, "")

    monkeypatch.setattr(accept, "launch_once", launch)
    result = run_faults(world, runs=5)
    assert result.stored and result.gate.passed
    stored = read_record(world, result.record_sha256)
    assert len(stored.scenarios) == 17
    assert all(len(item.closures) == 256 for item in stored.scenarios)
    assert all(item.closures[0].window_ns == FAULT_END for item in stored.scenarios)
    assert (world.store.evidence_dir(PROJECT) / f"{result.record_sha256}.json").stat().st_size <= lab_evidence.RECORD_LIMIT


@pytest.mark.parametrize("change", ["duplicate", "mixed-runs", "extra-id", "bound-end"])
def test_fault_gate_blocks_inconsistent_command_record(world, monkeypatch, change):
    from test_esp32_accept import HASH, IMAGE_ID

    monkeypatch.setattr(accept, "image_identifier", lambda *args: IMAGE_ID)
    monkeypatch.setattr(accept, "emulator_binary_hash", lambda *args: HASH)
    def launch(private, *, template, runtime, expected):
        case = next(case for case, schedule in SCHEDULES.items() if template.faults == schedule)
        return accept.Launched("ended", True, fault_tap(EXPECTED_ACTIONS[case]), "")
    monkeypatch.setattr(accept, "launch_once", launch)
    result = run_faults(world)
    data = read_record(world, result.record_sha256).model_dump(mode="json", by_alias=True)
    assert evidence.evaluate("firmware-faults", data).passed
    scenario = data["scenarios"][0]
    if change == "duplicate":
        scenario["closures"].append(dict(scenario["closures"][0]))
    elif change == "mixed-runs":
        scenario["runs"] = 4
    elif change == "extra-id":
        data["scenarios"].append({**scenario, "id": "A99"})
    else:
        scenario["closures"][0]["closure_ns"] = scenario["closures"][0]["window_ns"]
    result = evidence.evaluate("firmware-faults", data)
    assert not result.passed
    if change == "extra-id":
        assert not any("A99" in blocker for blocker in result.blockers)


@pytest.mark.parametrize("change", ["zero", "touch"])
def test_fault_gate_accepts_non_overlapping_command_rows(world, monkeypatch, change):
    from test_esp32_accept import HASH, IMAGE_ID

    monkeypatch.setattr(accept, "image_identifier", lambda *args: IMAGE_ID)
    monkeypatch.setattr(accept, "emulator_binary_hash", lambda *args: HASH)
    def launch(private, *, template, runtime, expected):
        case = next(case for case, schedule in SCHEDULES.items() if template.faults == schedule)
        return accept.Launched("ended", True, fault_tap(EXPECTED_ACTIONS[case]), "")
    monkeypatch.setattr(accept, "launch_once", launch)
    result = run_faults(world)
    data = read_record(world, result.record_sha256).model_dump(mode="json", by_alias=True)
    rows = data["scenarios"][0]["closures"]
    first = rows[0]
    rows.append({**first, "closure_ns": 0 if change == "zero" else 1,
                 "window_ns": first["window_ns"] if change == "zero"
                 else first["window_ns"] - first["closure_ns"]})
    assert evidence.evaluate("firmware-faults", data).passed


def machine_values(world):
    return [call["args"][call["args"].index("-machine") + 1] for call in world.launches()]


def test_fault_command_refuses_a_build_without_a_record(world):
    (world.build / "build.json").unlink(missing_ok=True)
    with pytest.raises(ValueError, match="build record"):
        run_faults(world, cases=["A6-pro"])
    assert world.launches() == []


def test_fault_production_record_runs_but_cannot_pass_fixture_gate(world):
    write_fixture_record(world, subject="firmware-image", profile="production-board")
    clean_taps(world)
    result = run_faults(world, cases=["A6-pro"])
    assert result.subject_kind == "production-image"
    assert any("Subject kind production-image is not allowed" in item for item in result.gate.blockers)


def test_record_preserves_observed_fault_time_and_schedule(world):
    clean_taps(world)
    result = run_faults(world, cases=["A6-pro"])
    stored = read_record(world, result.record_sha256)
    item = next(item for item in stored.interventions if item.id == "A6-pro-fault-0-stall")
    assert f"schedule={SCHEDULES['A6-pro']}" in item.description
    assert f"observed_fault_ns={FIRE}" in item.description
    assert "fault_events_before=1 fault_events_inside=0" in item.description


def test_unobserved_fault_never_gets_an_action_time(world, monkeypatch):
    from test_esp32_accept import HASH, IMAGE_ID

    monkeypatch.setattr(accept, "image_identifier", lambda *args: IMAGE_ID)
    monkeypatch.setattr(accept, "emulator_binary_hash", lambda *args: HASH)
    monkeypatch.setattr(accept, "launch_once", lambda *args, **kwargs: accept.Launched(
        "ended", True, fault_tap(None), ""))
    result = run_faults(world, cases=["A6-pro"])
    stored = read_record(world, result.record_sha256)
    item = next(item for item in stored.interventions if item.id == "A6-pro-fault-0-stall")
    assert f"schedule={SCHEDULES['A6-pro']}" in item.description
    assert "observed_fault_ns" not in item.description


def test_recorded_multi_case_trace_selects_and_validates_fault_timeline(world, monkeypatch):
    from test_esp32_accept import HASH, IMAGE_ID

    monkeypatch.setattr(accept, "image_identifier", lambda *args: IMAGE_ID)
    monkeypatch.setattr(accept, "emulator_binary_hash", lambda *args: HASH)

    def launch(private, *, template, runtime, expected):
        case = next(case for case, schedule in SCHEDULES.items() if template.faults == schedule)
        text = fault_tap(EXPECTED_ACTIONS[case])
        for gpio in (25, 27, 32):
            text = text.replace(f"P 0 {gpio} X N", f"P 0 {gpio} Z N")
        return accept.Launched("ended", True, text, "")

    monkeypatch.setattr(accept, "launch_once", launch)
    result = run_faults(world, cases=["A6-pro", "A6-app"])
    stored = read_record(world, result.record_sha256)
    sha = stored.scenarios[0].pin_trace_sha256
    assert stored.scenarios[1].pin_trace_sha256 == sha
    with pytest.raises(ValueError, match="ambiguous"):
        lab_stimulus.fault_stimulus_for(world.store, PROJECT, sha)
    trace, declared, scenario = lab_stimulus.fault_stimulus_for(world.store, PROJECT, sha, scenario_id="A6-app")
    timeline = cosim.fault_timeline(trace, declared, scenario, command_s=0.5,
                                    channels={"door": 25, "light": 27, "lock": 32},
                                    relay_pins=RELAY_PINS, trigger_pin=TRIGGER_PIN,
                                    schedules={name: f"{FAULT_TRIGGER}:{action}" for name, action in FAULT_CASES})
    assert timeline.scenario_id == "A6-app"
    assert timeline.schedule == SCHEDULES["A6-app"]
    assert timeline.trigger_ns == 500_000_000
    assert timeline.action_ns == 625_000_000
    assert timeline.initial_pins["26"].drive == "unknown"
    assert [(item.t_ns, item.drive) for item in timeline.events] == [(500_000_000, "high"), (700_000_000, "low")]


def test_recorded_a7_reset_releases_relay_inside_fault_pair(world, monkeypatch):
    from test_esp32_accept import HASH, IMAGE_ID

    monkeypatch.setattr(accept, "image_identifier", lambda *args: IMAGE_ID)
    monkeypatch.setattr(accept, "emulator_binary_hash", lambda *args: HASH)
    text = fault_tap("reset=dig")
    for gpio in (25, 27, 32):
        text = text.replace(f"P 0 {gpio} X N", f"P 0 {gpio} Z N")
    text = text.replace(f"F {FIRE} 0 end",
                        f"P {FIRE} 25 Z N gpio c\nP {FIRE} 26 X N gpio c\nF {FIRE} 0 end")
    text = text.replace(f"P {LOW} 25 L N sig25 p\n", "")
    monkeypatch.setattr(accept, "launch_once", lambda *args, **kwargs: accept.Launched("ended", True, text, ""))
    result = run_faults(world, cases=["A7-dig"])
    stored = read_record(world, result.record_sha256)
    trace, declared, scenario = lab_stimulus.fault_stimulus_for(
        world.store, PROJECT, stored.scenarios[0].pin_trace_sha256)
    timeline = cosim.fault_timeline(trace, declared, scenario, command_s=0.5,
                                    channels={"door": 25, "light": 27, "lock": 32},
                                    relay_pins=RELAY_PINS, trigger_pin=TRIGGER_PIN,
                                    schedules={name: f"{FAULT_TRIGGER}:{action}" for name, action in FAULT_CASES})
    assert timeline.initial_pins["26"].drive == "unknown"
    assert timeline.resets[0].t_ns == timeline.action_ns
    assert timeline.action_events_inside == 2
    assert timeline.events[timeline.action_event_index].drive == "hiz"
    assert timeline.events[timeline.action_event_index + 1].drive == "unknown"


# ---- the case table, the gate and the titles agree --------------------------------------------------------------------

def test_the_case_table_matches_the_expected_actions():
    assert {case.id: case.action for case in accept_faults.CASES} == EXPECTED_ACTIONS
    assert len(accept_faults.CASES) == 17


def test_the_gate_names_every_case_in_table_order():
    assert evidence.GATES["firmware-faults"].scenarios == tuple(case.id for case in accept_faults.CASES)


def test_the_titles_name_every_case_and_the_retired_ids_are_gone():
    titles = lab_evidence.SCENARIO_TITLES
    assert all(titles.get(case.id) for case in accept_faults.CASES)
    assert not {"A6", "A7", "A9"} & set(titles)


def test_every_case_id_is_within_the_readers_scenario_id_bound():
    assert all(len(case.id) <= evidence.SCENARIO_ID_LIMIT for case in accept_faults.CASES)


def test_the_run_bound_is_twenty_seconds():
    assert accept_faults.FAULT_RUN_END_NS == FAULT_END


@pytest.mark.parametrize("case_id", list(EXPECTED_ACTIONS))
def test_each_case_schedule_is_one_canonical_fault(case_id):
    schedule = SCHEDULES[case_id]
    (fault,) = faults.parse(schedule)
    assert faults.encode([fault]) == schedule


# ---- the emulator takes a schedule and records it --------------------------------------------------------------------

@pytest.mark.parametrize("case_id", list(EXPECTED_ACTIONS))
def test_each_case_is_given_its_schedule_in_the_machine_argument(case_id, tmp_path):
    options = emulator.arguments(emulator.Launch(workdir=tmp_path, end_ns=FAULT_END, faults=SCHEDULES[case_id]),
                                 "/work")
    assert options[1] == f"esp32,trace-end-ns={FAULT_END},trace-faults={SCHEDULES[case_id]}"


def test_a_valid_schedule_is_accepted_and_kept(tmp_path):
    assert emulator.Launch(workdir=tmp_path, end_ns=FAULT_END, faults="t=1:brownout").faults == "t=1:brownout"


@pytest.mark.parametrize("schedule", ["t=1:STALL=pro", "t=1:brownout;", "gpio25=H+1:poke=gpio.out.25=2", ""])
def test_an_invalid_or_empty_schedule_is_refused(tmp_path, schedule):
    with pytest.raises(ValueError):
        emulator.Launch(workdir=tmp_path, end_ns=FAULT_END, faults=schedule)


def test_no_schedule_adds_no_fault_argument(tmp_path):
    options = emulator.arguments(emulator.Launch(workdir=tmp_path, end_ns=FAULT_END), "/work")
    assert options[1] == f"esp32,trace-end-ns={FAULT_END}"
    assert not any("trace-faults" in option for option in options)


def test_the_recorded_environment_names_the_schedule_only_when_there_is_one():
    options = ["-icount", "shift=3,align=off,sleep=off", "-rtc", "base=2026-01-01T00:00:00,clock=vm"]
    with_schedule = accept.expected_environment(options, FAULT_END, 1, IMAGE, faults="t=1:brownout")
    assert with_schedule["faults"] == "t=1:brownout"
    assert "faults" not in accept.expected_environment(options, 9_000_000_000, 1, IMAGE)


# ---- the command --------------------------------------------------------------------------------------------------

def test_three_clean_runs_of_every_case_pass_and_list_each_closure(clean_fault_run):
    _, result, _ = clean_fault_run
    assert [item.id for item in result.scenarios] == [case.id for case in accept_faults.CASES]
    assert result.gate.passed, result.gate.blockers
    assert all(item.closures for item in result.scenarios)
    assert {closure["scenario"] for closure in result.gate.closures} == set(EXPECTED_ACTIONS)
    assert len(result.outcomes) == 3 * 17 and set(result.outcomes) == {f"{case}:ended" for case in EXPECTED_ACTIONS}
    assert result.stored


def test_the_stored_record_has_one_scenario_per_case_and_confirms_each_poke(clean_fault_run):
    _, _, record = clean_fault_run
    assert [item.id for item in record.scenarios] == list(EXPECTED_ACTIONS)
    pokes = [item for item in record.interventions if item.kind == "guest-state"]
    assert len(pokes) == 5
    assert all(item.count == 1 and item.confirmed_by for item in pokes)


def test_command_cases_match_fault_gate_policy(clean_fault_run):
    _, result, record = clean_fault_run
    assert result.gate.passed, result.gate.blockers
    for case, scenario in zip(accept_faults.CASES, record.scenarios, strict=True):
        assert tuple(check.name for check in scenario.checks) == evidence.FAULT_CHECKS
        action = evidence.FAULT_ACTIONS[case.id]
        expected_id = f"{case.id}-fault-0-{action}"
        interventions = [item for item in record.interventions if item.id == expected_id]
        assert len(interventions) == 1
        assert interventions[0].kind == ("guest-state" if action == "poke" else "environment")


def test_every_case_is_launched_with_its_schedule_three_times(clean_fault_run):
    shared_world, _, _ = clean_fault_run
    expected = [f"esp32,trace-end-ns={FAULT_END},trace-faults={schedule}"
                for schedule in SCHEDULES.values() for _ in range(3)]
    assert machine_values(shared_world) == expected


def test_a_case_with_an_unmodelled_write_fails_modelled_and_the_others_stay_listed(world):
    clean_taps(world)
    world.config["fault_texts"][SCHEDULES["A7-dig"]]["tap"] = fault_tap("reset=dig", unmodelled=True)
    result = run_faults(world, cases=["A7-dig", "A8"])
    failed = next(item for item in result.scenarios if item.id == "A7-dig")
    assert not failed.passed
    assert any(check.name == "modelled" and check.status == "fail" for check in failed.checks)
    assert "Scenario A7-dig check modelled is fail." in result.gate.blockers
    assert not result.gate.passed
    others = [item for item in result.scenarios if item.id != "A7-dig"]
    assert all(item.closures for item in others)


def test_a_fault_that_did_not_fire_fails_fired(world):
    clean_taps(world)
    world.config["fault_texts"][SCHEDULES["A8"]]["tap"] = fault_tap(None)
    result = run_faults(world, cases=["A8"])
    scenario = next(item for item in result.scenarios if item.id == "A8")
    assert any(check.name == "fired" and check.status == "fail" for check in scenario.checks)


def test_a_run_with_two_fault_marks_fails_fired(world):
    clean_taps(world)
    world.config["fault_texts"][SCHEDULES["A6-pro"]]["tap"] = fault_tap("stall=pro", second_pair=True)
    result = run_faults(world, cases=["A6-pro"])
    scenario = next(item for item in result.scenarios if item.id == "A6-pro")
    assert any(check.name == "fired" and check.status == "fail" for check in scenario.checks)


def test_a_run_that_timed_out_is_not_complete(world):
    clean_taps(world)
    world.config["fault_variants"][SCHEDULES["A6-app"]] = "hang"
    result = run_faults(world, cases=["A6-app"], wall_timeout_s=2.0)
    assert "A6-app:timed-out" in result.outcomes
    scenario = next(item for item in result.scenarios if item.id == "A6-app")
    assert any(check.name == "complete" and check.status == "fail" for check in scenario.checks)
    assert not result.gate.passed


def test_an_undecodable_tap_is_a_failing_check_not_an_exception(world):
    clean_taps(world)
    world.config["fault_texts"][SCHEDULES["A9-gpio-out"]]["tap"] = "garbage\n"
    result = run_faults(world, cases=["A9-gpio-out", "A8"])
    scenario = next(item for item in result.scenarios if item.id == "A9-gpio-out")
    assert not scenario.passed and scenario.pin_trace_sha256 is None
    assert result.stored


def test_the_fault_command_accepts_a_project_on_its_esp32_pins(world):
    world.store.save(esp32_board(), None)
    clean_taps(world)
    assert run_faults(world, cases=["A8"], project="esp32-board").stored


def test_the_fault_command_refuses_a_project_without_an_esp32_before_launching(world):
    world.store.save(example("led-circuit"), None)
    with pytest.raises(ValueError, match="the project needs one supported ESP32 with GPIO 25, 27 and 32 connected"):
        run_faults(world, cases=["A8"], project="led-circuit")
    assert world.calls() == []


def test_only_the_named_cases_run_and_the_gate_is_blocked_for_each_missing_one(world):
    clean_taps(world)
    result = run_faults(world, cases=["A7-poweron", "A8"])
    assert [item.id for item in result.scenarios] == ["A7-poweron", "A8"]
    assert len(machine_values(world)) == 6
    assert not result.gate.passed
    missing = [blocker for blocker in result.gate.blockers if blocker.endswith("must appear exactly once.")]
    assert len(missing) == 15


def test_an_unknown_case_is_refused_before_anything_launches(world):
    clean_taps(world)
    with pytest.raises(ValueError, match="unknown fault case"):
        run_faults(world, cases=["A6-nope"])
    assert world.calls() == []


def test_fewer_than_three_runs_are_refused(world):
    clean_taps(world)
    with pytest.raises(ValueError, match="runs must be between 3 and 5"):
        run_faults(world, runs=2)
    assert world.calls() == []


def test_an_unreadable_first_tap_fails_only_its_case_and_the_record_is_stored(world):
    # The cases that were read are evaluated and stored; the unreadable case has no trace digest.
    clean_taps(world)
    world.config["fault_texts"][SCHEDULES["A6-pro"]]["tap"] = "garbage\n"
    result = run_faults(world)
    by_id = {item.id: item for item in result.scenarios}
    assert by_id["A6-pro"].pin_trace_sha256 is None and not by_id["A6-pro"].passed
    assert all(item.pin_trace_sha256 is not None for case_id, item in by_id.items() if case_id != "A6-pro")
    assert result.stored and not result.gate.passed
