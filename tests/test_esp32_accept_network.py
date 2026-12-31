import hashlib
import importlib.util
import json
import re
import shutil
import struct
import sys
import tempfile
import types
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_esp32_accept import write_build_metadata
from test_esp32_netrun import STANDIN

from tracecad.cli import example
from tracecad.esp32 import accept_network, netjudge, netrun, observations, runs, suite
from tracecad.esp32 import record as records
from tracecad.lab_evidence import firmware_view
from tracecad.store import Store

TESTS = Path(__file__).resolve().parent
# A made-up device with its own topics and one pin: the command knows nothing of the garage firmware.
SUITE = TESTS / "data" / "network_suite"
EXAMPLE_NETWORK = TESTS.parent / "examples" / "garage-controller" / "network"
PROJECT = "garage-controller"
IMAGE = "trace-emulator:local"
IMAGE_ID = "sha256:" + "e" * 64
SIMULATOR_ID = "sha256:" + "b" * 64
SOURCE = "c" * 40
NOW = datetime(2026, 12, 21, tzinfo=UTC)
EMQX = "emqx:5.8.8@sha256:" + "b" * 64
DRIVER = "d" * 64
SCENARIO = "hello"
GREETING = {"kind": "uart", "class": "greeting"}
BOOT_RESETS = [(364_000_000, "2", 1, 12)]
HANDSHAKE_STDERR = "wpa2-handshake-report 1\nwpa2-handshake-complete 500000000\n"
EMPTY = hashlib.sha256(b"").hexdigest()
INVALID_MARKER = "SECRET-DRIVER-BYTES"


def entry(name, kind, subtype, offset, size):
    return struct.pack("<2sBBII16sI", b"\xaa\x50", kind, subtype, offset, size, name.encode(), 0)


def observation_bytes(suite_sha256, rows=(GREETING,), *, scenario=SCENARIO, driver=DRIVER):
    """A driver's observation file: the start row, the rows and the end row, each with a time in file order."""
    body = [{"kind": "start", "schema": "trace.network-observations/1", "scenario": scenario,
             "suite_sha256": suite_sha256, "driver_sha256": driver}, *rows, {"kind": "end", "status": "complete"}]
    lines = [json.dumps({"t_ns": index * 1_000_000, **row}, sort_keys=True, separators=(",", ":"))
             for index, row in enumerate(body)]
    return ("\n".join(lines) + "\n").encode("utf-8")


def loose(data: bytes) -> bytes:
    """The same rows with reversed keys and the default separators."""
    lines = data.decode("utf-8").splitlines()
    return ("\n".join(json.dumps(dict(reversed(list(json.loads(line).items())))) for line in lines) + "\n").encode()


def tap_text(resets=BOOT_RESETS):
    """A pin tap of one boot: the initial block, the power-on record and the resets."""
    initial = [f"P 0 {gpio} X N none c" for gpio in range(40)]
    resets_text = [f"R {moment} {mask} {pro} {app}" for moment, mask, pro, app in resets]
    return "\n".join(["trace-tap 1", *initial, "R 0 f 1 1", *resets_text]) + "\n"


def suite_digest(tmp_path, directory=SUITE):
    with tempfile.TemporaryDirectory(dir=tmp_path) as private:
        return suite.load(directory, Path(private)).sha256


def suite_copy(tmp_path, *, scenarios=None, needs=None):
    """A copy of the made-up device's suite, changed as given. Without changes the copy is byte-for-byte the suite."""
    directory = tmp_path / "suite-copy"
    shutil.copytree(SUITE, directory)
    if scenarios is not None or needs is not None:
        data = json.loads((SUITE / "suite.json").read_text(encoding="utf-8"))
        if scenarios is not None:
            data["scenarios"] = scenarios
        if needs is not None:
            data["scenarios"][0]["needs"] = needs
        (directory / "suite.json").write_text(json.dumps(data), encoding="utf-8")
    return directory


def two_scenarios():
    hello = json.loads((SUITE / "suite.json").read_text(encoding="utf-8"))["scenarios"][0]
    bye = {**hello, "id": "bye", "title": "Bye", "limitation": "This suite checks a farewell."}
    return [hello, bye]


