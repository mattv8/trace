import ast
import hashlib
import json
import struct
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_esp32_scenarios import SPECS, UART

from tracecad import evidence, pintrace
from tracecad.cli import example
from tracecad.esp32 import accept, emulator, flash
from tracecad.lab_evidence import firmware_view
from tracecad.store import Store

PROJECT = "garage-controller"
IMAGE = "trace-esp32-qemu:local"
IMAGE_ID = "sha256:" + "e" * 64
BINARY = "/usr/local/bin/qemu-system-xtensa"
HASH_SCRIPT = 'sha256sum "$(command -v qemu-system-xtensa)"'
SOURCE = "c" * 40
END_NS = 9_000_000_000
HASH = "a" * 64
NOW = datetime(2026, 12, 21, tzinfo=UTC)
SCENARIOS = ["A1", "A2", "A3", "A4", "A5"]
CONTROLLER = ("relay_controller.cpp", "relay_controller.h", "pulse_state.h")
STANDIN = r'''#!__PYTHON__
import hashlib
import json
import os
import signal
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
config = json.loads((here / "config.json").read_text(encoding="utf-8"))
args = sys.argv[1:]
with (here / "calls.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps({"args": args, "env": sorted(os.environ)}) + "\n")
if args[:1] == ["rm"]:
    sys.exit(0)
if args[:2] == ["image", "inspect"]:
    if config["inspect_hang"]:
        signal.pause()
    sys.stdout.write(config["image_id"] + "\n")
    sys.stderr.write(config["inspect_stderr"])
    sys.exit(config["inspect_exit"])
if any("sha256sum" in argument for argument in args):
    if config["hash_hang"]:
        signal.pause()
    sys.stdout.write(config["hash_line"] + "\n")
    sys.stderr.write(config["hash_stderr"])
    sys.exit(config["hash_exit"])
with (here / "calls.jsonl").open("r", encoding="utf-8") as log:
    calls = [json.loads(line)["args"] for line in log]
number = sum("-machine" in call for call in calls)
variant = config["variants"].get(str(number), config["default"])
texts = config["texts"][variant]
mount = args[args.index("-v") + 1]
root = Path(mount[: -len(":/work")])
end = args[args.index("-machine") + 1].split("trace-end-ns=", 1)[1]
flash_bytes = (root / "flash.bin").read_bytes()
with (here / "launches.jsonl").open("a", encoding="utf-8") as record:
    record.write(json.dumps({
        "root": str(root), "flash": hashlib.sha256(flash_bytes).hexdigest(),
        "efuse": hashlib.sha256((root / "efuse.bin").read_bytes()).hexdigest(),
    }) + "\n")
if variant == "hang":
    signal.pause()


def emit(name, value):
    target = root / name
    if value is None:
        return
    if isinstance(value, dict) and value.get("symlink"):
        (root / "elsewhere").write_text("elsewhere", encoding="utf-8")
        target.symlink_to(root / "elsewhere")
    elif isinstance(value, dict):
        target.write_bytes(b"x" * (8 * 1024 * 1024 + 1))
    else:
        target.write_text(value, encoding="utf-8")


emit("tap.txt", texts["tap"])
emit("uart.log", texts["uart"])
mutate = config["mutate"]
if mutate and mutate["launch"] == number:
    Path(mutate["path"]).write_bytes(mutate["content"].encode("utf-8"))
if texts["completion"]:
    sys.stderr.write(f"trace-end-ns reached {end}\n")
sys.exit(0)
'''


def render_tap(width_delta=0):
    lines = ["trace-tap 1", *(f"P 0 {gpio} X N none c" for gpio in range(40)), "R 0 f 1 1"]
    events = [(363_811_176, "R 363811176 2 1 12")]  # the boot that starts the APP CPU
    for pin, signal_number, start, width in SPECS:
        end = start + width + (width_delta if pin == 25 else 0)
        for time, drive, source, timing in ((start - 500_000_000, "L", "gpio", "c"),
                                           (start, "H", f"sig{signal_number}", "c"),
                                           (end, "L", f"sig{signal_number}", "p")):
            events.append((time, f"P {time} {pin} {drive} N {source} {timing}"))
    lines.extend(text for _, text in sorted(events, key=lambda event: event[0]))
    return "\n".join(lines) + "\n"


