import json
import os
import shutil

import pytest
from test_evidence import record
from test_lab import recorded_trace

from tracecad import evidence, lab_results, lab_stimulus, pintrace
from tracecad.circuits.garage import model as garage_model
from tracecad.cli import example
from tracecad.lab_evidence import RECORD_LIMIT
from tracecad.lab_stimulus import stimulus_for
from tracecad.store import Store

PROJECT = "garage-controller"
NEEDS_PERMISSIONS = pytest.mark.skipif(os.geteuid() == 0, reason="root reads files whatever their mode")
NEIGHBOUR_KINDS = ["misnamed", "oversize", "unparseable", "other"]


@pytest.fixture
def project(tmp_path):
    store = Store(tmp_path)
    head = store.save(example(PROJECT), None)
    return store, head


@pytest.fixture
def solver(monkeypatch):
    calls = []

    def simulate(design, settings, pulses, drive=None):
        calls.append(drive)
        return {"status": "simulated", "engine": "fake", "axis": "s", "x": [], "traces": [],
                "events": [], "checks": [], "limitations": []}

    monkeypatch.setattr(garage_model, "run_garage", simulate)
    return calls


def store_trace(store, trace):
    directory = store.pin_trace_dir(PROJECT)
    directory.mkdir(parents=True, exist_ok=True)
    sha = pintrace.digest(trace)
    (directory / f"{sha}.json").write_text(trace.model_dump_json(by_alias=True))
    return sha


def record_json(trace_sha, *, method="emulated-peripheral", interventions=(), scenario="A2",
                created_at="2026-12-21T00:00:00+00:00"):
    data = record(method, "fixture", [scenario], "shape")
    data["scenarios"][0]["pin_trace_sha256"] = trace_sha
    data["interventions"] = list(interventions)
    data["created_at"] = created_at
    return evidence.FirmwareEvidence.model_validate(data).model_dump_json(by_alias=True)


def record_sha(text):
    return evidence.digest(evidence.FirmwareEvidence.model_validate_json(text))


def write_record(store, text, name=None):
    directory = store.evidence_dir(PROJECT)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / (name or f"{record_sha(text)}.json")).write_text(text)


def store_record(store, trace_sha, *, method="emulated-peripheral", interventions=(), scenario="A2"):
    write_record(store, record_json(trace_sha, method=method, interventions=interventions, scenario=scenario))


def test_profile_record_cannot_resolve_as_legacy_fault_even_with_colliding_id(project):
    from test_profile_evidence import pulse_record

    store, _ = project
    trace, _ = recorded_trace()
    sha = store_trace(store, trace)
    data = pulse_record()
    data["scenarios"][0]["id"] = "A6-pro"
    data["scenarios"][0]["pin_trace_sha256"] = sha
    write_record(store, evidence.FirmwareEvidence.model_validate(data).model_dump_json(by_alias=True))
    with pytest.raises(ValueError, match="profile"):
        lab_stimulus.fault_stimulus_for(store, PROJECT, sha, scenario_id="A6-pro")
    with pytest.raises(ValueError, match="profile"):
        stimulus_for(store, PROJECT, sha)
    store_record(store, sha, scenario="A7-dig")
    with pytest.raises(ValueError, match="profile"):
        lab_stimulus.fault_stimulus_for(store, PROJECT, sha, scenario_id="A7-dig")


def test_build_profile_marker_alone_refuses_legacy_replay(project):
    from test_profile_evidence import profile

    store, _ = project
    trace, _ = recorded_trace()
    sha = store_trace(store, trace)
    intervention = {"id": "build-record", "kind": "environment",
                    "description": f"checked against it, acceptance profile sha256 {profile().sha256};"}
    store_record(store, sha, interventions=[intervention], scenario="A6-pro")
    with pytest.raises(ValueError, match="profile"):
        stimulus_for(store, PROJECT, sha)
    with pytest.raises(ValueError, match="profile"):
        lab_stimulus.fault_stimulus_for(store, PROJECT, sha)


def test_legacy_replay_allows_build_record_without_profile_digest_label(project):
    store, _ = project
    trace, _ = recorded_trace()
    sha = store_trace(store, trace)
    intervention = {"id": "build-record", "kind": "environment", "description": "no acceptance profile was used"}
    store_record(store, sha, interventions=[intervention], scenario="A6-pro")
    assert stimulus_for(store, PROJECT, sha)[1].sha256 == sha
    assert lab_stimulus.fault_stimulus_for(store, PROJECT, sha)[2].id == "A6-pro"


