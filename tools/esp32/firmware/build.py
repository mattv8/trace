"""Build firmware images for the garage-door-opener repository, in Docker.

  build.py build <source-dir> <profile> <out-dir> [--allow-uncommitted] [--no-cache]
  build.py build-test-pair <source-dir> <profile> <key-dir> <out-dir> [--allow-uncommitted] [--no-cache]
  build.py build-fixture <source-dir> <out-dir> [--allow-uncommitted] [--no-cache]

The source directory is copied and never built in place. The output and key
directories must lie outside every git repository. A source with uncommitted
changes is refused unless --allow-uncommitted is given; then build.json says
source_commit_verified is false. --no-cache rebuilds the fetch stage once and the
build and out stages of the same run, without the Docker cache. See README.md.
"""

from __future__ import annotations

import argparse
import base64
import configparser
import enum
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from itertools import zip_longest
from pathlib import Path

sys.dont_write_bytecode = True
TOOL_DIR = Path(__file__).resolve().parent
CONTAINER_DIR = TOOL_DIR / "container"
sys.path.insert(0, str(CONTAINER_DIR))

import pins

DOCKERFILE = TOOL_DIR / "Dockerfile"
PROFILE_DIR = TOOL_DIR / "profiles"
TOOL_LOCK = TOOL_DIR / "locks" / "linux-arm64.json"
OUTPUT_FILES = pins.OUTPUT_FILES
PROFILE_NAME = re.compile(r"[a-z][a-z0-9-]*")
PROFILE_KEYS = frozenset({
    "name", "description", "pio_env", "source_config", "base_env", "board",
    "flash_mode", "flash_frequency_hz", "psram", "verification",
})
DERIVED_KEYS = ("base_env", "board", "flash_mode", "flash_frequency_hz", "psram")
PROFILE_SET_OPTIONS = ("board", "board_build.flash_mode", "board_build.f_flash")
CACHE_NAMES = frozenset({"__pycache__"})
FETCH_INPUTS = ("Dockerfile", "pins", "container")
TOOL_HASH_FILES = ("Dockerfile", "build.py")
TOOL_HASH_DIRECTORIES = (("container", "*.py"), ("locks", "*"), ("profiles", "*.json"))
GIT_ENV = {**os.environ, "LC_ALL": "C"}
ARCHES = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64", "amd64": "amd64"}
TEST_VERSIONS = ("1.1.0", "1.1.1")
KEY_HEADER = "include/ota_public_key.h"
VERSION_HEADER = "include/firmware_version.h"
KEY_BLOCK = re.compile(r'R"PEM\(.*?\)PEM"', re.DOTALL)
VERSION_LITERAL = re.compile(r'(#define\s+FIRMWARE_VERSION\s+")[0-9.]+(")')
BASE_IMAGE_PATTERN = re.compile(r"(?m)^FROM (\S+@sha256:[0-9a-f]{64}) AS fetch$")
PRIVATE_KEY_NAME = "test-ota-private.pem"
KEY_FILES = frozenset({"KIND", PRIVATE_KEY_NAME, "test-ota-public.pem"})
EXCLUDED_NAMES = frozenset({".git", ".pio", ".sessions", "__pycache__"})
BARE_MARKERS = ("HEAD", "objects", "refs")
PUBLIC_BLOCK = re.compile(r"-----BEGIN PUBLIC KEY-----\s*(.*?)\s*-----END PUBLIC KEY-----", re.DOTALL)
OUTPUT_DIRECTORY = "output directory"
FIXTURE_PROFILE = "fixture-native-rmt"
FIXTURE_DIRECTORY = "firmware/esp32_guest"
FIXTURE_FILES = pins.FIXTURE_FILES
CONTROLLER_DIRECTORY = "src/control"
CONTROLLER_FILES = pins.CONTROLLER_FILES
PLATFORM_IN_LOCK = re.compile(r"platform/espressif32/([^/\s]+)/")
TRACE_ROOT = TOOL_DIR.parents[2]
FIXTURE_NOTE = ("This image is a test fixture that links the controller sources into a small application; "
                "it is not the production firmware")
KEY_DIRECTORY = "key directory"


class BuildError(Exception):
    """A refusal or a failed step. The message is for the person running the tool."""


class KeyDir(enum.Enum):
    CREATE = "create"
    EXISTING = "existing"


@dataclass(frozen=True)
class Workspace:
    """context is the build context; source_context is the named context "firmware": the firmware
    source's export, or a fixture build's project."""
    context: Path
    source_context: Path
    log: Path
    no_cache: bool = False


@dataclass(frozen=True)
class BuildSpec:
    profile: str
    pio_env: str
    pio_config: str
    arch: str
    base_image: str
    commit: str | None
    verified: bool
    subject: str
    test_key_sha256: str = ""
    substituted: tuple[str, ...] = field(default=())
    source_tree_sha256: str = ""
    fixture_commit: str = ""
    fixture_verified: bool = False
    expected_version: str = ""
    production_profile_sha256: str = ""
    production_pins_sha256: str = ""

    @property
    def custom_profile(self) -> bool:
        return self.profile == "fixture-profile-rmt"


@dataclass(frozen=True)
class FixtureInputs:
    """The fixture's files as the tool put them in the build context: SHA-256 by name."""
    fixture_files: dict[str, str]
    controller_sources: dict[str, str]
    acceptance_sha256: str | None = None
    acceptance_file_sha256: str | None = None


@dataclass(frozen=True)
class Options:
    allow_uncommitted: bool = False
    no_cache: bool = False


SUBJECT_BY_SOURCE_CONFIG = {"repository": pins.FIRMWARE_IMAGE, "derived": pins.PROFILE_IMAGE,
                            "fixture": pins.FIXTURE_SUBJECT}
TEST_KEY_SUBJECT = pins.TEST_KEY_IMAGE


def subject_word(profile: dict, *, test_key: bool = False) -> str:
    """The word a build's record names its subject with. It follows the profile's kind alone, so a
    new board is a new profile file; a test-key build is a test-key image whatever its profile."""
    kind = profile["source_config"]
    if kind not in SUBJECT_BY_SOURCE_CONFIG:
        raise BuildError(f"no subject word for a profile of source_config {kind!r}")
    return TEST_KEY_SUBJECT if test_key else SUBJECT_BY_SOURCE_CONFIG[kind]


def validate_profile(data: dict) -> dict:
    unknown = sorted(set(data) - PROFILE_KEYS)
    if unknown:
        raise BuildError(f"profile has unknown keys: {', '.join(unknown)}")
    for key in ("name", "description", "pio_env", "source_config"):
        if key not in data:
            raise BuildError(f"profile lacks {key}")
    if data["source_config"] in ("repository", "fixture"):
        extra = sorted(set(data) & set(DERIVED_KEYS))
        if extra:
            raise BuildError(f"a {data['source_config']} profile takes no {', '.join(extra)}")
    elif data["source_config"] == "derived":
        missing = [key for key in DERIVED_KEYS if key not in data]
        if missing:
            raise BuildError(f"a derived profile lacks {', '.join(missing)}")
        if data["psram"] is not False:
            raise BuildError("psram must be false: no profile enables PSRAM")
    else:
        raise BuildError("source_config must be repository, derived or fixture")
    return data


def load_profile(name: str) -> dict:
    path = PROFILE_DIR / f"{name}.json"
    if not PROFILE_NAME.fullmatch(name) or not path.is_file():
        raise BuildError(f"unknown profile: {name}")
    return validate_profile(json.loads(path.read_text(encoding="utf-8")))


def option_line(key: str, value: str) -> str:
    """One platformio.ini option as text: a single-line value, or an indented block."""
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    if len(lines) == 1:
        return f"{key} = {lines[0]}"
    return f"{key} =\n" + "\n".join(f"    {line}" for line in lines)


