"""The launcher's contract with the real simulator Compose file, read through `docker compose config`.

Nothing here starts a container: `config` needs the Compose client and no daemon. The environment is exactly the one the
launcher sets for its calls, and the override is the one the launcher generates. Skipped where the client is absent.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tracecad.esp32 import netrun, suite

COMPOSE_FILE = Path(__file__).resolve().parents[1] / "tools" / "esp32" / "netsim" / "compose.yml"
IMAGE = "sha256:" + "a" * 64
DOCKER = shutil.which("docker")
SUITE = (Path(__file__).resolve().parent / "data" / "network_suite").resolve()


def _compose_available() -> bool:
    if DOCKER is None:
        return False
    return subprocess.run([DOCKER, "compose", "version"], capture_output=True, check=False).returncode == 0


pytestmark = pytest.mark.skipif(not _compose_available(), reason="the Docker client with Compose is not installed")


def plan(**changes):
    fields = {"scenario": "hello", "end_ns": 40_000_000_000, "ntp_silent": False, "controls": (),
              "device_host": "demo-sensor.local", "ssid": "trace-netsim-test", "manifest_target": "test-board"}
    fields.update(changes)
    return netrun.Plan(**fields)


def config_of(tmp_path, the_plan=None, *, with_override=True):
    """`docker compose config` of the simulator file with the launcher's environment and override."""
    the_plan = the_plan or plan()
    parent = tmp_path / "parent"
    work, emu = parent / "work", parent / "emu"
    work.mkdir(parents=True)
    emu.mkdir()
    command = [DOCKER, "compose", "-p", "trace-esp32-config-test", "-f", str(COMPOSE_FILE)]
    if with_override:
        override = parent / "override.yml"
        override.write_text(netrun.override_text(the_plan), encoding="utf-8")
        command += ["-f", str(override)]
    command += ["--profile", netrun.PROFILE, "config", "--format", "json"]
    env = netrun._environment(the_plan, IMAGE, work, emu, SUITE)
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout), result.stderr, env


def test_the_merged_emulator_command_is_the_override_list(tmp_path):
    the_plan = plan(ntp_silent=True)
    config, _, _ = config_of(tmp_path, the_plan)
    assert config["services"]["emulator"]["command"] == ["qemu-system-xtensa", *netrun.arguments(the_plan)]


def test_the_base_emulator_has_no_command_of_its_own(tmp_path):
    config, _, _ = config_of(tmp_path, with_override=False)
    assert not config["services"]["emulator"].get("command")


def test_the_emulator_entry_point_is_the_guard_that_refuses_an_empty_command(tmp_path):
    config, _, _ = config_of(tmp_path)
    entrypoint = config["services"]["emulator"]["entrypoint"]
    assert entrypoint[:2] == ["/bin/sh", "-c"]
    script = entrypoint[2].replace("$$", "$")
    assert subprocess.run(["sh", "-n", "-c", script], check=False).returncode == 0
    empty = subprocess.run([*entrypoint[:2], script, *entrypoint[3:]], check=False)
    assert empty.returncode == 2


def test_both_services_carry_the_firmware_profile(tmp_path):
    config, _, _ = config_of(tmp_path)
    assert "firmware" in config["services"]["emulator"]["profiles"]
    assert "firmware" in config["services"]["driver"]["profiles"]


def test_driver_starts_network_command_with_read_only_suite(tmp_path):
    config, _, env = config_of(tmp_path)
    driver = config["services"]["driver"]
    assert driver["command"] == ["network"]
    mount = next(volume for volume in driver["volumes"] if volume["target"] == "/suite")
    assert mount["source"] == env["NETSIM_SUITE_DIR"] and mount["read_only"]


def test_the_driver_binds_only_the_work_directory(tmp_path):
    config, _, _ = config_of(tmp_path)
    assert [volume["target"] for volume in config["services"]["driver"]["volumes"]
            if volume["target"] in ("/work", "/emu")] == ["/work"]


