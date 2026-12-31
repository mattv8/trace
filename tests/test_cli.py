import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tracecad import cli
from tracecad.store import Store


def invoke(directory, *args, env_overrides=None):
    env = os.environ.copy()
    for name in ("TRACE_IDENTITY_DB", "TRACE_IDENTITY_DB_FILE", "TRACE_TOKEN_FILE", "TRACE_TOKEN"):
        env.pop(name, None)
    pythonpath = os.pathsep.join(filter(None, (str(Path(__file__).resolve().parents[1]), env.get("PYTHONPATH"))))
    env.update({"TRACE_HOME": str(directory), "PYTHONPATH": pythonpath})
    env.update(env_overrides or {})
    return subprocess.run([sys.executable, "-c", "from tracecad.cli import main; main()", *args], env=env,
                          timeout=30, capture_output=True, text=True, check=False)


def test_demo_integrates_power_and_usb_without_overwriting(tmp_path):
    result = invoke(tmp_path, "demo")
    assert result.returncode == 0, result.stderr
    store = Store(tmp_path)
    garage = store.inspect("garage-controller")
    refs = {p["ref"] for p in garage["design"]["components"]}
    assert {"U1", "U2", "U3", "K1", "K2", "K3", "J1", "J2", "J3"} <= refs
    assert garage["jobs"][0]["kind"] == "preview"
    assert invoke(tmp_path, "demo").returncode == 0
    assert store.inspect("garage-controller") == garage


def test_serve_blocks_unauthenticated_external_address(tmp_path):
    result = invoke(tmp_path, "serve", "--host", "0.0.0.0")
    assert result.returncode != 0
    assert "TRACE_IDENTITY_DB" in result.stderr


def test_accounts_requires_database(tmp_path):
    result = invoke(tmp_path, "accounts", "migrate")
    assert result.returncode != 0
    assert "TRACE_IDENTITY_DB" in result.stderr


def test_serve_rejects_mixed_credentials(tmp_path):
    result = invoke(tmp_path, "serve", env_overrides={
        "TRACE_IDENTITY_DB": "postgresql://localhost/trace", "TRACE_TOKEN_FILE": str(tmp_path / "token")})
    assert result.returncode != 0
    assert "TRACE_TOKEN" in result.stderr


def test_identity_database_reads_secret_file(tmp_path, monkeypatch):
    from tracecad.cli import identity_database

    secret = tmp_path / "dsn"
    secret.write_text("postgresql://trace:secret@db/trace\n")
    monkeypatch.delenv("TRACE_IDENTITY_DB", raising=False)
    monkeypatch.setenv("TRACE_IDENTITY_DB_FILE", str(secret))
    assert identity_database(argparse.ArgumentParser()) == "postgresql://trace:secret@db/trace"


def test_identity_database_rejects_both_sources(tmp_path, monkeypatch):
    from tracecad.cli import identity_database

    monkeypatch.setenv("TRACE_IDENTITY_DB", "postgresql://localhost/trace")
    monkeypatch.setenv("TRACE_IDENTITY_DB_FILE", str(tmp_path / "dsn"))
    with pytest.raises(SystemExit):
        identity_database(argparse.ArgumentParser())


@pytest.mark.kicad
def test_native_garage_footprints_parse(tmp_path):
    from tracecad.cli import example

    store = Store(tmp_path)
    project = store.save(example("garage-controller"), None)
    if os.getenv("KICAD10_FOOTPRINT_DIR"):
        assert not [item for item in project["findings"] if item["code"] in {
            "placement_overlap", "placement_out_of_bounds", "placement_keepout", "footprint_unavailable"
        }]
    board = store.source(project["name"], project["revision"]) / "board.kicad_pcb"
    report = tmp_path / "report.json"
    subprocess.run([os.environ["KICAD_CLI"], "pcb", "drc", "--format", "json",
                    str(board), "-o", str(report)], timeout=30, check=True)
    if os.getenv("KICAD10_FOOTPRINT_DIR"):
        violations = {item["type"] for item in json.loads(report.read_text())["violations"]}
        assert not violations.intersection({"shorting_items", "copper_edge_clearance", "courtyards_overlap"})