GOOD_TAP = render_tap()
VARIANT_TEXTS = {
    "good": {"tap": GOOD_TAP, "uart": UART, "completion": True},
    "no-completion": {"tap": GOOD_TAP, "uart": UART, "completion": False},
    "truncated": {"tap": GOOD_TAP[:-12], "uart": UART, "completion": True},
    "width": {"tap": render_tap(width_delta=100_000), "uart": UART, "completion": True},
    "missing-tap": {"tap": None, "uart": UART, "completion": True},
    "garbage": {"tap": "garbage\n", "uart": UART, "completion": True},
    "hang": {"tap": None, "uart": "", "completion": False},
    "bad-uart": {"tap": GOOD_TAP, "uart": UART.replace("native-rmt", "fake-rmt"), "completion": True},
    "oversized-tap": {"tap": {"oversize": True}, "uart": UART, "completion": True},
    "symlink-tap": {"tap": {"symlink": True}, "uart": UART, "completion": True},
    "symlink-uart": {"tap": GOOD_TAP, "uart": {"symlink": True}, "completion": True},
    "oversized-uart": {"tap": GOOD_TAP, "uart": {"oversize": True}, "completion": True},
}


def entry(name, kind, subtype, offset, size):
    return struct.pack("<2sBBII16sI", b"\xaa\x50", kind, subtype, offset, size, name.encode(), 0)


