"""One emulator block in the Compose files, its number from .env, and its limits."""

import re
import shlex
from pathlib import Path

import pytest

from tracecad.firmware import execution

ROOT = Path(__file__).resolve().parents[1]
FILES = ("docker-compose.yml", "docker/docker-compose.dev.yml")
SEVEN_BLOCKS = "tests/stack/docker-compose.7205a48.yml"
SOCKETS = "/run/trace-emulator"
RUN_FILES = "/run/trace-run"
NUMBER = "${TRACE_EMULATORS:-7}"
RUN_FILES_OPTIONS = "size=64m,nr_inodes=64,mode=0700,uid=10001,gid=10001,nosuid,nodev,noexec"
# What an emulator may use and do. It runs foreign code, so none of this may get looser unnoticed.
LIMITS = """\
    network_mode: none
    read_only: true
      - /tmp:size=16m,noexec,nosuid
    mem_limit: 512m
    cpus: 2
    pids_limit: 128
    stop_grace_period: 15s
""".splitlines()
SETTINGS = {"image", "restart", "deploy", "command", "network_mode", "environment", "volumes", "read_only", "tmpfs", "cap_drop",
            "security_opt", "mem_limit", "cpus", "pids_limit", "stop_grace_period", "healthcheck"}
DEVELOPMENT_SETTINGS = {"build", "develop"}


def _read(name: str) -> str:
    return (ROOT / name).read_text()


def _block(text: str, section: str, name: str) -> list[str]:
    """The lines below `name` in a top-level section, without comments."""
    lines = text.split(f"\n{section}:\n")[1].splitlines()
    start = next(index for index, line in enumerate(lines) if re.match(rf"  {name}:", line)) + 1
    end = next((index for index in range(start, len(lines)) if re.match(r" {0,2}[^ #]", lines[index])), len(lines))
    return [line for line in lines[start:end] if line.strip() and not line.lstrip().startswith("#")]


def _list(block: list[str], key: str) -> list[str]:
    index = next(i for i, line in enumerate(block) if line.startswith(f"    {key}:"))
    value = block[index].split(":", 1)[1].strip()
    if value:
        assert value.startswith("[") and value.endswith("]")
        lexer = shlex.shlex(value[1:-1], posix=True)
        lexer.whitespace = ","
        lexer.whitespace_split = True
        return [item.strip() for item in lexer]
    values = []
    for line in block[index + 1:]:
        if not line.startswith("      - "):
            break
        values.append(line.strip()[2:].strip().strip("\"'"))
    return values


@pytest.fixture(params=FILES)
def compose(request) -> str:
    return _read(request.param)


def test_there_is_one_emulator_block_and_one_volume_for_it(compose):
    assert compose.count("tracecad.firmware.emulator_service") == 1
    assert sorted(re.findall(r"^  (emulator[^:]*):", compose, re.MULTILINE)) == ["emulator", "emulators"]
    assert "firmware-runs" not in compose
    mounts = [mount for role in ("firmware-worker", "emulator") for mount in
              _list(_block(compose, "services", role), "volumes") if mount.startswith("emulators:")]
    assert sorted(mounts) == sorted([f"emulators:{SOCKETS}", f"emulators:{SOCKETS}:ro"])


def test_env_sets_the_number_for_the_worker_and_the_emulators(compose):
    assert f"      replicas: {NUMBER}" in _block(compose, "services", "emulator")
    assert f"      TRACE_EMULATORS: {NUMBER}" in _block(compose, "services", "firmware-worker")
    assert re.findall(r"\$\{TRACE_EMULATORS[^}]*\}", compose) == [NUMBER, NUMBER]


