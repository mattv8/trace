import ast
import hashlib
import io
import json
import signal
import struct
import subprocess
import sys
import time as clock
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_esp32_scenarios import SPECS, UART

from tracecad import evidence, pintrace
from tracecad.cli import example
from tracecad.esp32 import accept, emulator, flash, runs, scenarios
from tracecad.lab_evidence import firmware_view
from tracecad.store import Store

PROJECT = "garage-controller"
IMAGE = "trace-emulator:local"
IMAGE_ID = "sha256:" + "e" * 64
BINARY = "/usr/local/bin/qemu-system-xtensa"
HASH_SCRIPT = 'sha256sum "$(command -v qemu-system-xtensa)"'
SOURCE = "c" * 40
# Modules that run or evaluate firmware; the HTTP and MCP servers may import none of them.
FIRMWARE_MODULES = frozenset({"tracecad.esp32.accept", "tracecad.esp32.emulator", "tracecad.esp32.netrun",
                              "tracecad.esp32.accept_network"})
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
machine = args[args.index("-machine") + 1]
schedule = machine.split("trace-faults=", 1)[1] if "trace-faults=" in machine else None
if schedule is None:
    variant = config["variants"].get(str(number), config["default"])
    texts = config["texts"][variant]
else:
    # A fault launch: its own tap and variant, chosen by the schedule it was given.
    variant = config["fault_variants"].get(schedule, "good")
    texts = config["fault_texts"][schedule]
mount = args[args.index("-v") + 1]
root = Path(mount[: -len(":/work")])
end = machine.split("trace-end-ns=", 1)[1].split(",", 1)[0]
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
    return build_world(tmp_path)


def build_world(tmp_path):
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
        "fault_variants": {}, "fault_texts": {},
    }
    result = World(store=store, fixture=accept.Fixture(build=build, sources=sources, source_commit=SOURCE),
                   qemu=qemu, docker=docker, build=build, config=config, home=tmp_path / "home")
    result.write_config()
    write_fixture_record(result)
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


@pytest.fixture(scope="module")
def default_pulse_run(tmp_path_factory):
    shared_world = build_world(tmp_path_factory.mktemp("default-pulse-run"))
    before = shared_world.store.inspect(PROJECT)
    return shared_world, run_accept(shared_world), before


def test_pulse_command_refuses_a_build_without_a_record(world):
    (world.build / "build.json").unlink(missing_ok=True)
    with pytest.raises(ValueError, match="build record"):
        run_accept(world)
    assert world.launches() == []


def test_pulse_subject_uses_the_fixture_record_profile(world):
    write_fixture_record(world, subject="fixture", profile="fixture-native-rmt")
    result = run_accept(world)
    assert read_record(world, result.record_sha256).subject.target == "fixture-native-rmt"


def install_profile_record(world, profile):
    raw = profile.model_dump_json().encode()
    source = b"// Synthetic source for the emulator stand-in.\n"
    source_hash = hashlib.sha256(source).hexdigest()
    sources = dict.fromkeys(profile.sources, source_hash)
    write_fixture_record(world, profile="fixture-profile-rmt", controller_sources=sources, pio_env="native-rmt",
                         fixture_commit=SOURCE, fixture_commit_verified=True,
                         acceptance_profile={"sha256": profile.sha256, "file_sha256": hashlib.sha256(raw).hexdigest()})
    for name in CONTROLLER:
        (world.fixture.sources / name).unlink()
    for name in profile.sources:
        for root in (world.build / "sources", world.fixture.sources):
            destination = root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(source)
    (world.build / "acceptance.json").write_bytes(raw)


def test_pulse_runtime_binds_custom_profile(world):
    from tracecad.circuits.registry import legacy_acceptance_profile

    profile = legacy_acceptance_profile()
    install_profile_record(world, profile)
    result = run_accept(world)
    record = read_record(world, result.record_sha256)
    assert result.gate.gate == "firmware-profile-pulses"
    assert result.gate.passed, result.gate.blockers
    assert record.acceptance_profile == profile
    assert record.acceptance_profile_sha256 == profile.sha256
    assert record.acceptance_kind == "pulses"
    assert record.subject.controller_sources_sha256 == {
        name: hashlib.sha256((world.fixture.sources / name).read_bytes()).hexdigest() for name in profile.sources
    }
    build = next(item.description for item in record.interventions if item.id == "build-record")
    assert profile.sha256 in build
    assert hashlib.sha256((world.build / "build.json").read_bytes()).hexdigest() in build
    assert any(item.id == item.kind == "acceptance-profile" and item.image_sha256 == profile.sha256
               for item in record.interventions)