def build_world(root: Path):
    store = Store(root / "home")
    store.save(example(PROJECT), None)
    build = root / "build"
    build.mkdir()
    (build / "bootloader.bin").write_bytes(b"boot")
    (build / "partitions.bin").write_bytes(entry("app0", 0, 0x10, 0x10000, 0x100000) + b"\xff" * 32)
    (build / "firmware.bin").write_bytes(b"\xe9" + b"production")
    (build / "firmware.elf").write_bytes(b"elf")
    qemu = root / "qemu"
    (qemu / "patches").mkdir(parents=True)
    (qemu / "source.lock").write_text(json.dumps({"qemu": {"commit": "b" * 40}}), encoding="utf-8")
    (qemu / "patches" / "series").write_bytes(b"a.patch\n")
    (qemu / "patches" / "a.patch").write_bytes(b"patch")
    (qemu / "models.json").write_text(json.dumps([{
        "name": "trace-rmt-tx", "version": "1", "validation": "self-authored",
        "rules": [{"id": "gpio-on-cpu-reset", "basis": "documented", "reference": "TRM", "text": "reset"}],
    }]), encoding="utf-8")
    compose = root / "compose.yml"
    compose.write_text(f"services:\n  broker:\n    image: {EMQX}\n", encoding="utf-8")
    standin = root / "standin"
    standin.mkdir()
    client = standin / "docker"
    client.write_text(STANDIN.replace("__PYTHON__", sys.executable), encoding="utf-8")
    client.chmod(0o755)
    config = {"up_exit": 0, "control_exit": {}, "down_exit": 0, "emulator_hang": False,
              "tap": tap_text(), "bound": True, "emulator_exit": 0, "requests": [], "burst": {},
              "links": {}, "dirs": [], "replace_control": None,
              "up_stderr": "", "emulator_delay_s": 0, "stderr_padding": 0,
              "work_links": {}, "work_fifos": [], "control_entries": 0,
              "observations": observation_bytes(suite_digest(root)).decode("utf-8"),
              "driver_exit": 0, "done_wait_s": 3, "image_id": IMAGE_ID, "ps_output": {}, "ps_exit": 0,
              "driver_tap": None, "driver_stderr": None, "efuse_write": None, "emulator_image": None,
              "emulator_cmd": None, "driver_image": SIMULATOR_ID, "stderr_extra": None, "driver_logs": None,
              "hash_line": "%s  /usr/local/bin/qemu-system-xtensa" % ("a" * 64)}
    (standin / "config.json").write_text(json.dumps(config), encoding="utf-8")
    result = {"store": store, "build": build, "qemu": qemu, "compose": compose, "client": client,
              "standin": standin, "config": config, "home": root / "home", "suite": SUITE}
    write_build_record(result, source_commit_verified=False)
    return result


def _record_evaluations(patch):
    seen = []
    real = netjudge.evaluate

    def recording(loaded, scenario_id, given, *, driver_sha256):
        seen.append({"scenario": scenario_id, "runs": list(given), "driver_sha256": driver_sha256})
        return real(loaded, scenario_id, given, driver_sha256=driver_sha256)

    patch.setattr(netjudge, "evaluate", recording)
    return seen


@pytest.fixture
def world(tmp_path):
    return build_world(tmp_path)


@pytest.fixture(scope="module")
def default_network_run(tmp_path_factory):
    root = tmp_path_factory.mktemp("default-network-run")
    runs_root = root / "runs-root"
    runs_root.mkdir()
    shared_world = build_world(root)
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(runs.RUNS_ENVIRONMENT, raising=False)
        patch.setattr(runs, "RUNS_ROOT", runs_root)
        seen = _record_evaluations(patch)
        result = accept(shared_world)
    return shared_world, result, tuple(seen)


@pytest.fixture(autouse=True)
def runs_root_under_the_test(tmp_path, monkeypatch):
    """Every run of a test creates its directories under the test's own directory, so residue a test leaves on
    purpose (a removal that is refused) never reaches the user's runs root."""
    root = tmp_path / "runs-root"
    root.mkdir()
    monkeypatch.delenv(runs.RUNS_ENVIRONMENT, raising=False)
    monkeypatch.setattr(runs, "RUNS_ROOT", root)


@pytest.fixture
def evaluations(monkeypatch):
    """Each evaluation the command makes, with the runs it was given, in order; the evaluation itself runs."""
    return _record_evaluations(monkeypatch)


def configure(world, **changes):
    world["config"].update(changes)
    (world["standin"] / "config.json").write_text(json.dumps(world["config"]), encoding="utf-8")


def observe(world, directory, scenario=SCENARIO):
    """The driver's observation file names the digest of the suite that the command loads from `directory`."""
    digest = suite_digest(world["build"].parent, directory)
    configure(world, observations=observation_bytes(digest, scenario=scenario).decode("utf-8"))


def patch_sessions(monkeypatch, transform):
    """Each launch runs as usual; `transform(number, session)` gives the session the command receives."""
    real = netrun.run
    launched = []

    def run(plan, loaded, **kwargs):
        session = real(plan, loaded, **kwargs)
        launched.append(session)
        return transform(len(launched), session)

    monkeypatch.setattr(netrun, "run", run)
    return launched


def accept(world, *, scenarios=None, runs=3, source=SOURCE, project=PROJECT, image=IMAGE, build=None,
           suite_dir=None):
    return accept_network.accept_network(
        world["store"], project, suite_dir=world["suite"] if suite_dir is None else suite_dir,
        build=world["build"] if build is None else build, scenario_ids=scenarios, image=image,
        qemu=world["qemu"], docker=str(world["client"]), source_commit=source, runs=runs,
        compose_file=world["compose"], now=lambda: NOW, wall_timeout_s=30.0, query_timeout_s=30.0,
    )


def calls(world):
    path = world["standin"] / "calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def launches(world):
    """One compose up per run: the emulator's arguments reach the profile through its environment."""
    return [call for call in calls(world) if "up" in call["args"]]