def derived_ini(profile: dict, source_ini_text: str) -> str:
    """platformio.ini for a derived profile: every option of the base environment, except the
    three the profile sets, so an option the firmware adds is carried without a change here."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(source_ini_text)
    section = f"env:{profile['base_env']}"
    if not parser.has_section(section):
        raise BuildError(f"the source platformio.ini has no [{section}]")
    base = parser[section]
    lines = [
        f"; Generated by tools/esp32/firmware/build.py from profiles/{profile['name']}.json. Do not edit.",
        "[platformio]",
        f"default_envs = {profile['pio_env']}",
        "",
        f"[env:{profile['pio_env']}]",
        option_line("board", profile["board"]),
        option_line("board_build.flash_mode", profile["flash_mode"]),
        option_line("board_build.f_flash", f"{profile['flash_frequency_hz']}L"),
    ]
    lines += [option_line(key, base[key]) for key in base if key not in PROFILE_SET_OPTIONS]
    return "\n".join(lines) + "\n"


def tree_sha256(root: Path, exclude: frozenset[str]) -> str:
    """SHA-256 over the relative names and the contents of every file under root, sorted."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in exclude for part in relative.parts):
            continue
        if path.is_symlink():
            raise BuildError(f"a symbolic link cannot be hashed: {relative}")
        if not path.is_file():
            continue
        data = path.read_bytes()
        digest.update(relative.as_posix().encode() + b"\0" + len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()


def tool_content_sha256(tool_dir: Path = TOOL_DIR, *, custom_profile: bool = False,
                        production_pins_sha256: str = "") -> str:
    """SHA-256 over the files that decide what a build does: the Dockerfile, build.py, the
    container scripts, locks and profiles, plus the exact staged pin digest for project production."""
    listed = [tool_dir / name for name in TOOL_HASH_FILES]
    for directory, pattern in TOOL_HASH_DIRECTORIES:
        listed += sorted((tool_dir / directory).glob(pattern))
    digest = hashlib.sha256()
    for path in listed:
        if path.is_symlink():
            raise BuildError(f"a symbolic link is not allowed in the tool's content hash: {path.name}")
        relative = path.relative_to(tool_dir).as_posix()
        data = path.read_bytes()
        digest.update(relative.encode() + b"\0" + len(data).to_bytes(8, "big") + data)
    if custom_profile:
        for path in (TRACE_ROOT / "tracecad/esp32/acceptance_profile.py", TRACE_ROOT / "tracecad/esp32/faults.py",
                     TRACE_ROOT / "tracecad/esp32/record.py",
                     *sorted((tool_dir / "native-rmt").glob("*"))):
            if path.is_symlink() or not path.is_file():
                raise BuildError(f"invalid custom build tool input: {path}")
            data = path.read_bytes()
            digest.update(path.name.encode() + b"\0" + len(data).to_bytes(8, "big") + data)
    if production_pins_sha256:
        digest.update(b"staged-production-pins\0" + bytes.fromhex(production_pins_sha256))
    return digest.hexdigest()


def output_lines(record: dict) -> list[str]:
    return [f"{name}: sha256 {entry['sha256']} ({entry['size']} bytes)"
            for name, entry in sorted(record.get("outputs", {}).items())]


def fixture_summary_lines(record: dict) -> list[str]:
    commit = record.get("source_commit") or "none (not a git repository)"
    verified = "verified" if record.get("source_commit_verified") else "NOT verified"
    fixture_state = "verified" if record.get("fixture_commit_verified") else "NOT verified"
    return [FIXTURE_NOTE,
            f"fixture: commit {record.get('fixture_commit')}, {fixture_state}",
            f"source: firmware commit {commit}, {verified}",
            "firmware version: not applicable (a fixture)",
            *output_lines(record)]


def summary_lines(record: dict, profile: dict) -> list[str]:
    """What a finished build says about itself, for the person who ran it."""
    subject_line = f"subject: {record.get('subject')}"
    if profile["source_config"] == "fixture":
        lines = fixture_summary_lines(record)
        if profile["name"] == "fixture-profile-rmt":
            lines[0] = "This image is a custom acceptance fixture; it is not the production firmware"
        return [subject_line, *lines]
    commit = record.get("source_commit") or "none (not a git repository)"
    verified = "verified" if record.get("source_commit_verified") else "NOT verified"
    lines = [subject_line, f"source: commit {commit}, {verified}"]
    if record.get("source_dirty"):
        lines.append(f"  source tree sha256: {record.get('source_tree_sha256')}")
    lines.append(f"architecture: {record.get('build_arch')}")
    lines.append(f"firmware version: {record.get('firmware_version') or 'unknown'} "
                 f"(from {record.get('firmware_version_from')})")
    lines.append(f"profile: {profile['name']} (environment {record.get('pio_env')})")
    if record.get("build_arch") == "arm64":
        lines.append("  tool pins: trust on first use for the aarch64 wheel digests; one source for the toolchain digest")
    for key, text in profile.get("verification", {}).items():
        if not text.startswith("verified"):
            lines.append(f"  {key}: {text}")
    lines.append(f"manifest target: {record.get('manifest_target')} (from {record.get('manifest_target_from')})")
    if profile["source_config"] == "derived" and record.get("manifest_target") != profile["pio_env"]:
        target = record.get("manifest_target")
        if target is None:
            lines.append("WARNING: this image's manifest target is unknown; it is not known which release it signs")
        else:
            lines.append(f"WARNING: this image signs {target}, a release target")
    for name, entry in sorted(record.get("outputs", {}).items()):
        lines.append(f"{name}: sha256 {entry['sha256']} ({entry['size']} bytes)")
    return lines


def key_header(original: str, public_pem: str) -> str:
    if KEY_BLOCK.search(original) is None:
        raise BuildError("the key header has no PEM block to replace")
    return KEY_BLOCK.sub(lambda _: f'R"PEM({public_pem})PEM"', original, count=1)


def version_header(original: str, version: str) -> str:
    if VERSION_LITERAL.search(original) is None:
        raise BuildError("the version header has no FIRMWARE_VERSION literal")
    return VERSION_LITERAL.sub(lambda found: found.group(1) + version + found.group(2), original, count=1)


def git_exe() -> str:
    found = shutil.which("git")
    if found is None:
        raise BuildError("git is required")
    return found


def git(source: Path | str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([git_exe(), "-C", str(source), *args], capture_output=True, text=True,
                          check=False, env=GIT_ENV)


def is_git_location(path: Path) -> bool:
    """True when the path is, or sits inside, a .git entry or a bare repository layout."""
    for candidate in (path, *path.parents):
        if candidate.name == ".git" or (candidate / ".git").exists():
            return True
        if all((candidate / marker).exists() for marker in BARE_MARKERS):
            return True
    return False


def require_outside_git(path: Path, what: str) -> None:
    """Fail closed: refuse anything inside a repository, and any git error other than 'not a repository'."""
    if is_git_location(path.resolve()):
        raise BuildError(f"{what} is inside a git repository: {path}")
    probe = path.resolve()
    while not probe.is_dir():
        probe = probe.parent
    result = git(probe, "rev-parse", "--is-inside-work-tree")
    if result.returncode == 0:
        if result.stdout.strip() == "true":
            raise BuildError(f"{what} is inside a git repository: {path}")
        return
    if "not a git repository" in result.stderr.lower():
        return
    raise BuildError(f"cannot tell whether {path} is inside a git repository: {result.stderr.strip()}")


def absolute(path: Path) -> Path:
    return Path(os.path.abspath(path))


def prepare_empty_dir(path: Path, what: str) -> None:
    if path.is_symlink():
        raise BuildError(f"the {what} is a symbolic link, which is refused: {path}")
    require_outside_git(path, what)
    if path.exists():
        if not path.is_dir():
            raise BuildError(f"the {what} is not a directory: {path}")
        if any(path.iterdir()):
            raise BuildError(f"the {what} is not empty: {path}")


def is_work_tree(source: Path) -> bool:
    top = git(source, "rev-parse", "--show-toplevel")
    if top.returncode != 0 and "not a git repository" not in top.stderr.lower():
        raise BuildError(f"git cannot inspect the source work tree: {top.stderr.strip()}")
    if top.returncode == 0 and not top.stdout.strip():
        raise BuildError("git returned an empty source work tree")
    return top.returncode == 0 and Path(top.stdout.strip()).resolve() == source.resolve()


def is_inside_work_tree(source: Path) -> bool:
    result = git(source, "rev-parse", "--is-inside-work-tree")
    if result.returncode != 0 and "not a git repository" not in result.stderr.lower():
        raise BuildError(f"git cannot inspect the source work tree: {result.stderr.strip()}")
    if result.returncode == 0 and result.stdout.strip() not in ("true", "false"):
        raise BuildError("git returned an invalid work tree state")
    return result.returncode == 0 and result.stdout.strip() == "true"


def git_state(source: Path) -> tuple[str | None, bool]:
    if not is_work_tree(source):
        return None, False
    head = git(source, "rev-parse", "HEAD")
    if head.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", head.stdout.strip()):
        raise BuildError("git cannot resolve a valid source HEAD")
    status = git(source, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all")
    if status.returncode != 0:
        raise BuildError(f"git cannot read source status: {status.stderr.strip()}")
    return head.stdout.strip(), status.stdout == ""


def resolve_source(source: Path, allow_uncommitted: bool) -> tuple[str | None, bool]:
    commit, clean = git_state(source)
    if commit is None:
        if (source / ".git").exists() and not is_work_tree(source):
            reason = git(source, "rev-parse", "--show-toplevel").stderr.strip() or "git could not read it"
            raise BuildError(f"git cannot read {source} as a work tree ({reason}); fix or remove its .git "
                             "entry. It is not copied as a plain directory, even with --allow-uncommitted")
        if is_inside_work_tree(source):
            raise BuildError(f"source must be the top level of a work tree, not a subdirectory of one: {source}")
        if not allow_uncommitted:
            raise BuildError("source is not a git work tree; pass --allow-uncommitted to build it unverified")
        return None, False
    if not clean:
        if not allow_uncommitted:
            raise BuildError("source has uncommitted changes; commit them or pass --allow-uncommitted")
        return commit, False
    return commit, True


def refuse_link_path(root: Path, name: str, tree: str) -> None:
    """Refuse a link in any component of name under root; tree names the tree in the message."""
    current = root
    for part in Path(name).parts:
        current = current / part
        if current.is_symlink():
            raise BuildError(f"{tree} holds a symbolic link, which the build refuses: {name}")


def parse_batch(data: bytes, count: int) -> list[bytes]:
    """The contents from `git cat-file --batch` output, one per requested object."""
    blobs = []
    position = 0
    for _ in range(count):
        end = data.index(b"\n", position)
        header = data[position:end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise BuildError(f"git cat-file returned an unexpected object: {data[position:end]!r}")
        size = int(header[2])
        start = end + 1
        blobs.append(data[start:start + size])
        position = start + size + 1
    return blobs


def cat_file_blobs(source: Path, commit: str, names: Sequence[str]) -> list[bytes]:
    request = "".join(f"{commit}:{name}\n" for name in names).encode("utf-8")
    result = subprocess.run([git_exe(), "-C", str(source), "cat-file", "--batch"],
                            input=request, capture_output=True, check=False, env=GIT_ENV)
    if result.returncode != 0:
        raise BuildError(f"git cat-file failed for {commit}")
    return parse_batch(result.stdout, len(names))


def archive_mismatch_error(commit: str, name: str) -> BuildError:
    return BuildError(f"the archive of {commit} differs from the commit's tree at {name} (attributes, filters "
                      "or a submodule); a verified build must match its commit")


def check_archive_matches(source: Path, commit: str, dest: Path) -> None:
    """A verified export must be the commit's tree: the same files, with the same contents."""
    listed = git(source, "ls-tree", "-r", "--name-only", "-z", commit)
    if listed.returncode != 0:
        raise BuildError(f"git ls-tree failed for {commit}: {listed.stderr.strip()}")
    expected = sorted(name for name in listed.stdout.split("\0") if name)
    for name in expected:
        refuse_newline_name(name)
    extracted = sorted(path.relative_to(dest).as_posix() for path in dest.rglob("*") if path.is_file())
    for want, have in zip_longest(expected, extracted):
        if want != have:
            raise archive_mismatch_error(commit, want if want is not None else have)
    for name, blob in zip(expected, cat_file_blobs(source, commit, expected)):
        if (dest / name).read_bytes() != blob:
            raise archive_mismatch_error(commit, name)


def refuse_newline_name(name: str) -> None:
    if "\n" in name:
        raise BuildError(f"a file name with a newline is refused: {name!r}")


def export_committed(source: Path, commit: str, dest: Path) -> None:
    archive = subprocess.run([git_exe(), "-C", str(source), "archive", "--format=tar", commit],
                             capture_output=True, check=False, env=GIT_ENV)
    if archive.returncode != 0:
        raise BuildError(f"git archive failed for {commit}")
    dest.mkdir(parents=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            for member in tar.getmembers():
                if member.issym() or member.islnk():
                    raise BuildError(f"the committed tree holds a link, which the build refuses: {member.name}")
            tar.extractall(dest, filter="data")
    except tarfile.TarError as error:
        raise BuildError(f"the committed tree cannot be extracted safely: {error}") from None
    check_archive_matches(source, commit, dest)


def export_listed(source: Path, dest: Path) -> None:
    """A work tree with uncommitted changes: exactly the tracked and untracked, not-ignored files."""
    listed = git(source, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if listed.returncode != 0:
        raise BuildError(f"git ls-files failed: {listed.stderr.strip()}")
    names = [name for name in listed.stdout.split("\0") if name]
    for name in names:
        refuse_newline_name(name)
        refuse_link_path(source, name, "the source")
    dest.mkdir(parents=True)
    for name in names:
        origin = source / name
        if not origin.exists():
            continue
        if origin.is_dir():
            raise BuildError(f"{name} is a directory; submodules are not supported")
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(origin, target)


def export_plain(source: Path, dest: Path) -> None:
    """A source that is not a repository: copy it, refusing any link anywhere in it."""
    links = []
    for root, dirs, files in os.walk(source):
        dirs[:] = [name for name in dirs if name not in EXCLUDED_NAMES]
        for entry in [*dirs, *files]:
            path = Path(root) / entry
            if path.is_symlink():
                links.append(str(path.relative_to(source)))
    if links:
        raise BuildError("the source holds symbolic links, which the build refuses: " + ", ".join(sorted(links)))
    shutil.copytree(source, dest, ignore=shutil.ignore_patterns(*EXCLUDED_NAMES))


def export_source(source: Path, dest: Path, commit: str | None) -> None:
    """Copy the source for the build context. A verified commit goes through git archive and is
    checked against the commit's tree; otherwise only the files git lists (a work tree) or the
    whole directory (not a repository)."""
    if commit is not None:
        export_committed(source, commit, dest)
    elif is_work_tree(source):
        export_listed(source, dest)
    else:
        export_plain(source, dest)


def docker_arch() -> str:
    result = subprocess.run(["docker", "info", "--format", "{{.Architecture}}"],
                            capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise BuildError(f"docker is not available: {result.stderr.strip()[:200]}")
    arch = ARCHES.get(result.stdout.strip())
    if arch is None:
        raise BuildError(f"unsupported Docker architecture: {result.stdout.strip()}")
    return arch


def base_image() -> str:
    found = BASE_IMAGE_PATTERN.search(DOCKERFILE.read_text(encoding="utf-8"))
    if found is None:
        raise BuildError("the Dockerfile's fetch base image is not pinned by digest")
    return found.group(1)


def platform_for(arch: str) -> str:
    return f"linux/{arch}"


def docker_run_argv(arch: str, name: str, image: str, command: Sequence[str], *,
                    mounts: Sequence[str] = ()) -> list[str]:
    """A container that runs the given command with no network, as the invoking user."""
    argv = ["docker", "run", "--rm", "--name", name, "--network", "none",
            "--platform", platform_for(arch), "--user", f"{os.getuid()}:{os.getgid()}"]
    for mount in mounts:
        argv += ["-v", mount]
    return [*argv, image, *command]


def docker_build_argv(context: Path, target: str, arch: str, *, tag: str = "", no_cache: bool = False,
                      no_cache_filter: Sequence[str] = (), build_args: dict[str, str] | None = None,
                      firmware: Path | None = None, output: Path | None = None) -> list[str]:
    argv = ["docker", "build", "--progress=plain", "--platform", platform_for(arch), "--target", target]
    if no_cache:
        argv.append("--no-cache")
    for stage in no_cache_filter:
        argv += ["--no-cache-filter", stage]
    if tag:
        argv += ["-t", tag]
    if firmware is not None:
        argv += ["--build-context", f"firmware={firmware}"]
    if output is not None:
        argv += ["--output", f"type=local,dest={output}"]
    for name, value in (build_args or {}).items():
        argv += ["--build-arg", f"{name}={value}"]
    return [*argv, str(context)]


def run_logged(argv: list[str], log: Path) -> None:
    with log.open("a", encoding="utf-8") as handle:
        result = subprocess.run(argv, stdout=handle, stderr=subprocess.STDOUT, check=False)
    if result.returncode != 0:
        tail = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-30:])
        raise BuildError(f"{argv[1]} failed; last lines of the log:\n{tail}")


def fetch_tag(context: Path, arch: str) -> str:
    """The fetch image is named by everything the fetch stage copies in (the Dockerfile, the pin
    files and the container scripts) and by the architecture. The profile is not an input."""
    digest = hashlib.sha256()
    for part in FETCH_INPUTS:
        path = context / part
        content = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else tree_sha256(path, CACHE_NAMES)
        digest.update(part.encode() + b"\0" + content.encode())
    return f"trace-esp32-firmware:fetch-{digest.hexdigest()[:12]}-{arch}"


def build_arguments(spec: BuildSpec) -> dict[str, str]:
    if not spec.base_image:
        raise BuildError("the base image digest is empty; the Dockerfile's fetch FROM must pin one")
    if spec.verified and not spec.commit:
        raise BuildError("a verified build needs its source commit")
    if spec.fixture_verified and not spec.fixture_commit:
        raise BuildError("a verified fixture build needs its fixture commit")
    return {
        "BUILD_ARCH": spec.arch,
        "PIO_ENV": spec.pio_env,
        "PIO_CONFIG": spec.pio_config,
        "PROFILE": spec.profile,
        "SOURCE_COMMIT": spec.commit or "",
        "SOURCE_VERIFIED": "true" if spec.verified else "false",
        "TOOL_SHA256": tool_content_sha256(custom_profile=spec.custom_profile,
                                              production_pins_sha256=spec.production_pins_sha256),
        "SOURCE_TREE_SHA256": spec.source_tree_sha256,
        "BASE_IMAGE": spec.base_image,
        "SUBJECT": spec.subject,
        "TEST_KEY_SHA256": spec.test_key_sha256,
        "SUBSTITUTED_HEADERS": ",".join(spec.substituted),
        "FIXTURE_COMMIT": spec.fixture_commit,
        "FIXTURE_VERIFIED": "true" if spec.fixture_verified else "false",
    }


def apply_toolchain_pin(repo_lock: str, arch: str, tool: dict) -> str:
    """Apply the arm64 toolchain line to the firmware lock; refuse a lock that does not fit."""
    try:
        return pins.apply_toolchain(repo_lock, arch, tool["toolchain"])
    except ValueError as error:
        raise BuildError(f"firmware lock: {error}") from None


def write_context(workspace: Workspace, arch: str, profile: dict, pin_source: Path | None = None) -> None:
    """The build context. pins/ is what the fetch stage reads, taken from pin_source (the firmware
    source) when given; profile/ reaches the build stage only."""
    context, source = workspace.context, workspace.source_context
    pins_from = pin_source or source
    shutil.copy(DOCKERFILE, context / "Dockerfile")
    shutil.copytree(CONTAINER_DIR, context / "container", ignore=shutil.ignore_patterns("__pycache__"))
    pin_dir = context / "pins"
    pin_dir.mkdir()
    tool = json.loads(TOOL_LOCK.read_text(encoding="utf-8"))
    repo_lock = (pins_from / "tools" / "platformio-ci.lock").read_text(encoding="utf-8")
    (pin_dir / "platformio-ci.lock").write_text(apply_toolchain_pin(repo_lock, arch, tool), encoding="utf-8")
    shutil.copy(pins_from / "tools" / "install_toolchain.py", pin_dir / "install_toolchain.py")
    requirements_ci = (pins_from / "requirements-ci.txt").read_text(encoding="utf-8")
    esptool_ci = (pins_from / "tools" / "esptool-ci.txt").read_text(encoding="utf-8")
    (pin_dir / "requirements-ci.txt").write_text(requirements_ci, encoding="utf-8")
    (pin_dir / "esptool-ci.txt").write_text(esptool_ci, encoding="utf-8")
    (pin_dir / "requirements-pio.txt").write_text(pins.pio_requirements(requirements_ci, esptool_ci), encoding="utf-8")
    shutil.copy(TOOL_LOCK, pin_dir / "linux-arm64.json")
    profile_dir = context / "profile"
    profile_dir.mkdir()
    (profile_dir / "profile.json").write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")
    if profile["source_config"] == "derived":
        platformio_ini = (pins_from / "platformio.ini").read_text(encoding="utf-8")
        (profile_dir / "profile.ini").write_text(derived_ini(profile, platformio_ini), encoding="utf-8")


def profile_config_path(profile: dict) -> str:
    return "/profile/profile.ini" if profile["source_config"] == "derived" else ""


def build_fetch_image(workspace: Workspace, arch: str) -> str:
    tag = fetch_tag(workspace.context, arch)
    run_logged(docker_build_argv(workspace.context, "fetch", arch, tag=tag, no_cache=workspace.no_cache,
                                 build_args={"BUILD_ARCH": arch}), workspace.log)
    return tag


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_result(spec: BuildSpec, result: Path, fixture: FixtureInputs | None) -> None:
    """Refuse a build whose record or files differ from what was asked for: the container's
    Dockerfile and record script are not trusted to return the request unchanged."""
    if spec.custom_profile != (fixture is not None and fixture.acceptance_sha256 is not None):
        raise BuildError("the build profile and acceptance fixture do not match")
    if not spec.custom_profile and os.path.lexists(result / "acceptance.json"):
        raise BuildError("a legacy build must not contain an acceptance profile")
    if spec.custom_profile:
        from tracecad.esp32.record import BUILD_RECORD_LIMIT, _read_file
        from tracecad.evidence import _json_loads

        try:
            record = _json_loads(_read_file(result / "build.json", limit=BUILD_RECORD_LIMIT).decode("utf-8"))
        except (OSError, ValueError, RecursionError):
            raise BuildError("the build's build.json cannot be read") from None
        if type(record) is not dict:
            raise BuildError("the build's build.json is not a JSON object")
    else:
        record = read_record(result / "build.json")
        if "acceptance_profile" in record:
            raise BuildError("a legacy build must not declare an acceptance profile")
    for key, value in expected_record(spec, fixture).items():
        if key not in record or record[key] != value:
            shown = repr(record[key]) if key in record else "missing"
            raise BuildError(f"the build's {key} is {shown}, not {value!r} as requested")
    for name in pins.ARTIFACTS:
        path = result / name
        if path.is_symlink() or not path.is_file():
            raise BuildError(f"the build wrote no {name}")
        entry = record.get("outputs", {}).get(name, {})
        if spec.custom_profile:
            from tracecad.esp32.record import ELF_LIMIT, FLASH_PART_LIMIT, _hash_file

            try:
                output_digest = _hash_file(path, limit=ELF_LIMIT if name == "firmware.elf" else FLASH_PART_LIMIT)
            except (OSError, ValueError):
                raise BuildError(f"the build's {name} is invalid") from None
        else:
            output_digest = sha256_file(path)
        if entry.get("sha256") != output_digest or entry.get("size") != path.stat().st_size:
            raise BuildError(f"{name} does not match the sha256 and size that its record gives")
    if fixture is not None and fixture.acceptance_sha256 is not None:
        from tracecad.esp32.acceptance_profile import MAX_PROFILE_BYTES, parse_profile
        from tracecad.esp32.record import _check_profile_sources, _read_file

        try:
            raw = _read_file(result / "acceptance.json", limit=MAX_PROFILE_BYTES)
            found = parse_profile(raw)
        except (OSError, ValueError):
            raise BuildError("the build's acceptance profile is unreadable") from None
        if found.sha256 != fixture.acceptance_sha256 or hashlib.sha256(raw).hexdigest() != fixture.acceptance_file_sha256:
            raise BuildError("the build's acceptance profile differs from the snapshot")
        try:
            _check_profile_sources(fixture.controller_sources, found, result / "sources")
        except (OSError, ValueError):
            raise BuildError("the build's fixture sources differ from the snapshot") from None
    else:
        check_sources(result / "sources", fixture)


def read_record(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise BuildError(f"the build's {path.name} cannot be read: {error}") from None
    if not isinstance(record, dict):
        raise BuildError(f"the build's {path.name} is not a JSON object")
    return record


def expected_record(spec: BuildSpec, fixture: FixtureInputs | None) -> dict:
    """What the build's record must say: every field the tool sends to the container, with the value
    sent. A field sent to the container is listed here, so a container that drops it is refused."""
    expected = {
        "subject": spec.subject, "profile": spec.profile, "pio_env": spec.pio_env,
        "build_arch": spec.arch, "base_image": spec.base_image,
        "source_commit": spec.commit or None, "source_commit_verified": spec.verified,
        "tool_content_sha256": tool_content_sha256(custom_profile=spec.custom_profile,
                                              production_pins_sha256=spec.production_pins_sha256),
    }
    if spec.source_tree_sha256:
        expected["source_tree_sha256"] = spec.source_tree_sha256
    if spec.production_profile_sha256:
        expected["production_profile_sha256"] = spec.production_profile_sha256
    if spec.production_pins_sha256:
        expected["production_pins_sha256"] = spec.production_pins_sha256
    if spec.test_key_sha256:
        expected["test_key_public_sha256"] = spec.test_key_sha256
        expected["substituted_headers"] = list(spec.substituted)
    # A normal build requests no version, so its firmware_version has nothing to be compared with.
    if spec.expected_version:
        expected["firmware_version"] = spec.expected_version
    if fixture is not None:
        expected |= {"fixture_commit": spec.fixture_commit or None, "fixture_commit_verified": spec.fixture_verified,
                     "fixture_files": fixture.fixture_files, "controller_sources": fixture.controller_sources}
        if fixture.acceptance_sha256 is not None:
            expected["acceptance_profile"] = {"sha256": fixture.acceptance_sha256,
                                               "file_sha256": fixture.acceptance_file_sha256}
    return expected


def check_sources(sources: Path, fixture: FixtureInputs | None) -> None:
    if fixture is None:
        if os.path.lexists(sources):
            raise BuildError("a firmware build must not hold a sources directory")
        return
    if sources.is_symlink():
        raise BuildError("sources/ is a symbolic link")
    names = sorted(path.name for path in sources.iterdir()) if sources.is_dir() else []
    if names != sorted(fixture.controller_sources):
        raise BuildError(f"sources/ holds {names}, not exactly the controller files {sorted(CONTROLLER_FILES)}")
    for name in fixture.controller_sources:
        refuse_link_path(sources, name, "the build output")
        if not (sources / name).is_file():
            raise BuildError(f"sources/{name} is not a regular file")
        if sha256_file(sources / name) != fixture.controller_sources[name]:
            raise BuildError(f"sources/{name} is not the file the tool sent to the build")


def build_firmware(workspace: Workspace, spec: BuildSpec, result: Path,
                   fixture: FixtureInputs | None = None) -> None:
    """The build and out stages, then the check of what came back; with --no-cache, only those two
    stages are rebuilt."""
    run_logged(docker_build_argv(workspace.context, "out", spec.arch,
                                 no_cache_filter=("build", "out") if workspace.no_cache else (),
                                 build_args=build_arguments(spec), firmware=workspace.source_context,
                                 output=result), workspace.log)
    check_result(spec, result, fixture)


def print_summary(record_path: Path, profile: dict) -> None:
    record = json.loads(record_path.read_text(encoding="utf-8"))
    for line in summary_lines(record, profile):
        print(line)


def copy_outputs(result: Path, out_dir: Path, fixture: FixtureInputs | None = None) -> None:
    sidecar = result / "acceptance.json"
    profile_data = None
    if fixture is not None and fixture.acceptance_sha256 is not None:
        from tracecad.esp32.acceptance_profile import MAX_PROFILE_BYTES
        from tracecad.esp32.record import _read_file

        try:
            profile_data = _read_file(sidecar, limit=MAX_PROFILE_BYTES)
        except (OSError, ValueError):
            raise BuildError("the build's acceptance profile is unreadable") from None
        if hashlib.sha256(profile_data).hexdigest() != fixture.acceptance_file_sha256:
            raise BuildError("the build's acceptance profile differs from the snapshot")
    elif os.path.lexists(sidecar):
        raise BuildError("a legacy build must not contain an acceptance profile")
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in OUTPUT_FILES:
        shutil.copy2(result / name, out_dir / name)
    if (result / "sources").is_dir():
        shutil.copytree(result / "sources", out_dir / "sources")
    if profile_data is not None:
        (out_dir / "acceptance.json").write_bytes(profile_data)


def scratch_root() -> Path:
    """Scratch lives under the home directory: Colima shares only $HOME with its VM, so
    bind mounts of other paths reach the container as empty, root-owned directories."""
    root = Path.home() / ".cache" / "trace-esp32-firmware"
    root.mkdir(parents=True, exist_ok=True)
    require_outside_git(root, "scratch directory")
    return root


@contextmanager
def scratch_directory() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="esp32-firmware-", dir=scratch_root()) as name:
        yield Path(name)


def make_workspace(scratch: Path, no_cache: bool) -> Workspace:
    context = scratch / "context"
    context.mkdir()
    return Workspace(context=context, source_context=scratch / "firmware", log=scratch / "docker.log",
                     no_cache=no_cache)


def run_build(source: Path, profile_name: str, out_dir: Path, options: Options) -> None:
    if profile_name.endswith(".json"):
        run_profile_build(source, out_dir, None, options, project_profile=profile_name)
        return
    profile = load_profile(profile_name)
    if profile["source_config"] == "fixture":
        raise BuildError(f"{profile_name} is a test fixture; build it with build-fixture")
    run_profile_build(source, out_dir, profile, options)


def run_build_fixture(source: Path, out_dir: Path, options: Options, acceptance_profile: str | None = None) -> None:
    if acceptance_profile is not None:
        run_custom_fixture(source, out_dir, options, acceptance_profile)
        return
    run_profile_build(source, out_dir, load_profile(FIXTURE_PROFILE), options)


def write_profile_fixture_project(project: Path, source: Path, profile_path: str) -> FixtureInputs:
    from tracecad.esp32.acceptance_profile import MAX_PROFILE_BYTES, parse_profile
    from tracecad.esp32.record import (
        _DIR_FLAGS,
        SOURCE_FILE_LIMIT,
        _read_child,
        _require_dir_fd,
    )

    def read_relative(root: int, name: str, limit: int) -> bytes:
        if (not re.fullmatch(r"[A-Za-z0-9_.+/-]+", name)
                or any(part in ("", ".", "..") for part in name.split("/"))):
            raise BuildError(f"invalid profile input path: {name}")
        directory = os.dup(root)
        try:
            parts = name.split("/")
            for part in parts[:-1]:
                child = os.open(part, _DIR_FLAGS, dir_fd=directory)
                os.close(directory)
                directory = child
            return _read_child(directory, parts[-1], limit)
        finally:
            os.close(directory)

    try:
        _require_dir_fd()
        root = os.open(source, _DIR_FLAGS)
        try:
            raw = read_relative(root, profile_path, MAX_PROFILE_BYTES)
            profile = parse_profile(raw)
            files = {name: read_relative(root, name, SOURCE_FILE_LIMIT) for name in profile.sources}
        finally:
            os.close(root)
    except (OSError, ValueError) as error:
        raise BuildError(f"invalid acceptance profile or source: {error}") from None
    project.mkdir(parents=True)
    for name, content in files.items():
        target = project / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    (project / "platformio.ini").write_text(
        "[env:native-rmt]\nplatform = espressif32@6.12.0\nboard = tinypico\nframework = arduino\n"
        "board_build.partitions = min_spiffs.csv\nbuild_unflags = -std=gnu++11\n"
        "build_flags = -std=gnu++17 -Wall -Wextra\n", encoding="utf-8")
    (project / "acceptance.json").write_bytes(raw)
    file_sha256 = hashlib.sha256(raw).hexdigest()
    (project / "trace-profile.json").write_text(json.dumps({"sources": list(profile.sources), "sha256": profile.sha256,
                                                           "file_sha256": file_sha256}), encoding="utf-8")
    return FixtureInputs(fixture_files={}, controller_sources={name: hashlib.sha256(data).hexdigest()
                                                               for name, data in files.items()},
                         acceptance_sha256=profile.sha256, acceptance_file_sha256=file_sha256)


def run_custom_fixture(source: Path, out_dir: Path, options: Options, acceptance_profile: str) -> None:
    source, out_dir = absolute(source), absolute(out_dir)
    prepare_empty_dir(out_dir, OUTPUT_DIRECTORY)
    commit, verified = resolve_source(source, options.allow_uncommitted)
    if commit is None:
        raise BuildError("a custom fixture requires a Git source with a valid HEAD")
    profile = {**load_profile(FIXTURE_PROFILE), "name": "fixture-profile-rmt"}
    with scratch_directory() as scratch:
        workspace = make_workspace(scratch, options.no_cache)
        firmware = workspace.source_context
        if verified:
            export_source(source, firmware, commit)
        else:
            firmware = source
        project = scratch / "project"
        fixture = write_profile_fixture_project(project, firmware, acceptance_profile)
        trusted = TOOL_DIR / "native-rmt"
        pin_source = scratch / "trusted"
        (pin_source / "tools").mkdir(parents=True)
        for name in ("platformio-ci.lock", "install_toolchain.py", "esptool-ci.txt"):
            shutil.copyfile(trusted / name, pin_source / "tools" / name)
        shutil.copyfile(trusted / "requirements-ci.txt", pin_source / "requirements-ci.txt")
        arch = docker_arch()
        check_platform_pin((project / "platformio.ini").read_text(encoding="utf-8"),
                           (trusted / "platformio-ci.lock").read_text(encoding="utf-8"), "native-rmt")
        workspace = replace(workspace, source_context=project)
        write_context(workspace, arch, profile, pin_source=pin_source)
        build_fetch_image(workspace, arch)
        spec = BuildSpec(profile="fixture-profile-rmt", pio_env="native-rmt", pio_config="", arch=arch,
                         base_image=base_image(), commit=commit, verified=verified, subject="fixture",
                         source_tree_sha256="" if verified else tree_sha256(project, CACHE_NAMES),
                         fixture_commit=commit, fixture_verified=verified)
        result = scratch / "result"
        build_firmware(workspace, spec, result, fixture)
        copy_outputs(result, out_dir, fixture)
        print_summary(result / "build.json", profile)


def production_profile(source: Path, name: str) -> dict:
    from tracecad.esp32.record import _read_file
    from tracecad.evidence import _json_loads

    if not re.fullmatch(r"[A-Za-z0-9_.+/-]+", name) or any(
            part in ("", ".", "..") for part in name.split("/")):
        raise BuildError("production profile must be a relative path under the source")
    refuse_link_path(source, name, "the source")
    try:
        raw = _read_file(source / name, limit=4096)
        data = _json_loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeError, RecursionError) as error:
        raise BuildError(f"cannot read production profile {name}: {error}") from None
    if type(data) is not dict or set(data) != {"pio_env", "version_marker", "target_marker"}:
        raise BuildError("production profile requires exactly pio_env, version_marker and target_marker")
    if not isinstance(data["pio_env"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", data["pio_env"]):
        raise BuildError("production profile pio_env is invalid")
    markers = [data["version_marker"], data["target_marker"]]
    if any(not isinstance(marker, str) or not re.fullmatch(r"[\x20-\x7e]{1,64}", marker) for marker in markers):
        raise BuildError("production profile markers must be printable ASCII prefixes of 1 to 64 characters")
    if (markers[0] in markers[1] or markers[1] in markers[0]
            or any(markers[0].endswith(markers[1][:size]) or markers[1].endswith(markers[0][:size])
                   for size in range(1, min(map(len, markers))))):
        raise BuildError("production profile markers must not overlap")
    return data


PROJECT_OVERRIDE_OPTIONS = frozenset({"extends", "extra_configs", "extra_script", "extra_scripts", "platform_packages"})
ARDUINO_SOURCE_SUFFIXES = frozenset({".c", ".cc", ".cpp", ".cxx", ".ino", ".pde", ".s"})


def validate_project_ini(source: Path, pio_env: str, lock: Path) -> None:
    """Check the flat, pinned Arduino project before invoking Docker."""
    ini = source / "platformio.ini"
    if not ini.is_file():
        raise BuildError("the production project is missing platformio.ini")
    parser = configparser.ConfigParser(interpolation=None)
    try:
        ini_text = ini.read_text(encoding="utf-8")
        parser.read_string(ini_text)
        lock_text = lock.read_text(encoding="utf-8")
    except (OSError, UnicodeError, configparser.Error) as error:
        raise BuildError(f"invalid platformio.ini or Trace pin: {error}") from None
    if parser.defaults():
        raise BuildError("production platformio.ini does not support DEFAULT options")
    for section in parser.sections():
        for name, value in parser.items(section):
            if name in PROJECT_OVERRIDE_OPTIONS or (section == "platformio" and name != "default_envs"):
                raise BuildError(f"production platformio.ini does not support {name} in [{section}]")
            if "${" in value or "%(" in value or "$PROJECT_HASH" in value:
                raise BuildError(f"production platformio.ini does not support interpolation in {name}")
            if any(line.lstrip().startswith("!") for line in value.splitlines()):
                raise BuildError(f"production platformio.ini does not support shell commands in {name}")
    section = f"env:{pio_env}"
    if not parser.has_section(section):
        raise BuildError(f"platformio.ini lacks environment {pio_env}")
    settings = dict(parser.items("env")) if parser.has_section("env") else {}
    settings.update(parser.items(section))
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", settings.get("board", "")):
        raise BuildError(f"production platformio.ini needs a board identifier for {pio_env}")
    if settings.get("framework") != "arduino":
        raise BuildError(f"production platformio.ini needs framework = arduino for {pio_env}")
    if not any(path.is_file() and path.suffix.lower() in ARDUINO_SOURCE_SUFFIXES
               for path in (source / "src").rglob("*")):
        raise BuildError("the production Arduino project needs a source file under src/")
    if (source / ".pio").exists():
        raise BuildError("the production project must not commit PlatformIO build state under .pio/")
    check_platform_pin(ini_text, lock_text, pio_env, project_production=True)


def require_pin_files(source: Path) -> None:
    for name in ("tools/platformio-ci.lock", "tools/install_toolchain.py", "requirements-ci.txt",
                 "tools/esptool-ci.txt"):
        if not (source / name).is_file():
            raise BuildError(f"firmware pin file is missing: {name}")


def run_profile_build(source: Path, out_dir: Path, profile: dict | None, options: Options,
                      *, project_profile: str | None = None) -> None:
    """Build one profile from a firmware source. The two commands share every step; a fixture
    adds its own project (its files and the controller sources) and checks its platform pin."""
    source = absolute(source)
    out_dir = absolute(out_dir)
    subject = subject_word(profile) if profile is not None else None
    prepare_empty_dir(out_dir, OUTPUT_DIRECTORY)
    commit, verified = resolve_source(source, options.allow_uncommitted)
    if project_profile is not None and not verified:
        raise BuildError("a production project profile requires a clean committed source")
    fixture = profile is not None and profile["source_config"] == "fixture"
    fixture_commit, fixture_verified = resolve_fixture(TRACE_ROOT, options.allow_uncommitted) if fixture else ("", False)
    with scratch_directory() as scratch:
        workspace = make_workspace(scratch, options.no_cache)
        firmware = workspace.source_context
        export_source(source, firmware, commit if verified else None)
        pin_source = firmware
        profile_sha256 = ""
        pins_sha256 = ""
        if project_profile is not None:
            data = production_profile(firmware, project_profile)
            marker_file = firmware / "trace-production-profile.json"
            if os.path.lexists(marker_file):
                raise BuildError("source already contains trace-production-profile.json")
            trusted = TOOL_DIR / "native-rmt"
            pin_source = scratch / "trusted"
            (pin_source / "tools").mkdir(parents=True)
            try:
                for name in ("platformio-ci.lock", "install_toolchain.py", "esptool-ci.txt"):
                    shutil.copyfile(trusted / name, pin_source / "tools" / name)
                shutil.copyfile(trusted / "requirements-ci.txt", pin_source / "requirements-ci.txt")
            except OSError as error:
                raise BuildError(f"cannot stage Trace's production build pins: {error}") from None
            validate_project_ini(firmware, data["pio_env"], pin_source / "tools" / "platformio-ci.lock")
            profile_bytes = (json.dumps(data, sort_keys=True) + "\n").encode("utf-8")
            marker_file.write_bytes(profile_bytes)
            profile_sha256 = hashlib.sha256(profile_bytes).hexdigest()
            profile = {"name": "project-production", "description": "Project production profile",
                       "pio_env": data["pio_env"], "source_config": "repository"}
        require_pin_files(pin_source)
        assert profile is not None
        if subject is None:
            subject = subject_word(profile)
        arch = docker_arch()
        fixture_inputs = None
        if fixture:
            project = scratch / "project"
            write_fixture_project(project, TRACE_ROOT, fixture_commit if fixture_verified else None, firmware)
            check_platform_pin((project / "platformio.ini").read_text(encoding="utf-8"),
                               (firmware / "tools" / "platformio-ci.lock").read_text(encoding="utf-8"),
                               profile["pio_env"])
            workspace = replace(workspace, source_context=project)
            fixture_inputs = FixtureInputs(
                fixture_files={name: sha256_file(project / name) for name in FIXTURE_FILES},
                controller_sources={name: sha256_file(project / "src" / name) for name in CONTROLLER_FILES},
            )
        write_context(workspace, arch, profile, pin_source=pin_source)
        if project_profile is not None:
            pins_sha256 = tree_sha256(workspace.context / "pins", frozenset())
        build_fetch_image(workspace, arch)
        spec = BuildSpec(
            profile=profile["name"], pio_env=profile["pio_env"], pio_config=profile_config_path(profile),
            arch=arch, base_image=base_image(), commit=commit, verified=verified,
            subject=subject,
            source_tree_sha256="" if verified else tree_sha256(firmware, CACHE_NAMES),
            fixture_commit=fixture_commit, fixture_verified=fixture_verified,
            production_profile_sha256=profile_sha256, production_pins_sha256=pins_sha256,
        )
        result = scratch / "result"
        build_firmware(workspace, spec, result, fixture_inputs)
        copy_outputs(result, out_dir)
        print_summary(result / "build.json", profile)


def read_working_fixture(root: Path, name: str) -> bytes:
    relative = f"{FIXTURE_DIRECTORY}/{name}"
    refuse_link_path(root, relative, "the Trace repository")
    path = root / relative
    if not path.is_file():
        raise BuildError(f"{relative} is missing")
    return path.read_bytes()


def read_committed_fixture(root: Path, commit: str, name: str) -> bytes:
    relative = f"{FIXTURE_DIRECTORY}/{name}"
    listing = git(root, "ls-tree", commit, "--", relative)
    if listing.returncode != 0:
        raise BuildError(f"git ls-tree failed for {relative}: {listing.stderr.strip()}")
    listed = listing.stdout.split()
    if len(listed) < 3:
        raise BuildError(f"{relative} is not in commit {commit}")
    mode, kind, digest = listed[0], listed[1], listed[2]
    if mode == "120000":
        raise BuildError(f"{relative} is a symbolic link in commit {commit}, which the build refuses")
    if kind != "blob":
        raise BuildError(f"{relative} is not a file in commit {commit}")
    blob = subprocess.run([git_exe(), "-C", str(root), "cat-file", "blob", digest],
                          capture_output=True, check=False, env=GIT_ENV)
    if blob.returncode != 0:
        raise BuildError(f"git cat-file failed for {relative}: {blob.stderr.decode(errors='replace').strip()}")
    return blob.stdout


def resolve_fixture(root: Path, allow_uncommitted: bool) -> tuple[str, bool]:
    """The commit of this repository, and whether the fixture's input files are unchanged from it.
    Only the files the build reads count: an uncommitted README does not make a build unverified."""
    if not is_work_tree(root):
        raise BuildError(f"this repository is not a git work tree at {root}; the fixture needs it")
    head = git(root, "rev-parse", "HEAD")
    if head.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", head.stdout.strip()):
        raise BuildError("git cannot resolve a valid fixture HEAD")
    commit = head.stdout.strip()
    inputs = [f"{FIXTURE_DIRECTORY}/{name}" for name in FIXTURE_FILES]
    status = git(root, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all", "--", *inputs)
    if status.returncode != 0:
        raise BuildError(f"git cannot read fixture status: {status.stderr.strip()}")
    if not status.stdout.strip():
        return commit, True
    if not allow_uncommitted:
        raise BuildError(f"the fixture's input files in {FIXTURE_DIRECTORY} have uncommitted changes; "
                         "commit them or pass --allow-uncommitted")
    return commit, False


def check_platform_pin(ini_text: str, lock_text: str, pio_env: str, *, project_production: bool = False) -> None:
    """The fixture must ask for the espressif32 platform the fetch stage installs: the one the
    firmware's lock pins. A mismatch is refused, naming both versions."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(ini_text)
    requested = next((parser.get(section, "platform") for section in (f"env:{pio_env}", "env")
                      if parser.has_option(section, "platform")), "")
    name, _, asked = requested.partition("@")
    project = "production project" if project_production else "fixture"
    if name != "espressif32" or not asked:
        raise BuildError(f"the {project}'s platformio.ini names no espressif32 platform for {pio_env}")
    pinned = PLATFORM_IN_LOCK.findall(lock_text)
    if len(pinned) != 1:
        raise BuildError("the firmware lock must name exactly one espressif32 platform")
    if pinned[0] != asked and project_production:
        raise BuildError(f"the production project asks for espressif32 {asked}, but Trace pins {pinned[0]}")
    if pinned[0] != asked:
        raise BuildError(f"the fixture asks for espressif32 {asked}, but the firmware's pin, which the fetch "
                         f"stage installs, is espressif32 {pinned[0]}; make the fixture's platformio.ini match")


def copy_controller_sources(firmware_export: Path, dest: Path) -> None:
    """The three controller files, exactly as the firmware source has them; a missing or linked one is refused."""
    dest.mkdir(parents=True, exist_ok=True)
    for name in CONTROLLER_FILES:
        origin = firmware_export / CONTROLLER_DIRECTORY / name
        if not origin.is_file():
            raise BuildError(f"the firmware source has no {CONTROLLER_DIRECTORY}/{name}")
        if origin.is_symlink():
            raise BuildError(f"the firmware source holds a symbolic link, which the build refuses: {CONTROLLER_DIRECTORY}/{name}")
        shutil.copy2(origin, dest / name)


def write_fixture_project(project: Path, root: Path, commit: str | None, firmware_export: Path) -> None:
    """The fixture's build project: its own files from the commit (or the working copy when
    uncommitted), and the controller sources from the firmware source."""
    project.mkdir(parents=True)
    for name in FIXTURE_FILES:
        target = project / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(read_working_fixture(root, name) if commit is None
                           else read_committed_fixture(root, commit, name))
    copy_controller_sources(firmware_export, project / "src")


def public_point(pem: str) -> bytes:
    """The affine X||Y of an uncompressed P-256 public key: the key's numbers, not its text."""
    found = PUBLIC_BLOCK.search(pem)
    if found is None:
        raise BuildError("the public key is not a PEM block")
    der = base64.b64decode("".join(found.group(1).split()))
    if len(der) < 68 or der[-68:-64] != b"\x03\x42\x00\x04":
        raise BuildError("the public key is not an uncompressed P-256 key")
    return der[-64:]


def release_point(source: Path) -> bytes | None:
    header = source / KEY_HEADER
    if not header.is_file():
        return None
    found = PUBLIC_BLOCK.search(header.read_text(encoding="utf-8"))
    return None if found is None else public_point(found.group(0))


def check_input_paths(key_dir: Path, out_dir: Path) -> None:
    key_dir, out_dir = key_dir.resolve(), out_dir.resolve()
    if key_dir.is_relative_to(out_dir) or out_dir.is_relative_to(key_dir):
        raise BuildError("the output directory and the key directory must not be inside one another")


def check_key_dir(key_dir: Path, source: Path) -> KeyDir:
    if ":" in str(key_dir):
        raise BuildError(f"the key directory path contains a colon, which a Docker volume argument cannot carry: {key_dir}")
    if key_dir.is_symlink():
        raise BuildError(f"the key directory is a symbolic link, which is refused: {key_dir}")
    require_outside_git(key_dir, KEY_DIRECTORY)
    if key_dir.exists() and not key_dir.is_dir():
        raise BuildError(f"the key directory is not a directory: {key_dir}")
    if not key_dir.exists() or not any(key_dir.iterdir()):
        return KeyDir.CREATE
    entries = list(key_dir.iterdir())
    for entry in entries:
        if entry.is_symlink():
            raise BuildError(f"the key directory holds a symbolic link, which is refused: {entry.name}")
    dir_mode = key_dir.lstat().st_mode & 0o777
    if dir_mode & 0o077:
        raise BuildError(f"the key directory has group or other permission bits (mode {dir_mode:04o}): {key_dir}; "
                         f"run: chmod go-rwx {shlex.quote(str(key_dir))}")
    names = {entry.name for entry in entries}
    if names < KEY_FILES:
        raise BuildError(f"a failed key generation left part of a key pair in {key_dir}; "
                         "delete that directory and run again")
    if names != KEY_FILES:
        raise BuildError(f"key directory is not a synthetic test key directory: {key_dir}")
    private = key_dir / PRIVATE_KEY_NAME
    private_mode = private.lstat().st_mode & 0o777
    if private_mode & 0o077:
        raise BuildError(f"the private test key has group or other permission bits (mode {private_mode:04o}): {private}; "
                         f"run: chmod go-rwx {shlex.quote(str(private))}")
    try:
        kind, digest = pins.parse_kind((key_dir / "KIND").read_text(encoding="utf-8"))
    except ValueError:
        raise BuildError(f"key directory is not a synthetic test key directory (KIND lacks a digest): {key_dir}") from None
    public = (key_dir / "test-ota-public.pem").read_bytes()
    if kind != pins.KEY_KIND or digest != hashlib.sha256(public).hexdigest():
        raise BuildError(f"key directory is not a synthetic test key directory (digest mismatch): {key_dir}")
    release = release_point(source)
    try:
        point = public_point(public.decode("utf-8")) if release is not None else None
    except ValueError as error:
        raise BuildError(f"the public key file is not a PEM public key: {error}") from None
    if release is not None and point == release:
        raise BuildError("the key directory holds the release verification key from the source's "
                         "include/ota_public_key.h; refusing it")
    return KeyDir.EXISTING


def check_key_dir_writable(key_dir: Path, arch: str, image: str, log: Path) -> None:
    """Refuse a key directory the container cannot write, before any key is generated."""
    try:
        run_logged(docker_run_argv(arch, f"trace-esp32-firmware-probe-{os.getpid()}", image,
                                   ["sh", "-c", "test -w /keys"], mounts=(f"{key_dir}:/keys",)), log)
    except BuildError as error:
        raise BuildError(
            f"the build container cannot write to {key_dir}. On Colima only $HOME is shared "
            "with the VM, so keep the key directory under your home directory."
        ) from error


def create_key_pair(key_dir: Path, arch: str, image: str, log: Path) -> None:
    key_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(key_dir, 0o700)
    check_key_dir_writable(key_dir, arch, image, log)
    run_logged(docker_run_argv(arch, f"trace-esp32-firmware-keygen-{os.getpid()}", image,
                               ["python", "/tool/keygen.py", "/keys"], mounts=(f"{key_dir}:/keys",)), log)


def version_sources(firmware: Path, scratch: Path, public_pem: str, version: str) -> Path:
    copy = scratch / f"src-{version}"
    shutil.copytree(firmware, copy)
    key_path = copy / KEY_HEADER
    key_path.write_text(key_header(key_path.read_text(encoding="utf-8"), public_pem), encoding="utf-8")
    version_path = copy / VERSION_HEADER
    version_path.write_text(version_header(version_path.read_text(encoding="utf-8"), version), encoding="utf-8")
    return copy


def check_pair(key_dir: Path, arch: str, pairs: Path, check: Path, image: str, log: Path) -> None:
    """Run the pair check in the fetch image; the target comes from the two build records."""
    run_logged(docker_run_argv(
        arch, f"trace-esp32-firmware-pair-check-{os.getpid()}", image,
        ["python", "/tool/pair_check.py",
         "--image", "1.1.0=/images/test-1.1.0/firmware.bin",
         "--image", "1.1.1=/images/test-1.1.1/firmware.bin",
         "--record", "1.1.0=/images/test-1.1.0/build.json",
         "--record", "1.1.1=/images/test-1.1.1/build.json",
         "--keys", "/keys", "--manifest-out", "/out/test-1.1.1.manifest.json",
         "--results-out", "/out/pair-check.json"],
        mounts=(f"{key_dir}:/keys:ro", f"{pairs}:/images:ro", f"{check}:/out"),
    ), log)


def run_build_test_pair(source: Path, profile_name: str, key_dir: Path, out_dir: Path, options: Options) -> None:
    profile = load_profile(profile_name)
    if profile["source_config"] == "fixture":
        raise BuildError(f"a fixture has no update to sign: {profile_name} is a fixture; a test pair takes a "
                         "repository or derived profile")
    subject = subject_word(profile, test_key=True)
    source = absolute(source)
    key_dir = absolute(key_dir)
    out_dir = absolute(out_dir)
    check_input_paths(key_dir, out_dir)
    prepare_empty_dir(out_dir, OUTPUT_DIRECTORY)
    key_state = check_key_dir(key_dir, source)
    if not (source / KEY_HEADER).is_file():
        raise BuildError(f"the source has no {KEY_HEADER}; the test pair needs that header to refuse the release key")
    commit, verified = resolve_source(source, options.allow_uncommitted)
    with scratch_directory() as scratch:
        workspace = make_workspace(scratch, options.no_cache)
        export_source(source, workspace.source_context, commit if verified else None)
        arch = docker_arch()
        write_context(workspace, arch, profile)
        image = build_fetch_image(workspace, arch)
        if key_state is KeyDir.CREATE:
            create_key_pair(key_dir, arch, image, workspace.log)
        public_pem = (key_dir / "test-ota-public.pem").read_text(encoding="utf-8")
        pair_key_sha = hashlib.sha256((key_dir / "test-ota-public.pem").read_bytes()).hexdigest()
        pairs = scratch / "pairs"
        for version in TEST_VERSIONS:
            copy = version_sources(workspace.source_context, scratch, public_pem, version)
            spec = BuildSpec(
                profile=profile["name"], pio_env=profile["pio_env"], pio_config=profile_config_path(profile),
                arch=arch, base_image=base_image(),
                commit=commit, verified=False, subject=subject,
                test_key_sha256=pair_key_sha,
                substituted=(KEY_HEADER, VERSION_HEADER), source_tree_sha256=tree_sha256(copy, CACHE_NAMES),
                expected_version=version,
            )
            build_firmware(replace(workspace, source_context=copy), spec, pairs / f"test-{version}")
        check = scratch / "check"
        check.mkdir()
        check_pair(key_dir, arch, pairs, check, image, workspace.log)
        for version in TEST_VERSIONS:
            copy_outputs(pairs / f"test-{version}", out_dir / f"test-{version}")
            print(f"test-{version}:")
            print_summary(pairs / f"test-{version}" / "build.json", profile)
        shutil.copy2(check / "test-1.1.1.manifest.json", out_dir / "test-1.1.1.manifest.json")
        shutil.copy2(check / "pair-check.json", out_dir / "pair-check.json")


def parse_arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--no-cache", action="store_true",
                        help="rebuild the fetch stage once, and the build and out stages, without cache")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", parents=[shared])
    build.add_argument("--allow-uncommitted", action="store_true",
                       help="build a source with uncommitted changes; build.json says it is not verified")
    build.add_argument("source", type=Path)
    build.add_argument("profile")
    build.add_argument("out_dir", type=Path)
    fixture = commands.add_parser("build-fixture", parents=[shared])
    fixture.add_argument("--allow-uncommitted", action="store_true",
                         help="build with uncommitted changes in the firmware source or in the fixture files; "
                              "build.json says each one is not verified")
    fixture.add_argument("source", type=Path)
    fixture.add_argument("out_dir", type=Path)
    fixture.add_argument("--acceptance-profile")
    pair = commands.add_parser("build-test-pair", parents=[shared])
    pair.add_argument("--allow-uncommitted", action="store_true",
                      help="build a source with uncommitted changes; build.json says it is not verified")
    pair.add_argument("source", type=Path)
    pair.add_argument("profile")
    pair.add_argument("key_dir", type=Path)
    pair.add_argument("out_dir", type=Path)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_arguments(argv)
    options = Options(allow_uncommitted=args.allow_uncommitted, no_cache=args.no_cache)
    try:
        if args.command == "build":
            run_build(args.source, args.profile, args.out_dir, options)
        elif args.command == "build-fixture":
            run_build_fixture(args.source, args.out_dir, options, args.acceptance_profile)
        else:
            run_build_test_pair(args.source, args.profile, args.key_dir, args.out_dir, options)
    except BuildError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