def test_project_pin_check_uses_profile_pulses(world, monkeypatch):
    from tracecad.circuits.registry import legacy_acceptance_profile

    profile = legacy_acceptance_profile().model_copy(update={
        "pulses": (legacy_acceptance_profile().pulses[0].model_copy(update={"gpio": 26}),),
    })
    seen = []
    monkeypatch.setattr(accept, "esp32_with_pins",
                        lambda design, pins: seen.append(tuple(pins)) or {"target": "esp32-mini-1-n4"})
    accept.require_esp32(world.store, PROJECT, profile=profile)
    assert seen == [(26,)]


def test_project_pin_check_formats_one_profile_pin(world):
    from tracecad.circuits.registry import legacy_acceptance_profile

    legacy = legacy_acceptance_profile()
    profile = legacy.model_copy(update={"pulses": (legacy.pulses[0].model_copy(update={"gpio": 18}),)})
    with pytest.raises(ValueError, match=r"GPIO 18 connected$"):
        accept.require_esp32(world.store, PROJECT, profile=profile)


@pytest.fixture(params=["classic", "c6", "mixed"])
def acceptance_board(request, tmp_path):
    classic = {"ref": "U1", "value": "ESP32-MINI-1-N4", "mpn": "ESP32-MINI-1-N4",
               "footprint": "RF_Module:ESP32-MINI-1", "x": 10, "y": 10, "pins": {"20": "OUT"}}
    c6 = {"ref": "U2", "value": "ESP32-C6-MINI-1-N4", "mpn": "ESP32-C6-MINI-1-N4",
          "footprint": "RF_Module:ESP32-C6-MINI-1", "x": 25, "y": 10, "pins": {"5": "C6_IO"}}
    components = {"classic": [classic], "c6": [c6], "mixed": [classic, c6]}
    store = Store(tmp_path)
    store.save({"name": "legacy-test", "width": 40, "height": 25, "layers": 2,
                "components": components[request.param]}, None)
    return store, request.param == "classic"


def test_legacy_admission_needs_a_single_classic_gpio2(acceptance_board):
    from tracecad.circuits.registry import legacy_acceptance_profile

    store, classic_only = acceptance_board
    legacy = legacy_acceptance_profile()
    profile = legacy.model_copy(update={"pulses": (legacy.pulses[0].model_copy(update={"gpio": 2}),)})
    if classic_only:
        accept.require_esp32(store, "legacy-test", profile=profile)
    else:
        with pytest.raises(ValueError, match="GPIO 2 connected"):
            accept.require_esp32(store, "legacy-test", profile=profile)


def test_legacy_recommendation_requires_classic_but_records_remain_visible(acceptance_board, default_pulse_run):
    store, classic_only = acceptance_board
    world, result, _ = default_pulse_run
    filename = f"{result.record_sha256}.json"
    destination = store.evidence_dir("legacy-test")
    destination.mkdir(exist_ok=True)
    (destination / filename).write_bytes((world.evidence_dir() / filename).read_bytes())

    view = firmware_view(store, "legacy-test")
    assert view["record_command"] == ("tracecad esp32 accept --project legacy-test" if classic_only else None)
    assert [item["sha256"] for item in view["records"]] == [result.record_sha256]