def test_every_variable_the_file_interpolates_is_set_by_the_launcher(tmp_path):
    _, stderr, env = config_of(tmp_path, plan(ntp_silent=True))
    interpolated = set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", COMPOSE_FILE.read_text(encoding="utf-8")))
    assert interpolated <= set(env) - set(netrun.emulator.ENVIRONMENT), interpolated - set(env)
    assert "is not set" not in stderr, stderr


# The simulator's Compose file binds the emulator's own directory at /emu.
def test_the_emulator_binds_its_own_directory_at_emu(tmp_path):
    config, _, env = config_of(tmp_path)
    binds = {volume["target"]: volume["source"] for volume in config["services"]["emulator"]["volumes"]}
    assert binds.get("/emu") == env["TRACE_ESP32_EMU"]


def test_every_name_the_compose_file_interpolates_is_set_on_every_call(tmp_path):
    names = set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", COMPOSE_FILE.read_text(encoding="utf-8")))
    assert names <= {"NETSIM_NTP_SILENT", "TRACE_ESP32_IMAGE", "TRACE_ESP32_EMU", "TRACE_ESP32_WORK",
                     "NETSIM_WIFI_SSID", "NETSIM_SUITE_DIR", "NETSIM_DEVICE_HOST"}
    for ntp_silent in (False, True):
        env = netrun._environment(plan(ntp_silent=ntp_silent), IMAGE, tmp_path / "work", tmp_path / "emu", SUITE)
        assert names <= set(env)


@pytest.mark.parametrize("symlink", [False, True], ids=["original", "symlink-alias"])
def test_the_launchers_private_copy_renders_the_same_project_as_the_original(tmp_path, symlink, monkeypatch):
    the_plan = plan(ntp_silent=True)
    work, emu = tmp_path / "work", tmp_path / "emu"
    work.mkdir()
    emu.mkdir()
    env = netrun._environment(the_plan, IMAGE, work, emu, tmp_path / "private" / "suite")
    parent = tmp_path / "private"
    parent.mkdir()
    source = COMPOSE_FILE
    if symlink:
        source = tmp_path / "alias" / "compose.yml"
        source.parent.mkdir()
        source.symlink_to(COMPOSE_FILE)
    compose = netrun.ComposeFile(source.read_bytes(), source.stat().st_mode & 0o777, source.absolute().parent)
    loaded = suite.load(SUITE, tmp_path / "suite-source")
    work.joinpath("control").mkdir()
    emu.joinpath("efuse.bin").write_bytes(b"efuse")
    monkeypatch.setattr(netrun, "_stage", lambda *args, **kwargs: (work, emu))
    commands = []

    def capture(command, env, timeout):
        commands.append(command)
        return netrun._Call(1, "test stop")

    monkeypatch.setattr(netrun, "_call", capture)
    monkeypatch.setattr(netrun, "_teardown", lambda *args, **kwargs: None)
    with pytest.raises(netrun.SessionError):
        netrun._launch(the_plan, loaded, image=IMAGE, simulator_image=IMAGE, docker=DOCKER, compose=compose,
                       flash_dir=tmp_path, parent=parent, wall_timeout_s=2.0, launch_id="a" * 32,
                       running_version="1.2.0", project="trace-net-1a2b3c4d")
    launched = commands[0][:commands[0].index("up")]
    override = parent / netrun.OVERRIDE_NAME
    profile = ["--profile", netrun.PROFILE, "config", "--format", "json"]
    # Today's rendering: the original file, its own directory as the project directory.
    original = [DOCKER, "compose", "-p", launched[3], "-f", str(source), "-f", str(override)]
    rendered = []
    for command in (original, launched):
        result = subprocess.run(command + profile, env=env, capture_output=True, text=True, timeout=120, check=False)
        assert result.returncode == 0, result.stderr
        rendered.append(json.loads(result.stdout))
    assert rendered[0] == rendered[1]