def test_only_the_worker_may_change_the_shared_folder(compose):
    assert f"emulators:{SOCKETS}" in _list(_block(compose, "services", "firmware-worker"), "volumes")
    assert f"emulators:{SOCKETS}:ro" in _list(_block(compose, "services", "emulator"), "volumes")
    for service in ("firmware-worker", "emulator"):
        assert f"      TRACE_EMULATOR_DIR: {SOCKETS}" in _block(compose, "services", service)
    options = next(line for line in _block(compose, "volumes", "emulators") if line.startswith("      o: "))
    assert "mode=0770,uid=0,gid=10001,nosuid,nodev,noexec" in options


def test_worker_roles_are_isolated(compose):
    for role in ("worker", "sim-worker", "firmware-worker"):
        block = _block(compose, "services", role)
        command = "cad-worker" if role == "worker" else role
        assert f'    command: ["tracecad", "{command}"]' in block
        assert "    network_mode: none" in block
        assert "trace-data:/data" in _list(block, "volumes")
        assert "    read_only: true" in block
        assert _list(block, "cap_drop") == ["ALL"]
        assert "no-new-privileges:true" in _list(block, "security_opt")
        if role != "firmware-worker":
            assert not any("TRACE_EMULATOR" in line or "emulators:" in line for line in block)
        assert not any("SECRET" in line or "/run/secrets" in line for line in block)
    assert '      test: ["CMD", "python", "-m", "tracecad.firmware.health"]' in _block(compose, "services", "firmware-worker")
    assert '      test: ["CMD", "python", "-m", "tracecad.lab_runs.worker", "--health"]' in _block(compose, "services", "sim-worker")
    assert "    stop_grace_period: 15s" in _block(compose, "services", "firmware-worker")
    web = _block(compose, "services", "web")
    assert any("tracecad serve --sim-worker --host" in line for line in web)
    assert not any(re.match(r"      (worker|sim-worker|firmware-worker):", line) for line in web)


def test_production_worker_roles_have_separate_resource_limits():
    compose = _read("docker-compose.yml")
    for role in ("worker", "sim-worker", "firmware-worker"):
        block = _block(compose, "services", role)
        assert {"    mem_limit: 2g", "    cpus: 2", "    pids_limit: 256"} <= set(block)


def test_the_files_of_a_run_stay_in_its_container_with_the_limits_of_the_former_volume(compose):
    emulator = _block(compose, "services", "emulator")
    assert f"      TRACE_EMULATOR_FILES: {RUN_FILES}" in emulator
    assert f"      - {RUN_FILES}:{RUN_FILES_OPTIONS}" in emulator
    assert f'      o: "{RUN_FILES_OPTIONS}"' in _block(_read(SEVEN_BLOCKS), "volumes", "firmware-runs")


@pytest.mark.parametrize("name", [*FILES, SEVEN_BLOCKS])
def test_an_emulator_has_the_limits_that_it_had_with_seven_blocks(name):
    emulator = _block(_read(name), "services", "emulator")
    assert [line for line in LIMITS if line not in emulator] == []
    assert _list(emulator, "cap_drop") == ["ALL"]
    assert "no-new-privileges:true" in _list(emulator, "security_opt")
    settings = {line.split(":")[0].strip() for line in emulator if re.match(r"    \S", line)}
    assert settings - DEVELOPMENT_SETTINGS <= SETTINGS


def test_the_health_check_uses_what_the_image_has(compose):
    check = next(line for line in _block(compose, "services", "emulator") if line.startswith("      test: "))
    program, script = re.fullmatch(r'      test: \["CMD", "([^"]+)", "-I", "-S", "/app/([^"]+)"\]', check).groups()
    assert f"/usr/local/bin/{program}" in _read("docker/Dockerfile")
    assert (ROOT / script).is_file()


def test_the_env_template_names_the_numbers_that_the_code_has():
    template = " ".join(_read(".env.example").replace("\n# ", " ").split())
    assert f"a whole number from 0 to {execution.MOST_EMULATORS}, or 7 if unset" in template
    assert "\n# TRACE_EMULATORS=7\n" in _read(".env.example")