def test_prepare_reads_profile_before_checking_real_project_pins(world):
    from tracecad.esp32 import accept_faults
    from tracecad.esp32.acceptance_profile import parse_profile

    example_path = Path(__file__).resolve().parents[1] / "firmware/esp32_profile_example"
    raw = (example_path / "acceptance.json").read_bytes()
    profile = parse_profile(raw)
    sources = {}
    for name in profile.sources:
        content = (example_path / name).read_bytes()
        sources[name] = hashlib.sha256(content).hexdigest()
        for root in (world.build / "sources", world.fixture.sources):
            destination = root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
    (world.build / "acceptance.json").write_bytes(raw)
    write_fixture_record(world, profile="fixture-profile-rmt", controller_sources=sources, pio_env="native-rmt",
                         fixture_commit=SOURCE, fixture_commit_verified=True,
                         acceptance_profile={"sha256": profile.sha256, "file_sha256": hashlib.sha256(raw).hexdigest()})
    for name in CONTROLLER:
        (world.fixture.sources / name).unlink()
    design = esp32_board("profile-board")
    pins = next(part for part in design["components"] if part["ref"] == "U1")["pins"]
    for pad in ("11", "13", "15"):
        del pins[pad]
    pins.update({"30": "GPIO18", "32": "GPIO19"})
    world.store.save(design, None)
    with pytest.raises(ValueError, match="unknown fault case"):
        accept_faults.accept_faults(world.store, "profile-board", world.fixture, image=IMAGE, qemu=world.qemu,
                                   docker=str(world.docker), cases=["A6-pro"], query_timeout_s=30.0)
    assert world.calls() == []

    def prepare(project):
        return accept.prepare(world.store, project, world.fixture, image=IMAGE, qemu=world.qemu,
                              docker=str(world.docker), end_ns=END_NS, seed=1,
                              wall_timeout_s=30.0, query_timeout_s=30.0)

    assert prepare("profile-board").record.acceptance_profile == profile
    with pytest.raises(ValueError, match="GPIO 18 and 19 connected"):
        prepare(PROJECT)
    result = run_accept(world, project="profile-board")
    record = evidence.parse((world.store.evidence_dir("profile-board") / f"{result.record_sha256}.json").read_text())
    assert result.gate.gate == "firmware-profile-pulses"
    assert record.acceptance_profile == profile
    assert [item.id for item in record.scenarios] == list(scenarios.pulse_checks(profile))
    assert not result.gate.passed  # The stand-in runs the garage fixture, not this profile.


def test_pulse_production_record_runs_but_cannot_pass_fixture_gate(world):
    write_fixture_record(world, subject="firmware-image", profile="production-board")
    result = run_accept(world)
    assert result.subject_kind == "production-image"
    assert not result.gate.passed
    assert any("Subject kind production-image is not allowed" in item for item in result.gate.blockers)


def workdir_of(call):
    mount = call["args"][call["args"].index("-v") + 1]
    return Path(mount[: -len(":/work")])


def firmware_sha(build):
    return hashlib.sha256((build / "firmware.bin").read_bytes()).hexdigest()


def assembled_image_sha(build, tmp_path):
    digests = [hashlib.sha256((build / name).read_bytes()).hexdigest()
               for name in ("bootloader.bin", "partitions.bin", "firmware.bin")]
    flash.assemble(tmp_path / "expected.bin", build / "bootloader.bin", build / "partitions.bin",
                   build / "firmware.bin", bootloader_sha256=digests[0],
                   partitions_sha256=digests[1], firmware_sha256=digests[2])
    return hashlib.sha256((tmp_path / "expected.bin").read_bytes()).hexdigest()


def test_three_good_runs_store_a_passing_record(default_pulse_run):
    world, result, before = default_pulse_run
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


def test_interventions_are_the_environment_declarations_and_name_the_image(default_pulse_run):
    world, result, _ = default_pulse_run
    record = read_record(world, result.record_sha256)
    assert [(item.id, item.kind) for item in record.interventions] == [
        ("synthetic-efuse", "environment"), ("rng-seed", "environment"), ("icount", "environment"),
        ("rtc-base", "environment"), ("flash-image", "environment"), ("emulator-image", "environment"),
        ("build-record", "environment"),
    ]
    assert all(item.description for item in record.interventions)
    assert IMAGE_ID in record.interventions[-2].description
    assert record.subject.kind == "fixture" and record.subject.target == "fixture-native-rmt"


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
    with pytest.raises(ValueError, match="build output changed after its record was checked"):
        run_accept(world)
    assert world.launches() == []
    assert not world.evidence_dir().exists()