def stored_text(world, result, project=PROJECT):
    return (world["home"] / "projects" / project / "firmware-evidence" / f"{result.record_sha256}.json").read_text(
        encoding="utf-8")


def stored_record(world, result, project=PROJECT):
    return json.loads(stored_text(world, result, project))


def statuses(result):
    return {check.name: check.status for check in result.scenarios[0].checks}


def write_build_record(world, **changes):
    fields = {"source_commit": SOURCE, "source_commit_verified": True, "tool_content_sha256": "f" * 64,
              "subject": "firmware-image", "profile": "demo-sensor", "manifest_target": "demo-sensor",
              "firmware_version_from": "image-marker", "firmware_version": "1.2.0"}
    fields.update(changes)
    write_build_metadata(world["build"], fields)


def test_compose_symlink_preserves_alias_parent(tmp_path):
    target = tmp_path / "target" / "compose.yml"
    target.parent.mkdir()
    target.write_bytes(b"services: {}\n")
    alias = tmp_path / "alias" / "compose.yml"
    alias.parent.mkdir()
    alias.symlink_to(target)
    assert accept_network._read_compose(alias).directory == alias.parent


# ---- refusals: every one comes before the first call to the container runtime -------------------------------------

def test_network_command_refuses_a_build_without_a_record(world):
    (world["build"] / "build.json").unlink(missing_ok=True)
    with pytest.raises(ValueError, match="build record"):
        accept(world)
    assert calls(world) == []


@pytest.mark.parametrize("change", [
    {"scenarios": ["nope"]}, {"scenarios": ["hello", "hello"]}, {"runs": 2}, {"runs": 6},
    {"source": "ABC"}, {"project": "missing-project"}, {"image": "-v=/:/host"},
    {"build": "missing"}, {"suite_dir": "missing"},
])
def test_refusals_launch_nothing(world, change):
    kwargs = {key: (world["home"] / "absent" if value == "missing" else value) for key, value in change.items()}
    with pytest.raises(ValueError):
        accept(world, **kwargs)
    assert calls(world) == []
    assert not (world["home"] / "projects" / PROJECT / "firmware-evidence").exists()


def test_a_test_key_build_is_refused_before_anything_is_launched(world, monkeypatch):
    write_build_record(world, subject="test-key-image", source_commit_verified=False)
    monkeypatch.setattr(netrun, "run", lambda *args, **kwargs: pytest.fail("launched"))
    with pytest.raises(ValueError) as caught:
        accept(world)
    assert str(caught.value) == "a test-key image is not covered in this version: the accepted update is not run"
    assert calls(world) == []


def test_a_build_for_another_commit_refuses_the_build(world):
    write_build_record(world, source_commit="a" * 40)
    with pytest.raises(ValueError, match="another source commit"):
        accept(world)
    assert calls(world) == []


def test_a_malformed_image_hash_refuses_before_any_launch(world):
    configure(world, hash_line="NOT-A-HASH  /usr/local/bin/qemu-system-xtensa")
    with pytest.raises(ValueError):
        accept(world)
    assert launches(world) == []


def test_a_scenario_that_needs_the_running_version_is_refused_without_one(world, tmp_path):
    write_build_record(world, firmware_version_from=None)
    directory = suite_copy(tmp_path, needs=["firmware_version"])
    with pytest.raises(ValueError, match="running firmware version"):
        accept(world, suite_dir=directory)
    assert calls(world) == []


def test_a_scenario_that_needs_the_manifest_target_is_refused_without_one(world, tmp_path):
    write_build_record(world, manifest_target=None)
    directory = suite_copy(tmp_path, needs=["manifest_target"])
    with pytest.raises(ValueError, match="manifest target"):
        accept(world, suite_dir=directory)
    assert calls(world) == []


def test_a_scenario_that_needs_nothing_runs_without_a_running_version_or_manifest_target(world):
    write_build_record(world, firmware_version_from=None, manifest_target=None)
    result = accept(world)
    assert result.outcomes == ["hello:ended"] * 3
    assert result.stored


# ---- the launches and the observation files ------------------------------------------------------------------------

def test_every_launch_and_the_profile_use_the_resolved_image_id(default_network_run):
    shared_world, _, _ = default_network_run
    assert len(launches(shared_world)) == 3
    for call in launches(shared_world):
        assert call["image"] == IMAGE_ID and "--no-build" in call["args"]
    queries = [call["args"] for call in calls(shared_world) if call["args"][:2] == ["image", "inspect"]]
    assert queries == [["image", "inspect", "--format", "{{.Id}}", IMAGE],
                       ["image", "inspect", "--format", "{{.Id}}", "trace-netsim:local"]]


