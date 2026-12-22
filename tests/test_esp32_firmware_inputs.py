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
    assert names == ["mini", "tinypico"]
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
            "build-test-pair", str(repo), str(repo / "keys"), str(Path(temporary) / "out"),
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
        result = run_build(
            "build-test-pair", str(source), str(keys), str(Path(temporary) / "out"),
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
    assert pins.check_wheel("bitarray-3.13.0-py3-none-any.whl", "a" * 64, firmware, "amd64", tool) is None
    assert pins.check_wheel("cffi-2.1.1-cp312-cp312-manylinux_aarch64.whl", "c" * 64, firmware, "arm64", tool) is None
    assert pins.check_wheel("cffi-2.1.1-cp312-cp312-manylinux_aarch64.whl", "c" * 64, firmware, "amd64", tool)
    assert pins.check_wheel("bitarray-3.13.0-py3-none-any.whl", "f" * 64, firmware, "arm64", tool)
    assert pins.check_wheel("unknown-1.0.0-py3-none-any.whl", "a" * 64, firmware, "arm64", tool)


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
        with pytest.raises(build.BuildError, match="release"):
            build.check_key_dir(keys, source)


def test_kind_without_a_digest_is_refused():
    with tempfile.TemporaryDirectory() as temporary:
        keys = Path(temporary) / "keys"
        keys.mkdir()
        (keys / "test-ota-private.pem").write_text("x\n")
        (keys / "test-ota-public.pem").write_text("y\n")
        (keys / "KIND").write_text("synthetic-test-key\n")
        with pytest.raises(build.BuildError, match="synthetic test key"):
            build.check_key_dir(keys, Path(temporary))


def test_kind_with_a_wrong_digest_is_refused():
    with tempfile.TemporaryDirectory() as temporary:
        keys = Path(temporary) / "keys"
        keys.mkdir()
        (keys / "test-ota-private.pem").write_text("x\n")
        (keys / "test-ota-public.pem").write_text("y\n")
        (keys / "KIND").write_text("synthetic-test-key\npublic-sha256: " + "0" * 64 + "\n")
        with pytest.raises(build.BuildError, match="synthetic test key"):
            build.check_key_dir(keys, Path(temporary))


def test_kind_with_the_right_digest_is_accepted():
    with tempfile.TemporaryDirectory() as temporary:
        keys = Path(temporary) / "keys"
        keys.mkdir()
        public = b"public key stand-in\n"
        (keys / "test-ota-private.pem").write_text("x\n")
        (keys / "test-ota-public.pem").write_bytes(public)
        (keys / "KIND").write_text(pins.kind_file(public))
        assert build.check_key_dir(keys, Path(temporary)) is build.KeyDir.EXISTING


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
        keys.mkdir()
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
                           base_image=build.base_image(), commit=None, verified=False)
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
    build.build_fetch_image(build.Workspace(context=context, firmware=context, log=context / "log"), arch)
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
    workspace = build.Workspace(context=context, firmware=firmware, log=tmp_path / "log")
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
                           base_image="", commit=None, verified=False)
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


def fake_docker(monkeypatch) -> list[list[str]]:
    """Replace the Docker layer: record every argument list and write what the builds would write."""
    calls: list[list[str]] = []

    def run_logged(argv, log):
        calls.append(list(argv))
        if "--output" in argv:
            dest = Path(argv[argv.index("--output") + 1].split("dest=", 1)[1])
            dest.mkdir(parents=True, exist_ok=True)
            for name in pins.ARTIFACTS:
                (dest / name).write_bytes(name.encode())
            record = {"outputs": {}, "source_commit": "", "source_commit_verified": False, "source_dirty": True,
                      "build_arch": "arm64", "pio_env": "tinypico", "manifest_target": "tinypico",
                      "manifest_target_from": "image-marker"}
            (dest / "build.json").write_text(json.dumps(record))
        if "/tool/pair_check.py" in argv:
            out_mount = next(item for item in mounts_of(argv) if item.endswith(":/out"))
            out = Path(out_mount[: -len(":/out")])
            (out / "test-1.1.1.manifest.json").write_text("{}\n")
            (out / "pair-check.json").write_text("{}\n")

    monkeypatch.setattr(build, "run_logged", run_logged)
    monkeypatch.setattr(build, "docker_arch", lambda: "arm64")
    return calls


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
    calls = fake_docker(monkeypatch)
    out = tmp_path / "out"
    build.run_build_test_pair(source, keys, out, build.Options())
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
    calls = fake_docker(monkeypatch)
    build.run_build_test_pair(source, keys, tmp_path / "out", build.Options(no_cache=True))
    fetch = [argv for argv in calls if "fetch" in argv and "--target" in argv]
    assert len(fetch) == 1 and "--no-cache" in fetch[0]
    for argv in (argv for argv in calls if "--output" in argv):
        assert "--no-cache" not in argv
        filters = [argv[index + 1] for index, item in enumerate(argv) if item == "--no-cache-filter"]
        assert filters == ["build", "out"]


def record_main(tmp_path, monkeypatch, *, verified="true", commit="c" * 40, tree="", provenance="present",
                source_file=True):
    record = load_module(RECORD, "esp32_record_main")
    tmp_path.mkdir(parents=True, exist_ok=True)
    build_dir = tmp_path / "build"
    build_dir.mkdir(exist_ok=True)
    (build_dir / "firmware.bin").write_bytes(b"\x7fELF" + MARKER + b"tinypico\0")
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
            "--base-image", "python@sha256:" + "0" * 64, "--subject", "firmware-image",
            "--provenance", str(prov), "--profile-json", str(tmp_path / "none.json"),
            "--profile-ini", str(tmp_path / "none.ini")]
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
        build.run_build_test_pair(source, tmp_path / "keys", tmp_path / "out", build.Options())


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