def test_fixture_changed_after_record_validation_is_refused(world, monkeypatch):
    real = accept.records.read_build_record
    def changed(*args):
        record = real(*args)
        (world.build / "firmware.bin").write_bytes(b"\xe9replacement")
        return record
    monkeypatch.setattr(accept.records, "read_build_record", changed)
    with pytest.raises(ValueError):
        run_accept(world)
    assert world.launches() == []


@pytest.mark.parametrize("change", ["extra-id", "mixed-runs"])
def test_pulse_gate_blocks_inconsistent_command_record(world, change):
    result = run_accept(world)
    data = read_record(world, result.record_sha256).model_dump(mode="json", by_alias=True)
    assert evidence.evaluate("firmware-pulses", data).passed
    if change == "extra-id":
        data["scenarios"].append({**data["scenarios"][0], "id": "A99"})
    else:
        data["scenarios"][0]["runs"] = 4
    result = evidence.evaluate("firmware-pulses", data)
    assert not result.passed
    assert not any("A99" in blocker for blocker in result.blockers)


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


@pytest.mark.parametrize(("variant", "faulty", "blocker"), [
    ("no-completion", 2, "Scenario A1 check complete is fail."),
    ("no-completion", 3, "Scenario A1 check complete is fail."),
    ("truncated", 2, "Scenario A1 check complete is fail."),
    ("width", 2, "Scenario A2 check width is fail."),
    ("missing-tap", 2, "Scenario A1 check complete is fail."),
    ("garbage", 2, "Scenario A1 check complete is fail."),
    ("bad-uart", 2, "Scenario A1 check target is fail."),
    ("oversized-tap", 2, "Scenario A1 check complete is fail."),
    ("symlink-tap", 2, "Scenario A1 check complete is fail."),
    ("symlink-uart", 2, "Scenario A1 check target is fail."),
    ("oversized-uart", 2, "Scenario A1 check target is fail."),
])
def test_later_unobserved_run_is_blocked_by_the_named_check_and_still_stored(world, variant, faulty, blocker):
    world.config["variants"] = {str(faulty): variant}
    result = run_accept(world)
    assert not result.gate.passed
    assert blocker in result.gate.blockers
    assert result.stored
    assert len(list(world.pin_trace_dir().iterdir())) == 1


def test_later_timed_out_run_is_blocked_and_still_stored(world, monkeypatch):
    real_run = accept.emulator.run
    limits = []

    def run(launch, runtime):
        hangs = len(limits) == 1
        limits.append(1.0 if hangs else launch.wall_timeout_s)
        # A killed launch may not log, so selecting variants by logged launch count is unsafe.
        world.config["default"] = "hang" if hangs else "good"
        world.write_config()
        return real_run(launch.model_copy(update={"wall_timeout_s": limits[-1]}), runtime)

    monkeypatch.setattr(accept.emulator, "run", run)
    result = run_accept(world)
    assert limits == [30.0, 1.0, 30.0]
    assert result.outcomes == ["ended", "timed-out", "ended"]
    assert not result.gate.passed
    assert "Scenario A1 check complete is fail." in result.gate.blockers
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


def esp32_board(name="esp32-board"):
    design = example(PROJECT)
    design["name"] = name
    design["components"] = [part for part in design["components"] if part["ref"] != "R6"]
    return design


def test_a_project_that_is_not_the_garage_is_accepted_on_its_esp32_pins(world):
    world.store.save(esp32_board(), None)
    result = run_accept(world, project="esp32-board")
    assert result.gate.passed and result.stored


def test_a_project_without_an_esp32_is_refused_with_the_pins_it_needs(world):
    world.store.save(example("led-circuit"), None)
    with pytest.raises(ValueError, match="one supported classic ESP32 with GPIO 25, 27 and 32 connected"):
        run_accept(world, project="led-circuit")


def test_a_project_whose_esp32_has_issues_is_refused(world):
    design = esp32_board()
    next(part for part in design["components"] if part["ref"] == "U1")["mcu"] = {"target": "esp32-mini-1-n4"}
    world.store.save(design, None)
    with pytest.raises(ValueError, match="one supported classic ESP32"):
        run_accept(world, project="esp32-board")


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