def write_neighbour(store, kind, trace_sha):
    text = record_json(trace_sha)
    if kind == "misnamed":
        write_record(store, text, name=f"{'f' * 64}.json")
    elif kind == "oversize":
        write_record(store, text + " " * (RECORD_LIMIT + 1 - len(text)))
    elif kind == "unparseable":
        write_record(store, "{not json", name=f"{'d' * 64}.json")
    elif kind == "other":
        write_record(store, record_json("9" * 64))


def environment(identifier):
    return {"id": identifier, "kind": "environment", "description": "bench supply"}


def trace_with_resets(resets):
    trace, _ = recorded_trace()
    return trace.model_copy(update={"resets": [pintrace.ResetEvent.model_validate(item) for item in resets]})


def app_cpu_reset_trace():
    return trace_with_resets([{"t_ns": 1_100_000_000, "cause": "SW_CPU", "scope": "app-cpu",
                               "injected_by": "firmware"}])


def run_cli(monkeypatch, capsys, store, *args):
    from tracecad.cli import main

    monkeypatch.setenv("TRACE_HOME", str(store.root))
    monkeypatch.setattr("sys.argv", ["tracecad", "lab", PROJECT, *args])
    main()
    return json.loads(capsys.readouterr().out)


def refuse_cli(monkeypatch, capsys, store, *args):
    with pytest.raises(SystemExit) as refused:
        run_cli(monkeypatch, capsys, store, *args)
    err = capsys.readouterr().err
    assert refused.value.code == 2
    assert "error:" in err and "Traceback" not in err
    return err


def test_pin_trace_drives_lab_and_names_record(project, solver, monkeypatch, capsys):
    store, _ = project
    trace, _ = recorded_trace()
    sha = store_trace(store, trace)
    store_record(store, sha, interventions=[environment("bench")])
    before = sorted(path.relative_to(store.root) for path in store.root.rglob("*"))

    report = run_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--settings", '{"scenario":"door"}')

    assert report["stimulus"] == {"kind": "pin-trace", "method": "emulated-peripheral", "sha256": sha,
                                  "label": "emulated-peripheral; interventions: bench (environment)",
                                  "steered": False, "interventions": ["bench"]}
    assert "capture" not in report
    assert solver[0] is not None
    results_dir = store.evidence_dir(PROJECT).parent / "lab-results"
    assert sorted(path.relative_to(store.root) for path in store.root.rglob("*")
                  if not path.is_relative_to(results_dir)) == before
    assert lab_results.list_results(store, PROJECT)[0]["source"] == "cli"


def test_lookup_builds_declaration_from_record(project):
    store, _ = project
    trace, _ = recorded_trace()
    sha = store_trace(store, trace)
    store_record(store, sha, interventions=[environment("bench")])

    found, declared = stimulus_for(store, PROJECT, sha)

    assert pintrace.digest(found) == sha
    assert declared.method == "emulated-peripheral"
    assert declared.sha256 == sha
    assert [item.id for item in declared.interventions] == ["bench"]


def test_fault_lookup_binds_trace_to_one_scenario_in_multi_case_record(project):
    store, _ = project
    trace, _ = recorded_trace()
    sha = store_trace(store, trace)
    data = record("emulated-peripheral", "fixture", ["A6-pro", "A7-dig"], "shape")
    data["scenarios"][0]["pin_trace_sha256"] = sha
    data["scenarios"][1]["pin_trace_sha256"] = "a" * 64
    write_record(store, evidence.FirmwareEvidence.model_validate(data).model_dump_json(by_alias=True))
    found, declared, scenario = lab_stimulus.fault_stimulus_for(store, PROJECT, sha)
    assert pintrace.digest(found) == declared.sha256 == sha
    assert scenario.id == "A6-pro"


def test_fault_lookup_refuses_ambiguous_scenario_binding(project):
    store, _ = project
    trace, _ = recorded_trace()
    sha = store_trace(store, trace)
    data = record("emulated-peripheral", "fixture", ["A6-pro", "A7-dig"], "shape")
    for scenario in data["scenarios"]:
        scenario["pin_trace_sha256"] = sha
    write_record(store, evidence.FirmwareEvidence.model_validate(data).model_dump_json(by_alias=True))
    with pytest.raises(ValueError, match="ambiguous"):
        lab_stimulus.fault_stimulus_for(store, PROJECT, sha)
    _, _, scenario = lab_stimulus.fault_stimulus_for(store, PROJECT, sha, scenario_id="A7-dig")
    assert scenario.id == "A7-dig"
    with pytest.raises(ValueError, match="missing"):
        lab_stimulus.fault_stimulus_for(store, PROJECT, sha, scenario_id="A8")