@pytest.mark.kicad
def test_native_led_preview_and_fabrication(tmp_path):
    from tracecad.cli import example
    from tracecad.jobs import Jobs

    store = Store(tmp_path)
    project = store.save(example("led-circuit"), None)
    jobs = Jobs(store)
    for kind, files in [
        ("preview", ["schematic.svg", "pcb.svg", "top.png", "iso.png", "board.glb"]),
        ("manufacturing", ["manufacturing-review.zip", "board.step", "bom.csv", "position.csv"]),
    ]:
        job = jobs.submit("led-circuit", project["revision"], kind)
        assert jobs.run_once()
        result = jobs.get("led-circuit", job["id"])
        assert result["status"] != "failed", result["findings"][:10]
        for file in files:
            assert jobs.file("led-circuit", job["id"], file).stat().st_size > 0


def accept_argv(directory, *extra):
    return ["tracecad", "esp32", "accept", "--project", "garage-controller",
            "--fixture-build", str(directory / "build"), "--fixture-sources", str(directory / "sources"),
            "--source-commit", "a" * 40, "--image", "trace-emulator:local", *extra]


def fake_result(passed):
    from tracecad import evidence
    from tracecad.esp32 import accept

    gate = evidence.GateResult(
        gate="firmware-pulses", passed=passed, blockers=[] if passed else ["Scenario A1 did not pass."],
        label="emulated-peripheral", steered=False, models=[], not_evidence_for=["startup"],
    )
    return accept.Result(record_sha256="b" * 64, gate=gate, scenarios=[], stored=True,
                         outcomes=["ended"] * 3, source_commit_verified=False, subject_kind="fixture")


def run_accept_command(monkeypatch, tmp_path, argv, fake):
    from tracecad import cli
    from tracecad.esp32 import accept

    monkeypatch.setattr(accept, "accept_pulses", fake)
    monkeypatch.setenv("TRACE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as caught:
        cli.main()
    return caught.value.code


@pytest.mark.parametrize(("passed", "code"), [(True, 0), (False, 1)])
def test_esp32_accept_exit_codes_and_json(tmp_path, monkeypatch, capsys, passed, code):
    seen = {}

    def fake(store, project, fixture, **kwargs):
        seen.update(project=project, fixture=fixture, **kwargs)
        return fake_result(passed)

    assert run_accept_command(monkeypatch, tmp_path, accept_argv(tmp_path), fake) == code
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"record_sha256", "stored", "gate", "scenarios", "outcomes", "not_evidence_for",
                         "source_commit_verified", "subject_kind"}
    assert set(data["gate"]) == {"gate", "passed", "blockers", "steered"}
    assert data["gate"]["passed"] is passed and data["stored"] is True
    assert data["source_commit_verified"] is False and data["subject_kind"] == "fixture"
    assert data["outcomes"] == ["ended"] * 3 and data["not_evidence_for"] == ["startup"]
    assert seen["project"] == "garage-controller" and seen["runs"] == 3
    assert seen["qemu"] == Path("tools/esp32/qemu") and seen["image"] == "trace-emulator:local"
    assert seen["fixture"].source_commit == "a" * 40
    assert seen["fixture"].build == tmp_path / "build" and seen["fixture"].sources == tmp_path / "sources"


def test_esp32_accept_refusal_exits_two_with_message(tmp_path, monkeypatch, capsys):
    def refuse(*args, **kwargs):
        raise ValueError("the project needs one supported ESP32 with GPIO 25, 27 and 32 connected")

    assert run_accept_command(monkeypatch, tmp_path, accept_argv(tmp_path), refuse) == 2
    assert "the project needs one supported ESP32 with GPIO 25, 27 and 32 connected" in capsys.readouterr().err