def test_timed_out_hash_query_removes_its_container_by_name(world, monkeypatch):
    world.config["hash_hang"] = True
    hung = []

    class WaitForHashLog(subprocess.Popen):
        def wait(self, timeout=None):
            if accept.HASH_SCRIPT not in self.args or hung:
                return super().wait(timeout=timeout)
            hung.append((self, timeout))
            deadline = clock.monotonic() + 30.0
            log = world.standin_dir / "calls.jsonl"
            while True:
                text = log.read_text(encoding="utf-8") if log.exists() else ""
                complete_lines = text.split("\n")[:-1]
                if any("sha256sum" in line for line in complete_lines):
                    break
                assert self.poll() is None and clock.monotonic() < deadline, "the hash query never started"
                clock.sleep(0.01)
            return super().wait(timeout=0.01)

    monkeypatch.setattr(accept.subprocess, "Popen", WaitForHashLog)
    with pytest.raises(ValueError, match="timed out"):
        run_accept(world, query_timeout_s=30.0)
    assert len(hung) == 1
    process, limit = hung[0]
    assert limit == 30.0
    assert process.returncode == -signal.SIGKILL
    hash_call = next(call["args"] for call in world.calls()
                     if any("sha256sum" in argument for argument in call["args"]))
    name = hash_call[hash_call.index("--name") + 1]
    removals = [call["args"] for call in world.calls() if call["args"][:1] == ["rm"]]
    assert ["rm", "-f", name] in removals
    assert world.launches() == []


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("cleanup_failure", ["none", "kill", "remove", "remove-false"])
def test_interrupted_hash_query_reaps_and_removes(monkeypatch, interruption, cleanup_failure):
    calls = []
    original = interruption("interrupted")

    class Process:
        stdout = io.BytesIO(b"")
        stderr = io.BytesIO(b"")

        def wait(self, timeout=None):
            calls.append(("wait", timeout))
            if len([call for call in calls if call[0] == "wait"]) == 1:
                raise original
            return 0

        def kill(self):
            calls.append(("kill",))
            if cleanup_failure == "kill":
                raise OSError("kill failed")

    def remove(docker, name):
        calls.append(("remove", name))
        if cleanup_failure == "remove":
            raise OSError("remove failed")
        return cleanup_failure != "remove-false"

    monkeypatch.setattr(accept.subprocess, "Popen", lambda *args, **kwargs: Process())
    monkeypatch.setattr(accept, "_remove", remove)
    with pytest.raises(interruption) as caught:
        accept._query("docker", [], timeout=1.0, container="query-name")
    assert caught.value is original
    assert calls == [("wait", 1.0), ("kill",), ("wait", accept.REMOVE_TIMEOUT_S), ("remove", "query-name")]
    if cleanup_failure != "none":
        assert any(("container removal failed" if cleanup_failure == "remove-false" else f"{cleanup_failure} failed")
                   in note for note in caught.value.__notes__)