def test_netsim_writer_observations_are_readable_by_acceptance(tmp_path, monkeypatch):
    peer = types.ModuleType("netsim.peer")
    peer.Message = type("Message", (), {})
    uart = types.ModuleType("netsim.uart")
    uart.UartLine = type("UartLine", (), {})
    monkeypatch.setitem(sys.modules, "netsim", types.ModuleType("netsim"))
    monkeypatch.setitem(sys.modules, "netsim.peer", peer)
    monkeypatch.setitem(sys.modules, "netsim.uart", uart)
    path = TESTS.parent / "tools" / "esp32" / "netsim" / "netsim" / "observations.py"
    spec = importlib.util.spec_from_file_location("netsim_observation_contract", path)
    writer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(writer)
    output = tmp_path / "observations.jsonl"
    observer = writer.Observer(output, clock=lambda: 0)
    try:
        observer.start(SCENARIO, "a" * 64, DRIVER)
        observer.record("greeting", at=1, value="hello")
        observer.end_complete(at=2)
    finally:
        observer.close()
    parsed = observations.parse(output.read_bytes(), scenario=SCENARIO)
    assert parsed.complete
    assert parsed.suite_sha256 == "a" * 64
    assert parsed.driver_sha256 == DRIVER
    assert parsed.rows[1]["value"] == "hello"


def test_a_run_is_launched_with_the_plan_the_manifest_gives(world, monkeypatch):
    plans = []
    images = []
    real = netrun.run

    def capturing(plan, loaded, **kwargs):
        plans.append(plan)
        images.append((kwargs["image"], kwargs["simulator_image"]))
        return real(plan, loaded, **kwargs)

    monkeypatch.setattr(netrun, "run", capturing)
    write_build_record(world, manifest_target="demo-sensor")
    accept(world)
    assert len(plans) == 3
    assert images == [(IMAGE_ID, SIMULATOR_ID)] * 3
    assert all(plan.scenario == SCENARIO and plan.end_ns == 1_000_000_000 and plan.controls == ()
               and plan.device_host == "demo-sensor.local" and plan.manifest_target == "demo-sensor"
               and plan.ntp_silent is False for plan in plans)


@pytest.fixture(scope="module")
def loose_observation_run(tmp_path_factory):
    root = tmp_path_factory.mktemp("loose-observation-run")
    runs_root = root / "runs-root"
    runs_root.mkdir()
    shared_world = build_world(root)
    configure(shared_world, observations=loose(shared_world["config"]["observations"].encode("utf-8")).decode("utf-8"))
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(runs.RUNS_ENVIRONMENT, raising=False)
        patch.setattr(runs, "RUNS_ROOT", runs_root)
        result = accept(shared_world)
    return shared_world, result


def test_observation_files_store_the_canonical_form_in_their_own_directory(loose_observation_run):
    world, result = loose_observation_run
    canonical = observation_bytes(suite_digest_of_world(world))
    digest = hashlib.sha256(canonical).hexdigest()
    observations = world["home"] / "projects" / PROJECT / "firmware-observations"
    assert (observations / f"{digest}.jsonl").read_bytes() == canonical
    loose_digest = hashlib.sha256(loose(canonical)).hexdigest()
    assert not (observations / f"{loose_digest}.jsonl").exists()
    view = firmware_view(world["store"], PROJECT)
    assert view["records"][0]["sha256"] == result.record_sha256


def suite_digest_of_world(world):
    return suite_digest(world["build"].parent)


def test_each_scenario_lists_one_observation_digest_per_run(loose_observation_run):
    world, result = loose_observation_run
    digest = hashlib.sha256(observation_bytes(suite_digest_of_world(world))).hexdigest()
    assert stored_record(world, result)["scenarios"][0]["observations_sha256"] == [digest] * 3


def test_a_run_with_no_observation_file_is_listed_as_none(world, evaluations):
    configure(world, observations=None)
    result = accept(world)
    assert result.outcomes == ["hello:ended:observations-none"] * 3
    assert result.scenarios == [] and evaluations == [] and not result.stored


INVALID_ROW = f'{{"t_ns":1,"kind":"NOPE","marker":"{INVALID_MARKER}"}}'


def test_a_rejected_observation_file_is_listed_by_reason_and_leaves_nothing_to_store(world, evaluations):
    lines = world["config"]["observations"].splitlines()
    lines.insert(1, INVALID_ROW)
    configure(world, observations="\n".join(lines) + "\n")
    result = accept(world)
    assert result.outcomes == ["hello:ended:observations-rejected"] * 3
    assert result.scenarios == [] and evaluations == [] and not result.stored
    assert result.observations == [EMPTY] * 3
    assert INVALID_MARKER not in result.model_dump_json()
    assert not any(path.is_file() and INVALID_MARKER.encode("utf-8") in path.read_bytes()
                   for path in world["home"].rglob("*"))


def test_a_launch_whose_observations_are_not_accepted_stores_nothing(world, evaluations):
    configure(world, observations="garbage\n")
    result = accept(world)
    assert not result.stored and evaluations == []
    assert result.observations == [EMPTY] * 3
    assert not (world["home"] / "projects" / PROJECT / "firmware-evidence").exists()


def test_a_launch_that_cannot_start_refuses_and_stores_nothing(world):
    configure(world, up_exit=1)
    with pytest.raises(ValueError, match="could not be started"):
        accept(world)
    assert not (world["home"] / "projects" / PROJECT / "firmware-evidence").exists()