def test_esp32_accept_passes_runs_flag(tmp_path, monkeypatch):
    seen = {}

    def fake(store, project, fixture, **kwargs):
        seen.update(kwargs)
        return fake_result(True)

    assert run_accept_command(monkeypatch, tmp_path, accept_argv(tmp_path, "--runs", "4"), fake) == 0
    assert seen["runs"] == 4


def test_esp32_accept_reports_unstored_blocked_records(tmp_path, monkeypatch, capsys):
    result = fake_result(False).model_copy(update={"stored": False, "record_sha256": "c" * 64})
    assert run_accept_command(monkeypatch, tmp_path, accept_argv(tmp_path), lambda *a, **k: result) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["stored"] is False and data["gate"]["passed"] is False


def test_esp32_accept_unexpected_exception_exits_two_with_class_name_only(tmp_path, monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise RuntimeError("secret detail")

    assert run_accept_command(monkeypatch, tmp_path, accept_argv(tmp_path), broken) == 2
    err = capsys.readouterr().err
    assert "RuntimeError" in err and "secret detail" not in err


def test_esp32_accept_runs_two_is_refused_before_any_work(tmp_path, monkeypatch, capsys):
    argv = accept_argv(tmp_path, "--runs", "2")
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setenv("TRACE_HOME", str(tmp_path / "home"))
    from tracecad import cli

    with pytest.raises(SystemExit) as caught:
        cli.main()
    assert caught.value.code == 2
    assert "runs must be between 3 and 5" in capsys.readouterr().err


def network_argv(directory, *extra):
    return ["tracecad", "esp32", "accept-network", "--project", "garage-controller",
            "--build", str(directory / "build"), "--suite", str(directory / "suite"),
            "--source-commit", "a" * 40, "--image", "trace-emulator:local", *extra]


def fake_network_result(passed):
    from tracecad import evidence
    from tracecad.esp32 import accept_network

    gate = evidence.GateResult(gate="firmware-network", passed=passed,
                               blockers=[] if passed else ["Scenario bye must appear exactly once."],
                               label="emulated-system", steered=False, models=[], not_evidence_for=["startup"])
    return accept_network.Result(record_sha256="d" * 64, gate=gate, scenarios=[], stored=True,
                                 outcomes=["hello:ended"] * 3, observations=["f" * 64] * 3,
                                 source_commit_verified=False, subject_kind="production-image")


def run_network_command(monkeypatch, tmp_path, argv, fake):
    from tracecad import cli
    from tracecad.esp32 import accept_network

    monkeypatch.setattr(accept_network, "accept_network", fake)
    monkeypatch.setenv("TRACE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as caught:
        cli.main()
    return caught.value.code


@pytest.mark.parametrize(("passed", "code"), [(True, 0), (False, 1)])
def test_esp32_accept_network_exit_codes_and_json(tmp_path, monkeypatch, capsys, passed, code):
    seen = {}

    def fake(store, project, **kwargs):
        seen.update(project=project, **kwargs)
        return fake_network_result(passed)

    argv = network_argv(tmp_path, "--scenario", "hello", "--scenario", "bye")
    assert run_network_command(monkeypatch, tmp_path, argv, fake) == code
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"record_sha256", "stored", "gate", "scenarios", "outcomes", "not_evidence_for",
                         "source_commit_verified", "subject_kind", "observations"}
    assert data["gate"]["passed"] is passed and data["observations"] == ["f" * 64] * 3
    assert data["gate"]["label"] == "emulated-system"
    assert seen["scenario_ids"] == ["hello", "bye"] and seen["runs"] == 3
    assert seen["suite_dir"] == tmp_path / "suite"
    assert seen["compose_file"] == Path("tools/esp32/netsim/compose.yml")


def test_esp32_accept_network_without_scenarios_passes_none_so_the_command_runs_the_whole_suite(
        tmp_path, monkeypatch, capsys):
    seen = {}

    def fake(store, project, **kwargs):
        seen.update(kwargs)
        return fake_network_result(True)

    assert run_network_command(monkeypatch, tmp_path, network_argv(tmp_path), fake) == 0
    assert seen["scenario_ids"] is None


def test_esp32_accept_network_requires_the_suite_directory_before_work(tmp_path, monkeypatch, capsys):
    def never(*args, **kwargs):
        pytest.fail("accept_network must not run")

    argv = network_argv(tmp_path)
    del argv[argv.index("--suite"):argv.index("--suite") + 2]
    assert run_network_command(monkeypatch, tmp_path, argv, never) == 2
    assert "--suite" in capsys.readouterr().err


def test_esp32_accept_network_refusal_exits_two_with_its_message(tmp_path, monkeypatch, capsys):
    def refuse(*args, **kwargs):
        raise ValueError("the networked run could not be started")

    assert run_network_command(monkeypatch, tmp_path, network_argv(tmp_path), refuse) == 2
    assert "could not be started" in capsys.readouterr().err


def test_esp32_accept_network_unexpected_exception_exits_two_with_class_name(tmp_path, monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise OSError("/private/detail")

    assert run_network_command(monkeypatch, tmp_path, network_argv(tmp_path), broken) == 2
    err = capsys.readouterr().err
    assert "OSError" in err and "/private/detail" not in err


@pytest.mark.parametrize("commit", ["A" * 40, "a" * 39, "g" * 40])
def test_esp32_accept_rejects_bad_source_commit_before_work(tmp_path, monkeypatch, capsys, commit):
    def never(*args, **kwargs):
        pytest.fail("accept_pulses must not run")

    argv = accept_argv(tmp_path)
    argv[argv.index("a" * 40)] = commit
    assert run_accept_command(monkeypatch, tmp_path, argv, never) == 2
    assert "--source-commit" in capsys.readouterr().err


@pytest.mark.parametrize("signame", ["SIGTERM", "SIGHUP"])
def test_esp32_accept_network_turns_a_termination_signal_into_system_exit(tmp_path, monkeypatch, signame):
    import signal

    from tracecad import cli
    from tracecad.esp32 import accept_network

    signum = getattr(signal, signame)
    seen_handler = {}

    def fake(store, project, **kwargs):
        seen_handler["during"] = signal.getsignal(signum)
        os.kill(os.getpid(), signum)
        return fake_network_result(True)

    previous = signal.signal(signum, signal.SIG_IGN)
    try:
        monkeypatch.setattr(accept_network, "accept_network", fake)
        monkeypatch.setenv("TRACE_HOME", str(tmp_path / "home"))
        monkeypatch.setattr(sys, "argv", network_argv(tmp_path))
        with pytest.raises(SystemExit) as caught:
            cli.main()
        assert caught.value.code == 128 + signum
        assert seen_handler["during"] is cli._exit_on_termination
        assert signal.getsignal(signum) is signal.SIG_IGN
    finally:
        signal.signal(signum, previous)


@pytest.mark.parametrize("command, function, arguments, options", [
    ("couple", "run_coupling", ["--flash", "flash.bin", "--image", "trace-emulator:local", "--corner", "cold", "--corner", "weak"],
     {"corner": ["cold", "weak"], "image": "trace-emulator:local"}),
    ("study", "run_study", ["--study", "joint", "--workers", "2", "--report", "report.json"],
     {"study": "joint", "workers": 2, "report": Path("report.json")}),
])
def test_solver_commands_run_the_stored_revision_and_return_its_verdict(tmp_path, monkeypatch, command, function, arguments, options):
    from tracecad import cli
    from tracecad.store import Store

    seen = []
    monkeypatch.setenv("TRACE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(Store, "inspect", lambda self, name, revision=None: {"design": {"name": name, "revision": revision}})
    monkeypatch.setattr(cli, function, lambda design, args: seen.append((design, vars(args))) or 1)
    monkeypatch.setattr(sys, "argv", ["tracecad", command, "pump", "--revision", "r2", *arguments])
    with pytest.raises(SystemExit) as caught:
        cli.main()
    assert caught.value.code == 1
    ((design, given),) = seen
    assert design == {"name": "pump", "revision": "r2"}
    assert options.items() <= given.items()


def test_study_of_a_design_without_one_is_explained(tmp_path):
    assert invoke(tmp_path, "demo").returncode == 0
    result = invoke(tmp_path, "study", "led-circuit", "--study", "joint")
    assert result.returncode == 2
    assert result.stderr.endswith("error: the design has no simulation_spec\n")


def test_esp32_help_texts_say_what_the_commands_do(monkeypatch, capsys):
    import sys as _sys

    from tracecad import cli

    monkeypatch.setattr(_sys, "argv", ["tracecad", "esp32", "--help"])
    with pytest.raises(SystemExit):
        cli.main()
    text = " ".join(capsys.readouterr().out.split())  # argparse wraps the help lines
    assert "3 to 5 times" in text and "network suite's scenarios" in text


def test_esp32_accept_network_has_no_replacement_build_option(tmp_path, monkeypatch):
    def never(store, project, **kwargs):
        pytest.fail("the command must not run")

    assert run_network_command(monkeypatch, tmp_path,
                               network_argv(tmp_path, "--replacement-build", "replacement"), never) == 2


def faults_argv(directory, *extra):
    return ["tracecad", "esp32", "accept-faults", "--project", "garage-controller",
            "--fixture-build", str(directory / "build"), "--fixture-sources", str(directory / "sources"),
            "--source-commit", "a" * 40, "--image", "trace-emulator:local", *extra]


def fake_faults_result(passed):
    from tracecad import evidence
    from tracecad.esp32 import accept

    gate = evidence.GateResult(
        gate="firmware-faults", passed=passed, blockers=[] if passed else ["Scenario A8 check modelled is fail."],
        label="emulated-peripheral", steered=False, models=[], not_evidence_for=["startup"],
        closures=[{"scenario": "A8", "fault": "A8", "gpio": 25, "closure_ns": 5, "window_ns": 10}])
    return accept.Result(record_sha256="a" * 64, gate=gate, scenarios=[], stored=True, outcomes=["A8:ended"],
                         source_commit_verified=True, subject_kind="fixture")


def run_faults_command(monkeypatch, tmp_path, argv, fake):
    from tracecad import cli
    from tracecad.esp32 import accept_faults

    monkeypatch.setattr(accept_faults, "accept_faults", fake)
    monkeypatch.setenv("TRACE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as caught:
        cli.main()
    return caught.value.code


def test_accept_faults_forwards_its_cases_and_runs_and_exits_by_the_gate(tmp_path, monkeypatch, capsys):
    seen = {}

    def fake(store, project, fixture, **kwargs):
        seen.update(kwargs)
        return fake_faults_result(True)

    code = run_faults_command(monkeypatch, tmp_path,
                              faults_argv(tmp_path, "--case", "A8", "--case", "A6-pro", "--runs", "4"), fake)
    assert code == 0
    assert seen["cases"] == ["A8", "A6-pro"] and seen["runs"] == 4


def test_accept_faults_without_cases_runs_them_all_and_prints_the_gate_closures(tmp_path, monkeypatch, capsys):
    seen = {}

    def fake(store, project, fixture, **kwargs):
        seen.update(kwargs)
        return fake_faults_result(False)

    code = run_faults_command(monkeypatch, tmp_path, faults_argv(tmp_path), fake)
    assert code == 1
    assert seen["cases"] is None and seen["runs"] == 3
    summary = json.loads(capsys.readouterr().out)
    assert summary["gate"]["closures"][0]["scenario"] == "A8"
    assert summary["gate"]["blockers"] == ["Scenario A8 check modelled is fail."]
    assert "diagnostic_cases" not in summary["gate"]


@pytest.mark.parametrize(("gate_passed", "scenario_passed"), [(True, False), (False, True)])
def test_accept_faults_identifies_diagnostic_without_changing_stored_verdict(
    tmp_path, monkeypatch, capsys, gate_passed, scenario_passed
):
    from tracecad import evidence

    result = fake_faults_result(gate_passed)
    gate = result.gate.model_copy(update={"diagnostic_cases": ["A7-mwdt0-cpu"]})
    scenario = evidence.Scenario(id="A7-mwdt0-cpu", passed=scenario_passed, checks=[], runs=3,
                                 reproducibility="shape")
    scenarios = [scenario]
    if gate_passed:
        scenarios.append(evidence.Scenario(id="A8", passed=True, checks=[], runs=3, reproducibility="shape"))
    result = result.model_copy(update={"gate": gate, "scenarios": scenarios})
    code = run_faults_command(monkeypatch, tmp_path, faults_argv(tmp_path), lambda *a, **k: result)
    summary = json.loads(capsys.readouterr().out)
    assert code == (0 if gate_passed else 1)
    assert summary["gate"]["diagnostic_cases"] == ["A7-mwdt0-cpu"]
    assert summary["gate"]["passed"] is gate_passed
    assert summary["scenarios"][0] == {"id": "A7-mwdt0-cpu", "passed": False, "disposition": "diagnostic"}
    assert [item["id"] for item in summary["scenarios"] if item["passed"]] == (["A8"] if gate_passed else [])
    assert result.scenarios[0].passed is scenario_passed


def test_accept_faults_refuses_an_unknown_case_with_status_two(tmp_path, monkeypatch):
    reached = []

    def fake(store, project, fixture, **kwargs):
        reached.append(kwargs["cases"])
        raise ValueError("unknown fault case")

    assert run_faults_command(monkeypatch, tmp_path, faults_argv(tmp_path, "--case", "A6-nope"), fake) == 2
    assert reached == [["A6-nope"]]


def test_the_firmware_worker_is_the_one_of_this_package(tmp_path):
    from tracecad.cli import FirmwareChild

    stranger = tmp_path / "tracecad"
    stranger.mkdir()
    (stranger / "__init__.py").write_text("raise SystemExit('a stranger')")
    answer = subprocess.run([*FirmwareChild.command, "--help"], cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(tmp_path)},
                            capture_output=True, text=True, check=False)
    assert answer.returncode == 0 and "--backend" in answer.stdout, answer.stderr


@pytest.fixture
def worker_with(tmp_path, monkeypatch):
    """Runs `tracecad worker` with a number of emulators. Returns the firmware workers that it made."""
    children, worked = [], []

    class Child:
        def __init__(self):
            children.append(self)

        def check(self):
            pass

        def stop(self):
            pass

    class Jobs:
        def __init__(self, _store):
            pass

        def work(self, tick=None):
            worked.append(tick)

    monkeypatch.setattr(cli, "FirmwareChild", Child)
    monkeypatch.setattr(cli, "Jobs", Jobs)
    monkeypatch.setenv("TRACE_EMULATOR_DIR", str(tmp_path))

    def run(count):
        monkeypatch.setenv("TRACE_EMULATORS", count)
        cli.run_worker(cli.Store(tmp_path / "home"))
        assert len(worked) == 1  # The other work goes on in every case.
        return children

    return run


@pytest.mark.parametrize(("count", "children"), [("0", 0), ("-0", 0), ("0000000001", 1), ("16", 1), ("18", 1)])
def test_the_firmware_worker_starts_when_there_are_emulators(worker_with, caplog, count, children):
    with caplog.at_level("INFO", "tracecad.cli"):
        assert len(worker_with(count)) == children
    assert caplog.messages == {
        "-0": ["TRACE_EMULATORS in .env is 0. Firmware runs and impedance are switched off."],
        "0": ["TRACE_EMULATORS in .env is 0. Firmware runs and impedance are switched off."],
        "18": ["TRACE_EMULATORS in .env is 18. Trace uses 16, the most that it supports."]}.get(count, [])


@pytest.mark.parametrize("count", ["-1", "abc", "2.5"])
def test_a_worker_with_a_wrong_number_of_emulators_ends_with_one_sentence(worker_with, count):
    with pytest.raises(SystemExit) as ended:
        worker_with(count)
    assert ended.value.code == f"TRACE_EMULATORS in .env is '{count}'. It must be a whole number from 0 to 16."