@pytest.mark.parametrize("phase", ["start", "join", "timeout", "timeout-remove-fails", "timeout-kill-interrupt"])
def test_query_cleanup_covers_reader_lifetime(monkeypatch, phase):
    calls = []
    readers = []
    interruption = KeyboardInterrupt("interrupted")

    class Process:
        stdout = io.BytesIO(b"")
        stderr = io.BytesIO(b"")
        def wait(self, timeout=None):
            calls.append(("wait", timeout))
            if timeout == 1.0 and phase.startswith("timeout"):
                raise subprocess.TimeoutExpired("docker", 1.0)
            return 0
        def kill(self):
            calls.append(("kill",))
            if phase == "timeout-kill-interrupt":
                raise SystemExit("cleanup interrupted")

    class Reader:
        def __init__(self, **kwargs):
            self.index = len(readers)
            readers.append(self)
        def start(self):
            calls.append(("start", self.index))
            if self.index == 0 and phase == "start":
                raise interruption
        def join(self, timeout=None):
            calls.append(("join", self.index, timeout))
            if self.index == 0 and phase == "join" and timeout is None:
                raise interruption
        def is_alive(self):
            return False

    monkeypatch.setattr(accept.subprocess, "Popen", lambda *args, **kwargs: Process())
    monkeypatch.setattr(accept.threading, "Thread", Reader)
    monkeypatch.setattr(accept, "_remove", lambda docker, name: (
        calls.append(("remove", name)), phase != "timeout-remove-fails")[1])
    if phase.startswith("timeout"):
        message = "container removal failed" if phase == "timeout-remove-fails" else "query timed out"
        with pytest.raises(ValueError, match=message) as caught:
            accept._query("docker", [], timeout=1.0, container="query-name")
        if phase == "timeout-kill-interrupt":
            assert any("SystemExit" in note for note in caught.value.__notes__)
    else:
        with pytest.raises(KeyboardInterrupt) as caught:
            accept._query("docker", [], timeout=1.0, container="query-name")
        assert caught.value is interruption
    assert ("kill",) in calls and ("wait", accept.REMOVE_TIMEOUT_S) in calls
    assert ("remove", "query-name") in calls
    if phase == "start":
        assert not any(call[0] == "join" for call in calls)
        assert ("start", 1) not in calls
    else:
        assert ("join", 0, accept.REMOVE_TIMEOUT_S) in calls
        assert ("join", 1, accept.REMOVE_TIMEOUT_S) in calls


@pytest.mark.parametrize("change", [
    "unknown-project", "no-esp32", "fixture-missing", "models-missing", "hash-malformed",
    "hash-uppercase", "hash-relative-path", "image-id-malformed", "commit-invalid",
    "runs-two", "runs-six", "image-option", "docker-empty",
])
def test_refusals_launch_nothing(world, change):
    project, fixture, image, docker, runs = PROJECT, world.fixture, IMAGE, None, 3
    if change == "unknown-project":
        project = "missing-project"
    elif change == "no-esp32":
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


def test_result_names_the_fixture_source_commit_as_unverified(default_pulse_run):
    _, result, _ = default_pulse_run
    assert result.source_commit_verified is False


# cli.py is not in this static list: its `esp32` commands import the firmware modules inside the command function (the
# local firmware entry point). The runtime import-chain test below pins that nothing loads them at import time.
@pytest.mark.parametrize("module", ["api.py", "mcp_server.py", "hosted_mcp.py", "lab.py", "worker.py", "jobs.py",
                                    "fabrication.py", "qualification.py"])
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
    assert not imported & FIRMWARE_MODULES


def test_http_and_mcp_import_chains_never_load_acceptance():
    # The server modules, and the CLI and the PCB, export and manufacturing paths that the servers share code with.
    code = ("import sys, tracecad.api, tracecad.mcp_server, tracecad.hosted_mcp, tracecad.cli, tracecad.lab, "
            "tracecad.worker, tracecad.jobs, tracecad.fabrication, tracecad.qualification\n"
            f"print([name for name in {tuple(sorted(FIRMWARE_MODULES))!r} if name in sys.modules])")
    root = Path(accept.__file__).resolve().parents[2]
    result = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True,
                            timeout=120, check=True)
    assert result.stdout.strip() == "[]"


def test_unobserved_placeholder_claims_no_pull():
    decoded = accept.unobserved_trace(1_000)
    assert {state.pull for state in decoded.trace.initial.values()} == {"unknown"}


# ---- the build's own record gives the fixture's claims (tools/esp32/firmware, build.json) -----------------------

def write_build_metadata(build, fields):
    fields["outputs"] = {
        name: {"sha256": hashlib.sha256((build / name).read_bytes()).hexdigest(), "size": (build / name).stat().st_size}
        for name in ("firmware.bin", "firmware.elf", "bootloader.bin", "partitions.bin")
    }
    (build / "build.json").write_text(json.dumps(fields), encoding="utf-8")