def read_lines(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@dataclass
class World:
    store: Store
    fixture: accept.Fixture
    qemu: Path
    docker: Path
    build: Path
    config: dict
    home: Path

    @property
    def standin_dir(self):
        return self.docker.parent

    def write_config(self):
        (self.standin_dir / "config.json").write_text(json.dumps(self.config), encoding="utf-8")

    def calls(self):
        return read_lines(self.standin_dir / "calls.jsonl")

    def launches(self):
        return [call for call in self.calls() if "-machine" in call["args"]]

    def launch_files(self):
        return read_lines(self.standin_dir / "launches.jsonl")

    def evidence_dir(self):
        return self.home / "projects" / PROJECT / "firmware-evidence"

    def pin_trace_dir(self):
        return self.home / "projects" / PROJECT / "pin-traces"


@pytest.fixture
def world(tmp_path):
    store = Store(tmp_path / "home")
    store.save(example(PROJECT), None)
    build = tmp_path / "build"
    build.mkdir()
    (build / "bootloader.bin").write_bytes(b"boot")
    (build / "partitions.bin").write_bytes(entry("app0", 0, 0x10, 0x10000, 0x100000) + b"\xff" * 32)
    (build / "firmware.bin").write_bytes(b"\xe9" + b"fixture")
    (build / "firmware.elf").write_bytes(b"elf")
    sources = tmp_path / "sources"
    sources.mkdir()
    for name in CONTROLLER:
        (sources / name).write_text(f"// {name}\n", encoding="utf-8")
    qemu = tmp_path / "qemu"
    (qemu / "patches").mkdir(parents=True)
    (qemu / "source.lock").write_text(json.dumps({"qemu": {"commit": "b" * 40}}), encoding="utf-8")
    (qemu / "patches" / "series").write_bytes(b"a.patch\n")
    (qemu / "patches" / "a.patch").write_bytes(b"patch")
    (qemu / "models.json").write_text(json.dumps([{
        "name": "trace-rmt-tx", "version": "1", "validation": "self-authored",
        "rules": [{"id": "gpio-on-cpu-reset", "basis": "documented",
                   "reference": "TRM", "text": "GPIO is reset by the CPU reset."}],
    }]), encoding="utf-8")
    docker_dir = tmp_path / "docker"
    docker_dir.mkdir()
    docker = docker_dir / "docker"
    docker.write_text(STANDIN.replace("__PYTHON__", sys.executable), encoding="utf-8")
    docker.chmod(0o755)
    config = {
        "image_id": IMAGE_ID, "inspect_exit": 0, "inspect_stderr": "", "inspect_hang": False,
        "hash_line": f"{HASH}  {BINARY}", "hash_exit": 0, "hash_stderr": "", "hash_hang": False,
        "default": "good", "variants": {}, "texts": VARIANT_TEXTS, "mutate": None,
    }
    result = World(store=store, fixture=accept.Fixture(build=build, sources=sources, source_commit=SOURCE),
                   qemu=qemu, docker=docker, build=build, config=config, home=tmp_path / "home")
    result.write_config()
    return result


def run_accept(world, *, project=PROJECT, image=IMAGE, docker=None, runs=3, wall_timeout_s=30.0,
               query_timeout_s=30.0, fixture=None, **overrides):
    world.write_config()
    return accept.accept_pulses(
        world.store, project, world.fixture if fixture is None else fixture, image=image,
        qemu=world.qemu, docker=str(world.docker if docker is None else docker), runs=runs,
        end_ns=END_NS, wall_timeout_s=wall_timeout_s, query_timeout_s=query_timeout_s,
        now=lambda: NOW, **overrides,
    )


def read_record(world, digest):
    return evidence.parse((world.evidence_dir() / f"{digest}.json").read_text(encoding="utf-8"))


def workdir_of(call):
    mount = call["args"][call["args"].index("-v") + 1]
    return Path(mount[: -len(":/work")])


def firmware_sha(build):
    return hashlib.sha256((build / "firmware.bin").read_bytes()).hexdigest()


def assembled_image_sha(build, tmp_path):
    flash.assemble(tmp_path / "expected.bin", build / "bootloader.bin", build / "partitions.bin",
                   build / "firmware.bin")
    return hashlib.sha256((tmp_path / "expected.bin").read_bytes()).hexdigest()


def test_three_good_runs_store_a_passing_record(world):
    before = world.store.inspect(PROJECT)
    result = run_accept(world)
    assert result.gate.passed and result.gate.blockers == []
    assert result.gate.gate == "firmware-pulses"
    assert result.stored and result.outcomes == ["ended"] * 3
    assert result.source_commit_verified is False
    assert [item.id for item in result.scenarios] == SCENARIOS
    assert all(item.passed and item.runs == 3 for item in result.scenarios)
    assert world.store.inspect(PROJECT) == before
    view = firmware_view(world.store, PROJECT)
    assert len(view["records"]) == 1
    item = view["records"][0]
    assert item["sha256"] == result.record_sha256
    assert item["subject"]["source_commit_verified"] is False
    assert item["subject"]["source_commit"] == SOURCE
    assert [(gate["gate"], gate["passed"]) for gate in item["gates"]] == [("firmware-pulses", True)]
    assert all(scenario["pin_trace_available"] for scenario in item["scenarios"])


def test_interventions_are_the_environment_declarations_and_name_the_image(world):
    result = run_accept(world)
    record = read_record(world, result.record_sha256)
    assert [(item.id, item.kind) for item in record.interventions] == [
        ("synthetic-efuse", "environment"), ("rng-seed", "environment"), ("icount", "environment"),
        ("rtc-base", "environment"), ("flash-image", "environment"), ("emulator-image", "environment"),
    ]
    assert all(item.description for item in record.interventions)
    assert IMAGE_ID in record.interventions[-1].description
    assert record.subject.kind == "fixture" and record.subject.target == "tinypico"


def test_emulator_options_use_file_names_and_no_debugger(world):
    result = run_accept(world)
    options = read_record(world, result.record_sha256).emulator.options
    assert "file=flash.bin,if=mtd,format=raw" in options
    assert "file:uart.log" in options
    assert "-gdb" not in options and not any("/work" in option for option in options)


@pytest.mark.parametrize("runs", [3, 5])
def test_exactly_runs_launches_each_in_a_fresh_directory(world, runs):
    run_accept(world, runs=runs)
    launches = world.launches()
    directories = [workdir_of(call) for call in launches]
    assert len(launches) == runs
    assert len(set(directories)) == runs
    assert all("-gdb" not in call["args"] for call in launches)
    assert not any(directory.exists() for directory in directories)


def test_every_query_and_launch_uses_the_resolved_image_id(world, monkeypatch):
    monkeypatch.setenv("TRACE_UNRELATED_SECRET", "hidden")
    run_accept(world)
    calls = world.calls()
    inspect = [call for call in calls if call["args"][:2] == ["image", "inspect"]]
    assert [call["args"] for call in inspect] == [["image", "inspect", "--format", "{{.Id}}", IMAGE]]
    hashes = [call for call in calls if any("sha256sum" in argument for argument in call["args"])]
    assert len(hashes) == 1
    args = hashes[0]["args"]
    assert args[:6] == ["run", "--rm", "--pull", "never", "--network", "none"]
    assert args[6] == "--name" and args[7].startswith("trace-esp32-query-")
    assert args[8:] == [IMAGE_ID, "sh", "-c", HASH_SCRIPT]
    assert "TRACE_UNRELATED_SECRET" not in hashes[0]["env"]
    for call in world.launches():
        assert IMAGE_ID in call["args"] and IMAGE not in call["args"]


def test_launch_arguments_follow_the_runner_contract(world):
    run_accept(world)
    first = world.launches()[0]["args"]
    assert first[:5] == ["run", "--pull", "never", "--network", "none"]
    assert first[5] == "--name" and first[7] == "-v"
    assert first[9:11] == [IMAGE_ID, "qemu-system-xtensa"]
    assert first[11:13] == ["-machine", f"esp32,trace-end-ns={END_NS}"]


def test_fixture_is_read_once_so_every_run_flashes_the_same_image(world, tmp_path):
    expected = assembled_image_sha(world.build, tmp_path)
    original = firmware_sha(world.build)
    world.config["mutate"] = {"launch": 1, "path": str(world.build / "firmware.bin"),
                              "content": "\xe9changed after the first launch"}
    result = run_accept(world)
    assert result.gate.passed
    files = world.launch_files()
    assert [item["flash"] for item in files] == [expected] * 3
    assert read_record(world, result.record_sha256).subject.firmware_sha256 == original


def test_fixture_changed_before_assembly_refuses_before_any_launch(world, monkeypatch):
    real_assemble = flash.assemble

    def changing_assemble(destination, bootloader, partitions, firmware, **kwargs):
        firmware.write_bytes(b"\xe9changed before assembly")
        return real_assemble(destination, bootloader, partitions, firmware, **kwargs)

    monkeypatch.setattr(flash, "assemble", changing_assemble)
    with pytest.raises(ValueError, match="fixture changed while it was read"):
        run_accept(world)
    assert world.launches() == []
    assert not world.evidence_dir().exists()


def test_repeated_accept_is_idempotent(world):
    first = run_accept(world)
    second = run_accept(world)
    assert first.record_sha256 == second.record_sha256 and second.stored
    assert len(list(world.evidence_dir().iterdir())) == 1


@pytest.mark.parametrize("error", [OSError, ValueError])
def test_launch_that_cannot_start_refuses_and_removes_directories(world, monkeypatch, error):
    seen = []

    def failing(launch, runtime):
        seen.append(launch.workdir)
        assert launch.workdir.is_dir()
        raise error("launch failed")

    monkeypatch.setattr(emulator, "run", failing)
    with pytest.raises(ValueError, match="could not be started"):
        run_accept(world)
    assert len(seen) == 1 and not any(directory.exists() for directory in seen)
    assert not world.evidence_dir().exists()


def test_unexpected_launch_exception_is_not_swallowed(world, monkeypatch):
    def broken(launch, runtime):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(emulator, "run", broken)
    with pytest.raises(RuntimeError, match="unexpected"):
        run_accept(world)


def test_outcome_environment_mismatch_makes_that_run_unobserved(world, monkeypatch):
    real = emulator.run
    count = [0]

    def tampered(launch, runtime):
        count[0] += 1
        outcome = real(launch, runtime)
        if count[0] == 2:
            outcome = outcome.model_copy(update={"environment": {**outcome.environment, "seed": 99}})
        return outcome

    monkeypatch.setattr(emulator, "run", tampered)
    result = run_accept(world)
    assert not result.gate.passed
    assert "Scenario A1 check complete is fail." in result.gate.blockers
    assert result.stored


def test_outcome_environment_mismatch_in_run_one_stores_nothing(world, monkeypatch):
    real = emulator.run
    count = [0]

    def tampered(launch, runtime):
        count[0] += 1
        outcome = real(launch, runtime)
        if count[0] == 1:
            outcome = outcome.model_copy(update={"environment": {**outcome.environment, "seed": 99}})
        return outcome

    monkeypatch.setattr(emulator, "run", tampered)
    result = run_accept(world)
    assert not result.stored and not result.gate.passed
    assert not world.evidence_dir().exists() and not world.pin_trace_dir().exists()


@pytest.mark.parametrize(("variant", "faulty", "wall", "blocker"), [
    ("no-completion", 2, 30.0, "Scenario A1 check complete is fail."),
    ("no-completion", 3, 30.0, "Scenario A1 check complete is fail."),
    ("truncated", 2, 30.0, "Scenario A1 check complete is fail."),
    ("width", 2, 30.0, "Scenario A2 check width is fail."),
    ("missing-tap", 2, 30.0, "Scenario A1 check complete is fail."),
    ("garbage", 2, 30.0, "Scenario A1 check complete is fail."),
    ("hang", 2, 1.0, "Scenario A1 check complete is fail."),
    ("bad-uart", 2, 30.0, "Scenario A1 check target is fail."),
    ("oversized-tap", 2, 30.0, "Scenario A1 check complete is fail."),
    ("symlink-tap", 2, 30.0, "Scenario A1 check complete is fail."),
    ("symlink-uart", 2, 30.0, "Scenario A1 check target is fail."),
    ("oversized-uart", 2, 30.0, "Scenario A1 check target is fail."),
])
def test_later_unobserved_run_is_blocked_by_the_named_check_and_still_stored(world, variant, faulty, wall,
                                                                             blocker):
    world.config["variants"] = {str(faulty): variant}
    result = run_accept(world, wall_timeout_s=wall)
    assert not result.gate.passed
    assert blocker in result.gate.blockers
    assert result.stored
    assert len(list(world.pin_trace_dir().iterdir())) == 1


@pytest.mark.parametrize("variant", ["missing-tap", "garbage", "oversized-tap", "symlink-tap", "hang"])
def test_first_run_unobserved_stores_nothing(world, variant):
    world.config["variants"] = {"1": variant}
    result = run_accept(world, wall_timeout_s=1.0 if variant == "hang" else 30.0)
    assert not result.stored and not result.gate.passed
    assert "Scenario A1 check complete is fail." in result.gate.blockers
    assert len(result.record_sha256) == 64
    assert not world.evidence_dir().exists() and not world.pin_trace_dir().exists()


def test_width_variant_names_the_width_blocker_for_the_pulse_scenario(world):
    world.config["variants"] = {"2": "width"}
    result = run_accept(world)
    assert not result.gate.passed
    assert "Scenario A2 check width is fail." in result.gate.blockers
    assert "Scenario A1 check width is fail." not in result.gate.blockers
    record = read_record(world, result.record_sha256)
    width = next(check for check in record.scenarios[1].checks if check.name == "width")
    assert width.status == "fail" and "Run 2" in width.detail


def test_no_observed_digest_stores_nothing(world, monkeypatch):
    def unavailable(trace):
        raise ValueError("unavailable")

    monkeypatch.setattr(pintrace, "digest", unavailable)
    result = run_accept(world)
    assert not result.stored and not result.gate.passed
    assert "Scenario A1 check trace-digest is fail." in result.gate.blockers
    assert len(result.record_sha256) == 64
    assert not world.evidence_dir().exists() and not world.pin_trace_dir().exists()


def test_corrupt_project_is_not_reported_as_unknown(world):
    (world.home / "projects" / PROJECT / "head.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="project cannot be read"):
        run_accept(world)
    assert world.calls() == []


def test_image_query_failure_refuses_with_a_bounded_stderr_tail(world):
    world.config["inspect_exit"] = 1
    world.config["inspect_stderr"] = "x" * 10_000 + "NEEDLE"
    with pytest.raises(ValueError, match="emulator image query failed") as error:
        run_accept(world)
    assert "NEEDLE" in str(error.value) and len(str(error.value)) < 400
    assert world.launches() == []


def test_timed_out_image_query_refuses(world):
    world.config["inspect_hang"] = True
    with pytest.raises(ValueError, match="timed out"):
        run_accept(world, query_timeout_s=1.0)
    assert world.launches() == []


def test_timed_out_hash_query_removes_its_container_by_name(world):
    world.config["hash_hang"] = True
    with pytest.raises(ValueError, match="timed out"):
        run_accept(world, query_timeout_s=1.0)
    hash_call = next(call["args"] for call in world.calls()
                     if any("sha256sum" in argument for argument in call["args"]))
    name = hash_call[hash_call.index("--name") + 1]
    removals = [call["args"] for call in world.calls() if call["args"][:1] == ["rm"]]
    assert ["rm", "-f", name] in removals
    assert world.launches() == []


@pytest.mark.parametrize("change", [
    "unknown-project", "not-garage", "fixture-missing", "models-missing", "hash-malformed",
    "hash-uppercase", "hash-relative-path", "image-id-malformed", "commit-invalid",
    "runs-two", "runs-six", "image-option", "docker-empty",
])
def test_refusals_launch_nothing(world, change):
    project, fixture, image, docker, runs = PROJECT, world.fixture, IMAGE, None, 3
    if change == "unknown-project":
        project = "missing-project"
    elif change == "not-garage":
        project = world.store.save(example("led-circuit"), None)["name"]
    elif change == "fixture-missing":
        (world.build / "firmware.bin").unlink()
    elif change == "models-missing":
        (world.qemu / "models.json").unlink()
    elif change == "hash-malformed":
        world.config["hash_line"] = f"{'g' * 64}  {BINARY}"
    elif change == "hash-uppercase":
        world.config["hash_line"] = f"{'A' * 64}  {BINARY}"
    elif change == "hash-relative-path":
        world.config["hash_line"] = f"{HASH}  relative/qemu-system-xtensa"
    elif change == "image-id-malformed":
        world.config["image_id"] = "sha256:xyz"
    elif change == "commit-invalid":
        fixture = accept.Fixture(build=world.build, sources=world.fixture.sources, source_commit="ABC")
    elif change == "runs-two":
        runs = 2
    elif change == "runs-six":
        runs = 6
    elif change == "image-option":
        image = "-v=/:/host"
    elif change == "docker-empty":
        docker = ""
    with pytest.raises(ValueError):
        run_accept(world, project=project, image=image, docker=docker, runs=runs, fixture=fixture)
    assert world.launches() == []
    if change in ("image-option", "docker-empty", "runs-two", "runs-six", "commit-invalid"):
        assert world.calls() == []
    assert not world.evidence_dir().exists()


def test_result_names_the_fixture_source_commit_as_unverified(world):
    assert run_accept(world).source_commit_verified is False


@pytest.mark.parametrize("module", ["api.py", "mcp_server.py", "hosted_mcp.py"])
def test_http_and_mcp_never_import_firmware_acceptance(module):
    source = (Path(accept.__file__).resolve().parents[1] / module).read_text(encoding="utf-8")
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = f"tracecad.{base}".rstrip(".")
            imported.add(base)
            imported.update(f"{base}.{alias.name}" for alias in node.names)
    assert not imported & {"tracecad.esp32.accept", "tracecad.esp32.emulator"}


def test_http_and_mcp_import_chains_never_load_acceptance():
    code = ("import sys, tracecad.api, tracecad.mcp_server, tracecad.hosted_mcp\n"
            "print([name for name in ('tracecad.esp32.accept', 'tracecad.esp32.emulator') "
            "if name in sys.modules])")
    root = Path(accept.__file__).resolve().parents[2]
    result = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True,
                            timeout=120, check=True)
    assert result.stdout.strip() == "[]"


def test_unobserved_placeholder_claims_no_pull():
    decoded = accept._unobserved(1_000)
    assert {state.pull for state in decoded.trace.initial.values()} == {"unknown"}