@pytest.mark.parametrize("status", ["unresolved", "identity-mismatch", "efuse-changed"])
def test_a_launch_that_proves_nothing_contributes_its_status_and_nothing_else(world, monkeypatch, evaluations,
                                                                              status):
    patch_sessions(monkeypatch, lambda number, session: session.model_copy(
        update={"status": status, "identity_ok": False}))
    result = accept(world)
    assert result.outcomes == [f"hello:{status}"] * 3
    assert evaluations == [] and not result.stored


def test_an_efuse_changed_run_by_the_emulator_is_listed_and_leaves_nothing_to_evaluate(world, evaluations):
    configure(world, efuse_write="changed by the emulator")
    result = accept(world)
    assert result.outcomes == ["hello:efuse-changed"] * 3
    assert evaluations == [] and not result.stored


def test_an_identity_mismatch_is_listed_by_its_status_and_leaves_nothing_to_evaluate(world, evaluations):
    configure(world, emulator_image="sha256:" + "c" * 64)
    result = accept(world)
    assert result.outcomes == ["hello:identity-mismatch"] * 3
    assert evaluations == [] and not result.stored


def test_an_unconfirmed_teardown_is_reported_once_per_launch_and_stores_nothing(world, capsys, evaluations):
    configure(world, down_exit=1)
    result = accept(world)
    lines = [line for line in capsys.readouterr().err.splitlines() if "may still be running" in line]
    assert len(lines) == 3
    for line in lines:
        project = re.search(r"Compose project (trace-net-[0-9a-f]{8})", line).group(1)
        assert f"docker ps -a --filter label=com.docker.compose.project={project}" in line
        assert f"docker volume ls --filter label=com.docker.compose.project={project}" in line
        assert "docker rm -f" in line and "docker volume rm" in line
    assert result.outcomes == ["hello:exited"] * 3
    assert evaluations == [] and not result.stored
    assert result.observations == [EMPTY] * 3


def test_confirmed_teardown_reports_host_directory_residue(capsys):
    session = unproven_session("exited", "a" * 32).model_copy(update={
        "teardown_error": "work directory removal failed (OSError) at /runs/example; residue: work"})
    accept_network._show_unconfirmed_teardown(session)
    text = capsys.readouterr().err
    assert "/runs/example" in text and "residue: work" in text
    assert "running" not in text and len(text.splitlines()) == 1


def unproven_session(status, launch_id):
    return netrun.Session(
        project=PROJECT, launch_id=launch_id, status=status, identity_ok=False, teardown_ok=True,
        tap_read_in_full=False, handshakes=None, driver_diagnostics=[], actions=[], refusal=None,
        teardown_error=None, emulator_exit=None, driver_exit=None, bound_seen=False, observations=None, tap="",
        environment={})


def test_a_failed_driver_prints_its_tail_to_stderr_and_nowhere_else(world, capsys):
    configure(world, driver_exit=1, driver_logs="TAIL-MARKER-7f3 the driver said this\n")
    result = accept(world)
    captured = capsys.readouterr()
    assert "TAIL-MARKER-7f3" in captured.err
    assert "TAIL-MARKER-7f3" not in captured.out
    assert not result.stored and "TAIL-MARKER-7f3" not in result.model_dump_json()


def test_a_driver_that_exits_zero_prints_nothing_of_its_output(world, capsys):
    configure(world, driver_logs="SILENT-MARKER-2b9 not printed\n")
    accept(world)
    captured = capsys.readouterr()
    assert "SILENT-MARKER-2b9" not in captured.err and "SILENT-MARKER-2b9" not in captured.out


def test_a_launch_that_contributed_nothing_keeps_the_empty_digest_and_writes_no_blob(world, monkeypatch):
    def second_launch_proves_nothing(number, session):
        if number != 2:
            return session
        return session.model_copy(update={
            "status": "identity-mismatch", "identity_ok": False, "observations": None, "tap": "",
            "tap_read_in_full": False, "handshakes": None, "actions": [], "bound_seen": False,
            "driver_diagnostics": []})

    patch_sessions(monkeypatch, second_launch_proves_nothing)
    result = accept(world)
    assert result.stored
    assert stored_record(world, result)["scenarios"][0]["observations_sha256"][1] == EMPTY
    observations = world["store"].observation_dir(PROJECT)
    assert not (observations / f"{EMPTY}.jsonl").exists()
    # The two accepted launches have the same canonical bytes, so they share one blob.
    assert len(list(observations.glob("*.jsonl"))) == 1


def test_the_driver_digest_is_the_first_accepted_run_start_digest():
    from types import SimpleNamespace

    rejected = SimpleNamespace(reason="observations-rejected", run=SimpleNamespace(driver_sha256=None))
    accepted = SimpleNamespace(reason=None, run=SimpleNamespace(driver_sha256=DRIVER))
    assert accept_network._driver_hash([rejected, accepted]) == DRIVER
    assert accept_network._driver_hash([rejected]) is None


def test_a_run_with_its_handshake_announced_but_empty_fails_the_handshake_check(world, monkeypatch):
    patch_sessions(monkeypatch, lambda number, session: session.model_copy(update={"handshakes": []}))
    result = accept(world)
    assert statuses(result)["ap-handshake"] == "fail"