def test_fault_lookup_selects_equivalent_single_and_multi_case_records(project):
    store, _ = project
    sha = store_trace(store, recorded_trace()[0])
    selected = environment("A6-pro-fault-0-stall")
    other = {**environment("A9-gpio-out-fault-0-poke"), "kind": "guest-state"}
    common = environment("bench")
    single = record("emulated-peripheral", "fixture", ["A6-pro"], "shape")
    single["scenarios"][0]["pin_trace_sha256"] = sha
    single["interventions"] = [common, selected]
    multi = record("emulated-peripheral", "fixture", ["A6-pro", "A9-gpio-out"], "shape")
    multi["scenarios"][0] = single["scenarios"][0]
    multi["scenarios"][1]["pin_trace_sha256"] = "a" * 64
    multi["interventions"] = [common, selected, other]
    write_record(store, evidence.FirmwareEvidence.model_validate(multi).model_dump_json(by_alias=True))
    _, multi_declared, _ = lab_stimulus.fault_stimulus_for(store, PROJECT, sha, scenario_id="A6-pro")
    assert not evidence.evaluate_stimulus("lab-stimulus", [multi_declared]).steered
    write_record(store, evidence.FirmwareEvidence.model_validate(single).model_dump_json(by_alias=True))
    _, declared, scenario = lab_stimulus.fault_stimulus_for(store, PROJECT, sha, scenario_id="A6-pro")
    assert scenario.id == "A6-pro"
    assert [item.id for item in declared.interventions] == ["bench", "A6-pro-fault-0-stall"]
    assert declared == multi_declared


def test_fault_lookup_does_not_ignore_other_case_intervention_on_trace(project):
    store, _ = project
    trace = recorded_trace()[0]
    other = environment("A7-dig-fault-0-reset")
    trace.interventions.append(evidence.Intervention.model_validate(other))
    sha = store_trace(store, trace)
    single = record("emulated-peripheral", "fixture", ["A6-pro"], "shape")
    single["scenarios"][0]["pin_trace_sha256"] = sha
    multi = record("emulated-peripheral", "fixture", ["A6-pro", "A7-dig"], "shape")
    multi["scenarios"][0] = single["scenarios"][0]
    multi["interventions"] = [other]
    for data in (single, multi):
        write_record(store, evidence.FirmwareEvidence.model_validate(data).model_dump_json(by_alias=True))
    with pytest.raises(ValueError, match="ambiguous"):
        lab_stimulus.fault_stimulus_for(store, PROJECT, sha, scenario_id="A6-pro")


@pytest.mark.parametrize("changed", ["bench", "selected", "scenario"])
def test_fault_lookup_rejects_real_selected_record_conflicts(project, changed):
    store, _ = project
    sha = store_trace(store, recorded_trace()[0])
    data = record("emulated-peripheral", "fixture", ["A6-pro"], "shape")
    data["scenarios"][0]["pin_trace_sha256"] = sha
    data["interventions"] = [environment("bench"), environment("A6-pro-fault-0-stall")]
    write_record(store, evidence.FirmwareEvidence.model_validate(data).model_dump_json(by_alias=True))
    if changed == "scenario":
        data["scenarios"][0]["passed"] = not data["scenarios"][0]["passed"]
    else:
        data["interventions"][0 if changed == "bench" else 1]["description"] = "different"
    write_record(store, evidence.FirmwareEvidence.model_validate(data).model_dump_json(by_alias=True))
    with pytest.raises(ValueError, match="ambiguous|different"):
        lab_stimulus.fault_stimulus_for(store, PROJECT, sha, scenario_id="A6-pro")


def test_identical_declarations_from_two_records_are_accepted(project):
    store, _ = project
    trace, _ = recorded_trace()
    sha = store_trace(store, trace)
    store_record(store, sha, scenario="A2")
    store_record(store, sha, scenario="A3")

    _, declared = stimulus_for(store, PROJECT, sha)

    assert declared.method == "emulated-peripheral"


