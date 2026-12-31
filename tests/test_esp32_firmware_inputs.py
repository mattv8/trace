"""Input checks for the firmware build tool (tools/esp32/firmware). No Docker needed."""

import ast
import configparser
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "esp32" / "firmware"
DOCKERFILE = TOOL / "Dockerfile"
BUILD = TOOL / "build.py"
PINS = TOOL / "container" / "pins.py"
LOCK = TOOL / "locks" / "linux-arm64.json"
PROFILES = TOOL / "profiles"
HEX64 = re.compile(r"[0-9a-f]{64}")
EXACT_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[+.-][0-9A-Za-z.+-]+)?")
STAGE_NAMES = {"fetch", "build", "out"}
ALLOWED_PROFILE_KEYS = {
    "name",
    "description",
    "pio_env",
    "source_config",
    "base_env",
    "board",
    "flash_mode",
    "flash_frequency_hz",
    "psram",
    "verification",
}


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


build = load_module(BUILD, "esp32_firmware_build")
pins = load_module(PINS, "esp32_firmware_pins")


def run_build(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    """Run build.py with only git on PATH, so a Docker call would fail visibly."""
    git = shutil.which("git")
    assert git is not None, "git is required for these tests"
    env = {"PATH": str(Path(git).parent), "HOME": str(cwd)}
    return subprocess.run(
        [sys.executable, str(BUILD), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def git_repo(path: Path, *, dirty: bool) -> Path:
    path.mkdir(parents=True)
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    (path / "file.txt").write_text("one\n")
    subprocess.run(["git", "-C", str(path), "add", "file.txt"], check=True)
    subprocess.run(["git", "-C", str(path), *identity, "commit", "-q", "-m", "c"], check=True)
    if dirty:
        (path / "file.txt").write_text("two\n")
    return path


def test_dockerfile_base_images_are_pinned_by_digest():
    text = DOCKERFILE.read_text()
    syntax = re.search(r"(?m)^# syntax=\S+", text)
    assert syntax and "@sha256:" in syntax.group(0)
    for line in re.findall(r"(?m)^FROM (\S+)", text):
        if line in STAGE_NAMES or line == "scratch":
            continue
        assert re.search(r"@sha256:[0-9a-f]{64}$", line), line


def stage_blocks(text: str) -> dict[str, str]:
    blocks = {}
    for match in re.finditer(r"(?ms)^FROM (\S+) AS (\w+)\n(.*?)(?=^FROM |\Z)", text):
        blocks[match.group(2)] = match.group(3)
    return blocks


def network_runs(block: str) -> list[str]:
    return [line for line in block.splitlines() if line.startswith("RUN") and "--network=none" not in line]


def test_only_the_fetch_stage_uses_the_network():
    blocks = stage_blocks(DOCKERFILE.read_text())
    assert set(blocks) == STAGE_NAMES
    using_network = {name for name, block in blocks.items() if network_runs(block)}
    assert using_network == {"fetch"}


def test_linux_arm64_lock_pins_are_exact_and_digested():
    lock = json.loads(LOCK.read_text())
    toolchain = lock["toolchain"]
    assert toolchain["name"] == "toolchain-xtensa-esp32"
    assert EXACT_VERSION.fullmatch(toolchain["version"])
    assert HEX64.fullmatch(toolchain["sha256"])
    assert toolchain["url"].startswith("https://") and "linux_aarch64" in toolchain["url"]
    assert lock["wheels"], "the four compiled wheels are pinned"
    for wheel in lock["wheels"]:
        assert wheel["file"].endswith(".whl") and "aarch64" in wheel["file"]
        assert EXACT_VERSION.fullmatch(wheel["version"]), wheel
        assert HEX64.fullmatch(wheel["sha256"]), wheel


def test_profiles_parse_and_use_only_allowed_keys():
    names = sorted(path.stem for path in PROFILES.glob("*.json"))
    assert names == ["fixture-native-rmt", "mini", "tinypico"]
    for name in names:
        data = json.loads((PROFILES / f"{name}.json").read_text())
        assert set(data) <= ALLOWED_PROFILE_KEYS, name
        assert build.validate_profile(data)["name"] == name


def test_mini_profile_is_derived_from_tinypico_without_psram():
    mini = build.validate_profile(json.loads((PROFILES / "mini.json").read_text()))
    assert mini["base_env"] == "tinypico"
    assert mini["psram"] is False
    assert mini["board"] == "esp32dev"
    assert set(mini["verification"]) >= {"board", "flash_mode", "flash_frequency_hz", "psram"}


def test_profile_rules_refuse_psram_and_mixed_shapes():
    base = {"name": "x", "description": "d", "pio_env": "x"}
    for bad in (
        {**base, "source_config": "repository", "board": "esp32dev"},
        {**base, "source_config": "derived", "base_env": "tinypico", "board": "esp32dev",
         "flash_mode": "dio", "flash_frequency_hz": 40000000, "psram": True},
        {**base, "source_config": "derived", "base_env": "tinypico", "board": "esp32dev"},
        {**base, "source_config": "repository", "extra": 1},
    ):
        try:
            build.validate_profile(bad)
        except build.BuildError:
            continue
        raise AssertionError(f"accepted {bad}")


def test_build_refuses_output_inside_a_git_work_tree():
    with tempfile.TemporaryDirectory() as temporary:
        repo = git_repo(Path(temporary) / "repo", dirty=False)
        result = run_build("build", str(repo), "tinypico", str(repo / "out"), cwd=Path(temporary))
        assert result.returncode != 0
        assert "git repository" in result.stderr


def test_build_test_pair_refuses_key_directory_inside_a_repository():
    with tempfile.TemporaryDirectory() as temporary:
        repo = git_repo(Path(temporary) / "repo", dirty=False)
        result = run_build(
            "build-test-pair", str(repo), "tinypico", str(repo / "keys"), str(Path(temporary) / "out"),
            cwd=Path(temporary),
        )
        assert result.returncode != 0
        assert "git repository" in result.stderr


def test_build_refuses_uncommitted_source_unless_allowed():
    with tempfile.TemporaryDirectory() as temporary:
        source = git_repo(Path(temporary) / "src", dirty=True)
        result = run_build("build", str(source), "tinypico", str(Path(temporary) / "out"), cwd=Path(temporary))
        assert result.returncode != 0
        assert "uncommitted" in result.stderr


def test_build_test_pair_refuses_a_key_directory_that_is_not_a_test_key():
    with tempfile.TemporaryDirectory() as temporary:
        source = git_repo(Path(temporary) / "src", dirty=False)
        keys = Path(temporary) / "keys"
        keys.mkdir()
        (keys / "release-signing.pem").write_text("not a test key\n")
        os.chmod(keys, 0o700)
        result = run_build(
            "build-test-pair", str(source), "tinypico", str(keys), str(Path(temporary) / "out"),
            cwd=Path(temporary),
        )
        assert result.returncode != 0
        assert "synthetic test key" in result.stderr


def test_build_refuses_unknown_profile():
    with tempfile.TemporaryDirectory() as temporary:
        source = git_repo(Path(temporary) / "src", dirty=False)
        result = run_build("build", str(source), "release", str(Path(temporary) / "out"), cwd=Path(temporary))
        assert result.returncode != 0
        assert "unknown profile" in result.stderr


PROJECT_INI = "[env:myboard]\nplatform = espressif32@6.12.0\nboard = tinypico\nframework = arduino\n"


@pytest.mark.parametrize("ini,source,field", [
    (None, "src/main.cpp", "platformio.ini"),
    (PROJECT_INI.replace("board = tinypico\n", ""), "src/main.cpp", "board"),
    (PROJECT_INI.replace("framework = arduino\n", ""), "src/main.cpp", "framework"),
    (PROJECT_INI.replace("arduino", "espidf"), "src/main.cpp", "framework"),
    (PROJECT_INI.replace("espressif32@6.12.0", "espressif32@6.11.0"), "src/main.cpp", "Trace pins 6.12.0"),
    (PROJECT_INI, "src/readme.txt", "src/"),
    ("[platformio]\nextra_configs = override.ini\n" + PROJECT_INI, "src/main.cpp", "extra_configs"),
    (PROJECT_INI + "extends = env:override\n", "src/main.cpp", "extends"),
    (PROJECT_INI + "platform_packages = other-package\n", "src/main.cpp", "platform_packages"),
    (PROJECT_INI + "extra_scripts = build.py\n", "src/main.cpp", "extra_scripts"),
    (PROJECT_INI + "extra_script = build.py\n", "src/main.cpp", "extra_script"),
    ("[platformio]\nsrc_dir = other\n" + PROJECT_INI, "src/main.cpp", "src_dir"),
    ("[DEFAULT]\nplatform_packages = other-package\n" + PROJECT_INI, "src/main.cpp", "DEFAULT"),
    (PROJECT_INI + "build_flags = ${env:override.build_flags}\n", "src/main.cpp", "interpolation"),
    (PROJECT_INI + "build_flags = -DNAME=$PROJECT_HASH\n", "src/main.cpp", "interpolation"),
    (PROJECT_INI + "build_flags = !python build.py\n", "src/main.cpp", "build_flags"),
])
def test_project_production_rejects_incomplete_or_overridden_config_before_docker(tmp_path, monkeypatch,
                                                                                ini, source, field):
    firmware = git_repo(tmp_path / "firmware", dirty=False)
    files = {"build.json": json.dumps({"pio_env": "myboard", "version_marker": "version:",
                                         "target_marker": "target:"}), source: "void setup() {}"}
    if ini is not None:
        files["platformio.ini"] = ini
    commit_files(firmware, files)
    monkeypatch.setattr(build, "docker_arch", lambda: pytest.fail("Docker called before validation"))
    with pytest.raises(build.BuildError, match=field):
        build.run_build(firmware, "build.json", tmp_path / "out", build.Options())


def test_project_production_profile_uses_committed_export_and_trace_pins(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "require_outside_git", lambda path, what: None)
    source = git_repo(tmp_path / "firmware", dirty=False)
    profile = {"pio_env": "myboard", "version_marker": "myboard:version:", "target_marker": "myboard:target:"}
    commit_files(source, {"trace/build.json": json.dumps(profile),
                          "platformio.ini": PROJECT_INI, "src/main.cpp": "void setup() {}"})
    seen = {}
    monkeypatch.setattr(build, "docker_arch", lambda: "arm64")
    monkeypatch.setattr(build, "build_fetch_image", lambda workspace, arch: None)

    def inspect(workspace, spec, result, fixture=None):
        profile_bytes = (workspace.source_context / "trace-production-profile.json").read_bytes()
        seen["profile"] = json.loads(profile_bytes)
        assert build.expected_record(spec, fixture)["production_profile_sha256"] == hashlib.sha256(profile_bytes).hexdigest()
        pin_dir = workspace.context / "pins"
        seen["pin"] = (pin_dir / "platformio-ci.lock").read_text()
        pin_digest = build.tree_sha256(pin_dir, frozenset())
        assert build.expected_record(spec, fixture)["production_pins_sha256"] == pin_digest
        tool_digest = build.build_arguments(spec)["TOOL_SHA256"]
        assert tool_digest == build.expected_record(spec, fixture)["tool_content_sha256"]
        assert tool_digest != build.tool_content_sha256()
        result.mkdir()
        wrong_receipt = build.expected_record(spec, fixture) | {"production_pins_sha256": "0" * 64}
        (result / "build.json").write_text(json.dumps(wrong_receipt))
        with pytest.raises(build.BuildError, match="production_pins_sha256"):
            build.check_result(spec, result, fixture)
        for path in pin_dir.iterdir():
            original = path.read_bytes()
            path.write_bytes(original + b"changed")
            assert build.tool_content_sha256(production_pins_sha256=build.tree_sha256(pin_dir, frozenset())) != tool_digest
            path.write_bytes(original)
        seen["spec"] = spec
        raise build.BuildError("inspection complete")

    monkeypatch.setattr(build, "build_firmware", inspect)
    with pytest.raises(build.BuildError, match="inspection complete"):
        build.run_build(source, "trace/build.json", tmp_path / "out", build.Options())
    assert seen["profile"] == profile
    assert "espressif32" in seen["pin"]
    assert seen["spec"].pio_env == "myboard"
    assert seen["spec"].verified
    assert seen["spec"].commit == subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert not (source / "trace-production-profile.json").exists()


@pytest.mark.parametrize("change", [
    {"pio_env": "../bad"}, {"pio_env": ""}, {"version_marker": ""},
    {"version_marker": "a" * 65}, {"target_marker": "bad\n"},
    {"version_marker": "same", "target_marker": "same"},
    {"version_marker": "prefix", "target_marker": "prefix-long"},
    {"version_marker": "abc", "target_marker": "bcd"},
    {"extra": "no"}, {"version_marker": None},
])
def test_project_production_profile_refuses_bad_metadata_before_docker(tmp_path, monkeypatch, change):
    monkeypatch.setattr(build, "require_outside_git", lambda path, what: None)
    source = git_repo(tmp_path / "firmware", dirty=False)
    profile = {"pio_env": "myboard", "version_marker": "version:", "target_marker": "target:"} | change
    commit_files(source, {"build.json": json.dumps(profile),
                          "platformio.ini": "[env:myboard]\nplatform = espressif32@6.12.0\n"})
    monkeypatch.setattr(build, "docker_arch", lambda: pytest.fail("Docker called before validation"))
    with pytest.raises(build.BuildError):
        build.run_build(source, "build.json", tmp_path / "out", build.Options())


@pytest.mark.parametrize("profile_name,ini,extra", [
    ("../build.json", "[env:myboard]\nplatform = espressif32@6.12.0\n", {}),
    ("build.json", "[env:other]\nplatform = espressif32@6.12.0\n", {}),
    ("build.json", "[env:myboard]\nplatform = espressif32@6.11.0\n", {}),
    ("build.json", "not an ini", {}),
    ("build.json", "[env:myboard]\nplatform = espressif32@6.12.0\n",
     {"trace-production-profile.json": "{}"}),
])
def test_project_profile_rejects_invalid_inputs_before_docker(tmp_path, monkeypatch, profile_name, ini, extra):
    monkeypatch.setattr(build, "require_outside_git", lambda path, what: None)
    source = git_repo(tmp_path / "firmware", dirty=False)
    profile = {"pio_env": "myboard", "version_marker": "version:", "target_marker": "target:"}
    commit_files(source, {"build.json": json.dumps(profile), "platformio.ini": ini} | extra)
    monkeypatch.setattr(build, "docker_arch", lambda: pytest.fail("Docker called before validation"))
    with pytest.raises(build.BuildError):
        build.run_build(source, profile_name, tmp_path / "out", build.Options())


def test_legacy_missing_pin_is_reported_before_docker(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "require_outside_git", lambda path, what: None)
    source = git_repo(tmp_path / "firmware", dirty=False)
    monkeypatch.setattr(build, "docker_arch", lambda: pytest.fail("Docker called before validation"))
    with pytest.raises(build.BuildError, match="platformio-ci.lock"):
        build.run_build(source, "tinypico", tmp_path / "out", build.Options())


def test_project_profile_refuses_uncommitted_source_even_when_allowed(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "require_outside_git", lambda path, what: None)
    source = git_repo(tmp_path / "firmware", dirty=True)
    monkeypatch.setattr(build, "docker_arch", lambda: pytest.fail("Docker called before validation"))
    with pytest.raises(build.BuildError, match="committed"):
        build.run_build(source, "build.json", tmp_path / "out", build.Options(allow_uncommitted=True))


def test_requirements_drop_hashes_and_the_signing_cryptography_pin():
    ci = (
        "platformio==6.1.18 --hash=sha256:" + "a" * 64 + "\n"
        "cryptography==51.0.1 --hash=sha256:" + "b" * 64 + "\n"
    )
    esptool = "cryptography==45.0.7 --hash=sha256:" + "c" * 64 + "\nbitarray==3.13.0 --hash=sha256:" + "d" * 64 + "\n"
    text = pins.pio_requirements(ci, esptool)
    assert "--hash" not in text
    assert "cryptography==45.0.7" in text
    assert "cryptography==51.0.1" not in text
    assert "platformio==6.1.18" in text


def test_toolchain_line_is_replaced_only_on_arm64():
    lock = (
        "8026\t" + "1" * 64 + "\thttps://dl.registry.platformio.org/download/platformio/platform/espressif32/6.12.0/x.tar.gz\n"
        "12549\t" + "2" * 64 + "\thttps://dl.registry.platformio.org/download/espressif/tool/toolchain-xtensa-esp32/8.4.0+2021r2-patch5/toolchain-xtensa-esp32-linux_x86_64-8.4.0+2021r2-patch5.tar.gz\n"
    )
    toolchain = {"id": 12549, "name": "toolchain-xtensa-esp32", "version": "8.4.0+2021r2-patch5",
                 "sha256": "3" * 64, "url": "https://example.invalid/toolchain-xtensa-esp32-linux_aarch64.tar.gz"}
    arm = pins.apply_toolchain(lock, "arm64", toolchain).splitlines()
    assert arm[0] == lock.splitlines()[0]
    assert arm[1] == "12549\t" + "3" * 64 + "\t" + toolchain["url"]
    assert pins.apply_toolchain(lock, "amd64", toolchain) == lock
    try:
        pins.apply_toolchain(lock + lock.splitlines()[1] + "\n", "arm64", toolchain)
    except ValueError:
        return
    raise AssertionError("two toolchain lines were accepted")


def test_wheel_digest_checks():
    firmware = {("bitarray", "3.13.0"): "a" * 64, ("cffi", "2.1.1"): "b" * 64}
    tool = {"cffi-2.1.1-cp312-cp312-manylinux_aarch64.whl": "c" * 64}
    assert pins.wheel_source("bitarray-3.13.0-py3-none-any.whl", "a" * 64, firmware, "amd64", tool) == "firmware"
    assert pins.wheel_source("cffi-2.1.1-cp312-cp312-manylinux_aarch64.whl", "c" * 64, firmware, "arm64", tool) == "tool"
    assert pins.wheel_source("cffi-2.1.1-cp312-cp312-manylinux_aarch64.whl", "c" * 64, firmware, "amd64", tool) is None
    assert pins.wheel_source("bitarray-3.13.0-py3-none-any.whl", "f" * 64, firmware, "arm64", tool) is None
    assert pins.wheel_source("unknown-1.0.0-py3-none-any.whl", "a" * 64, firmware, "arm64", tool) is None


def test_test_key_header_substitution_changes_only_the_key_block():
    original = (
        "#pragma once\n\n// Release verification key.\n"
        'inline constexpr char kOtaPublicKey[] = R"PEM(-----BEGIN PUBLIC KEY-----\nOLD\n-----END PUBLIC KEY-----\n)PEM";\n'
    )
    public_pem = "-----BEGIN PUBLIC KEY-----\nNEW\n-----END PUBLIC KEY-----\n"
    changed = build.key_header(original, public_pem)
    assert "NEW" in changed and "OLD" not in changed
    assert changed.startswith("#pragma once\n\n// Release verification key.\n")
    try:
        build.key_header("no key here\n", public_pem)
    except build.BuildError:
        return
    raise AssertionError("a header without a key block was accepted")


def test_version_header_changes_only_the_version():
    header = '#ifndef FIRMWARE_VERSION_H\n#define FIRMWARE_VERSION "1.1.0"\n#endif\n'
    assert build.version_header(header, "1.1.1") == header.replace("1.1.0", "1.1.1")


def test_derived_ini_copies_base_flags_and_sets_the_board():
    source_ini = (
        "[platformio]\ndefault_envs = tinypico\n\n[env:tinypico]\n"
        "platform = espressif32@6.12.0\nboard = tinypico\nframework = arduino\n"
        "monitor_speed = 115200\nboard_build.partitions = min_spiffs.csv\n"
        "build_unflags = -std=gnu++11\nbuild_flags =\n    -std=gnu++17\n    -Wall\n    -Wextra\n"
    )
    profile = build.validate_profile(json.loads((PROFILES / "mini.json").read_text()))
    text = build.derived_ini(profile, source_ini)
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(text)
    section = parser["env:trace-derived-mini"]
    assert section["board"] == "esp32dev"
    assert section["board_build.flash_mode"] == "dio"
    assert section["board_build.f_flash"] == "40000000L"
    assert "-Wextra" in section["build_flags"]
    assert "psram" not in text.lower()
    assert "BOARD_HAS_PSRAM" not in text


def test_tool_directory_holds_no_binary_or_key_material():
    for path in TOOL.rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        data = path.read_bytes()
        assert b"\0" not in data, path
        assert b"PRIVATE KEY" not in data, path
        data.decode("utf-8")


# --- source copy, key directory, toolchain fit, and the repository check ---

def make_throwaway_key(directory: Path) -> tuple[str, str]:
    """Write a throwaway P-256 public key; return (PEM text, path). Needs cryptography."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    return pem


def link_outside(directory: Path, name: str) -> Path:
    outside = directory.parent / f"outside-{name}"
    outside.write_text("private material\n")
    link = directory / name
    link.symlink_to(outside)
    return link


def test_dirty_work_tree_refuses_a_link_to_a_file_outside_the_source():
    with tempfile.TemporaryDirectory() as temporary:
        source = git_repo(Path(temporary) / "src", dirty=True)
        link_outside(source, "private-link.txt")
        with pytest.raises(build.BuildError, match="private-link.txt"):
            build.export_source(source, Path(temporary) / "dest", None)


def test_plain_directory_refuses_a_link_to_a_file_outside_the_source():
    with tempfile.TemporaryDirectory() as temporary:
        source = Path(temporary) / "plain"
        source.mkdir()
        link_outside(source, "private-link.txt")
        with pytest.raises(build.BuildError, match="private-link.txt"):
            build.export_source(source, Path(temporary) / "dest", None)


def test_dirty_work_tree_copies_only_listed_files():
    with tempfile.TemporaryDirectory() as temporary:
        source = git_repo(Path(temporary) / "src", dirty=False)
        (source / ".gitignore").write_text("signing.*\n")
        subprocess.run(["git", "-C", str(source), "add", ".gitignore"], check=True)
        (source / "signing.pem").write_text("private key stand-in\n")
        (source / "new_source.c").write_text("int main(void) { return 0; }\n")
        dest = Path(temporary) / "dest"
        build.export_source(source, dest, None)
        assert (dest / "new_source.c").is_file()
        assert (dest / "file.txt").is_file()
        assert not (dest / "signing.pem").exists()


def test_committed_link_is_a_build_error_not_a_traceback():
    with tempfile.TemporaryDirectory() as temporary:
        source = git_repo(Path(temporary) / "src", dirty=False)
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
        link_outside(source, "committed-link.txt")
        subprocess.run(["git", "-C", str(source), "add", "committed-link.txt"], check=True)
        subprocess.run(["git", "-C", str(source), *identity, "commit", "-q", "-m", "link"], check=True)
        commit = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"],
                                capture_output=True, text=True, check=True).stdout.strip()
        with pytest.raises(build.BuildError, match="committed-link.txt"):
            build.export_source(source, Path(temporary) / "dest", commit)
        result = run_build("build", str(source), "tinypico", str(Path(temporary) / "out"), cwd=Path(temporary))
        assert result.returncode == 2
        assert "Traceback" not in result.stderr
        assert "committed-link.txt" in result.stderr


def test_relative_key_directory_is_used_as_its_absolute_path(monkeypatch):
    with tempfile.TemporaryDirectory() as temporary:
        monkeypatch.chdir(temporary)
        assert build.absolute(Path("keys")) == Path(os.getcwd()) / "keys"


def synthetic_key_dir(root: Path, name: str = "keys") -> Path:
    """A key directory as the tool leaves it: a valid KIND digest, the directory at 0700 and the private key at 0600."""
    keys = root / name
    keys.mkdir()
    public = b"public key stand-in\n"
    (keys / "test-ota-private.pem").write_text("x\n")
    (keys / "test-ota-public.pem").write_bytes(public)
    (keys / "KIND").write_text(pins.kind_file(public))
    os.chmod(keys, 0o700)
    os.chmod(keys / "test-ota-private.pem", 0o600)
    return keys


def test_key_directory_holding_the_release_public_key_is_refused():
    pytest.importorskip("cryptography")
    with tempfile.TemporaryDirectory() as temporary:
        source = Path(temporary) / "src"
        (source / "include").mkdir(parents=True)
        release_pem = make_throwaway_key(source)
        (source / "include" / "ota_public_key.h").write_text(
            '#pragma once\ninline constexpr char kOtaPublicKey[] = R"PEM(' + release_pem + ')PEM";\n'
        )
        keys = Path(temporary) / "keys"
        keys.mkdir()
        (keys / "test-ota-public.pem").write_text(release_pem)
        (keys / "test-ota-private.pem").write_text("not read\n")
        (keys / "KIND").write_text(pins.kind_file(release_pem.encode()))
        os.chmod(keys, 0o700)
        os.chmod(keys / "test-ota-private.pem", 0o600)
        with pytest.raises(build.BuildError, match="release"):
            build.check_key_dir(keys, source)


def test_kind_without_a_digest_is_refused():
    with tempfile.TemporaryDirectory() as temporary:
        keys = synthetic_key_dir(Path(temporary))
        (keys / "KIND").write_text("synthetic-test-key\n")
        with pytest.raises(build.BuildError, match="synthetic test key"):
            build.check_key_dir(keys, Path(temporary))


def test_kind_with_a_wrong_digest_is_refused():
    with tempfile.TemporaryDirectory() as temporary:
        keys = synthetic_key_dir(Path(temporary))
        (keys / "KIND").write_text("synthetic-test-key\npublic-sha256: " + "0" * 64 + "\n")
        with pytest.raises(build.BuildError, match="synthetic test key"):
            build.check_key_dir(keys, Path(temporary))


def test_kind_with_the_right_digest_is_accepted():
    with tempfile.TemporaryDirectory() as temporary:
        keys = synthetic_key_dir(Path(temporary))
        assert build.check_key_dir(keys, Path(temporary)) is build.KeyDir.EXISTING


def test_key_directory_with_other_permission_bits_is_refused(tmp_path):
    keys = synthetic_key_dir(tmp_path)
    os.chmod(keys, 0o755)
    with pytest.raises(build.BuildError) as error:
        build.check_key_dir(keys, tmp_path)
    assert str(error.value) == (f"the key directory has group or other permission bits (mode 0755): {keys}; "
                                f"run: chmod go-rwx {keys}")


def test_private_key_with_other_permission_bits_is_refused(tmp_path):
    keys = synthetic_key_dir(tmp_path)
    os.chmod(keys / "test-ota-private.pem", 0o644)
    with pytest.raises(build.BuildError) as error:
        build.check_key_dir(keys, tmp_path)
    assert str(error.value) == (f"the private test key has group or other permission bits (mode 0644): "
                                f"{keys / 'test-ota-private.pem'}; run: chmod go-rwx {keys / 'test-ota-private.pem'}")


def test_key_directory_path_with_a_space_is_quoted_in_the_repair_command(tmp_path):
    keys = synthetic_key_dir(tmp_path, "Test Keys")
    os.chmod(keys, 0o755)
    with pytest.raises(build.BuildError) as error:
        build.check_key_dir(keys, tmp_path)
    assert str(error.value).endswith(f"; run: chmod go-rwx '{keys}'")


@pytest.mark.parametrize(("mode", "label", "path_name"), [
    (0o750, "the key directory", None),
    (0o640, "the private test key", "test-ota-private.pem"),
], ids=["directory", "private"])
def test_group_readable_key_material_is_refused(tmp_path, mode, label, path_name):
    keys = synthetic_key_dir(tmp_path)
    found = keys if path_name is None else keys / path_name
    os.chmod(found, mode)
    with pytest.raises(build.BuildError) as error:
        build.check_key_dir(keys, tmp_path)
    assert str(error.value) == (f"{label} has group or other permission bits (mode {mode:04o}): {found}; "
                                f"run: chmod go-rwx {found}")


def test_link_inside_the_key_directory_is_refused():
    with tempfile.TemporaryDirectory() as temporary:
        keys = Path(temporary) / "keys"
        keys.mkdir()
        link_outside(keys, "test-ota-public.pem")
        with pytest.raises(build.BuildError, match="test-ota-public.pem"):
            build.check_key_dir(keys, Path(temporary))


def test_half_made_key_directory_says_to_delete_it():
    with tempfile.TemporaryDirectory() as temporary:
        keys = Path(temporary) / "keys"
        keys.mkdir(mode=0o700)
        os.chmod(keys, 0o700)
        (keys / "test-ota-private.pem").write_text("x\n")
        with pytest.raises(build.BuildError, match="delete"):
            build.check_key_dir(keys, Path(temporary))


def test_output_inside_or_around_the_key_directory_is_refused():
    with tempfile.TemporaryDirectory() as temporary:
        keys = Path(temporary) / "keys"
        keys.mkdir()
        with pytest.raises(build.BuildError, match="inside"):
            build.check_input_paths(keys, keys / "out")
        with pytest.raises(build.BuildError, match="inside"):
            build.check_input_paths(keys, keys)
        with pytest.raises(build.BuildError, match="inside"):
            build.check_input_paths(Path(temporary) / "out" / "keys", Path(temporary) / "out")
        build.check_input_paths(keys, Path(temporary) / "elsewhere")


def test_kind_file_round_trips():
    public = b"abc"
    kind, digest = pins.parse_kind(pins.kind_file(public))
    assert kind == pins.KEY_KIND
    assert digest == hashlib.sha256(public).hexdigest()
    with pytest.raises(ValueError):
        pins.parse_kind("synthetic-test-key\n")


def lock_with_toolchain(version: str = "8.4.0+2021r2-patch5", package_id: str = "12549") -> str:
    return (
        "8026\t" + "1" * 64 + "\thttps://dl.registry.platformio.org/download/platformio/platform/espressif32/6.12.0/x.tar.gz\n"
        + package_id + "\t" + "2" * 64 + "\thttps://dl.registry.platformio.org/download/espressif/tool/"
        "toolchain-xtensa-esp32/" + version + "/toolchain-xtensa-esp32-linux_x86_64-" + version + ".tar.gz\n"
    )


def override(**changes) -> dict:
    data = {"id": 12549, "name": "toolchain-xtensa-esp32", "version": "8.4.0+2021r2-patch5",
            "url": "https://example.invalid/toolchain-xtensa-esp32-linux_aarch64.tar.gz",
            "sha256": "3" * 64}
    data.update(changes)
    return data


def test_toolchain_version_mismatch_is_refused_with_the_lock_name():
    with pytest.raises(ValueError, match="locks/linux-arm64.json"):
        pins.apply_toolchain(lock_with_toolchain(version="8.4.1+2022r1"), "arm64", override())


def test_toolchain_package_id_mismatch_is_refused():
    with pytest.raises(ValueError, match="locks/linux-arm64.json"):
        pins.apply_toolchain(lock_with_toolchain(package_id="99999"), "arm64", override())


def test_matching_toolchain_is_applied():
    applied = pins.apply_toolchain(lock_with_toolchain(), "arm64", override())
    assert "3" * 64 in applied


def test_output_inside_dot_git_is_refused():
    with tempfile.TemporaryDirectory() as temporary:
        repo = git_repo(Path(temporary) / "repo", dirty=False)
        with pytest.raises(build.BuildError, match="git repository"):
            build.require_outside_git(repo / ".git" / "out", "output directory")


def test_bare_repository_layout_is_refused():
    with tempfile.TemporaryDirectory() as temporary:
        bare = Path(temporary) / "bare"
        (bare / "objects").mkdir(parents=True)
        (bare / "refs").mkdir()
        (bare / "HEAD").write_text("ref: refs/heads/main\n")
        with pytest.raises(build.BuildError, match="git repository"):
            build.require_outside_git(bare / "out", "output directory")


def test_unexpected_git_failure_is_refused(monkeypatch):
    with tempfile.TemporaryDirectory() as temporary:
        def failing(*args, **kwargs):
            return subprocess.CompletedProcess(args, 128, "", "fatal: detected dubious ownership\n")
        monkeypatch.setattr(build, "git", failing)
        with pytest.raises(build.BuildError, match="dubious ownership"):
            build.require_outside_git(Path(temporary) / "out", "output directory")


def test_plain_directory_outside_any_repository_is_accepted():
    with tempfile.TemporaryDirectory() as temporary:
        build.require_outside_git(Path(temporary) / "out", "output directory")


# --- the manifest target from the image, the derived environment, and the record ---

RECORD = TOOL / "container" / "record_build.py"
PAIR = TOOL / "container" / "pair_check.py"
README = TOOL / "README.md"
MARKER = b"garage-door-opener:firmware-target:"
VERSION_MARKER = b"garage-door-opener:firmware-version:"
SOURCE_LITERAL = 'int length = snprintf(manifest, sizeof(manifest), "tinypico\\n%s\\n%u\\n%s\\n",\n'


def image_with(*markers: bytes) -> bytes:
    body = b"\x7fELF" + b"\x00" * 64
    for marker in markers:
        body += marker
    return body + b"\x00" * 32


def test_image_marker_gives_the_target_from_the_image():
    record = load_module(RECORD, "esp32_record_build")
    image = image_with(MARKER + b"tinypico\0")
    assert record.resolve_target(image, "") == ("tinypico", "image-marker")


def test_source_literal_is_the_fallback_for_an_old_source():
    record = load_module(RECORD, "esp32_record_build")
    assert record.resolve_target(image_with(), SOURCE_LITERAL) == ("tinypico", "source-literal")


def test_marker_and_source_literal_must_agree():
    record = load_module(RECORD, "esp32_record_build")
    with pytest.raises(record.RecordError, match="disagree"):
        record.resolve_target(image_with(MARKER + b"trace-derived-mini\0"), SOURCE_LITERAL)


def test_two_target_markers_are_refused():
    record = load_module(RECORD, "esp32_record_build")
    with pytest.raises(record.RecordError, match="more than one"):
        record.resolve_target(image_with(MARKER + b"tinypico\0", MARKER + b"tinypico\0"), "")


def test_malformed_target_names_are_refused():
    record = load_module(RECORD, "esp32_record_build")
    for name in (b"Tiny", b"-tiny", b"tiny-", b"a" * 32, b"tiny pico"):
        with pytest.raises(record.RecordError, match="malformed"):
            record.resolve_target(image_with(MARKER + name + b"\0"), "")


def test_target_marker_without_its_nul_is_refused():
    record = load_module(RECORD, "esp32_record_build")
    with pytest.raises(record.RecordError, match="malformed"):
        record.resolve_target(b"\x7fELF" + MARKER + b"tinypico", "")


def test_no_marker_and_no_literal_is_unknown_not_an_error():
    record = load_module(RECORD, "esp32_record_build")
    assert record.resolve_target(image_with(), "") == (None, "unknown")


def test_longest_legal_target_is_accepted():
    record = load_module(RECORD, "esp32_record_build")
    name = "a" + "b" * 29 + "1"
    assert len(name) == 31
    assert record.resolve_target(image_with(MARKER + name.encode() + b"\0"), "") == (name, "image-marker")


def test_wheel_source_names_the_pin_that_matched():
    firmware = {("bitarray", "3.13.0"): "a" * 64}
    tool = {"cffi-2.1.1-cp312-cp312-manylinux2014_aarch64.whl": "c" * 64}
    assert pins.wheel_source("bitarray-3.13.0-py3-none-any.whl", "a" * 64, firmware, "amd64", tool) == "firmware"
    assert pins.wheel_source("cffi-2.1.1-cp312-cp312-manylinux2014_aarch64.whl", "c" * 64, {}, "arm64", tool) == "tool"
    assert pins.wheel_source("cffi-2.1.1-cp312-cp312-manylinux2014_aarch64.whl", "c" * 64, {}, "amd64", tool) is None


def test_pins_from_tool_lock_name_the_toolchain_and_the_wheels():
    record = load_module(RECORD, "esp32_record_build")
    sources = {"a.whl": "tool", "b.whl": "firmware"}
    assert record.pins_from_tool_lock("arm64", sources) == {"toolchain": "tool-lock", "wheels": ["a.whl"]}
    assert record.pins_from_tool_lock("amd64", sources) == {"toolchain": "firmware-lock", "wheels": []}


def test_build_record_has_the_provenance_fields():
    record = load_module(RECORD, "esp32_record_build")
    facts = record.RecordFacts(
        profile="mini", pio_env="trace-derived-mini", subject="firmware-image", commit="a" * 40,
        verified=False, base_image="python@sha256:" + "0" * 64, arch="arm64",
        manifest_target="trace-derived-mini", manifest_target_from="image-marker",
        tool_sha256="1" * 64, pins_from_tool_lock={"toolchain": "tool-lock", "wheels": []},
        platformio_core_version="6.1.18", packages=[], outputs={},
        profile_ini_sha256="2" * 64, profile_verification={"psram": "datasheet excerpt"},
        source_tree_sha256="3" * 64,
    )
    built = record.build_record(facts)
    for key in ("build_arch", "pins_from_tool_lock", "platformio_core_version", "profile_ini_sha256",
                "profile_verification", "tool_content_sha256", "source_dirty", "source_tree_sha256",
                "manifest_target", "manifest_target_from"):
        assert key in built, key
    assert built["source_dirty"] is True
    assert built["manifest_target_from"] == "image-marker"
    assert "tool_version" not in built


def test_pair_target_is_the_common_record_target():
    pytest.importorskip("cryptography")
    pair = load_module(PAIR, "esp32_pair_check")
    records = {
        "1.1.0": {"manifest_target": "tinypico", "manifest_target_from": "image-marker"},
        "1.1.1": {"manifest_target": "tinypico", "manifest_target_from": "image-marker"},
    }
    assert pair.pair_target(records) == ("tinypico", "image-marker")


def test_pair_target_refuses_differing_targets():
    pytest.importorskip("cryptography")
    pair = load_module(PAIR, "esp32_pair_check")
    records = {
        "1.1.0": {"manifest_target": "tinypico", "manifest_target_from": "image-marker"},
        "1.1.1": {"manifest_target": "trace-derived-mini", "manifest_target_from": "image-marker"},
    }
    with pytest.raises(pair.PairError, match="differ"):
        pair.pair_target(records)


def test_manifest_text_uses_the_record_target():
    pytest.importorskip("cryptography")
    pair = load_module(PAIR, "esp32_pair_check")
    text = pair.manifest_text(b"image", "1.1.1", "trace-derived-mini")
    assert text.startswith(b"trace-derived-mini\n1.1.1\n")


def test_derived_ini_copies_every_base_option_but_the_profile_set_ones():
    source_ini = (
        "[platformio]\ndefault_envs = tinypico\n\n[env:tinypico]\n"
        "platform = espressif32@6.12.0\nboard = tinypico\nframework = arduino\n"
        "monitor_speed = 115200\nboard_build.partitions = min_spiffs.csv\n"
        "board_build.flash_mode = qio\nboard_build.f_flash = 80000000L\n"
        "build_src_flags = -DNEW_OPTION=1\n"
        "build_unflags = -std=gnu++11\nbuild_flags =\n    -std=gnu++17\n"
        "    -DFIRMWARE_TARGET=\\\"$PIOENV\\\"\n    -Wall\n"
    )
    profile = build.validate_profile(json.loads((PROFILES / "mini.json").read_text()))
    text = build.derived_ini(profile, source_ini)
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(text)
    section = parser["env:trace-derived-mini"]
    assert section["build_src_flags"] == "-DNEW_OPTION=1"
    assert section["board"] == "esp32dev"
    assert section["board_build.flash_mode"] == "dio"
    assert section["board_build.f_flash"] == "40000000L"
    assert section["board_build.partitions"] == "min_spiffs.csv"
    assert '-DFIRMWARE_TARGET=\\"$PIOENV\\"' in section["build_flags"]


def test_mini_profile_environment_is_trace_derived_mini():
    mini = build.validate_profile(json.loads((PROFILES / "mini.json").read_text()))
    assert mini["pio_env"] == "trace-derived-mini"
    assert "before the per-target change" in mini["description"]
    assert "trace-derived-mini" in mini["description"]


def test_tool_content_hash_covers_tool_files_and_ignores_caches(tmp_path):
    (tmp_path / "a.py").write_text("one\n")
    first = build.tree_sha256(tmp_path, frozenset({"__pycache__"}))
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "a.pyc").write_bytes(b"\0")
    assert build.tree_sha256(tmp_path, frozenset({"__pycache__"})) == first
    (tmp_path / "a.py").write_text("two\n")
    assert build.tree_sha256(tmp_path, frozenset({"__pycache__"})) != first


def test_source_tree_hash_covers_names_as_well_as_contents(tmp_path):
    (tmp_path / "x.c").write_text("body\n")
    first = build.tree_sha256(tmp_path, frozenset())
    (tmp_path / "x.c").rename(tmp_path / "y.c")
    assert build.tree_sha256(tmp_path, frozenset()) != first


def test_summary_names_the_target_its_origin_and_the_not_verified_items():
    profile = build.validate_profile(json.loads((PROFILES / "mini.json").read_text()))
    record = {
        "source_commit": "a" * 40, "source_commit_verified": False, "build_arch": "arm64",
        "manifest_target": "trace-derived-mini", "manifest_target_from": "image-marker",
        "outputs": {"firmware.bin": {"sha256": "b" * 64, "size": 10}},
    }
    text = "\n".join(build.summary_lines(record, profile))
    assert "NOT verified" in text
    assert "trace-derived-mini" in text and "image-marker" in text
    assert "not verified" in text.lower()
    assert "b" * 64 in text


def test_mini_psram_is_attributed_to_the_excerpt_not_to_verification():
    mini = build.validate_profile(json.loads((PROFILES / "mini.json").read_text()))
    psram = mini["verification"]["psram"]
    assert "search index" in psram
    assert "not read" in psram
    assert not psram.startswith("verified")


# --- archive checks, the git locale, the fetch tag, the tool hash, and the record's inputs ---

KEYGEN = TOOL / "container" / "keygen.py"
VERIFY = TOOL / "container" / "verify_wheels.py"
FIRMWARE_TOOLCHAIN_LINE = (
    "12549\td356109e30ed9cbcfaba5fdee821b188fbc0781f5843aad490e20e9ac7b228dc\t"
    "https://dl.registry.platformio.org/download/espressif/tool/toolchain-xtensa-esp32/8.4.0+2021r2-patch5/"
    "toolchain-xtensa-esp32-linux_x86_64-8.4.0+2021r2-patch5.tar.gz"
)


def build_tree() -> ast.Module:
    return ast.parse(BUILD.read_text(encoding="utf-8"))


def function_named(tree: ast.Module, name: str) -> ast.FunctionDef:
    return next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)


def commit_files(repo: Path, files: dict[str, str]) -> str:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    for name, text in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), *identity, "commit", "-q", "-m", "files"], check=True)
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()


def network_violations(text: str) -> list[str]:
    """Lines that reach the network outside the fetch stage: ADD of a URL, COPY from an image."""
    violations = []
    stages = {"fetch", "build", "out", "firmware"}
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"ADD\s+\S*https?://", stripped):
            violations.append(stripped)
        copied = re.search(r"COPY\s+--from=(\S+)", stripped)
        if copied and copied.group(1) not in stages:
            violations.append(stripped)
    return violations


def test_network_check_refuses_add_urls_and_remote_copy_from():
    bad = "FROM x AS fetch\nADD https://example.invalid/a.tgz /a\nFROM fetch AS build\nCOPY --from=ghcr.io/x:1 /a /a\n"
    assert len(network_violations(bad)) == 2
    assert network_violations(DOCKERFILE.read_text()) == []


def test_dockerfile_arguments_have_no_defaults():
    assert not re.search(r"(?m)^ARG \w+=", DOCKERFILE.read_text())


def test_every_dockerfile_argument_is_passed_by_build_py():
    names = set(re.findall(r"(?m)^ARG (\w+)", DOCKERFILE.read_text()))
    spec = build.BuildSpec(profile="tinypico", pio_env="tinypico", pio_config="", arch="arm64",
                           base_image=build.base_image(), commit=None, verified=False,
                            subject="firmware-image")
    assert names <= set(build.build_arguments(spec))


def test_profile_files_reach_only_the_build_stage():
    blocks = stage_blocks(DOCKERFILE.read_text())
    assert "COPY profile" not in blocks["fetch"]
    assert "COPY profile/ /profile/" in blocks["build"]


def make_build_context(root: Path) -> Path:
    """A build context shaped as write_context leaves it: pins/, container/ and profile/."""
    context = root / "context"
    for part, name, text in (("pins", "a.txt", "one"), ("container", "check.py", "print(1)\n"),
                             ("profile", "profile.json", "{}\n")):
        (context / part).mkdir(parents=True)
        (context / part / name).write_text(text)
    return context


def test_fetch_tag_follows_the_pins_and_the_architecture(tmp_path):
    context = make_build_context(tmp_path)
    first = build.fetch_tag(context, "arm64")
    assert first == build.fetch_tag(context, "arm64")
    assert first != build.fetch_tag(context, "amd64")
    (context / "pins" / "a.txt").write_text("two")
    assert first != build.fetch_tag(context, "arm64")
    assert ":fetch-v1-" not in first


def capture_fetch_tag(context: Path, arch: str, monkeypatch) -> str:
    captured = []
    monkeypatch.setattr(build, "run_logged", lambda argv, log: captured.append(argv))
    build.build_fetch_image(build.Workspace(context=context, source_context=context, log=context / "log"), arch)
    return captured[0][captured[0].index("-t") + 1]


def test_changing_one_byte_of_a_container_script_changes_the_fetch_tag(tmp_path, monkeypatch):
    context = make_build_context(tmp_path)
    before = capture_fetch_tag(context, "arm64", monkeypatch)
    (context / "container" / "check.py").write_text("print(2)\n")
    assert capture_fetch_tag(context, "arm64", monkeypatch) != before


def test_the_profile_does_not_change_the_fetch_tag(tmp_path, monkeypatch):
    context = make_build_context(tmp_path)
    before = capture_fetch_tag(context, "arm64", monkeypatch)
    (context / "profile" / "profile.json").write_text('{"name": "mini"}\n')
    assert capture_fetch_tag(context, "arm64", monkeypatch) == before


def test_profile_files_are_written_outside_the_pins_directory(tmp_path):
    firmware = tmp_path / "firmware"
    (firmware / "tools").mkdir(parents=True)
    (firmware / "tools" / "platformio-ci.lock").write_text(
        "8026\t" + "1" * 64 + "\thttps://dl.registry.platformio.org/download/platformio/platform/espressif32/6.12.0/x.tar.gz\n"
        + FIRMWARE_TOOLCHAIN_LINE + "\n")
    (firmware / "tools" / "install_toolchain.py").write_text("# installer stand-in\n")
    (firmware / "tools" / "esptool-ci.txt").write_text("bitstring==4.3.1 --hash=sha256:" + "a" * 64 + "\n")
    (firmware / "requirements-ci.txt").write_text("platformio==6.1.18 --hash=sha256:" + "b" * 64 + "\n")
    (firmware / "platformio.ini").write_text("[platformio]\n[env:tinypico]\nbuild_flags = -Wall\n")
    context = tmp_path / "context"
    context.mkdir()
    workspace = build.Workspace(context=context, source_context=firmware, log=tmp_path / "log")
    mini = build.load_profile("mini")
    build.write_context(workspace, "amd64", mini)
    assert (context / "profile" / "profile.ini").is_file()
    assert (context / "profile" / "profile.json").is_file()
    assert not (context / "pins" / "profile.ini").exists()
    assert not (context / "pins" / "profile.json").exists()


def test_subdirectory_of_a_work_tree_gets_the_top_level_message(tmp_path):
    repo = git_repo(tmp_path / "repo", dirty=False)
    sub = repo / "sub"
    sub.mkdir()
    with pytest.raises(build.BuildError, match="top level"):
        build.resolve_source(sub, True)


def test_dirty_work_tree_under_allow_uncommitted_is_unverified(tmp_path):
    repo = git_repo(tmp_path / "repo", dirty=True)
    commit, verified = build.resolve_source(repo, True)
    assert re.fullmatch(r"[0-9a-f]{40}", commit)
    assert verified is False


def test_symlinked_output_directory_is_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "out"
    link.symlink_to(real)
    with pytest.raises(build.BuildError, match="symbolic link"):
        build.prepare_empty_dir(link, "output directory")


def test_dot_git_as_output_directory_is_refused(tmp_path):
    repo = git_repo(tmp_path / "repo", dirty=False)
    with pytest.raises(build.BuildError, match="git repository"):
        build.prepare_empty_dir(repo / ".git", "output directory")


def test_a_file_where_a_directory_is_expected_is_a_build_error(tmp_path):
    file_path = tmp_path / "not-a-directory"
    file_path.write_text("x\n")
    with pytest.raises(build.BuildError, match="not a directory"):
        build.prepare_empty_dir(file_path, "output directory")
    with pytest.raises(build.BuildError, match="not a directory"):
        build.check_key_dir(file_path, tmp_path)


def test_verified_export_takes_the_commit_and_excludes_untracked_and_ignored(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    commit = commit_files(repo, {".gitignore": "secret.pem\n", "src.c": "int a;\n"})
    (repo / "untracked.c").write_text("int b;\n")
    (repo / "secret.pem").write_text("private\n")
    dest = tmp_path / "dest"
    build.export_source(repo, dest, commit)
    assert (dest / "src.c").read_text() == "int a;\n"
    assert not (dest / "untracked.c").exists()
    assert not (dest / "secret.pem").exists()


def test_clean_archive_is_accepted(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    commit = commit_files(repo, {"a.c": "int a;\n", "b/c.h": "#define C 1\n"})
    dest = tmp_path / "dest"
    build.export_source(repo, dest, commit)
    assert (dest / "b" / "c.h").read_text() == "#define C 1\n"


def test_export_ignore_that_drops_a_committed_file_is_refused(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    commit = commit_files(repo, {".gitattributes": "secret.txt export-ignore\n", "secret.txt": "x\n", "a.c": "y\n"})
    with pytest.raises(build.BuildError, match="secret.txt"):
        build.export_source(repo, tmp_path / "dest", commit)


def test_export_subst_that_changes_a_file_is_refused(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    commit = commit_files(repo, {".gitattributes": "version.txt export-subst\n", "version.txt": "$Format:%H$\n"})
    with pytest.raises(build.BuildError, match="version.txt"):
        build.export_source(repo, tmp_path / "dest", commit)


def test_status_runs_without_optional_locks(tmp_path, monkeypatch):
    repo = git_repo(tmp_path / "repo", dirty=False)
    calls = []
    original = build.git

    def recording(source, *args):
        calls.append(args)
        return original(source, *args)

    monkeypatch.setattr(build, "git", recording)
    build.git_state(repo)
    status = [args for args in calls if "status" in args]
    assert status and status[0][0] == "--no-optional-locks"


def test_docker_run_argv_isolates_network_and_names_the_platform(tmp_path):
    argv = build.docker_run_argv("arm64", "trace-esp32-firmware-test", "image:tag", ["sh", "-c", "true"],
                                 mounts=(f"{tmp_path}:/keys",))
    assert argv[:2] == ["docker", "run"]
    assert argv[argv.index("--network") + 1] == "none"
    assert argv[argv.index("--platform") + 1] == "linux/arm64"
    assert argv[argv.index("-v") + 1] == f"{tmp_path}:/keys"
    assert argv[-3:] == ["sh", "-c", "true"]


def test_docker_build_argv_names_the_platform_and_the_cache_rule():
    fetch = build.docker_build_argv(Path("/c"), "fetch", "amd64", tag="t", no_cache=True)
    assert fetch[fetch.index("--platform") + 1] == "linux/amd64"
    assert "--no-cache" in fetch
    out = build.docker_build_argv(Path("/c"), "out", "arm64", no_cache_filter=("build", "out"))
    assert "--no-cache" not in out
    assert [out[index + 1] for index, item in enumerate(out) if item == "--no-cache-filter"] == ["build", "out"]


def test_base_image_must_be_present_before_docker(monkeypatch):
    monkeypatch.setattr(build, "base_image", lambda: "")
    spec = build.BuildSpec(profile="tinypico", pio_env="tinypico", pio_config="", arch="arm64",
                           base_image="", commit=None, verified=False, subject="firmware-image")
    with pytest.raises(build.BuildError, match="base image"):
        build.build_arguments(spec)


def test_output_file_names_have_one_definition_shared_with_the_container():
    record = load_module(RECORD, "esp32_record_build_shared")
    assert record.ARTIFACTS == pins.ARTIFACTS
    assert build.OUTPUT_FILES == pins.OUTPUT_FILES
    assert pins.OUTPUT_FILES == pins.ARTIFACTS + ("build.json",)


def test_parse_pins_refuses_a_line_with_two_hashes():
    with pytest.raises(ValueError):
        pins.parse_pins("a==1.0 --hash=sha256:" + "a" * 64 + " --hash=sha256:" + "b" * 64 + "\n")
    with pytest.raises(ValueError):
        pins.parse_pins("a==1.0\n")
    assert pins.parse_pins("a==1.0 --hash=sha256:" + "a" * 64 + "\n") == {("a", "1.0"): "a" * 64}


def test_profile_name_traversal_is_refused():
    for name in ("../x", "../../etc/passwd", "a/b"):
        with pytest.raises(build.BuildError, match="unknown profile"):
            build.load_profile(name)


def test_keygen_writes_a_0600_key_silently_and_never_overwrites(tmp_path, capsys):
    pytest.importorskip("cryptography")
    keygen = load_module(KEYGEN, "esp32_keygen")
    keygen.main(tmp_path)
    private = tmp_path / "test-ota-private.pem"
    assert stat.S_IMODE(private.stat().st_mode) == 0o600
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    assert pins.parse_kind((tmp_path / "KIND").read_text())[1] == hashlib.sha256(
        (tmp_path / "test-ota-public.pem").read_bytes()).hexdigest()
    with pytest.raises(SystemExit):
        keygen.main(tmp_path)


def test_pair_checks_and_signature_work_on_synthetic_bytes():
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    pair = load_module(PAIR, "esp32_pair_check_synthetic")
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    image = b"\x7fELF" + b"garage-door-opener:firmware-version:1.1.1\0" + public
    assert all(pair.image_checks(image, "1.1.1", public, "tinypico", False).values())
    twice = image + public
    assert pair.image_checks(twice, "1.1.1", public, "tinypico", False)["1.1.1 carries one public key block"] is False
    signed, _, _ = pair.sign_and_verify(image, private, public, "tinypico")
    assert signed == {"1.1.1 manifest verifies against the compiled-in key": True}
    other = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    signed, _, _ = pair.sign_and_verify(image, private, other, "tinypico")
    assert signed == {"1.1.1 manifest verifies against the compiled-in key": False}


def test_locked_packages_name_and_version_come_from_the_url():
    record = load_module(RECORD, "esp32_record_build_packages")
    lock = "8026\t" + "1" * 64 + "\thttps://dl.registry.platformio.org/download/platformio/platform/espressif32/6.12.0/espressif32-6.12.0.tar.gz\n"
    assert record.locked_packages(lock) == [{"id": 8026, "name": "espressif32", "version": "6.12.0", "sha256": "1" * 64}]


def test_arm64_record_states_the_trust_on_first_use_of_the_tool_pins():
    record = load_module(RECORD, "esp32_record_build_trust")
    facts = record.RecordFacts(
        profile="tinypico", pio_env="tinypico", subject="firmware-image", commit="a" * 40, verified=True,
        base_image="python@sha256:" + "0" * 64, arch="arm64", manifest_target="tinypico",
        manifest_target_from="image-marker", tool_sha256="1" * 64,
        pins_from_tool_lock={"toolchain": "tool-lock", "wheels": []}, platformio_core_version="6.1.18",
        packages=[], outputs={})
    assert "trust on first use" in record.build_record(facts)["tool_pin_provenance"]["wheels"]
    amd = facts.__class__(**{**facts.__dict__, "arch": "amd64", "pins_from_tool_lock": {"toolchain": "firmware-lock", "wheels": []}})
    assert "tool_pin_provenance" not in record.build_record(amd)


def test_record_names_its_profile_and_package_paths_under_profile():
    record = load_module(RECORD, "esp32_record_build_paths")
    assert record.DEFAULT_PROFILE_JSON == Path("/profile/profile.json")
    assert record.DEFAULT_PROFILE_INI == Path("/profile/profile.ini")


def test_verify_wheels_refuses_an_empty_wheel_set(tmp_path, monkeypatch):
    assert run_verify(tmp_path, monkeypatch, wheels=()) == 1


def test_verify_wheels_refuses_an_unpinned_wheel(tmp_path, monkeypatch):
    assert run_verify(tmp_path, monkeypatch, wheels=("unknown-1.0.0-py3-none-any.whl",)) == 1


def run_verify(tmp_path: Path, monkeypatch, wheels) -> int:
    verify = load_module(VERIFY, "esp32_verify_wheels_test")
    wheel_dir = tmp_path / "wheels"
    wheel_dir.mkdir()
    for name in wheels:
        (wheel_dir / name).write_bytes(b"not a wheel\n")
    pin_file = tmp_path / "requirements-ci.txt"
    pin_file.write_text("")
    tool_lock = tmp_path / "linux-arm64.json"
    tool_lock.write_text('{"wheels": []}')
    monkeypatch.setattr(sys, "argv", ["verify_wheels", str(wheel_dir), "--arch", "amd64",
                                      "--pins", str(pin_file), "--tool-lock", str(tool_lock),
                                      "--provenance-out", str(tmp_path / "provenance.json")])
    return verify.main()


def test_arm64_override_fits_the_firmware_lock_line_at_pin_time():
    tool = json.loads(build.TOOL_LOCK.read_text())
    lock = ("8026\t" + "1" * 64 + "\thttps://dl.registry.platformio.org/download/platformio/platform/"
            "espressif32/6.12.0/espressif32-6.12.0.tar.gz\n" + FIRMWARE_TOOLCHAIN_LINE + "\n")
    assert tool["toolchain"]["id"] == 12549
    assert tool["toolchain"]["name"] == "toolchain-xtensa-esp32"
    assert tool["toolchain"]["version"] == "8.4.0+2021r2-patch5"
    assert tool["toolchain"]["sha256"] in pins.apply_toolchain(lock, "arm64", tool["toolchain"])


def test_summary_states_each_not_verified_item_with_its_label():
    profile = build.load_profile("mini")
    record = {"source_commit": "a" * 40, "source_commit_verified": True, "build_arch": "amd64",
              "pio_env": "trace-derived-mini", "manifest_target": "trace-derived-mini",
              "manifest_target_from": "image-marker", "outputs": {}}
    text = "\n".join(build.summary_lines(record, profile))
    assert "psram: not verified: per the datasheet excerpt" in text
    assert "tool pins" not in text


def test_summary_names_trust_on_first_use_on_arm64():
    profile = build.load_profile("tinypico")
    record = {"source_commit": "a" * 40, "source_commit_verified": True, "build_arch": "arm64",
              "pio_env": "tinypico", "manifest_target": "tinypico", "manifest_target_from": "image-marker",
              "outputs": {}}
    assert "trust on first use" in "\n".join(build.summary_lines(record, profile))


def throwaway_keys() -> tuple[str, bytes]:
    """A throwaway P-256 key pair: (public PEM text, private PEM bytes). Needs cryptography."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(serialization.Encoding.PEM,
                                           serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    return public, private


def firmware_source(root: Path, release_pem: str) -> Path:
    """A committed, firmware-shaped repository: the verified path can build it."""
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    commit_files(root, {
        "platformio.ini": "[platformio]\n[env:tinypico]\nplatform = espressif32@6.12.0\nbuild_flags =\n    -Wall\n",
        "include/ota_public_key.h": '#pragma once\ninline constexpr char kOtaPublicKey[] = R"PEM('
                                    + release_pem + ')PEM";\n',
        "include/firmware_version.h": '#define FIRMWARE_VERSION "1.1.0"\n',
        "tools/platformio-ci.lock": "8026\t" + "1" * 64 + "\thttps://dl.registry.platformio.org/download/"
                                    "platformio/platform/espressif32/6.12.0/espressif32-6.12.0.tar.gz\n"
                                    + FIRMWARE_TOOLCHAIN_LINE + "\n",
        "tools/install_toolchain.py": "# installer stand-in\n",
        "tools/esptool-ci.txt": "bitstring==4.3.1 --hash=sha256:" + "a" * 64 + "\n",
        "requirements-ci.txt": "platformio==6.1.18 --hash=sha256:" + "b" * 64 + "\n",
    })
    return root


def build_args(argv: list[str]) -> dict[str, str]:
    return dict(argv[index + 1].split("=", 1) for index, item in enumerate(argv) if item == "--build-arg")


def mounts_of(argv: list[str]) -> list[str]:
    return [argv[index + 1] for index, item in enumerate(argv) if item == "-v"]


class Docker:
    """What the faked Docker layer was asked to do: every argument list, and for each build what its contexts held."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.builds: list[dict] = []


def fake_docker(monkeypatch) -> Docker:
    return faithful_docker(monkeypatch)


def test_git_cannot_read_source_is_refused_with_or_without_the_flag(tmp_path):
    pytest.importorskip("cryptography")
    source = tmp_path / "src"
    source.mkdir()
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    commit_files(source, {".gitignore": "signing.*\n", "a.c": "int a;\n"})
    _, private = throwaway_keys()
    (source / "signing.pem").write_bytes(private)
    (source / ".git" / "HEAD").write_text("garbage\n")
    with pytest.raises(build.BuildError):
        build.resolve_source(source, True)
    with pytest.raises(build.BuildError):
        build.resolve_source(source, False)


def test_test_pair_is_a_test_key_image_from_a_verified_source_with_read_only_mounts(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    release_pem, _ = throwaway_keys()
    test_pem, test_private = throwaway_keys()
    source = firmware_source(tmp_path / "src", release_pem)
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "test-ota-public.pem").write_bytes(test_pem.encode())
    (keys / "test-ota-private.pem").write_bytes(test_private)
    (keys / "KIND").write_text(pins.kind_file(test_pem.encode()))
    os.chmod(keys, 0o700)
    os.chmod(keys / "test-ota-private.pem", 0o600)
    calls = fake_docker(monkeypatch).calls
    out = tmp_path / "out"
    build.run_build_test_pair(source, "tinypico", keys, out, build.Options())
    builds = [argv for argv in calls if "--output" in argv]
    assert len(builds) == 2
    for argv in builds:
        args = build_args(argv)
        assert args["SUBJECT"] == "test-key-image"
        assert args["SOURCE_VERIFIED"] == "false"
        assert args["TEST_KEY_SHA256"] == hashlib.sha256(test_pem.encode()).hexdigest()
        assert args["SUBSTITUTED_HEADERS"] == "include/ota_public_key.h,include/firmware_version.h"
        assert re.fullmatch(r"[0-9a-f]{64}", args["SOURCE_TREE_SHA256"])
        assert args["TOOL_SHA256"] == build.tool_content_sha256()
    pair = [argv for argv in calls if "/tool/pair_check.py" in argv]
    assert len(pair) == 1
    mounts = mounts_of(pair[0])
    assert any(mount.endswith(":/keys:ro") for mount in mounts)
    assert any(mount.endswith(":/images:ro") for mount in mounts)
    assert any(mount.endswith(":/out") for mount in mounts)
    assert not any(mount.endswith(":/keys") for mount in mounts)
    assert (out / "test-1.1.0" / "firmware.bin").is_file()


def test_no_cache_rebuilds_only_the_build_and_out_stages_of_the_pair(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    release_pem, _ = throwaway_keys()
    test_pem, test_private = throwaway_keys()
    source = firmware_source(tmp_path / "src", release_pem)
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "test-ota-public.pem").write_bytes(test_pem.encode())
    (keys / "test-ota-private.pem").write_bytes(test_private)
    (keys / "KIND").write_text(pins.kind_file(test_pem.encode()))
    os.chmod(keys, 0o700)
    os.chmod(keys / "test-ota-private.pem", 0o600)
    calls = fake_docker(monkeypatch).calls
    build.run_build_test_pair(source, "tinypico", keys, tmp_path / "out", build.Options(no_cache=True))
    fetch = [argv for argv in calls if "fetch" in argv and "--target" in argv]
    assert len(fetch) == 1 and "--no-cache" in fetch[0]
    for argv in (argv for argv in calls if "--output" in argv):
        assert "--no-cache" not in argv
        filters = [argv[index + 1] for index, item in enumerate(argv) if item == "--no-cache-filter"]
        assert filters == ["build", "out"]


def record_main(tmp_path, monkeypatch, *, verified="true", commit="c" * 40, tree="", provenance="present",
                source_file=True, image=None, subject="firmware-image"):
    record = load_module(RECORD, "esp32_record_main")
    tmp_path.mkdir(parents=True, exist_ok=True)
    build_dir = tmp_path / "build"
    build_dir.mkdir(exist_ok=True)
    (build_dir / "firmware.bin").write_bytes(image or b"\x7fELF" + MARKER + b"tinypico\0")
    for name in ("firmware.elf", "bootloader.bin", "partitions.bin"):
        (build_dir / name).write_bytes(b"x")
    lock = tmp_path / "lock"
    lock.write_text("8026\t" + "1" * 64 + "\thttps://dl.registry.platformio.org/download/platformio/platform/"
                    "espressif32/6.12.0/espressif32-6.12.0.tar.gz\n")
    source = tmp_path / "image.cpp"
    if source_file:
        source.write_text("nothing here\n")
    prov = tmp_path / "wheel-provenance.json"
    if provenance == "present":
        prov.write_text(json.dumps([{"file": "a.whl", "sha256": "1" * 64, "source": "tool"},
                                    {"file": "b.whl", "sha256": "2" * 64, "source": "firmware"}]))
    out = tmp_path / "build.json"
    argv = ["record_build", "--build-dir", str(build_dir), "--lock", str(lock), "--source-file", str(source),
            "--out", str(out), "--profile", "tinypico", "--env", "tinypico", "--commit", commit,
            "--verified", verified, "--arch", "arm64", "--tool-sha256", "1" * 64,
            "--base-image", "python@sha256:" + "0" * 64, "--subject", subject,
            "--provenance", str(prov), "--profile-json", str(tmp_path / "none.json"),
            "--profile-ini", str(tmp_path / "none.ini"), "--work", str(tmp_path / "work")]
    if tree:
        argv += ["--source-tree-sha256", tree]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "6.1.18")
    code = record.main()
    return code, out


def test_record_writes_the_verified_flag_it_is_given(tmp_path, monkeypatch):
    code, out = record_main(tmp_path, monkeypatch, verified="true")
    assert code == 0
    written = json.loads(out.read_text())
    assert written["source_commit_verified"] is True
    assert written["source_commit"] == "c" * 40
    assert written["source_dirty"] is False
    code, out = record_main(tmp_path / "unverified", monkeypatch, verified="false", tree="3" * 64)
    assert code == 0
    written = json.loads(out.read_text())
    assert written["source_commit_verified"] is False
    assert written["source_dirty"] is True


def test_record_refuses_a_verified_build_without_a_commit(tmp_path, monkeypatch):
    code, out = record_main(tmp_path, monkeypatch, verified="true", commit="")
    assert code == 1 and not out.exists()


def test_record_refuses_an_unverified_build_without_a_tree_hash(tmp_path, monkeypatch):
    code, out = record_main(tmp_path, monkeypatch, verified="false", tree="")
    assert code == 1 and not out.exists()


def test_record_maps_wheel_provenance_to_the_tool_pins(tmp_path, monkeypatch):
    code, out = record_main(tmp_path, monkeypatch)
    assert code == 0
    assert json.loads(out.read_text())["pins_from_tool_lock"] == {"toolchain": "tool-lock", "wheels": ["a.whl"]}


def test_record_refuses_a_missing_wheel_provenance_file(tmp_path, monkeypatch):
    code, out = record_main(tmp_path, monkeypatch, provenance="absent")
    assert code == 1 and not out.exists()


def test_record_treats_a_missing_source_file_as_having_no_literal(tmp_path, monkeypatch):
    code, out = record_main(tmp_path, monkeypatch, source_file=False)
    assert code == 0
    written = json.loads(out.read_text())
    assert written["manifest_target"] == "tinypico"
    assert written["manifest_target_from"] == "image-marker"


def test_pair_target_refuses_records_that_disagree_about_the_origin():
    pytest.importorskip("cryptography")
    pair = load_module(PAIR, "esp32_pair_check_origin")
    records = {"1.1.0": {"manifest_target": "tinypico", "manifest_target_from": "image-marker"},
               "1.1.1": {"manifest_target": "tinypico", "manifest_target_from": "source-literal"}}
    with pytest.raises(pair.PairError, match="disagree"):
        pair.pair_target(records)


def test_image_checks_require_the_target_marker_when_the_origin_is_the_marker():
    pytest.importorskip("cryptography")
    pair = load_module(PAIR, "esp32_pair_check_marker")
    public, _ = throwaway_keys()
    public_bytes = public.encode()
    image = b"\x7fELF" + b"garage-door-opener:firmware-version:1.1.1\0" + public_bytes
    checks = pair.image_checks(image, "1.1.1", public_bytes, "tinypico", True)
    assert checks["1.1.1 target marker names tinypico"] is False
    marked = image + b"garage-door-opener:firmware-target:tinypico\0"
    assert pair.image_checks(marked, "1.1.1", public_bytes, "tinypico", True)[
        "1.1.1 target marker names tinypico"] is True


def test_no_list_names_docker_run_outside_the_isolating_helper():
    tree = build_tree()
    inside = {id(node) for node in ast.walk(function_named(tree, "docker_run_argv"))}
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)) and len(node.elts) >= 2 and id(node) not in inside:
            first, second = node.elts[0], node.elts[1]
            if isinstance(first, ast.Constant) and first.value == "docker" and \
                    isinstance(second, ast.Constant) and second.value == "run":
                raise AssertionError(f"docker run outside docker_run_argv, line {node.lineno}")


def test_derived_summary_warns_that_the_image_signs_a_release_target():
    profile = build.load_profile("mini")
    record = {"source_commit": "a" * 40, "source_commit_verified": True, "build_arch": "arm64",
              "pio_env": "trace-derived-mini", "manifest_target": "tinypico",
              "manifest_target_from": "source-literal", "outputs": {}}
    assert "WARNING: this image signs tinypico, a release target" in "\n".join(build.summary_lines(record, profile))


def test_derived_summary_has_no_warning_for_its_own_target():
    profile = build.load_profile("mini")
    record = {"source_commit": "a" * 40, "source_commit_verified": True, "build_arch": "arm64",
              "pio_env": "trace-derived-mini", "manifest_target": "trace-derived-mini",
              "manifest_target_from": "image-marker", "outputs": {}}
    assert "WARNING" not in "\n".join(build.summary_lines(record, profile))


def test_derived_summary_warns_when_the_target_is_unknown():
    profile = build.load_profile("mini")
    record = {"source_commit": "a" * 40, "source_commit_verified": True, "build_arch": "arm64",
              "pio_env": "trace-derived-mini", "manifest_target": None, "manifest_target_from": "unknown",
              "outputs": {}}
    assert "WARNING" in "\n".join(build.summary_lines(record, profile))


def test_input_paths_are_compared_after_resolving_links(tmp_path):
    keys = tmp_path / "keys"
    keys.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(keys)
    with pytest.raises(build.BuildError, match="inside one another"):
        build.check_input_paths(keys, alias / "out")


def test_a_source_without_the_release_header_is_refused_before_anything_else(tmp_path):
    source = tmp_path / "plain"
    source.mkdir()
    with pytest.raises(build.BuildError, match="include/ota_public_key.h"):
        build.run_build_test_pair(source, "tinypico", tmp_path / "keys", tmp_path / "out", build.Options())


def test_a_public_file_that_is_not_text_is_a_build_error_not_a_traceback(tmp_path):
    pytest.importorskip("cryptography")
    release_pem, _ = throwaway_keys()
    source = firmware_source(tmp_path / "src", release_pem)
    keys = tmp_path / "keys"
    keys.mkdir()
    garbage = b"\xff\xfe not a key\n"
    (keys / "test-ota-public.pem").write_bytes(garbage)
    (keys / "test-ota-private.pem").write_bytes(b"x\n")
    (keys / "KIND").write_text(pins.kind_file(garbage))
    with pytest.raises(build.BuildError):
        build.check_key_dir(keys, source)


def test_a_committed_file_name_with_a_newline_is_refused_by_name(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    commit = commit_files(repo, {"a\nb.c": "int a;\n", "ok.c": "int b;\n"})
    with pytest.raises(build.BuildError, match="newline"):
        build.export_source(repo, tmp_path / "dest", commit)


def test_archive_mismatch_names_the_likely_causes(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    commit = commit_files(repo, {".gitattributes": "version.txt export-subst\n", "version.txt": "$Format:%H$\n"})
    with pytest.raises(build.BuildError, match="attributes, filters or a submodule"):
        build.export_source(repo, tmp_path / "dest", commit)


def test_git_runs_in_the_c_locale(tmp_path, monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen["env"] = kwargs.get("env")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    build.git(tmp_path, "status")
    assert seen["env"] is not None and seen["env"].get("LC_ALL") == "C"


def test_the_fetch_tag_covers_the_dockerfile(tmp_path):
    context = make_build_context(tmp_path)
    (context / "Dockerfile").write_text("FROM x AS fetch\n")
    before = build.fetch_tag(context, "arm64")
    (context / "Dockerfile").write_text("FROM x AS fetch\nRUN true\n")
    assert build.fetch_tag(context, "arm64") != before


def test_a_colon_in_the_key_directory_is_refused(tmp_path):
    key_dir = tmp_path / "a:b" / "keys"
    with pytest.raises(build.BuildError, match="colon"):
        build.check_key_dir(key_dir, tmp_path)


def test_the_tool_content_hash_covers_the_allow_list_and_not_the_readme(tmp_path):
    tool = tmp_path / "tool"
    (tool / "container").mkdir(parents=True)
    (tool / "locks").mkdir()
    (tool / "profiles").mkdir()
    for name, text in [("Dockerfile", "FROM x\n"), ("build.py", "x = 1\n"), ("README.md", "one\n"),
                       ("container/check.py", "y = 1\n"), ("locks/lock.json", "{}\n"),
                       ("profiles/mini.json", "{}\n")]:
        (tool / name).write_text(text)
    first = build.tool_content_sha256(tool)
    (tool / "README.md").write_text("a typo fixed\n")
    (tool / ".DS_Store").write_bytes(b"\0")
    assert build.tool_content_sha256(tool) == first
    (tool / "profiles" / "mini.json").write_text('{"x": 1}\n')
    assert build.tool_content_sha256(tool) != first


def test_a_symlink_in_the_tool_allow_list_is_a_build_error(tmp_path):
    tool = tmp_path / "tool"
    tool.mkdir()
    (tool / "Dockerfile").write_text("FROM x\n")
    (tool / "build.py").symlink_to(tmp_path / "elsewhere.py")
    with pytest.raises(build.BuildError, match="symbolic link"):
        build.tool_content_sha256(tool)


def test_committed_relative_link_inside_the_tree_is_refused_by_the_member_check(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    commit_files(repo, {"real.c": "int a;\n"})
    (repo / "inside.c").symlink_to("real.c")
    subprocess.run(["git", "-C", str(repo), "add", "inside.c"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-q", "-m", "link"], check=True)
    commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                            capture_output=True, text=True, check=True).stdout.strip()
    with pytest.raises(build.BuildError, match="inside.c"):
        build.export_source(repo, tmp_path / "dest", commit)


def test_a_key_directory_that_is_a_symlink_is_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "keys"
    link.symlink_to(real)
    with pytest.raises(build.BuildError, match="symbolic link"):
        build.check_key_dir(link, tmp_path)


def test_the_linux_aarch64_name_is_required_in_the_override():
    tool = json.loads(build.TOOL_LOCK.read_text())
    lock = FIRMWARE_TOOLCHAIN_LINE + "\n"
    with pytest.raises(ValueError, match="linux_aarch64"):
        pins.apply_toolchain(lock, "arm64", {**tool["toolchain"], "url": "https://example.invalid/x-linux_x86_64.tar.gz"})


# --- the pulse fixture (build-fixture) ---

FIXTURE_FILES_TEXT = {
    "platformio.ini": "[platformio]\ndefault_envs = native-rmt\n\n[env]\nplatform = espressif32@6.12.0\n\n"
                    "[env:native-rmt]\nbuild_src_filter = +<*> -<rmt_timer.cpp>\n",
    "src/main.cpp": 'void setup() { std::printf("TRACE_TARGET native-rmt\\n"); }\n',
    "src/rmt_timer.cpp": "// timer stand-in\n",
}
CONTROL_TEXT = {"relay_controller.cpp": "// controller\n", "relay_controller.h": "// header\n",
                "pulse_state.h": "// state\n"}
TRACE_LINE = b"TRACE_TARGET native-rmt\0"  # the compiled form: GCC turns printf("...\\n") into puts()
TRACE_LINE_NEWLINE = b"TRACE_TARGET native-rmt\n"


def trace_repo(root: Path) -> str:
    """This repository's fixture directory, committed; returns the commit."""
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return commit_files(root, {f"firmware/esp32_guest/{name}": text for name, text in FIXTURE_FILES_TEXT.items()})


def firmware_repo(root: Path) -> str:
    """A firmware-shaped repository with the three controller files under src/control/."""
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    files = {f"src/control/{name}": text for name, text in CONTROL_TEXT.items()}
    files["platformio.ini"] = "[platformio]\n"
    files["tools/platformio-ci.lock"] = ("8026\t" + "1" * 64 + "\thttps://dl.registry.platformio.org/download/"
                                         "platformio/platform/espressif32/6.12.0/espressif32-6.12.0.tar.gz\n"
                                         + FIRMWARE_TOOLCHAIN_LINE + "\n")
    files["tools/install_toolchain.py"] = "# firmware installer\n"
    files["tools/esptool-ci.txt"] = "bitstring==4.3.1 --hash=sha256:" + "a" * 64 + "\n"
    files["requirements-ci.txt"] = "platformio==6.1.18 --hash=sha256:" + "b" * 64 + "\n"
    return commit_files(root, files)


def commit_symlink(root: Path, relative: str, target: str) -> str:
    link = root / relative
    link.unlink()
    link.symlink_to(target)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-q", "-m", "link"], check=True)
    return subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()


def firmware_export(root: Path) -> Path:
    """A directory shaped like the firmware's export: src/control/ holds the three controller files."""
    control = root / "src" / "control"
    control.mkdir(parents=True)
    for name, text in CONTROL_TEXT.items():
        (control / name).write_text(text)
    return root


def test_the_fixture_profile_is_a_fixture_and_the_build_command_refuses_it(tmp_path):
    profile = build.load_profile("fixture-native-rmt")
    assert profile["source_config"] == "fixture"
    assert profile["pio_env"] == "native-rmt"
    with pytest.raises(build.BuildError, match="build-fixture"):
        build.run_build(tmp_path / "src", "fixture-native-rmt", tmp_path / "out", build.Options())


def test_the_controller_file_list_is_the_acceptances_list():
    text = (ROOT / "tracecad" / "esp32" / "record.py").read_text(encoding="utf-8")
    listed = re.search(r"CONTROLLER_SOURCES = \((.*?)\)", text).group(1)
    assert build.CONTROLLER_FILES == tuple(re.findall(r'"([^"]+)"', listed))


def test_a_missing_controller_file_is_named(tmp_path):
    firmware = tmp_path / "firmware"
    (firmware / "src" / "control").mkdir(parents=True)
    for name in ("relay_controller.cpp", "relay_controller.h"):
        (firmware / "src" / "control" / name).write_text("x\n")
    with pytest.raises(build.BuildError, match="pulse_state.h"):
        build.copy_controller_sources(firmware, tmp_path / "dest")


def test_a_clean_trace_fixture_is_verified_at_its_commit(tmp_path):
    commit = trace_repo(tmp_path / "trace")
    assert build.resolve_fixture(tmp_path / "trace", False) == (commit, True)


def test_a_dirty_trace_fixture_is_refused_without_the_flag_and_recorded_with_it(tmp_path):
    root = tmp_path / "trace"
    trace_repo(root)
    (root / "firmware" / "esp32_guest" / "src" / "main.cpp").write_text("changed\n")
    with pytest.raises(build.BuildError, match="firmware/esp32_guest"):
        build.resolve_fixture(root, False)
    commit, verified = build.resolve_fixture(root, True)
    assert re.fullmatch(r"[0-9a-f]{40}", commit) and verified is False


def test_the_fixture_files_come_from_the_commit_and_the_controllers_from_the_firmware(tmp_path):
    root = tmp_path / "trace"
    commit = trace_repo(root)
    firmware = firmware_export(tmp_path / "firmware")
    project = tmp_path / "project"
    build.write_fixture_project(project, root, commit, firmware)
    for name, text in FIXTURE_FILES_TEXT.items():
        assert (project / name).read_text() == text
    for name, text in CONTROL_TEXT.items():
        assert (project / "src" / name).read_text() == text


def test_a_committed_fixture_link_is_refused_by_name(tmp_path):
    root = tmp_path / "trace"
    trace_repo(root)
    commit = commit_symlink(root, "firmware/esp32_guest/src/main.cpp", "rmt_timer.cpp")
    with pytest.raises(build.BuildError, match="src/main.cpp"):
        build.write_fixture_project(tmp_path / "project", root, commit, firmware_export(tmp_path / "firmware"))


def test_an_uncommitted_fixture_link_is_refused_by_name(tmp_path):
    root = tmp_path / "trace"
    trace_repo(root)
    main = root / "firmware" / "esp32_guest" / "src" / "main.cpp"
    main.unlink()
    (tmp_path / "elsewhere.cpp").write_text("OUTSIDE\n")
    main.symlink_to(tmp_path / "elsewhere.cpp")
    with pytest.raises(build.BuildError, match="src/main.cpp"):
        build.write_fixture_project(tmp_path / "project", root, None, firmware_export(tmp_path / "firmware"))


def test_write_context_takes_the_pins_from_the_firmware_source(tmp_path):
    firmware = tmp_path / "firmware"
    (firmware / "tools").mkdir(parents=True)
    (firmware / "tools" / "platformio-ci.lock").write_text(FIRMWARE_TOOLCHAIN_LINE + "\n")
    (firmware / "tools" / "install_toolchain.py").write_text("# firmware installer\n")
    (firmware / "tools" / "esptool-ci.txt").write_text("bitstring==4.3.1 --hash=sha256:" + "a" * 64 + "\n")
    (firmware / "requirements-ci.txt").write_text("platformio==6.1.18 --hash=sha256:" + "b" * 64 + "\n")
    project = tmp_path / "project"
    project.mkdir()
    context = tmp_path / "context"
    context.mkdir()
    workspace = build.Workspace(context=context, source_context=project, log=tmp_path / "log")
    build.write_context(workspace, "amd64", build.load_profile("fixture-native-rmt"), firmware)
    assert (context / "pins" / "install_toolchain.py").read_text() == "# firmware installer\n"


def test_build_fixture_refuses_an_output_directory_inside_a_repository(tmp_path, capsys):
    repo = git_repo(tmp_path / "repo", dirty=False)
    code = build.main(["build-fixture", str(tmp_path / "src"), str(repo / "out")])
    assert code == 2
    assert "git repository" in capsys.readouterr().err


def record_fixture_main(tmp_path, monkeypatch, *, trace_lines: int = 1, fixture_commit: str = "d" * 40,
                       extra: bytes = b"", fixture_verified: str = "true"):
    record = load_module(RECORD, "esp32_record_fixture")
    work = tmp_path / "work"
    (work / "src").mkdir(parents=True, exist_ok=True)
    for name, text in FIXTURE_FILES_TEXT.items():
        (work / name).write_text(text)
    for name, text in CONTROL_TEXT.items():
        (work / "src" / name).write_text(text)
    build_dir = tmp_path / "build"
    build_dir.mkdir(exist_ok=True)
    (build_dir / "firmware.bin").write_bytes(b"\x7fELF\0" + TRACE_LINE * trace_lines + extra)
    for name in ("firmware.elf", "bootloader.bin", "partitions.bin"):
        (build_dir / name).write_bytes(b"x")
    lock = tmp_path / "lock"
    lock.write_text("8026\t" + "1" * 64 + "\thttps://dl.registry.platformio.org/download/platformio/platform/"
                    "espressif32/6.12.0/espressif32-6.12.0.tar.gz\n")
    prov = tmp_path / "prov.json"
    prov.write_text("[]")
    out = tmp_path / "build.json"
    argv = ["record_build", "--build-dir", str(build_dir), "--lock", str(lock),
            "--source-file", str(tmp_path / "none.cpp"), "--out", str(out),
            "--profile", "fixture-native-rmt", "--env", "native-rmt", "--commit", "c" * 40, "--verified", "true",
            "--arch", "arm64", "--tool-sha256", "1" * 64, "--base-image", "python@sha256:" + "0" * 64,
            "--subject", "fixture", "--fixture-commit", fixture_commit, "--fixture-verified", fixture_verified,
            "--provenance", str(prov), "--profile-json", str(tmp_path / "none.json"),
            "--profile-ini", str(tmp_path / "none.ini"), "--work", str(work)]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "6.1.18")
    return record.main(), out


def test_record_requires_the_trace_target_line_exactly_once(tmp_path, monkeypatch):
    code, _ = record_fixture_main(tmp_path / "one", monkeypatch, trace_lines=1)
    assert code == 0
    code, out = record_fixture_main(tmp_path / "none", monkeypatch, trace_lines=0)
    assert code == 1 and not out.exists()
    code, out = record_fixture_main(tmp_path / "two", monkeypatch, trace_lines=2)
    assert code == 1 and not out.exists()


def test_the_trace_line_counts_in_either_compiled_form(tmp_path, monkeypatch):
    record = load_module(RECORD, "esp32_record_trace_forms")
    assert record.count_trace_line(b"\x7fELF\0" + TRACE_LINE) == 1
    assert record.count_trace_line(b"\x7fELF\0" + TRACE_LINE_NEWLINE) == 1
    assert record.count_trace_line(b"\x7fELF\0" + TRACE_LINE + TRACE_LINE_NEWLINE) == 2
    assert record.count_trace_line(b"\x7fELF") == 0


def test_the_record_of_a_fixture_names_its_inputs_and_has_no_manifest_target(tmp_path, monkeypatch):
    code, out = record_fixture_main(tmp_path, monkeypatch)
    assert code == 0
    written = json.loads(out.read_text())
    assert written["subject"] == "fixture"
    assert written["fixture_commit"] == "d" * 40
    assert written["fixture_commit_verified"] is True
    assert set(written["fixture_files"]) == set(FIXTURE_FILES_TEXT)
    assert set(written["controller_sources"]) == set(CONTROL_TEXT)
    assert written["manifest_target"] is None
    assert written["manifest_target_from"] == "not-applicable"


def test_the_summary_says_what_a_fixture_image_is_in_one_line():
    profile = build.load_profile("fixture-native-rmt")
    record = {"source_commit": "a" * 40, "source_commit_verified": True, "build_arch": "arm64",
              "pio_env": "native-rmt", "manifest_target": None, "manifest_target_from": "not-applicable",
              "subject": "fixture", "outputs": {}}
    lines = build.summary_lines(record, profile)
    assert lines[1].startswith("This image is a test fixture that links the controller sources")
    assert "not the production firmware" in lines[1]
    assert "WARNING" not in "\n".join(lines)


def test_custom_fixture_summary_does_not_claim_garage_sources():
    profile = {**build.load_profile("fixture-native-rmt"), "name": "fixture-profile-rmt"}
    lines = build.summary_lines({"subject": "fixture", "outputs": {}}, profile)
    assert "acceptance fixture" in lines[1]
    assert "links the controller sources" not in lines[1]


# --- the fix round for build-fixture: result checks, exports, inputs, platform, target text ---

CONTAINER_DIR = TOOL / "container"


def snapshot(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def hash_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def firmware_version_of(named: Path) -> str | None:
    """The version the source's header names, which the fake image carries as its marker."""
    header = named / "include" / "firmware_version.h"
    found = re.search(r'#define FIRMWARE_VERSION "([^"]+)"', header.read_text()) if header.is_file() else None
    return None if found is None else found.group(1)


def fake_image(version: str | None) -> bytes:
    if version is None:
        return b"firmware.bin"
    return b"\x7fELF" + VERSION_MARKER + version.encode() + b"\0"


def container_result(argv: list[str], mutate) -> dict:
    """What the container writes for one build, from its arguments and the two contexts it was given."""
    args = build_args(argv)
    context = Path(argv[-1])
    named = Path(argv[argv.index("--build-context") + 1].split("=", 1)[1])
    dest = Path(argv[argv.index("--output") + 1].split("dest=", 1)[1])
    seen = {"args": args, "context": snapshot(context), "named": snapshot(named)}
    dest.mkdir(parents=True, exist_ok=True)
    fixture = args["SUBJECT"] == "fixture"
    version = None if fixture else firmware_version_of(named)
    for name in pins.ARTIFACTS:
        (dest / name).write_bytes(fake_image(version) if name == "firmware.bin" else name.encode())
    record = {
        "subject": args["SUBJECT"], "profile": args["PROFILE"], "pio_env": args["PIO_ENV"],
        "source_commit": args["SOURCE_COMMIT"] or None,
        "source_commit_verified": args["SOURCE_VERIFIED"] == "true",
        "outputs": {name: {"sha256": hash_of(dest / name), "size": (dest / name).stat().st_size}
                    for name in pins.ARTIFACTS},
        "build_arch": args["BUILD_ARCH"],
        "manifest_target": None if fixture else args["PIO_ENV"],
        "manifest_target_from": "not-applicable" if fixture else "image-marker",
        "firmware_version": version,
        "firmware_version_from": "not-applicable" if fixture else ("image-marker" if version else "unknown"),
        "base_image": args["BASE_IMAGE"], "tool_content_sha256": args["TOOL_SHA256"],
    }
    if args["SOURCE_TREE_SHA256"]:
        record["source_tree_sha256"] = args["SOURCE_TREE_SHA256"]
    if args["TEST_KEY_SHA256"]:
        record["test_key_public_sha256"] = args["TEST_KEY_SHA256"]
    if args["SUBSTITUTED_HEADERS"]:
        record["substituted_headers"] = args["SUBSTITUTED_HEADERS"].split(",")
    if fixture and args["PROFILE"] == "fixture-profile-rmt":
        writer = load_module(RECORD, "profile_container_result")
        record.update(writer.profile_fixture_facts(named, dest, args["FIXTURE_COMMIT"],
                                                   args["FIXTURE_VERIFIED"] == "true"))
    elif fixture:
        record.update(
            fixture_commit=args["FIXTURE_COMMIT"] or None,
            fixture_commit_verified=args["FIXTURE_VERIFIED"] == "true",
            fixture_files={name: hash_of(named / name) for name in pins.FIXTURE_FILES},
            controller_sources={name: hash_of(named / "src" / name) for name in pins.CONTROLLER_FILES},
        )
        (dest / "sources").mkdir()
        for name in pins.CONTROLLER_FILES:
            (dest / "sources" / name).write_bytes((named / "src" / name).read_bytes())
    if mutate is not None:
        mutate(record, dest)
    (dest / "build.json").write_text(json.dumps(record))
    return seen


def faithful_docker(monkeypatch, mutate=None) -> Docker:
    """Replace the Docker layer: each build writes what its container would write, and mutate(record, dest)
    may change what is returned. The tool's own checks then see that result."""
    docker = Docker()

    def run_logged(argv, log):
        docker.calls.append(list(argv))
        if "--output" in argv:
            docker.builds.append(container_result(argv, mutate))
        if "/tool/pair_check.py" in argv:
            out_mount = next(item for item in mounts_of(argv) if item.endswith(":/out"))
            out = Path(out_mount[: -len(":/out")])
            (out / "test-1.1.1.manifest.json").write_text("{}\n")
            (out / "pair-check.json").write_text("{}\n")

    monkeypatch.setattr(build, "run_logged", run_logged)
    monkeypatch.setattr(build, "docker_arch", lambda: "arm64")
    return docker


def fixture_setup(tmp_path, monkeypatch) -> tuple[Path, Path]:
    """This repository with its fixture committed, and a committed firmware source; returns (trace, firmware)."""
    trace = tmp_path / "trace"
    trace_repo(trace)
    monkeypatch.setattr(build, "TRACE_ROOT", trace)
    firmware = tmp_path / "firmware"
    firmware_repo(firmware)
    return trace, firmware


def test_fixture_build_sends_exactly_the_expected_paths_and_the_fixture_bytes(tmp_path, monkeypatch):
    _, firmware = fixture_setup(tmp_path, monkeypatch)
    docker = faithful_docker(monkeypatch)
    build.run_build_fixture(firmware, tmp_path / "out", build.Options())
    (seen,) = docker.builds
    assert set(seen["named"]) == {"platformio.ini", "src/main.cpp", "src/rmt_timer.cpp",
                                  *(f"src/{name}" for name in CONTROL_TEXT)}
    assert set(seen["context"]) == {
        "Dockerfile", "profile/profile.json",
        *(f"container/{path.name}" for path in CONTAINER_DIR.glob("*.py")),
        "pins/platformio-ci.lock", "pins/install_toolchain.py", "pins/requirements-ci.txt",
        "pins/esptool-ci.txt", "pins/requirements-pio.txt", "pins/linux-arm64.json",
    }
    for name, text in FIXTURE_FILES_TEXT.items():
        assert seen["named"][name] == text.encode()


def test_a_committed_fixture_sends_the_commit_bytes_when_the_worktree_is_hidden_changed(tmp_path, monkeypatch):
    trace, firmware = fixture_setup(tmp_path, monkeypatch)
    (trace / "firmware" / "esp32_guest" / "src" / "main.cpp").write_text("hidden change\n")
    subprocess.run(["git", "-C", str(trace), "update-index", "--assume-unchanged",
                    "firmware/esp32_guest/src/main.cpp"], check=True)
    docker = faithful_docker(monkeypatch)
    build.run_build_fixture(firmware, tmp_path / "out", build.Options())
    assert docker.builds[0]["named"]["src/main.cpp"] == FIXTURE_FILES_TEXT["src/main.cpp"].encode()
    assert docker.builds[0]["args"]["FIXTURE_VERIFIED"] == "true"


def test_an_uncommitted_fixture_sends_the_working_copy_and_is_recorded_unverified(tmp_path, monkeypatch):
    trace, firmware = fixture_setup(tmp_path, monkeypatch)
    (trace / "firmware" / "esp32_guest" / "src" / "main.cpp").write_text("changed\n")
    docker = faithful_docker(monkeypatch)
    build.run_build_fixture(firmware, tmp_path / "out", build.Options(allow_uncommitted=True))
    assert docker.builds[0]["named"]["src/main.cpp"] == b"changed\n"
    written = json.loads((tmp_path / "out" / "build.json").read_text())
    assert written["fixture_commit_verified"] is False
    assert written["source_commit_verified"] is True


@pytest.mark.parametrize("firmware_dirty, fixture_dirty", [(False, False), (False, True), (True, False), (True, True)])
def test_each_flag_follows_its_own_repository(tmp_path, monkeypatch, firmware_dirty, fixture_dirty):
    trace, firmware = fixture_setup(tmp_path, monkeypatch)
    if firmware_dirty:
        (firmware / "src" / "control" / "relay_controller.cpp").write_text("dirty\n")
    if fixture_dirty:
        (trace / "firmware" / "esp32_guest" / "src" / "main.cpp").write_text("dirty\n")
    docker = faithful_docker(monkeypatch)
    build.run_build_fixture(firmware, tmp_path / "out", build.Options(allow_uncommitted=True))
    args = docker.builds[0]["args"]
    assert args["SOURCE_VERIFIED"] == ("false" if firmware_dirty else "true")
    assert args["FIXTURE_VERIFIED"] == ("false" if fixture_dirty else "true")


def test_a_change_elsewhere_in_this_repository_leaves_the_fixture_verified(tmp_path, monkeypatch):
    trace, firmware = fixture_setup(tmp_path, monkeypatch)
    commit_files(trace, {"other/a.txt": "one\n"})
    (trace / "other" / "a.txt").write_text("two\n")
    (trace / "other" / "new.txt").write_text("untracked\n")
    docker = faithful_docker(monkeypatch)
    build.run_build_fixture(firmware, tmp_path / "out", build.Options())
    assert docker.builds[0]["args"]["FIXTURE_VERIFIED"] == "true"


@pytest.mark.parametrize("name", ["README.md", "run.py"])
def test_an_uncommitted_file_that_is_not_an_input_does_not_unverify_the_fixture(tmp_path, name):
    root = tmp_path / "trace"
    commit = trace_repo(root)
    (root / "firmware" / "esp32_guest" / name).write_text("uncommitted\n")
    assert build.resolve_fixture(root, False) == (commit, True)


def test_the_fixture_file_list_is_the_content_of_the_fixture_directory():
    directory = build.TRACE_ROOT / build.FIXTURE_DIRECTORY
    sources = [path.relative_to(directory).as_posix() for path in (directory / "src").rglob("*") if path.is_file()]
    assert sorted(build.FIXTURE_FILES) == sorted(["platformio.ini", *sources])


def test_the_repository_root_constant_finds_the_real_fixture():
    assert build.TRACE_ROOT == ROOT
    assert (build.TRACE_ROOT / build.FIXTURE_DIRECTORY / "platformio.ini").is_file()


def test_an_uncommitted_fixture_link_to_an_existing_file_is_refused_without_reading_it(tmp_path):
    root = tmp_path / "trace"
    trace_repo(root)
    outside = tmp_path / "outside.cpp"
    outside.write_text("OUTSIDE\n")
    main = root / "firmware" / "esp32_guest" / "src" / "main.cpp"
    main.unlink()
    main.symlink_to(outside)
    with pytest.raises(build.BuildError, match="src/main.cpp"):
        build.read_working_fixture(root, "src/main.cpp")


def test_an_uncommitted_fixture_reached_through_a_linked_directory_is_refused(tmp_path):
    root = tmp_path / "trace"
    trace_repo(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "main.cpp").write_text("OUTSIDE\n")
    src = root / "firmware" / "esp32_guest" / "src"
    for child in src.iterdir():
        child.unlink()
    src.rmdir()
    src.symlink_to(outside)
    with pytest.raises(build.BuildError, match="src/main.cpp"):
        build.read_working_fixture(root, "src/main.cpp")


def set_key(key, value):
    def mutate(record, dest):
        record[key] = value
    return mutate


def replace_file(relative, data):
    def mutate(record, dest):
        (dest / relative).write_bytes(data)
    return mutate


FIXTURE_RESULT_CHANGES = [
    ("subject", set_key("subject", "firmware-image"), "subject"),
    ("profile", set_key("profile", "tinypico"), "profile"),
    ("pio_env", set_key("pio_env", "tinypico"), "pio_env"),
    ("source commit", set_key("source_commit", "e" * 40), "source_commit"),
    ("source verified flag", set_key("source_commit_verified", False), "source_commit_verified"),
    ("fixture commit", set_key("fixture_commit", "f" * 40), "fixture_commit"),
    ("fixture verified flag", set_key("fixture_commit_verified", False), "fixture_commit_verified"),
    ("output hash in the record", lambda record, dest: record["outputs"]["firmware.bin"].update(sha256="0" * 64),
     "firmware.bin"),
    ("output bytes after the hash", replace_file("firmware.bin", b"other"), "firmware.bin"),
    ("an extra file in sources", lambda record, dest: (dest / "sources" / "extra.cpp").write_text("x"), "sources"),
    ("a missing file in sources", lambda record, dest: (dest / "sources" / "pulse_state.h").unlink(), "sources"),
    ("sources bytes", replace_file("sources/relay_controller.cpp", b"changed"), "relay_controller.cpp"),
    ("controller hash in the record",
     lambda record, dest: record["controller_sources"].update({"pulse_state.h": "0" * 64}), "controller_sources"),
    ("fixture file hash in the record",
     lambda record, dest: record["fixture_files"].update({"src/main.cpp": "0" * 64}), "fixture_files"),
]


@pytest.mark.parametrize("mutate, names", [(mutate, names) for _, mutate, names in FIXTURE_RESULT_CHANGES],
                         ids=[label for label, _, _ in FIXTURE_RESULT_CHANGES])
def test_a_fixture_result_that_differs_from_the_request_is_refused(tmp_path, monkeypatch, mutate, names):
    fixture_setup(tmp_path, monkeypatch)
    faithful_docker(monkeypatch, mutate)
    with pytest.raises(build.BuildError, match=names):
        build.run_build_fixture(tmp_path / "firmware", tmp_path / "out", build.Options())
    assert not (tmp_path / "out" / "firmware.bin").exists()


FIRMWARE_RESULT_CHANGES = [
    ("subject", set_key("subject", "test-key-image"), "subject"),
    ("profile", set_key("profile", "mini"), "profile"),
    ("pio_env", set_key("pio_env", "mini"), "pio_env"),
    ("source commit", set_key("source_commit", "e" * 40), "source_commit"),
    ("verified flag", set_key("source_commit_verified", False), "source_commit_verified"),
    ("output bytes", replace_file("firmware.bin", b"other"), "firmware.bin"),
    ("a sources directory", lambda record, dest: (dest / "sources").mkdir(), "sources"),
]


@pytest.mark.parametrize("mutate, names", [(mutate, names) for _, mutate, names in FIRMWARE_RESULT_CHANGES],
                         ids=[label for label, _, _ in FIRMWARE_RESULT_CHANGES])
def test_a_firmware_result_that_differs_from_the_request_is_refused(tmp_path, monkeypatch, mutate, names):
    firmware = tmp_path / "firmware"
    firmware_repo(firmware)
    faithful_docker(monkeypatch, mutate)
    with pytest.raises(build.BuildError, match=names):
        build.run_build(firmware, "tinypico", tmp_path / "out", build.Options())
    assert not (tmp_path / "out" / "firmware.bin").exists()


def test_the_record_of_a_fixture_build_has_the_hash_values_of_the_committed_files(tmp_path, monkeypatch):
    _, firmware = fixture_setup(tmp_path, monkeypatch)
    faithful_docker(monkeypatch)
    build.run_build_fixture(firmware, tmp_path / "out", build.Options())
    written = json.loads((tmp_path / "out" / "build.json").read_text())
    for name, text in FIXTURE_FILES_TEXT.items():
        assert written["fixture_files"][name] == hashlib.sha256(text.encode()).hexdigest()
    for name, text in CONTROL_TEXT.items():
        assert written["controller_sources"][name] == hashlib.sha256(text.encode()).hexdigest()


def test_a_verified_build_without_its_commit_is_refused_by_the_tool():
    spec = build.BuildSpec(profile="tinypico", pio_env="tinypico", pio_config="", arch="arm64",
                           base_image="python@sha256:" + "0" * 64, commit="", verified=True,
                           subject="firmware-image")
    with pytest.raises(build.BuildError, match="source commit"):
        build.build_arguments(spec)


def test_a_verified_fixture_without_its_commit_is_refused_by_the_tool():
    spec = build.BuildSpec(profile="fixture-native-rmt", pio_env="native-rmt", pio_config="", arch="arm64",
                           base_image="python@sha256:" + "0" * 64, commit="a" * 40, verified=True,
                           subject="fixture", fixture_commit="", fixture_verified=True)
    with pytest.raises(build.BuildError, match="fixture commit"):
        build.build_arguments(spec)


def test_a_fixture_record_without_its_commit_is_refused_by_the_record_writer(tmp_path, monkeypatch):
    code, out = record_fixture_main(tmp_path, monkeypatch, fixture_commit="")
    assert code == 1 and not out.exists()


def test_the_record_refuses_a_fixture_key_that_collides_with_its_own_key():
    record = load_module(RECORD, "esp32_record_collision")
    facts = record.RecordFacts(
        profile="fixture-native-rmt", pio_env="native-rmt", subject="fixture", commit="c" * 40, verified=True,
        base_image="python@sha256:" + "0" * 64, arch="arm64", manifest_target=None,
        manifest_target_from="not-applicable", tool_sha256="1" * 64, pins_from_tool_lock={},
        platformio_core_version="6.1.18", packages=[], outputs={}, fixture={"outputs": {}},
    )
    with pytest.raises(record.RecordError, match="outputs"):
        record.build_record(facts)


def test_a_failed_listing_of_a_committed_fixture_file_names_the_file(tmp_path):
    root = tmp_path / "trace"
    trace_repo(root)
    with pytest.raises(build.BuildError, match="ls-tree failed for firmware/esp32_guest/src/main.cpp"):
        build.read_committed_fixture(root, "0" * 40, "src/main.cpp")


def test_a_failed_blob_read_names_the_file(tmp_path, monkeypatch):
    root = tmp_path / "trace"
    commit = trace_repo(root)

    def listing(*args):
        return subprocess.CompletedProcess(args, 0, stdout="100644 blob " + "0" * 40 +
                                           "\tfirmware/esp32_guest/src/main.cpp\n", stderr="")

    monkeypatch.setattr(build, "git", listing)
    with pytest.raises(build.BuildError, match="cat-file failed for firmware/esp32_guest/src/main.cpp"):
        build.read_committed_fixture(root, commit, "src/main.cpp")


def test_a_tree_entry_that_is_not_a_blob_is_refused_by_name(tmp_path):
    root = tmp_path / "trace"
    trace_repo(root)
    subprocess.run(["git", "-C", str(root), "update-index", "--add", "--cacheinfo",
                    "160000," + "1" * 40 + ",firmware/esp32_guest/src/main.cpp"], check=True)
    # Commit the index as it is: commit_files would run git add -A, which puts the working file's blob back.
    subprocess.run(["git", "-C", str(root), "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                    "commit", "-q", "-m", "gitlink"], check=True)
    commit = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                            check=True).stdout.strip()
    with pytest.raises(build.BuildError, match="src/main.cpp is not a file"):
        build.read_committed_fixture(root, commit, "src/main.cpp")


FIRMWARE_LOCK_6_12 = ("8026\t" + "1" * 64 + "\thttps://dl.registry.platformio.org/download/platformio/platform/"
                      "espressif32/6.12.0/espressif32-6.12.0.tar.gz\n")


def test_the_fixture_platform_must_be_the_one_the_fetch_stage_installs():
    asked = "[env]\nplatform = espressif32@6.13.0\n\n[env:native-rmt]\nbuild_flags = -Wall\n"
    with pytest.raises(build.BuildError, match="6.13.0") as error:
        build.check_platform_pin(asked, FIRMWARE_LOCK_6_12, "native-rmt")
    assert "6.12.0" in str(error.value)
    build.check_platform_pin(asked.replace("6.13.0", "6.12.0"), FIRMWARE_LOCK_6_12, "native-rmt")


def test_a_fixture_without_a_platform_is_refused():
    with pytest.raises(build.BuildError, match="no espressif32 platform"):
        build.check_platform_pin("[env:native-rmt]\nbuild_flags = -Wall\n", FIRMWARE_LOCK_6_12, "native-rmt")


def test_the_real_fixture_platform_matches_the_firmware_pin():
    text = (build.TRACE_ROOT / build.FIXTURE_DIRECTORY / "platformio.ini").read_text(encoding="utf-8")
    build.check_platform_pin(text, FIRMWARE_LOCK_6_12, "native-rmt")


def test_the_allow_uncommitted_help_for_the_fixture_names_both_source_trees(capsys):
    with pytest.raises(SystemExit):
        build.parse_arguments(["build-fixture", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "firmware source" in text and "fixture files" in text


@pytest.mark.parametrize("image, count", [
    (b"TRACE_TARGET native-rmt\0", 1),
    (b"\x7fELF" + b"XTRACE_TARGET native-rmt\0", 0),
    (b"\x7fELF\0" + b"TRACE_TARGET timed-fake-rmt\0", 0),
    (b"\x7fELF\0" + b"TRACE_TARGET native-rmt-x\0", 0),
    (b"\x7fELF\0" + b"TRACE_TARGET native-rmt\r\n", 0),
    (b"\x7fELF\0" + TRACE_LINE + TRACE_LINE, 2),
], ids=["at-the-start", "prefixed", "other-target", "longer-name", "carriage-return", "text-twice"])
def test_the_trace_line_must_start_after_a_non_printable_byte(image, count):
    record = load_module(RECORD, "esp32_record_near_miss")
    assert record.count_trace_line(image) == count


def test_the_record_writes_the_controller_files_it_hashes_into_the_export(tmp_path, monkeypatch):
    code, out = record_fixture_main(tmp_path, monkeypatch)
    assert code == 0
    exported = tmp_path / "work" / "export" / "sources"
    assert sorted(path.name for path in exported.iterdir()) == sorted(CONTROL_TEXT)
    written = json.loads(out.read_text())
    for name, text in CONTROL_TEXT.items():
        assert (exported / name).read_text() == text
        assert hash_of(exported / name) == written["controller_sources"][name]


def test_the_record_hashes_the_fixture_files_it_names(tmp_path, monkeypatch):
    code, out = record_fixture_main(tmp_path, monkeypatch)
    assert code == 0
    written = json.loads(out.read_text())
    for name, text in FIXTURE_FILES_TEXT.items():
        assert written["fixture_files"][name] == hashlib.sha256(text.encode()).hexdigest()


def test_a_firmware_record_still_creates_the_export_directory_the_image_copies(tmp_path, monkeypatch):
    code, _ = record_main(tmp_path, monkeypatch)
    assert code == 0
    export = tmp_path / "work" / "export"
    assert export.is_dir() and not any(export.iterdir())


def test_a_fixture_changed_in_the_working_copy_is_refused_without_the_flag(tmp_path, monkeypatch):
    trace, firmware = fixture_setup(tmp_path, monkeypatch)
    (trace / "firmware" / "esp32_guest" / "src" / "main.cpp").write_text("changed\n")
    docker = faithful_docker(monkeypatch)
    with pytest.raises(build.BuildError, match="uncommitted"):
        build.run_build_fixture(firmware, tmp_path / "out", build.Options())
    assert docker.calls == []


# --- the firmware version in the record (addition A) ---


@pytest.mark.parametrize("image, version, origin", [
    (b"\x7fELF" + VERSION_MARKER + b"1.1.0\0", "1.1.0", "image-marker"),
    (b"\x7fELF" + VERSION_MARKER + b"12.3.45\0", "12.3.45", "image-marker"),
    (b"\x7fELF", None, "unknown"),
    (b"\x7fELF" + VERSION_MARKER + b"1.1.0\0" + VERSION_MARKER + b"1.1.0\0", None, "unknown"),
    (b"\x7fELF" + VERSION_MARKER + b"1.1.0-rc1\0", None, "unknown"),
    (b"\x7fELF" + VERSION_MARKER + b"1.1\0", None, "unknown"),
    (b"\x7fELF" + VERSION_MARKER + b"123456.1.1\0", None, "unknown"),
    (b"\x7fELF" + VERSION_MARKER + b"12345.1.1\0", None, "unknown"),
    (b"\x7fELF" + VERSION_MARKER + b"9999.1.1\0", "9999.1.1", "image-marker"),
], ids=["one-marker", "longer-parts", "no-marker", "two-markers", "suffix", "two-parts", "six-digit-part",
        "five-digit-part", "four-digit-part"])
def test_the_firmware_version_is_read_from_its_one_marker_or_left_null(tmp_path, monkeypatch, image, version,
                                                                      origin):
    code, out = record_main(tmp_path, monkeypatch, image=image + MARKER + b"tinypico\0")
    assert code == 0
    written = json.loads(out.read_text())
    assert written["firmware_version"] == version
    assert written["firmware_version_from"] == origin


def test_a_fixture_record_has_no_firmware_version_even_with_a_marker(tmp_path, monkeypatch):
    code, out = record_fixture_main(tmp_path, monkeypatch, extra=VERSION_MARKER + b"1.1.0\0")
    assert code == 0
    written = json.loads(out.read_text())
    assert written["firmware_version"] is None
    assert written["firmware_version_from"] == "not-applicable"


def test_the_summary_names_the_firmware_version_and_where_it_came_from():
    profile = build.load_profile("tinypico")
    record = {"source_commit": "a" * 40, "source_commit_verified": True, "build_arch": "arm64",
              "pio_env": "tinypico", "manifest_target": "tinypico", "manifest_target_from": "image-marker",
              "firmware_version": "1.1.0", "firmware_version_from": "image-marker", "outputs": {}}
    assert "firmware version: 1.1.0 (from image-marker)" in build.summary_lines(record, profile)


def delete_key(key):
    def mutate(record, dest):
        del record[key]
    return mutate


def set_output_size(name, size):
    def mutate(record, dest):
        record["outputs"][name]["size"] = size
    return mutate


CHECKED_FIELD_CHANGES = [
    ("build arch missing", delete_key("build_arch"), "build_arch"),
    ("base image missing", delete_key("base_image"), "base_image"),
    ("tool hash missing", delete_key("tool_content_sha256"), "tool_content_sha256"),
    ("source commit missing", delete_key("source_commit"), "source_commit"),
    ("firmware size", set_output_size("firmware.bin", 1), "firmware.bin"),
]


@pytest.mark.parametrize("mutate, names", [(mutate, names) for _, mutate, names in CHECKED_FIELD_CHANGES],
                         ids=[label for label, _, _ in CHECKED_FIELD_CHANGES])
def test_a_firmware_result_missing_or_altering_a_checked_field_is_refused(tmp_path, monkeypatch, mutate, names):
    firmware = tmp_path / "firmware"
    firmware_repo(firmware)
    faithful_docker(monkeypatch, mutate)
    with pytest.raises(build.BuildError, match=names):
        build.run_build(firmware, "tinypico", tmp_path / "out", build.Options())
    assert not (tmp_path / "out" / "firmware.bin").exists()


def test_a_plain_directory_builds_unverified_and_its_record_names_no_commit(tmp_path, monkeypatch):
    root = tmp_path / "plain"
    firmware_repo(root)
    shutil.rmtree(root / ".git")
    faithful_docker(monkeypatch)
    build.run_build(root, "tinypico", tmp_path / "out", build.Options(allow_uncommitted=True))
    written = json.loads((tmp_path / "out" / "build.json").read_text())
    assert written["source_commit"] is None and written["source_commit_verified"] is False


def test_a_plain_directory_whose_record_lacks_its_commit_is_refused(tmp_path, monkeypatch):
    root = tmp_path / "plain"
    firmware_repo(root)
    shutil.rmtree(root / ".git")
    faithful_docker(monkeypatch, delete_key("source_commit"))
    with pytest.raises(build.BuildError, match="source_commit"):
        build.run_build(root, "tinypico", tmp_path / "out", build.Options(allow_uncommitted=True))


def test_a_missing_artifact_is_refused_by_name(tmp_path, monkeypatch):
    firmware = tmp_path / "firmware"
    firmware_repo(firmware)

    def drop_elf(record, dest):
        (dest / "firmware.elf").unlink()

    faithful_docker(monkeypatch, drop_elf)
    with pytest.raises(build.BuildError, match="firmware.elf"):
        build.run_build(firmware, "tinypico", tmp_path / "out", build.Options())


def test_a_build_json_that_is_not_json_is_a_build_error(tmp_path):
    result = tmp_path / "result"
    result.mkdir()
    (result / "build.json").write_text("{not json")
    spec = build.BuildSpec(profile="tinypico", pio_env="tinypico", pio_config="", arch="arm64",
                           base_image="python@sha256:" + "0" * 64, commit="c" * 40, verified=True,
                           subject="firmware-image")
    with pytest.raises(build.BuildError, match="build.json"):
        build.check_result(spec, result, None)


def pair_setup(tmp_path):
    release_pem, _ = throwaway_keys()
    test_pem, test_private = throwaway_keys()
    source = firmware_source(tmp_path / "src", release_pem)
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "test-ota-public.pem").write_bytes(test_pem.encode())
    (keys / "test-ota-private.pem").write_bytes(test_private)
    (keys / "KIND").write_text(pins.kind_file(test_pem.encode()))
    os.chmod(keys, 0o700)
    os.chmod(keys / "test-ota-private.pem", 0o600)
    return source, keys


PAIR_FIELD_CHANGES = [
    ("test key hash missing", delete_key("test_key_public_sha256"), "test_key_public_sha256"),
    ("substituted headers missing", delete_key("substituted_headers"), "substituted_headers"),
    ("source tree hash missing", delete_key("source_tree_sha256"), "source_tree_sha256"),
]


@pytest.mark.parametrize("mutate, names", [(mutate, names) for _, mutate, names in PAIR_FIELD_CHANGES],
                         ids=[label for label, _, _ in PAIR_FIELD_CHANGES])
def test_a_test_pair_result_missing_a_checked_field_is_refused(tmp_path, monkeypatch, mutate, names):
    pytest.importorskip("cryptography")
    source, keys = pair_setup(tmp_path)
    faithful_docker(monkeypatch, mutate)
    with pytest.raises(build.BuildError, match=names):
        build.run_build_test_pair(source, "tinypico", keys, tmp_path / "out", build.Options())


@pytest.mark.parametrize("name", list(CONTROL_TEXT))
def test_each_controller_file_in_sources_is_compared_with_the_context(tmp_path, monkeypatch, name):
    _, firmware = fixture_setup(tmp_path, monkeypatch)
    faithful_docker(monkeypatch, replace_file(f"sources/{name}", b"changed"))
    with pytest.raises(build.BuildError, match=name):
        build.run_build_fixture(firmware, tmp_path / "out", build.Options())


def test_a_fixture_build_copies_its_sources_into_the_output_directory(tmp_path, monkeypatch):
    _, firmware = fixture_setup(tmp_path, monkeypatch)
    faithful_docker(monkeypatch)
    build.run_build_fixture(firmware, tmp_path / "out", build.Options())
    for name, text in CONTROL_TEXT.items():
        assert (tmp_path / "out" / "sources" / name).read_text() == text


@pytest.mark.parametrize("sidecar", ["file", "symlink", "dangling"])
def test_legacy_build_refuses_profile_sidecar(tmp_path, monkeypatch, sidecar):
    _, firmware = fixture_setup(tmp_path, monkeypatch)

    def add_sidecar(record, dest):
        path = dest / "acceptance.json"
        if sidecar != "file":
            path.symlink_to(dest / ("firmware.bin" if sidecar == "symlink" else "missing"))
        else:
            path.write_text("{}")

    faithful_docker(monkeypatch, add_sidecar)
    with pytest.raises(build.BuildError):
        build.run_build_fixture(firmware, tmp_path / "out", build.Options())


def test_legacy_fixture_refuses_extra_empty_directory(tmp_path, monkeypatch):
    _, firmware = fixture_setup(tmp_path, monkeypatch)
    faithful_docker(monkeypatch, lambda record, dest: (dest / "sources" / "extra").mkdir())
    with pytest.raises(build.BuildError):
        build.run_build_fixture(firmware, tmp_path / "out", build.Options())


def test_legacy_fixture_refuses_directory_named_as_source(tmp_path, monkeypatch):
    _, firmware = fixture_setup(tmp_path, monkeypatch)

    def replace_source(record, dest):
        path = dest / "sources" / "relay_controller.cpp"
        path.unlink()
        path.mkdir()

    faithful_docker(monkeypatch, replace_source)
    with pytest.raises(build.BuildError, match="regular file"):
        build.run_build_fixture(firmware, tmp_path / "out", build.Options())


def test_legacy_firmware_refuses_dangling_sources_symlink(tmp_path, monkeypatch):
    firmware = tmp_path / "firmware"
    firmware_repo(firmware)
    faithful_docker(monkeypatch, lambda record, dest: (dest / "sources").symlink_to(dest / "missing"))
    with pytest.raises(build.BuildError, match="sources directory"):
        build.run_build(firmware, "tinypico", tmp_path / "out", build.Options())


@pytest.mark.parametrize("command", ["status", "rev-parse HEAD", "rev-parse --show-toplevel"])
def test_git_state_refuses_failed_commands(tmp_path, monkeypatch, command):
    repo = git_repo(tmp_path / "repo", dirty=False)
    original = build.git

    def failing_git(source, *args):
        if (command == "status" and "status" in args
                or command == "rev-parse HEAD" and args == ("rev-parse", "HEAD")
                or command == "rev-parse --show-toplevel" and args == ("rev-parse", "--show-toplevel")):
            return subprocess.CompletedProcess(args, 1, "", "failed")
        return original(source, *args)

    monkeypatch.setattr(build, "git", failing_git)
    with pytest.raises(build.BuildError):
        build.resolve_source(repo, True)


@pytest.mark.parametrize("command", ["status", "rev-parse HEAD"])
def test_fixture_git_state_refuses_failed_commands(tmp_path, monkeypatch, command):
    repo = git_repo(tmp_path / "repo", dirty=False)
    original = build.git

    def failing_git(source, *args):
        if (command == "status" and "status" in args
                or command == "rev-parse HEAD" and args == ("rev-parse", "HEAD")):
            return subprocess.CompletedProcess(args, 1, "", "failed")
        return original(source, *args)

    monkeypatch.setattr(build, "git", failing_git)
    with pytest.raises(build.BuildError):
        build.resolve_fixture(repo, True)


def test_git_state_refuses_empty_work_tree_output(tmp_path, monkeypatch):
    repo = git_repo(tmp_path / "repo", dirty=False)
    original = build.git

    def empty_top(source, *args):
        if args == ("rev-parse", "--show-toplevel"):
            return subprocess.CompletedProcess(args, 0, "", "")
        return original(source, *args)

    monkeypatch.setattr(build, "git", empty_top)
    with pytest.raises(build.BuildError, match="empty source work tree"):
        build.resolve_source(repo, True)


def test_a_fixture_asking_for_another_platform_is_refused_before_docker(tmp_path, monkeypatch):
    trace, firmware = fixture_setup(tmp_path, monkeypatch)
    text = FIXTURE_FILES_TEXT["platformio.ini"].replace("espressif32@6.12.0", "espressif32@6.13.0")
    commit_files(trace, {"firmware/esp32_guest/platformio.ini": text})
    docker = faithful_docker(monkeypatch)
    with pytest.raises(build.BuildError, match="6.13.0"):
        build.run_build_fixture(firmware, tmp_path / "out", build.Options())
    assert docker.calls == []


def test_the_platform_pin_refuses_a_lock_without_exactly_one_espressif32_line():
    ini = "[env]\nplatform = espressif32@6.12.0\n"
    framework = "8070\t" + "2" * 64 + "\thttps://dl.registry.platformio.org/download/platformio/tool/x/1.0/x.tar.gz\n"
    with pytest.raises(build.BuildError, match="exactly one"):
        build.check_platform_pin(ini, framework, "native-rmt")
    with pytest.raises(build.BuildError, match="exactly one"):
        build.check_platform_pin(ini, FIRMWARE_LOCK_6_12 + FIRMWARE_LOCK_6_12, "native-rmt")


def test_the_platform_pin_refuses_a_platform_that_is_not_espressif32():
    with pytest.raises(build.BuildError, match="names no espressif32 platform"):
        build.check_platform_pin("[env]\nplatform = atmelavr@1.0\n", FIRMWARE_LOCK_6_12, "native-rmt")


def test_a_fixture_build_passes_no_platformio_config(tmp_path, monkeypatch):
    _, firmware = fixture_setup(tmp_path, monkeypatch)
    docker = faithful_docker(monkeypatch)
    build.run_build_fixture(firmware, tmp_path / "out", build.Options())
    assert docker.builds[0]["args"]["PIO_CONFIG"] == ""


def test_custom_fixture_project_uses_only_declared_snapshot_files(tmp_path):
    example = Path(__file__).resolve().parents[1] / "firmware/esp32_profile_example"
    project = tmp_path / "project"
    snapshot = build.write_profile_fixture_project(project, example, "acceptance.json")
    assert snapshot.controller_sources == {"src/main.cpp": build.sha256_file(example / "src/main.cpp")}
    assert (project / "src/main.cpp").read_bytes() == (example / "src/main.cpp").read_bytes()
    assert "extra_scripts" not in (project / "platformio.ini").read_text()


@pytest.mark.parametrize("dirty", [False, True])
def test_custom_fixture_command_round_trip(tmp_path, monkeypatch, dirty):
    from tracecad.esp32.record import read_build_record

    example = Path(__file__).resolve().parents[1] / "firmware/esp32_profile_example"
    source = git_repo(tmp_path / "source", dirty=False)
    commit = commit_files(source, {"acceptance.json": (example / "acceptance.json").read_text(),
                                   "src/main.cpp": (example / "src/main.cpp").read_text()})
    if dirty:
        with (source / "src/main.cpp").open("a") as stream:
            stream.write("\n// dirty fixture\n")
    faithful_docker(monkeypatch)
    output = tmp_path / "output"
    args = ["build-fixture", str(source), str(output), "--acceptance-profile", "acceptance.json"]
    if dirty:
        args.append("--allow-uncommitted")
    assert build.main(args) == 0
    record = read_build_record(output, commit)
    assert record.verified is not dirty
    assert record.acceptance_profile is not None
    assert record.validated_sources == {"src/main.cpp": hash_of(source / "src/main.cpp")}


def test_custom_fixture_command_requires_git_head(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    docker = faithful_docker(monkeypatch)
    assert build.main(["build-fixture", str(source), str(tmp_path / "out"),
                       "--allow-uncommitted", "--acceptance-profile", "acceptance.json"]) == 2
    assert not docker.calls


@pytest.mark.parametrize("name", ["../acceptance.json", "/acceptance.json", "a//b", "./acceptance.json"])
def test_custom_fixture_rejects_ambiguous_profile_path(tmp_path, name):
    with pytest.raises(build.BuildError):
        build.write_profile_fixture_project(tmp_path / "project", tmp_path, name)


@pytest.mark.parametrize("part", ["profile", "source", "directory"])
def test_custom_fixture_rejects_symlinked_inputs(tmp_path, part):
    example = Path(__file__).resolve().parents[1] / "firmware/esp32_profile_example"
    source = tmp_path / "source"
    shutil.copytree(example, source)
    if part == "directory":
        shutil.rmtree(source / "src")
        (source / "src").symlink_to(example / "src", target_is_directory=True)
    else:
        name = "acceptance.json" if part == "profile" else "src/main.cpp"
        (source / name).unlink()
        (source / name).symlink_to(example / name)
    with pytest.raises(build.BuildError):
        build.write_profile_fixture_project(tmp_path / "project", source, "acceptance.json")


def test_custom_tool_identity_covers_profile_validator(tmp_path, monkeypatch):
    root = tmp_path / "trace"
    validation = root / "tracecad/esp32"
    validation.mkdir(parents=True)
    (validation / "acceptance_profile.py").write_text("validator v1")
    (validation / "faults.py").write_text("faults v1")
    (validation / "record.py").write_text("record v1")
    monkeypatch.setattr(build, "TRACE_ROOT", root)
    before = build.tool_content_sha256(custom_profile=True)
    (validation / "acceptance_profile.py").write_text("validator v2")
    assert build.tool_content_sha256(custom_profile=True) != before


def test_custom_fixture_container_records_snapshot_bytes(tmp_path):
    example = Path(__file__).resolve().parents[1] / "firmware/esp32_profile_example"
    project = tmp_path / "project"
    snapshot = build.write_profile_fixture_project(project, example, "acceptance.json")
    record = load_module(RECORD, "profile_fixture_record")
    actual = record.profile_fixture_facts(project, tmp_path / "export", "a" * 40, True)
    assert actual["controller_sources"] == snapshot.controller_sources
    assert actual["acceptance_profile"] == {"sha256": snapshot.acceptance_sha256,
                                            "file_sha256": snapshot.acceptance_file_sha256}
    assert (tmp_path / "export/acceptance.json").read_bytes() == (example / "acceptance.json").read_bytes()


def test_custom_fixture_result_is_checked_before_copy(tmp_path):
    example = Path(__file__).resolve().parents[1] / "firmware/esp32_profile_example"
    project = tmp_path / "project"
    snapshot = build.write_profile_fixture_project(project, example, "acceptance.json")
    record_module = load_module(RECORD, "profile_fixture_result_record")
    result = tmp_path / "result"
    result.mkdir()
    facts = record_module.profile_fixture_facts(project, result, "a" * 40, True)
    spec = build.BuildSpec(profile="fixture-profile-rmt", pio_env="native-rmt", pio_config="", arch="arm64",
                           base_image="base", commit="a" * 40, verified=True, subject="fixture",
                           fixture_commit="a" * 40, fixture_verified=True)
    for name in pins.ARTIFACTS:
        (result / name).write_bytes(name.encode())
    data = {**build.expected_record(spec, snapshot), **facts,
            "outputs": {name: {"sha256": build.sha256_file(result / name), "size": (result / name).stat().st_size}
                        for name in pins.ARTIFACTS}}
    (result / "build.json").write_text(json.dumps(data))
    build.check_result(spec, result, snapshot)
    (result / "acceptance.json").write_bytes((result / "acceptance.json").read_bytes() + b" ")
    with pytest.raises(build.BuildError, match="acceptance profile"):
        build.check_result(spec, result, snapshot)
    with pytest.raises(build.BuildError, match="acceptance profile"):
        build.copy_outputs(result, tmp_path / "copy", snapshot)
    (result / "acceptance.json").write_bytes((example / "acceptance.json").read_bytes())
    (result / "acceptance.json").unlink()
    (result / "acceptance.json").symlink_to(example / "acceptance.json")
    with pytest.raises(build.BuildError, match="acceptance profile"):
        build.copy_outputs(result, tmp_path / "copy", snapshot)
    (result / "acceptance.json").unlink()
    (result / "acceptance.json").write_bytes((example / "acceptance.json").read_bytes())
    (result / "firmware.bin").unlink()
    (result / "firmware.bin").symlink_to(example / "src/main.cpp")
    with pytest.raises(build.BuildError, match="firmware.bin"):
        build.check_result(spec, result, snapshot)


@pytest.mark.parametrize("extra", ["empty-directory", "symlink"])
def test_custom_fixture_output_rejects_extra_entries(tmp_path, extra):
    from tracecad.esp32.acceptance_profile import parse_profile
    from tracecad.esp32.record import _check_profile_sources

    example = Path(__file__).resolve().parents[1] / "firmware/esp32_profile_example"
    project = tmp_path / "project"
    snapshot = build.write_profile_fixture_project(project, example, "acceptance.json")
    sources = tmp_path / "sources"
    shutil.copytree(project / "src", sources / "src")
    if extra == "empty-directory":
        (sources / "extra").mkdir()
    else:
        (sources / "extra").symlink_to(example / "src", target_is_directory=True)
    with pytest.raises(ValueError):
        _check_profile_sources(snapshot.controller_sources, parse_profile((project / "acceptance.json").read_bytes()),
                               sources)


def test_the_fixture_summary_states_its_commit_its_verified_state_and_the_firmware_commit():
    profile = build.load_profile("fixture-native-rmt")
    record = {"source_commit": "a" * 40, "source_commit_verified": True, "fixture_commit": "b" * 40,
              "fixture_commit_verified": False, "outputs": {}}
    lines = build.summary_lines(record, profile)
    assert f"source: firmware commit {'a' * 40}, verified" in lines
    assert f"fixture: commit {'b' * 40}, NOT verified" in lines
    record["fixture_commit_verified"] = True
    assert f"fixture: commit {'b' * 40}, verified" in build.summary_lines(record, profile)


def test_the_summary_says_unknown_when_the_record_has_no_version():
    profile = build.load_profile("tinypico")
    record = {"source_commit": "a" * 40, "source_commit_verified": True, "build_arch": "arm64",
              "pio_env": "tinypico", "manifest_target": "tinypico", "manifest_target_from": "image-marker",
              "firmware_version": None, "firmware_version_from": "unknown", "outputs": {}}
    assert "firmware version: unknown (from unknown)" in build.summary_lines(record, profile)


def test_the_fixture_needs_the_trace_repository_to_be_a_work_tree(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(build.BuildError, match="not a git work tree"):
        build.resolve_fixture(plain, False)


def test_an_unterminated_version_marker_gives_no_version():
    record = load_module(RECORD, "esp32_record_unterminated")
    assert record.firmware_version(b"\x7fELF" + VERSION_MARKER + b"1.1.0") is None


@pytest.mark.parametrize(("version", "expected"), [
    ("01.2.3", None), ("1.02.3", None), ("1.2.03", None), ("00.0.0", None),
    ("0.0.0", "0.0.0"), ("1.1.0", "1.1.0"), ("9999.9999.9999", "9999.9999.9999"),
])
def test_firmware_version_requires_canonical_parts(version, expected):
    record = load_module(RECORD, "esp32_record_canonical")
    assert record.firmware_version(VERSION_MARKER + version.encode() + b"\0") == expected


@pytest.mark.parametrize(("version", "expected", "origin"), [
    ("01.2.3", None, "unknown"), ("1.2.3", "1.2.3", "image-marker"),
])
def test_produced_version_record_is_accepted_by_reader(tmp_path, monkeypatch, version, expected, origin):
    from tracecad.esp32.record import read_build_record

    image = MARKER + b"tinypico\0" + VERSION_MARKER + version.encode() + b"\0"
    code, out = record_main(tmp_path, monkeypatch, image=image)
    assert code == 0
    written = json.loads(out.read_text())
    shutil.copyfile(out, tmp_path / "build" / "build.json")
    result = read_build_record(tmp_path / "build", "c" * 40)
    assert result is not None
    assert result.firmware_version == expected
    assert written["firmware_version"] == expected
    assert written["firmware_version_from"] == origin


def test_producer_and_reader_version_patterns_match():
    from tracecad.esp32.record import VERSION_PATTERN

    record = load_module(RECORD, "esp32_record_pattern")
    assert record.VERSION_TEXT.pattern == VERSION_PATTERN


def test_a_changed_firmware_source_sends_its_working_copy_and_hashes_it(tmp_path, monkeypatch):
    _, firmware = fixture_setup(tmp_path, monkeypatch)
    controller = firmware / "src" / "control" / "relay_controller.cpp"
    controller.write_text("dirty one\n")
    docker = faithful_docker(monkeypatch)
    build.run_build_fixture(firmware, tmp_path / "first", build.Options(allow_uncommitted=True))
    assert docker.builds[0]["named"]["src/relay_controller.cpp"] == b"dirty one\n"
    controller.write_text("dirty two\n")
    docker = faithful_docker(monkeypatch)
    build.run_build_fixture(firmware, tmp_path / "second", build.Options(allow_uncommitted=True))
    assert docker.builds[0]["named"]["src/relay_controller.cpp"] == b"dirty two\n"
    assert docker.builds[0]["args"]["SOURCE_TREE_SHA256"] != ""


def test_a_fixture_record_says_when_the_fixture_is_not_verified(tmp_path, monkeypatch):
    code, out = record_fixture_main(tmp_path, monkeypatch, fixture_verified="false")
    assert code == 0
    assert json.loads(out.read_text())["fixture_commit_verified"] is False


def test_an_uncommitted_fixture_file_that_is_missing_is_named(tmp_path):
    root = tmp_path / "trace"
    trace_repo(root)
    (root / "firmware" / "esp32_guest" / "src" / "main.cpp").unlink()
    with pytest.raises(build.BuildError, match="src/main.cpp is missing"):
        build.read_working_fixture(root, "src/main.cpp")


def test_a_link_in_the_trace_fixture_names_the_trace_repository(tmp_path):
    root = tmp_path / "trace"
    trace_repo(root)
    main = root / "firmware" / "esp32_guest" / "src" / "main.cpp"
    main.unlink()
    main.symlink_to(tmp_path / "elsewhere.cpp")
    with pytest.raises(build.BuildError, match="the Trace repository holds a symbolic link"):
        build.read_working_fixture(root, "src/main.cpp")


def test_a_test_build_that_names_another_version_than_requested_is_refused(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    release_pem, _ = throwaway_keys()
    test_pem, test_private = throwaway_keys()
    source = firmware_source(tmp_path / "src", release_pem)
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "test-ota-public.pem").write_bytes(test_pem.encode())
    (keys / "test-ota-private.pem").write_bytes(test_private)
    (keys / "KIND").write_text(pins.kind_file(test_pem.encode()))
    os.chmod(keys, 0o700)
    os.chmod(keys / "test-ota-private.pem", 0o600)
    faithful_docker(monkeypatch, set_key("firmware_version", "9.9.9"))
    with pytest.raises(build.BuildError, match="firmware_version"):
        build.run_build_test_pair(source, "tinypico", keys, tmp_path / "out", build.Options())
    assert not (tmp_path / "out" / "test-1.1.0").exists()


# --- the subject word follows the profile's kind: profile-image for a derived profile ---


def derived_firmware_repo(root: Path) -> Path:
    """A firmware repository whose platformio.ini has the environment a derived profile copies."""
    firmware_repo(root)
    commit_files(root, {"platformio.ini": "[platformio]\n[env:tinypico]\nbuild_flags = -Wall\n"})
    return root


@pytest.mark.parametrize("profile_name, test_key, word", [
    ("tinypico", False, "firmware-image"),
    ("mini", False, "profile-image"),
    ("fixture-native-rmt", False, "fixture"),
    ("mini", True, "test-key-image"),
    ("tinypico", True, "test-key-image"),
], ids=["repository", "derived", "fixture", "test-key-of-derived", "test-key-of-repository"])
def test_the_subject_word_follows_the_profile_kind_and_a_test_key(profile_name, test_key, word):
    assert build.subject_word(build.load_profile(profile_name), test_key=test_key) == word


def test_a_derived_profile_build_names_its_image_profile_image(tmp_path, monkeypatch):
    firmware = derived_firmware_repo(tmp_path / "firmware")
    docker = faithful_docker(monkeypatch)
    build.run_build(firmware, "mini", tmp_path / "out", build.Options())
    assert docker.builds[0]["args"]["SUBJECT"] == "profile-image"
    assert json.loads((tmp_path / "out" / "build.json").read_text())["subject"] == "profile-image"


def test_a_repository_profile_build_names_its_image_firmware_image(tmp_path, monkeypatch):
    firmware = tmp_path / "firmware"
    firmware_repo(firmware)
    docker = faithful_docker(monkeypatch)
    build.run_build(firmware, "tinypico", tmp_path / "out", build.Options())
    assert docker.builds[0]["args"]["SUBJECT"] == "firmware-image"


def test_a_derived_build_whose_record_names_another_word_is_refused(tmp_path, monkeypatch):
    firmware = derived_firmware_repo(tmp_path / "firmware")
    faithful_docker(monkeypatch, set_key("subject", "firmware-image"))
    with pytest.raises(build.BuildError, match="subject"):
        build.run_build(firmware, "mini", tmp_path / "out", build.Options())
    assert not (tmp_path / "out" / "firmware.bin").exists()


def test_the_record_writer_accepts_the_profile_image_word(tmp_path, monkeypatch):
    code, out = record_main(tmp_path, monkeypatch, subject="profile-image")
    assert code == 0
    assert json.loads(out.read_text())["subject"] == "profile-image"


# --- the test-key pair takes its profile ---


def test_the_tinypico_test_pair_builds_as_it_did_before_the_profile_argument(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    source, keys = pair_setup(tmp_path)
    docker = faithful_docker(monkeypatch)
    build.run_build_test_pair(source, "tinypico", keys, tmp_path / "out", build.Options())
    assert len(docker.builds) == 2
    for seen, version in zip(docker.builds, ("1.1.0", "1.1.1")):
        args = seen["args"]
        assert (args["PROFILE"], args["PIO_ENV"], args["PIO_CONFIG"]) == ("tinypico", "tinypico", "")
        assert args["SUBJECT"] == "test-key-image"
        assert (args["SOURCE_VERIFIED"], args["FIXTURE_COMMIT"], args["FIXTURE_VERIFIED"]) == ("false", "", "false")
        assert args["SUBSTITUTED_HEADERS"] == "include/ota_public_key.h,include/firmware_version.h"
        assert args["BUILD_ARCH"] == "arm64"
        record = json.loads((tmp_path / "out" / f"test-{version}" / "build.json").read_text())
        assert (record["profile"], record["pio_env"], record["subject"]) == ("tinypico", "tinypico", "test-key-image")
        assert record["manifest_target"] == "tinypico"
        assert record["firmware_version"] == version


def test_a_derived_profile_test_pair_carries_its_profile_environment_and_subject(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    source, keys = pair_setup(tmp_path)
    docker = faithful_docker(monkeypatch)
    build.run_build_test_pair(source, "mini", keys, tmp_path / "out", build.Options())
    assert len(docker.builds) == 2
    for seen in docker.builds:
        args = seen["args"]
        assert (args["PROFILE"], args["PIO_ENV"]) == ("mini", "trace-derived-mini")
        assert args["PIO_CONFIG"] == "/profile/profile.ini"
        assert args["SUBJECT"] == "test-key-image"
        assert "profile/profile.ini" in seen["context"]
    record = json.loads((tmp_path / "out" / "test-1.1.0" / "build.json").read_text())
    assert (record["profile"], record["pio_env"], record["subject"]) == ("mini", "trace-derived-mini", "test-key-image")


def test_the_fixture_profile_has_no_test_pair_and_is_refused_before_docker(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    source, keys = pair_setup(tmp_path)
    docker = faithful_docker(monkeypatch)
    with pytest.raises(build.BuildError, match="a fixture has no update to sign"):
        build.run_build_test_pair(source, "fixture-native-rmt", keys, tmp_path / "out", build.Options())
    assert docker.calls == []


def test_the_pair_command_takes_its_profile_and_refuses_a_call_without_one():
    assert build.parse_arguments(["build-test-pair", "src", "tinypico", "keys", "out"]).profile == "tinypico"
    with pytest.raises(SystemExit):
        build.parse_arguments(["build-test-pair", "src", "keys", "out"])


def test_a_profile_kind_the_table_does_not_know_is_refused_before_any_build(tmp_path, monkeypatch):
    firmware = derived_firmware_repo(tmp_path / "firmware")
    docker = faithful_docker(monkeypatch)
    monkeypatch.delitem(build.SUBJECT_BY_SOURCE_CONFIG, "derived")
    with pytest.raises(build.BuildError, match="no subject word"):
        build.run_build(firmware, "mini", tmp_path / "out", build.Options())
    assert docker.calls == []


def test_a_test_pair_of_a_kind_the_table_does_not_know_is_refused_before_any_build(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    source, keys = pair_setup(tmp_path)
    docker = faithful_docker(monkeypatch)
    monkeypatch.delitem(build.SUBJECT_BY_SOURCE_CONFIG, "derived")
    with pytest.raises(build.BuildError, match="no subject word"):
        build.run_build_test_pair(source, "mini", keys, tmp_path / "out", build.Options())
    assert docker.calls == []


def test_the_four_subject_words_are_defined_once_in_the_container_pins():
    assert set(pins.SUBJECTS) == {"firmware-image", "profile-image", "test-key-image", "fixture"}
    assert set(build.SUBJECT_BY_SOURCE_CONFIG.values()) | {build.TEST_KEY_SUBJECT} == set(pins.SUBJECTS)


@pytest.mark.parametrize("subject", ["firmware-image", "profile-image", "test-key-image"])
def test_the_record_writer_accepts_every_word_the_tool_names(tmp_path, monkeypatch, subject):
    code, out = record_main(tmp_path, monkeypatch, subject=subject)
    assert code == 0
    assert json.loads(out.read_text())["subject"] == subject


def test_the_summary_names_the_subject_on_its_first_line():
    tinypico = build.load_profile("tinypico")
    firmware = {"source_commit": "a" * 40, "source_commit_verified": True, "build_arch": "arm64",
                "pio_env": "tinypico", "manifest_target": "tinypico", "manifest_target_from": "image-marker",
                "firmware_version": "1.1.0", "firmware_version_from": "image-marker", "subject": "firmware-image",
                "outputs": {}}
    assert build.summary_lines(firmware, tinypico)[0] == "subject: firmware-image"
    fixture = {"source_commit": "a" * 40, "source_commit_verified": True, "fixture_commit": "b" * 40,
               "fixture_commit_verified": True, "subject": "fixture", "outputs": {}}
    assert build.summary_lines(fixture, build.load_profile("fixture-native-rmt"))[0] == "subject: fixture"


def test_the_pair_prints_a_derived_profiles_summary_with_its_profile_and_subject(tmp_path, monkeypatch, capsys):
    pytest.importorskip("cryptography")
    source, keys = pair_setup(tmp_path)
    faithful_docker(monkeypatch)
    build.run_build_test_pair(source, "mini", keys, tmp_path / "out", build.Options())
    printed = capsys.readouterr().out
    assert printed.count("subject: test-key-image") == 2
    assert printed.count("profile: mini (environment trace-derived-mini)") == 2
    assert "profile: tinypico" not in printed


def test_a_build_spec_needs_its_subject():
    with pytest.raises(TypeError):
        build.BuildSpec(profile="mini", pio_env="trace-derived-mini", pio_config="/profile/profile.ini",
                        arch="arm64", base_image="python@sha256:" + "0" * 64, commit="c" * 40, verified=True)