def test_a_handshake_line_reaches_the_evaluation_as_its_time(world):
    configure(world, stderr_extra=HANDSHAKE_STDERR)
    result = accept(world)
    assert statuses(result)["ap-handshake"] == "pass"


def test_a_malformed_handshake_run_is_listed_as_malformed_handshake(world, evaluations):
    configure(world, stderr_extra="wpa2-handshake-complete 9x\n")
    result = accept(world)
    assert result.outcomes == ["hello:malformed-handshake"] * 3
    assert [(run.status, run.observed) for run in evaluations[0]["runs"]] == [("malformed-handshake", True)] * 3


def test_each_run_is_given_its_bound_its_teardown_and_its_launch_identity(default_network_run):
    shared_world, result, seen = default_network_run
    given = seen[0]["runs"]
    assert [run.end_ns for run in given] == [1_000_000_000] * 3
    assert [run.teardown_ok for run in given] == [True] * 3
    assert [run.launch_id for run in given] == stored_launch_ids(shared_world, result)


def stored_launch_ids(world, result):
    return stored_record(world, result)["scenarios"][0]["launch_ids"]


def test_the_driver_check_is_given_the_records_driver_hash(default_network_run):
    _, _, seen = default_network_run
    assert [item["driver_sha256"] for item in seen] == [DRIVER]


# ---- the record: its suite, its limitations, its interventions ----------------------------------------------------

def test_a_blocked_record_is_stored_with_its_outcomes(default_network_run):
    shared_world, result, _ = default_network_run
    assert result.stored and result.outcomes == ["hello:ended"] * 3
    assert not result.gate.passed
    assert result.scenarios[0].id == "hello" and result.scenarios[0].runs == 3
    record = stored_record(shared_world, result)
    assert record["method"] == "emulated-system" and record["subject"]["kind"] == "production-image"
    assert record["subject"]["source_commit_verified"] is False


def test_the_record_names_the_suite_and_its_driver_by_digest(default_network_run):
    shared_world, result, _ = default_network_run
    record = stored_record(shared_world, result)
    assert record["network_suite"] == {
        "id": "demo-sensor", "title": "Demo sensor", "sha256": suite_digest(shared_world["build"].parent),
        "driver_sha256": DRIVER,
        "scenarios": [{"id": "hello", "title": "Hello", "checks": ["greeted"]}],
    }


def test_the_limitations_name_the_common_sentence_the_driver_and_each_launched_scenario(default_network_run):
    shared_world, result, _ = default_network_run
    limitations = stored_record(shared_world, result)["not_evidence_for"]
    assert accept_network.COMMON_LIMITATION in limitations
    assert accept_network.DRIVER_LIMITATION in limitations
    assert "This suite checks a greeting." in limitations
    assert "Home Assistant" not in accept_network.COMMON_LIMITATION + accept_network.DRIVER_LIMITATION


def test_the_limitations_name_only_the_launched_scenarios(world):
    directory = suite_copy(world["build"].parent, scenarios=two_scenarios())
    observe(world, directory)
    result = accept(world, scenarios=["hello"], suite_dir=directory)
    limitations = stored_record(world, result)["not_evidence_for"]
    assert "This suite checks a greeting." in limitations
    assert "This suite checks a farewell." not in limitations


def test_the_record_names_the_compose_file_and_the_scenario_override_by_sha256(default_network_run):
    shared_world, result, _ = default_network_run
    interventions = {
        item["id"]: item["description"] for item in stored_record(shared_world, result)["interventions"]
    }
    compose_sha = hashlib.sha256(shared_world["compose"].read_bytes()).hexdigest()
    override_sha = hashlib.sha256(netrun.override_text(plan_for("hello")).encode("utf-8")).hexdigest()
    assert compose_sha in interventions["compose-file"]
    assert override_sha in interventions["override-hello"]


def plan_for(scenario):
    return netrun.Plan(scenario=scenario, end_ns=1_000_000_000, ntp_silent=False, controls=(),
                       device_host="demo-sensor.local", ssid="trace-netsim", manifest_target="demo-sensor")


def test_the_interventions_name_the_suite_the_driver_and_the_launch_environment(default_network_run):
    shared_world, result, _ = default_network_run
    interventions = {
        item["id"]: item["description"] for item in stored_record(shared_world, result)["interventions"]
    }
    assert {"synthetic-efuse", "emulator-image", "access-point", "passphrase-file", "bound-hello",
            "simulator-image", "broker-digest", "network-suite", "flash-image", "build-record"} <= set(interventions)
    assert f"sha256 {suite_digest(shared_world['build'].parent)}" in interventions["network-suite"]
    assert "demo-sensor" in interventions["network-suite"]
    assert DRIVER in interventions["driver"]