def test_gate_refusal_is_the_lab_result_not_an_error(project, solver, monkeypatch, capsys):
    store, _ = project
    trace, _ = recorded_trace()
    sha = store_trace(store, trace)
    store_record(store, sha, method="mock")

    report = run_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--settings", '{"scenario":"door"}')

    assert report["status"] == "unavailable"
    assert report["stimulus"] == {"kind": "pin-trace", "sha256": sha}
    assert solver == []


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("with_cpu_reset", [False, True])
def test_stored_trace_drives_the_real_solver(project, monkeypatch, capsys, with_cpu_reset):
    store, _ = project
    trace = app_cpu_reset_trace() if with_cpu_reset else recorded_trace()[0]
    sha = store_trace(store, trace)
    store_record(store, sha)

    report = run_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--settings", '{"scenario":"door"}')

    assert report["status"] == "simulated"
    assert report["stimulus"] == {"kind": "pin-trace", "method": "emulated-peripheral", "sha256": sha,
                                  "label": "emulated-peripheral", "steered": False, "interventions": []}
    cpu_notes = [item for item in report["limitations"] if "CPU reset" in item]
    if with_cpu_reset:
        assert cpu_notes == [("A CPU reset (app-cpu) at 1100000000 ns lies inside the window; "
                              "CPU resets do not reset the pads in this model.")]
    else:
        assert cpu_notes == []


def test_pin_trace_without_settings_is_refused(project, monkeypatch, capsys):
    store, _ = project
    sha = store_trace(store, recorded_trace()[0])
    store_record(store, sha)

    err = refuse_cli(monkeypatch, capsys, store, "--pin-trace", sha)

    assert "--pin-trace requires --settings" in err


def test_without_option_the_capture_still_drives_the_lab(project, monkeypatch, capsys):
    store, _ = project
    sha = store_trace(store, recorded_trace()[0])
    store_record(store, sha)

    report = run_cli(monkeypatch, capsys, store, "--settings", '{"scenario":"door"}')

    assert report["stimulus"]["kind"] == "capture"


@pytest.mark.parametrize("digest", ["ABC", "A" * 64, "a" * 63, "a" * 63 + "g", "a" * 65])
def test_malformed_digest_is_refused(project, monkeypatch, capsys, digest):
    store, _ = project
    store_record(store, store_trace(store, recorded_trace()[0]))

    err = refuse_cli(monkeypatch, capsys, store, "--pin-trace", digest, "--settings", '{"scenario":"door"}')

    assert "64 lowercase hexadecimal" in err


def test_digest_no_record_names_is_refused(project, monkeypatch, capsys):
    store, _ = project
    sha = store_trace(store, recorded_trace()[0])

    err = refuse_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--settings", '{"scenario":"door"}')

    assert "No stored firmware evidence record names pin trace" in err


def test_named_trace_missing_from_store_is_refused(project, monkeypatch, capsys):
    store, _ = project
    trace, _ = recorded_trace()
    sha = pintrace.digest(trace)
    store_record(store, sha)

    err = refuse_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--settings", '{"scenario":"door"}')

    assert "is missing" in err


def test_named_trace_with_other_content_is_refused(project, monkeypatch, capsys):
    store, _ = project
    trace, _ = recorded_trace()
    sha = pintrace.digest(trace)
    store_record(store, sha)
    other, _ = recorded_trace(extra_light=True)
    store.pin_trace_dir(PROJECT).mkdir(parents=True, exist_ok=True)
    (store.pin_trace_dir(PROJECT) / f"{sha}.json").write_text(other.model_dump_json(by_alias=True))

    err = refuse_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--settings", '{"scenario":"door"}')

    assert "unreadable: name does not match content" in err


def test_named_trace_that_does_not_parse_is_refused(project, monkeypatch, capsys):
    store, _ = project
    trace, _ = recorded_trace()
    sha = pintrace.digest(trace)
    store_record(store, sha)
    store.pin_trace_dir(PROJECT).mkdir(parents=True, exist_ok=True)
    (store.pin_trace_dir(PROJECT) / f"{sha}.json").write_text("{}")

    err = refuse_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--settings", '{"scenario":"door"}')

    assert "unreadable: invalid record" in err


def test_records_with_different_declarations_are_refused(project, monkeypatch, capsys):
    store, _ = project
    trace, _ = recorded_trace()
    sha = store_trace(store, trace)
    store_record(store, sha, interventions=[environment("bench")])
    store_record(store, sha, interventions=[environment("other")], scenario="A3")

    err = refuse_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--settings", '{"scenario":"door"}')

    assert "different declarations" in err


@pytest.mark.parametrize("kind", NEIGHBOUR_KINDS)
def test_bad_neighbour_beside_good_record_is_skipped(project, kind):
    store, _ = project
    sha = store_trace(store, recorded_trace()[0])
    store_record(store, sha, interventions=[environment("bench")])
    write_neighbour(store, kind, sha)

    _, declared = stimulus_for(store, PROJECT, sha)

    assert [item.id for item in declared.interventions] == ["bench"]