def write_fixture_record(world, **changes):
    fields = {"source_commit": SOURCE, "source_commit_verified": True, "tool_content_sha256": "f" * 64,
              "subject": "fixture", "profile": "fixture-native-rmt",
              "controller_sources": {name: hashlib.sha256((world.fixture.sources / name).read_bytes()).hexdigest()
                                     for name in CONTROLLER}}
    fields.update(changes)
    write_build_metadata(world.build, fields)


def stored_fixture_record(world, digest):
    return json.loads((world.store.root / "projects" / PROJECT / "firmware-evidence" / f"{digest}.json")
                      .read_text(encoding="utf-8"))


def test_the_fixture_record_gives_the_verified_claim_when_both_flags_hold(world):
    write_fixture_record(world, subject="fixture", fixture_commit_verified=True)
    result = run_accept(world)
    assert result.source_commit_verified is True
    assert stored_fixture_record(world, result.record_sha256)["subject"]["kind"] == "fixture"


def test_a_fixture_record_for_another_commit_refuses_the_build(world):
    write_fixture_record(world, source_commit="a" * 40)
    with pytest.raises(ValueError, match="another source commit"):
        run_accept(world)


def test_a_test_key_record_gives_a_test_key_subject_and_is_named_by_one_intervention(world):
    write_fixture_record(world, subject="test-key-image", source_commit_verified=False)
    result = run_accept(world)
    stored = stored_fixture_record(world, result.record_sha256)
    assert stored["subject"]["kind"] == "test-key-image"
    interventions = {item["id"]: item["description"] for item in stored["interventions"]}
    record_sha = hashlib.sha256((world.build / "build.json").read_bytes()).hexdigest()
    assert record_sha in interventions["build-record"]


# ---- M: the pulse acceptance's run directories are the networked runs' (the same root, the same refusal) -----------

def test_the_pulse_run_directories_are_under_the_runs_root(world, monkeypatch, tmp_path):
    root = tmp_path / "runs-root"
    monkeypatch.delenv(runs.RUNS_ENVIRONMENT, raising=False)
    monkeypatch.setattr(runs, "RUNS_ROOT", root)
    seen = []
    real_run = accept.emulator.run

    def recording(launch, runtime):
        seen.append(str(launch.workdir))
        return real_run(launch, runtime)

    monkeypatch.setattr(accept.emulator, "run", recording)
    run_accept(world)
    assert seen and all(path.startswith(str(root.resolve()) + "/") for path in seen)


def test_a_pulse_run_the_engine_cannot_see_is_refused_with_the_setting(world, monkeypatch):
    engine = 'Error response from daemon: invalid mount config for type "bind": bind source path does not exist: /x'

    def refused(launch, runtime):
        return accept.emulator.Outcome(status="exited", exit_code=125, wall_s=0.0, stderr_tail=engine,
                                       environment={}, cleanup_error=None)

    monkeypatch.setattr(accept.emulator, "run", refused)
    with pytest.raises(ValueError) as error:
        run_accept(world)
    assert "TRACE_ESP32_RUNS" in str(error.value) and "cannot see" in str(error.value)


def test_a_changed_fixture_source_refuses_the_pulse_acceptance_by_name(world):
    write_fixture_record(world, subject="fixture", fixture_commit_verified=True)
    (world.fixture.sources / "relay_controller.cpp").write_text("// changed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="relay_controller.cpp differs from its build record"):
        run_accept(world)


def test_the_pulse_result_names_the_fixture_kind_beside_the_verified_claim(world):
    assert run_accept(world).subject_kind == "fixture"


def test_an_input_error_while_the_tap_is_read_is_an_unreadable_tap_not_an_exception(tmp_path, monkeypatch):
    # An error after the file was opened is the same as a file that cannot be read: it is not observed.
    import os

    from tracecad.esp32 import accept

    tap_file = tmp_path / "tap.txt"
    tap_file.write_text("trace-tap 1\n", encoding="utf-8")

    real_fstat = os.fstat

    def failing_stat(fd):
        # Only the accept module's read fails; the test runner's own calls are unaffected.
        if sys._getframe(1).f_globals.get("__name__") == accept.__name__:
            raise OSError("input error")
        return real_fstat(fd)

    monkeypatch.setattr(os, "fstat", failing_stat)
    assert accept._read(tap_file, 4096) == ""