def test_the_emulator_options_are_the_common_ones_whichever_scenario_comes_first(world, monkeypatch):
    directory = suite_copy(world["build"].parent, scenarios=two_scenarios())
    observe(world, directory)
    captured = []
    real_assemble = records.assemble

    def recording(*, emulator, **kwargs):
        captured.append(list(emulator.options))
        return real_assemble(emulator=emulator, **kwargs)

    monkeypatch.setattr(records, "assemble", recording)
    accept(world, scenarios=["hello", "bye"], suite_dir=directory)
    accept(world, scenarios=["bye", "hello"], suite_dir=directory)
    expected = [argument.replace("/emu/", "").replace("/work/", "") for argument in netrun.common_arguments()]
    assert captured[0] == captured[1] == expected
    assert "esp32" in captured[0] and not any("trace-end-ns" in option or "trace-faults" in option
                                              for option in captured[0])


def test_two_runs_of_one_scenario_with_different_override_texts_are_a_programming_error():
    plan = plan_for("hello")
    right = hashlib.sha256(netrun.override_text(plan).encode("utf-8")).hexdigest()
    sessions = [types_namespace(override_sha256=right), types_namespace(override_sha256="0" * 64)]
    with pytest.raises(ValueError):
        accept_network._override_sha256(plan, sessions)
    assert accept_network._override_sha256(plan, sessions[:1]) == right


def types_namespace(**values):
    from types import SimpleNamespace

    return SimpleNamespace(environment=values)


def test_the_verified_claim_comes_from_the_build_record(world):
    write_build_record(world)
    assert accept(world).source_commit_verified is True


def test_an_unverified_build_record_is_named_without_a_verified_claim(default_network_run):
    shared_world, result, _ = default_network_run
    assert result.source_commit_verified is False
    assert "build-record" in {item["id"] for item in stored_record(shared_world, result)["interventions"]}


def test_the_result_names_the_subject_kind_beside_the_verified_claim(default_network_run):
    _, result, _ = default_network_run
    assert result.subject_kind == "production-image" and result.source_commit_verified is False


def test_the_stored_record_carries_each_runs_launch_identity(default_network_run):
    shared_world, result, _ = default_network_run
    scenario = stored_record(shared_world, result)["scenarios"][0]
    assert len(scenario["launch_ids"]) == 3 == len(scenario["observations_sha256"])
    assert len(set(scenario["launch_ids"])) == 3
    assert all(uuid.UUID(identity).version == 4 for identity in scenario["launch_ids"])


def test_observation_digests_are_stored_in_run_order_for_distinct_payloads(world, monkeypatch):
    digest_of = suite_digest(world["build"].parent)
    payloads = [observation_bytes(digest_of, [GREETING] * count) for count in (1, 2, 3)]
    expected = [hashlib.sha256(netjudge_canonical(payload)).hexdigest() for payload in payloads]
    assert len(set(expected)) == 3
    real_run = netrun.run
    handed = iter(payloads)

    def varied(plan, loaded, **kwargs):
        return real_run(plan, loaded, **kwargs).model_copy(update={"observations": next(handed)})

    monkeypatch.setattr(netrun, "run", varied)
    result = accept(world)
    assert stored_record(world, result)["scenarios"][0]["observations_sha256"] == expected


def netjudge_canonical(payload):
    from tracecad.esp32 import observations

    return observations.parse(payload, scenario=SCENARIO).canonical


# ---- the gate: a made-up device passes its own suite; a selection leaves the gate blocked ----------------------

def test_a_made_up_device_passes_its_own_suite_and_the_gate_accepts_it(world, evaluations):
    configure(world, stderr_extra=HANDSHAKE_STDERR)
    result = accept(world)
    assert statuses(result) == {"runs": "pass", "complete": "pass", "tap": "pass", "controls": "pass",
                                "resets": "pass", "driver-identity": "pass", "ap-handshake": "pass",
                                "greeted": "pass"}
    assert result.gate.passed, result.gate.blockers
    assert result.gate.label.startswith("production-image; suite demo-sensor (")


def test_real_verdicts_on_the_made_up_device_block_the_gate_only_for_the_unknown_handshake(default_network_run):
    _, result, _ = default_network_run
    assert statuses(result) == {"runs": "pass", "complete": "pass", "tap": "pass", "controls": "pass",
                                "resets": "pass", "driver-identity": "pass", "ap-handshake": "unknown",
                                "greeted": "pass"}
    assert not result.scenarios[0].passed and not result.gate.passed
    assert "Scenario hello check ap-handshake is unknown." in result.gate.blockers


def test_a_selection_leaves_the_gate_blocked_and_names_the_missing_scenario(world):
    directory = suite_copy(world["build"].parent, scenarios=two_scenarios())
    observe(world, directory)
    configure(world, stderr_extra=HANDSHAKE_STDERR)
    result = accept(world, scenarios=["hello"], suite_dir=directory)
    assert result.stored and not result.gate.passed
    assert "Scenario bye must appear exactly once." in result.gate.blockers
    assert [item["id"] for item in stored_record(world, result)["scenarios"]] == ["hello"]


def test_without_a_selection_every_scenario_of_the_suite_is_launched(world, monkeypatch):
    directory = suite_copy(world["build"].parent, scenarios=two_scenarios())
    observe(world, directory)
    launched = []
    real_run = netrun.run

    def recording(plan, loaded, **kwargs):
        launched.append(plan.scenario)
        return real_run(plan, loaded, **kwargs)

    monkeypatch.setattr(netrun, "run", recording)
    accept(world, suite_dir=directory)
    assert sorted(set(launched)) == ["bye", "hello"] and len(launched) == 6