@pytest.mark.parametrize("kind", NEIGHBOUR_KINDS)
def test_bad_record_alone_names_nothing(project, kind):
    store, _ = project
    sha = store_trace(store, recorded_trace()[0])
    write_neighbour(store, kind, sha)

    with pytest.raises(ValueError, match="No stored firmware evidence record names pin trace"):
        stimulus_for(store, PROJECT, sha)


@NEEDS_PERMISSIONS
def test_unreadable_record_beside_good_record_is_skipped(project):
    store, _ = project
    sha = store_trace(store, recorded_trace()[0])
    store_record(store, sha, interventions=[environment("bench")])
    text = record_json(sha)
    write_record(store, text)
    path = store.evidence_dir(PROJECT) / f"{record_sha(text)}.json"
    path.chmod(0)
    try:
        _, declared = stimulus_for(store, PROJECT, sha)
    finally:
        path.chmod(0o600)

    assert [item.id for item in declared.interventions] == ["bench"]


@NEEDS_PERMISSIONS
def test_unreadable_record_alone_names_nothing(project):
    store, _ = project
    sha = store_trace(store, recorded_trace()[0])
    text = record_json(sha)
    write_record(store, text)
    path = store.evidence_dir(PROJECT) / f"{record_sha(text)}.json"
    path.chmod(0)
    try:
        with pytest.raises(ValueError, match="No stored firmware evidence record names pin trace"):
            stimulus_for(store, PROJECT, sha)
    finally:
        path.chmod(0o600)


@NEEDS_PERMISSIONS
def test_unreadable_trace_is_refused_with_one_message(project, monkeypatch, capsys):
    store, _ = project
    trace, _ = recorded_trace()
    sha = store_trace(store, trace)
    store_record(store, sha)
    path = store.pin_trace_dir(PROJECT) / f"{sha}.json"
    path.chmod(0)
    try:
        err = refuse_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--settings", '{"scenario":"door"}')
    finally:
        path.chmod(0o600)

    assert "Stored pin trace" in err and "is unreadable" in err


def test_symlinked_record_is_not_used(project):
    store, _ = project
    sha = store_trace(store, recorded_trace()[0])
    text = record_json(sha)
    outside = store.root / "outside-record.json"
    outside.write_text(text)
    directory = store.evidence_dir(PROJECT)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{record_sha(text)}.json").symlink_to(outside)

    with pytest.raises(ValueError, match="No stored firmware evidence record names pin trace"):
        stimulus_for(store, PROJECT, sha)


def test_symlinked_trace_is_refused(project, monkeypatch, capsys):
    store, _ = project
    trace, _ = recorded_trace()
    sha = store_trace(store, trace)
    store_record(store, sha)
    outside = store.root / "outside-trace.json"
    outside.write_text(trace.model_dump_json(by_alias=True))
    path = store.pin_trace_dir(PROJECT) / f"{sha}.json"
    path.unlink()
    path.symlink_to(outside)

    err = refuse_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--settings", '{"scenario":"door"}')

    assert "is unreadable: not a regular file" in err


def record_with_digest_prefix(trace_sha, prefix):
    for minute in range(10):
        for second in range(60):
            text = record_json(trace_sha, created_at=f"2026-12-21T00:{minute:02d}:{second:02d}+00:00")
            if record_sha(text).startswith(prefix):
                return text
    raise AssertionError(f"no record digest starts with {prefix}")


def test_record_beyond_the_view_cap_is_not_used(project):
    store, _ = project
    sha = store_trace(store, recorded_trace()[0])
    # Invalid record-form names sort before this digest, placing it beyond the record budget.
    write_record(store, record_with_digest_prefix(sha, "f"))
    for number in range(65):
        write_record(store, "not a record", name=f"{number:064x}.json")

    with pytest.raises(ValueError, match="No stored firmware evidence record names pin trace"):
        stimulus_for(store, PROJECT, sha)


def test_record_within_the_view_cap_is_used_beside_many_bad_files(project):
    store, _ = project
    sha = store_trace(store, recorded_trace()[0])
    store_record(store, sha, interventions=[environment("bench")])
    for number in range(100):
        write_record(store, "not a record", name=f"zz-junk-{number:03d}.json")

    _, declared = stimulus_for(store, PROJECT, sha)

    assert [item.id for item in declared.interventions] == ["bench"]