def test_the_suite_changed_on_disk_after_loading_has_no_effect(world, tmp_path, monkeypatch):
    directory = suite_copy(tmp_path)
    configure(world, stderr_extra=HANDSHAKE_STDERR)
    real_run = netrun.run

    def changing(plan, loaded, **kwargs):
        (directory / "judge.py").write_text("def judge(scenario_id, run):\n    return []\n", encoding="utf-8")
        data = json.loads((directory / "suite.json").read_text(encoding="utf-8"))
        data["title"] = "Changed on disk"
        (directory / "suite.json").write_text(json.dumps(data), encoding="utf-8")
        return real_run(plan, loaded, **kwargs)

    monkeypatch.setattr(netrun, "run", changing)
    result = accept(world, suite_dir=directory)
    assert statuses(result)["greeted"] == "pass"
    assert result.gate.passed
    assert stored_record(world, result)["network_suite"]["title"] == "Demo sensor"


def test_a_project_that_is_not_a_garage_project_is_accepted(world):
    world["store"].save(example("led-circuit"), None)
    result = accept(world, project="led-circuit")
    assert result.outcomes == ["hello:ended"] * 3 and result.stored
    assert stored_record(world, result, project="led-circuit")["network_suite"]["id"] == "demo-sensor"


def test_the_garage_example_judge_names_its_manifest_checks_for_a_run_without_rows(tmp_path):
    loaded = suite.load(EXAMPLE_NETWORK, tmp_path / "private")
    for scenario in loaded.manifest.scenarios:
        run = suite.Run(scenario.id, (), None, scenario.end_ns, scenario.ntp_silent, (), None)
        checks = loaded.judge(scenario.id, run)
        assert [check.name for check in checks] == scenario.checks
        assert all(check.detail != suite.FAILURE for check in checks)


# ---- the second round: refusals before publication, interrupted launches, toolchain, controls, the parser's digest --

def test_a_record_the_validation_refuses_publishes_no_observation_file(world, monkeypatch):
    def refuse(item, traces):
        raise ValueError("Invalid evidence bounds")

    monkeypatch.setattr(records, "validate", refuse)
    with pytest.raises(ValueError, match="Invalid evidence bounds"):
        accept(world)
    observations_dir = world["home"] / "projects" / PROJECT / "firmware-observations"
    assert not observations_dir.exists() or not any(observations_dir.iterdir())


def test_a_start_that_fails_and_whose_teardown_fails_names_the_project_after_the_refusal(world):
    configure(world, up_exit=1, down_exit=1)
    with pytest.raises(ValueError) as caught:
        accept(world)
    message = str(caught.value)
    assert message.startswith("the networked run could not be started")
    project = re.search(r"trace-net-[0-9a-f]{8}", message).group(0)
    assert f"Compose project {project} may still be running" in message
    assert "docker rm -f" in message and "docker volume rm" in message


def test_an_interrupted_launch_whose_teardown_fails_prints_the_recovery_line(world, monkeypatch, capsys):
    configure(world, down_exit=1)
    real_call = netrun._call
    projects = []

    def interrupting(command, env, timeout):
        if "up" in command:
            projects.append(command[command.index("-p") + 1])
            raise KeyboardInterrupt
        return real_call(command, env, timeout)

    monkeypatch.setattr(netrun, "_call", interrupting)
    with pytest.raises(KeyboardInterrupt):
        accept(world)
    text = capsys.readouterr().err
    assert f"Compose project {projects[0]} may still be running" in text
    assert "docker rm -f" in text


def test_the_subject_toolchain_is_the_build_records_or_empty(world):
    result = accept(world)
    assert stored_record(world, result)["subject"]["toolchain"] == {}
    write_build_record(world, toolchain={"idf": "5.1"})
    result = accept(world)
    assert stored_record(world, result)["subject"]["toolchain"] == {"idf": "5.1"}


def test_the_shipped_suite_gives_each_run_one_control_intervention_naming_its_actions(world, monkeypatch):
    observe(world, EXAMPLE_NETWORK, scenario="broker-restart")
    actions = [netrun.Action(n=1, action="stop-broker", exit=0), netrun.Action(n=2, action="start-broker", exit=0)]
    patch_sessions(monkeypatch, lambda number, session: session.model_copy(update={"actions": actions}))
    result = accept(world, scenarios=["broker-restart"], suite_dir=EXAMPLE_NETWORK)
    interventions = {item["id"]: item["description"] for item in stored_record(world, result)["interventions"]}
    controls = sorted(key for key in interventions if key.startswith("control-"))
    assert controls == ["control-broker-restart-1", "control-broker-restart-2", "control-broker-restart-3"]
    assert "run 1" in interventions["control-broker-restart-1"]
    assert "stop-broker (exit 0), start-broker (exit 0)" in interventions["control-broker-restart-1"]
    assert not any(re.fullmatch(r"control-broker-restart-\d+-\d+", key) for key in interventions)
