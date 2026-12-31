"""Assemble evidence; caller-named directories are the trust boundary."""

import hashlib
import json
import os
import re
import stat
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from tracecad import evidence, lab_evidence, pintrace
from tracecad.esp32.acceptance_profile import (
    MAX_PROFILE_BYTES,
    AcceptanceProfile,
    parse_profile,
)
from tracecad.evidence import Method, SubjectKind, Target, _json_loads


def _read_file(path: Path, *, limit: int, allow_empty: bool = False) -> bytes:
    if path.is_symlink():
        raise ValueError("input is a symbolic link")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("input is not a regular file")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("input is too large")
    if not data and not allow_empty:
        raise ValueError("input is empty")
    return data


def _hash_file(path: Path, *, limit: int) -> str:
    if path.is_symlink():
        raise ValueError("input is a symbolic link")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    result = hashlib.sha256()
    size = 0
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("input is not a regular file")
        while chunk := stream.read(min(1024 * 1024, limit - size + 1)):
            size += len(chunk)
            if size > limit:
                raise ValueError("input is too large")
            result.update(chunk)
    if not size:
        raise ValueError("input is empty")
    return result.hexdigest()


# The build's own record (tools/esp32/firmware, "build.json"): the outputs the commands use, and the claims it makes.
BUILD_RECORD = "build.json"
BUILD_OUTPUTS = ("firmware.bin", "firmware.elf", "bootloader.bin", "partitions.bin")
CONTROLLER_SOURCES = ("relay_controller.cpp", "relay_controller.h", "pulse_state.h")
# Bound build metadata before parsing.
BUILD_RECORD_LIMIT = 1024 * 1024
# Flash parts cannot exceed the largest supported flash capacity.
FLASH_PART_LIMIT = 16 * 1024 * 1024
# ELF debug information can be much larger than a flash image.
ELF_LIMIT = 256 * 1024 * 1024
# Bound the size of each controller or fixture source.
SOURCE_FILE_LIMIT = 1024 * 1024
# Bound the JSON model catalog before parsing.
MODELS_LIMIT = 4 * 1024 * 1024
# Bound source metadata before parsing.
SOURCE_LOCK_LIMIT = 64 * 1024
# Bound the list of patch names before parsing.
SERIES_LIMIT = 64 * 1024
# Bound an individual patch before hashing.
PATCH_LIMIT = 4 * 1024 * 1024
# Bound the aggregate hashing work for a patch series.
SERIES_TOTAL_LIMIT = 64 * 1024 * 1024
# Limit repeated patch entries as well as distinct patches.
SERIES_MAX_PATCHES = 256
VERSION_PATTERN = r"(?:0|[1-9][0-9]{0,3})\.(?:0|[1-9][0-9]{0,3})\.(?:0|[1-9][0-9]{0,3})"
# Where the record's firmware version came from: only the image's own marker verifies the running version.
VERSION_ORIGINS = ("image-marker", "unknown", "not-applicable")


# The tool's subject words (tools/esp32/firmware/container/record_build.py) and the evidence's subject kinds.
RECORD_SUBJECTS = {"firmware-image": "production-image", "profile-image": "profile-image",
                   "test-key-image": "test-key-image", "fixture": "fixture"}


class BuildRecord(NamedTuple):
    sha256: str
    tool_content_sha256: str | None
    # The firmware repository's commit (the controller files) and, for a fixture, this repository's commit of the
    # fixture's own files, as the record states them.
    source_commit_verified: bool
    fixture_commit_verified: bool | None
    # What the record verifies: a fixture only when both flags are true; otherwise the source commit's flag.
    verified: bool
    # The subject kind the record names, or None when it names none (a production build).
    kind: SubjectKind | None
    # A fixture's controller sources, name to SHA-256, as the record lists them; None for other records.
    controller_sources: dict[str, str] | None = None
    # The dotted version compiled into the image, as the record states it; None when the record has none.
    firmware_version: str | None = None
    # A fixture's own commit, as the record states it (this repository's commit of the fixture's files).
    fixture_commit: str | None = None
    # A read record has a profile; the other fields may be absent in older or non-test-key records.
    profile: str | None = None
    manifest_target: str | None = None
    test_key_public_sha256: str | None = None
    firmware_image_sha256: str | None = None
    outputs: dict[str, str] | None = None
    validated_sources: dict[str, str] | None = None
    # The toolchain the build record states, as name and version pairs; None when the record states none.
    toolchain: dict[str, str] | None = None
    acceptance_profile: AcceptanceProfile | None = None


def build_record_intervention(record: BuildRecord) -> evidence.Intervention:
    """Names the build's record, and every flag it states, so a reader sees where the verified claim comes from."""
    tool = record.tool_content_sha256 or "none"
    flags = f"source_commit_verified={_word(record.source_commit_verified)}"
    checked = "the outputs' sha256 and the source commit"
    if record.fixture_commit_verified is not None:
        flags += (f", fixture_commit {record.fixture_commit or 'none'}"
                  f", fixture_commit_verified={_word(record.fixture_commit_verified)}")
        checked += " and the fixture sources' sha256"
    if record.acceptance_profile is not None:
        checked += f" and acceptance profile sha256 {record.acceptance_profile.sha256}"
    return evidence.Intervention(id="build-record", kind="environment",
                                 description=f"build record sha256 {record.sha256}: checked against it, {checked}; "
                                             f"the record is not signed, so this shows consistency only, not where the build came from; "
                                             f"tool content sha256 {tool}; {flags}")


def _word(flag: bool) -> str:
    return "true" if flag else "false"


def _check_production_record(data: dict, image: bytes) -> None:
    profile = data.get("production_profile")
    if type(profile) is not dict or set(profile) != {"pio_env", "version_marker", "target_marker"}:
        raise ValueError("build record production profile is malformed")
    env = profile["pio_env"]
    markers = [profile["version_marker"], profile["target_marker"]]
    if type(env) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", env):
        raise ValueError("build record production environment is malformed")
    if any(type(marker) is not str or not re.fullmatch(r"[\x20-\x7e]{1,64}", marker) for marker in markers):
        raise ValueError("build record production markers are malformed")
    if (markers[0] in markers[1] or markers[1] in markers[0]
            or any(markers[0].endswith(markers[1][:size]) or markers[1].endswith(markers[0][:size])
                   for size in range(1, min(map(len, markers))))):
        raise ValueError("build record production markers overlap")
    digest = hashlib.sha256((json.dumps(profile, sort_keys=True) + "\n").encode()).hexdigest()
    pins = data.get("production_pins_sha256")
    commit = data.get("source_commit")
    if (digest != data.get("production_profile_sha256") or env != data.get("pio_env")
            or type(pins) is not str or not re.fullmatch(r"[0-9a-f]{64}", pins)
            or type(commit) is not str or not re.fullmatch(r"[0-9a-f]{40}", commit)
            or data.get("source_commit_verified") is not True or data.get("subject") != "firmware-image"
            or data.get("source_dirty") is not False
            or data.get("firmware_version_from") != "image-marker"
            or data.get("manifest_target_from") != "image-marker"):
        raise ValueError("build record production metadata is inconsistent")
    for prefix, field, pattern, limit in (
        (markers[0], "firmware_version", VERSION_PATTERN, 14),
        (markers[1], "manifest_target", r"[a-z0-9](?:[a-z0-9_-]{0,29}[a-z0-9])?", 31),
    ):
        marker = prefix.encode("ascii")
        found = image.find(marker)
        if found < 0 or image.find(marker, found + 1) != -1:
            raise ValueError("build record production image marker is not unique")
        start = found + len(marker)
        end = image.find(b"\0", start, start + limit + 1)
        value = image[start:end].decode("ascii", "replace") if end >= 0 else ""
        if not re.fullmatch(pattern, value) or value != data.get(field):
            raise ValueError("build record production image marker does not match")


def read_build_record(build: Path, source_commit: str | None) -> BuildRecord | None:
    """The build directory's record, checked against its outputs and the source commit; None when there is none.

    A record that names another commit, or an output whose bytes differ from the record's SHA-256, is refused.
    """
    path = build / BUILD_RECORD
    if not os.path.lexists(path):
        return None
    try:
        raw = _read_file(path, limit=BUILD_RECORD_LIMIT)
        data = _json_loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        raise ValueError("build record is unreadable") from None
    if type(data) is not dict:
        raise ValueError("build record is malformed")
    commit = data.get("source_commit")
    if commit is None:
        raise ValueError("build record has no source commit")
    if source_commit is not None and commit != source_commit:
        raise ValueError("build record names another source commit")
    outputs = data.get("outputs")
    if outputs is None:
        raise ValueError("build record has no output list")
    if type(outputs) is not dict or set(outputs) != set(BUILD_OUTPUTS):
        raise ValueError("build record output list is malformed")
    for name in BUILD_OUTPUTS:
        entry = outputs.get(name)
        if (type(entry) is not dict or type(entry.get("sha256")) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            raise ValueError("build output does not match its build record")
    verified = data.get("source_commit_verified")
    if type(verified) is not bool:
        raise ValueError("build record does not state whether the commit was verified")
    word = data.get("subject")
    if word is not None and (type(word) is not str or word not in RECORD_SUBJECTS):
        raise ValueError("build record names an unknown subject kind")
    kind = RECORD_SUBJECTS[word] if word is not None else None
    fixture_verified = None
    if kind == "fixture":
        # A fixture is verified only when both its firmware commit and its own commit are verified.
        fixture_verified = data.get("fixture_commit_verified") is True
        claim = verified and fixture_verified
    else:
        claim = verified
    tool = data.get("tool_content_sha256")
    if not (type(tool) is str and re.fullmatch(r"[0-9a-f]{64}", tool)):
        tool = None
    fixture_commit = data.get("fixture_commit") if kind == "fixture" else None
    if fixture_commit is not None and not (type(fixture_commit) is str and re.fullmatch(r"[0-9a-f]{40}", fixture_commit)):
        raise ValueError("build record names a malformed fixture commit")
    controllers = data.get("controller_sources") if kind == "fixture" else None
    if kind == "fixture" and controllers is None:
        raise ValueError("build record lists no controller sources")
    if controllers is not None and (type(controllers) is not dict or not all(
            type(name) is str and type(digest) is str and re.fullmatch(r"[0-9a-f]{64}", digest)
            for name, digest in controllers.items())):
        raise ValueError("build record lists its controller sources in a malformed way")
    if controllers is not None and data.get("profile") != "fixture-profile-rmt" and set(controllers) != set(CONTROLLER_SOURCES):
        raise ValueError("build record lists incorrect controller sources")
    version = data.get("firmware_version")
    if version is not None and not (type(version) is str and re.fullmatch(VERSION_PATTERN, version)):
        raise ValueError("build record names a malformed firmware version")
    origin = data.get("firmware_version_from")
    if origin is not None and origin not in VERSION_ORIGINS:
        raise ValueError("build record names an unknown firmware version origin")
    if origin != "image-marker":
        # Only the image's own marker verifies the version; a record without the origin is from an older tool.
        version = None
    profile, target = data.get("profile"), data.get("manifest_target")
    test_key = data.get("test_key_public_sha256")
    if type(profile) is not str or not re.fullmatch(evidence.TARGET_PATTERN, profile):
        raise ValueError("build record has a missing or malformed profile")
    if profile != "project-production" and any(
            name in data for name in ("production_profile", "production_profile_sha256", "production_pins_sha256")):
        raise ValueError("build record production metadata has an incorrect build profile")
    acceptance = None
    if profile == "fixture-profile-rmt":
        if kind != "fixture":
            raise ValueError("build record acceptance profile requires a fixture")
        if (type(data.get("fixture_commit_verified")) is not bool
                or fixture_commit != commit or fixture_verified != verified):
            raise ValueError("build record acceptance profile names inconsistent source snapshots")
        metadata = data.get("acceptance_profile")
        if type(metadata) is not dict or set(metadata) != {"sha256", "file_sha256"}:
            raise ValueError("build record acceptance profile is missing or malformed")
        try:
            directory = os.open(build, _DIR_FLAGS)
            try:
                profile_data = _read_child(directory, "acceptance.json", MAX_PROFILE_BYTES)
                acceptance = parse_profile(profile_data)
            finally:
                os.close(directory)
        except (OSError, ValueError):
            raise ValueError("build record acceptance profile is unreadable") from None
        if metadata["sha256"] != acceptance.sha256 or metadata["file_sha256"] != hashlib.sha256(profile_data).hexdigest():
            raise ValueError("build record acceptance profile digest does not match")
        if data.get("pio_env") != acceptance.target:
            raise ValueError("build record acceptance profile target does not match pio environment")
        if set(controllers) != set(acceptance.sources):
            raise ValueError("build record acceptance profile source list does not match")
    elif "acceptance_profile" in data or os.path.lexists(build / "acceptance.json"):
        raise ValueError("build record acceptance profile has an incorrect build profile")
    if target is not None and type(target) is not str:
        raise ValueError("build record names a malformed target")
    if test_key is not None and not (type(test_key) is str and re.fullmatch(r"[0-9a-f]{64}", test_key)):
        raise ValueError("build record names a malformed test key identification")
    toolchain = data.get("toolchain")
    if toolchain is not None and not (type(toolchain) is dict and all(
            type(name) is str and type(value) is str for name, value in toolchain.items())):
        raise ValueError("build record names a malformed toolchain")
    for name in BUILD_OUTPUTS:
        if profile == "project-production" and name == "firmware.bin":
            image = _read_file(build / name, limit=FLASH_PART_LIMIT)
            digest = hashlib.sha256(image).hexdigest()
            _check_production_record(data, image)
        else:
            digest = _hash_file(build / name, limit=ELF_LIMIT if name == "firmware.elf" else FLASH_PART_LIMIT)
        if outputs[name]["sha256"] != digest:
            raise ValueError("build output does not match its build record")
    result = BuildRecord(sha256=hashlib.sha256(raw).hexdigest(), tool_content_sha256=tool,
                       source_commit_verified=verified, fixture_commit_verified=fixture_verified,
                       verified=claim, kind=kind, controller_sources=controllers, firmware_version=version,
                       fixture_commit=fixture_commit, profile=profile, manifest_target=target,
                       test_key_public_sha256=test_key, firmware_image_sha256=outputs["firmware.bin"]["sha256"],
                       outputs={name: outputs[name]["sha256"] for name in BUILD_OUTPUTS}, toolchain=toolchain,
                       acceptance_profile=acceptance)
    return check_fixture_sources(result, build / "sources") if acceptance else result


def check_fixture_sources(record: BuildRecord, sources: Path) -> BuildRecord:
    """A fixture's sources directory must hold exactly the files the record lists, with the record's SHA-256 each."""
    if record.acceptance_profile is not None:
        return record._replace(validated_sources=_check_profile_sources(
            record.controller_sources, record.acceptance_profile, sources))
    if record.controller_sources is None:
        raise ValueError("build record lists no controller sources")
    if set(record.controller_sources) != set(CONTROLLER_SOURCES):
        raise ValueError("build record lists incorrect controller sources")
    remaining = set(CONTROLLER_SOURCES)
    try:
        with os.scandir(sources) as entries:
            for entry in entries:
                if entry.name not in remaining:
                    raise ValueError(f"fixture sources contain {entry.name}, which the build record does not list")
                remaining.remove(entry.name)
    except FileNotFoundError:
        raise ValueError("fixture sources directory is missing") from None
    except OSError:
        raise ValueError("fixture sources directory cannot be read") from None
    if remaining:
        raise ValueError(f"fixture source {min(remaining)} is missing from the sources directory")
    for name, digest in record.controller_sources.items():
        if _hash_file(sources / name, limit=SOURCE_FILE_LIMIT) != digest:
            raise ValueError(f"fixture source {name} differs from its build record")
    return record._replace(validated_sources=dict(record.controller_sources))


def _check_profile_sources(expected: dict[str, str] | None, profile: AcceptanceProfile, sources: Path) -> dict[str, str]:
    if expected is None or set(expected) != set(profile.sources):
        raise ValueError("acceptance profile source list does not match")
    found = {}

    def visit(directory: int, prefix: str) -> None:
        with os.scandir(directory) as entries:
            for entry in entries:
                name = f"{prefix}{entry.name}"
                if entry.is_dir(follow_symlinks=False):
                    if not any(path.startswith(name + "/") for path in expected):
                        raise ValueError("acceptance profile contains an undeclared directory")
                    child = os.open(entry.name, _DIR_FLAGS, dir_fd=directory)
                    try:
                        visit(child, name + "/")
                    finally:
                        os.close(child)
                else:
                    if name not in expected:
                        raise ValueError("acceptance profile contains an undeclared source")
                    found[name] = hashlib.sha256(_read_child(directory, entry.name, SOURCE_FILE_LIMIT)).hexdigest()

    try:
        _require_dir_fd()
        directory = os.open(sources, _DIR_FLAGS)
        try:
            visit(directory, "")
        finally:
            os.close(directory)
    except OSError:
        raise ValueError("acceptance profile sources are unreadable") from None
    if found != expected:
        raise ValueError("acceptance profile sources do not match the build record")
    return found



def subject(
    kind: SubjectKind, target: Target, *, build_record: BuildRecord,
    source_commit: str, source_commit_verified: bool, toolchain: Mapping[str, str],
) -> evidence.Subject:
    outputs = build_record.outputs
    if outputs is None or (kind == "fixture" and build_record.validated_sources is None):
        raise ValueError("Invalid subject")
    try:
        return evidence.Subject(
            kind=kind, target=target, silicon_variant="emulated-esp32-dual-core",
            firmware_sha256=outputs["firmware.bin"], elf_sha256=outputs["firmware.elf"],
            bootloader_sha256=outputs["bootloader.bin"], partitions_sha256=outputs["partitions.bin"], source_commit=source_commit,
            source_commit_verified=source_commit_verified,
            controller_sources_sha256=build_record.validated_sources, toolchain=dict(toolchain),
        )
    except ValueError:
        pass
    raise ValueError("Invalid subject")


_DIR_FD_SUPPORTED = (
    all(function in os.supports_dir_fd for function in (os.open, os.stat, os.mkdir, os.link, os.unlink))
    and os.stat in os.supports_follow_symlinks
    and os.link in os.supports_follow_symlinks
)
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


class InputTooLarge(ValueError):
    pass


def _require_dir_fd() -> None:
    if not _DIR_FD_SUPPORTED or not getattr(os, "O_DIRECTORY", 0) or not getattr(os, "O_NOFOLLOW", 0):
        raise OSError("Descriptor-relative operations are unavailable")


def _read_child(directory: int, name: str, limit: int) -> bytes:
    """Read a bounded regular file under the directory descriptor."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("input is not a regular file")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise InputTooLarge("input is too large")
    return data


def patch_series_sha256(patches: Path) -> str:
    _require_dir_fd()
    directory = os.open(patches, _DIR_FLAGS)
    try:
        return _patch_series(directory)
    finally:
        os.close(directory)


def _patch_series(directory: int) -> str:
    try:
        series = _read_child(directory, "series", SERIES_LIMIT)
    except ValueError:
        raise ValueError("Invalid patch series") from None
    result = hashlib.sha256(series)
    count = total = 0
    for line in series.split(b"\n"):
        if line and line[-1] in b" \t\r\v\f":
            raise ValueError("Invalid patch series")
        if not line or line.startswith(b"#"):
            continue
        if not re.fullmatch(rb"[a-zA-Z0-9][a-zA-Z0-9._+-]*\.patch", line):
            raise ValueError("Invalid patch series")
        count += 1
        if count > SERIES_MAX_PATCHES:
            raise ValueError("Invalid patch series")
        try:
            patch = _read_child(directory, line.decode("ascii"), min(PATCH_LIMIT, SERIES_TOTAL_LIMIT - total))
        except ValueError:
            raise ValueError("Invalid patch series") from None
        except OSError:
            patch = None
        if patch is None:
            raise ValueError("Unreadable patch in series")
        total += len(patch)
        result.update(patch)
    return result.hexdigest()


def emulator(qemu: Path, *, binary_sha256: str, options: Sequence[str], seed: int) -> evidence.Emulator:
    if not isinstance(binary_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", binary_sha256):
        raise ValueError("invalid emulator binary SHA-256")
    _require_dir_fd()
    directory = os.open(qemu, _DIR_FLAGS)
    try:
        try:
            raw = _read_child(directory, "source.lock", SOURCE_LOCK_LIMIT)
            lock = evidence._json_loads(raw.decode("utf-8"))
            commit = lock["qemu"]["commit"]
        except (ValueError, KeyError, TypeError):
            commit = None
        if commit is None:
            raise ValueError("Invalid source lock")
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("invalid QEMU commit")
        patches = os.open("patches", _DIR_FLAGS, dir_fd=directory)
        try:
            patch_digest = _patch_series(patches)
        finally:
            os.close(patches)
    finally:
        os.close(directory)
    try:
        return evidence.Emulator(base_commit=commit, patch_series_sha256=patch_digest,
                                 binary_sha256=binary_sha256, options=list(options), seed=seed)
    except ValueError:
        pass
    raise ValueError("Invalid emulator")


def models(path: Path) -> list[evidence.Model]:
    try:
        raw = _read_file(path, limit=MODELS_LIMIT)
        data = evidence._json_loads(raw.decode("utf-8"))
        return _models(data)
    except (ValueError, TypeError):
        pass
    raise ValueError("Invalid models file")


def _models(data) -> list[evidence.Model]:
    if not isinstance(data, list):
        raise ValueError("models must be an array")  # noqa: TRY004
    result = []
    for model in data:
        if not isinstance(model, dict) or set(model) != {"name", "version", "validation", "rules"}:
            raise ValueError("invalid model shape")
        if not isinstance(model["rules"], list):
            raise ValueError("model rules must be an array")  # noqa: TRY004
        rules = []
        for rule in model["rules"]:
            if not isinstance(rule, dict) or set(rule) != {"id", "basis", "reference", "text"}:
                raise ValueError("invalid model rule shape")
            if any(not isinstance(rule[key], str) or not rule[key].strip() for key in ("reference", "text")):
                raise ValueError("model rule reference and text must be non-empty")
            rules.append(evidence.ModelRule(id=rule["id"], basis=rule["basis"]))
        result.append(evidence.Model(name=model["name"], version=model["version"],
                                     validation=model["validation"], rules=rules))
    return result


def assemble(
    *, method: Method, subject: evidence.Subject, emulator: evidence.Emulator,
    models: Sequence[evidence.Model], scenarios: Sequence[evidence.Scenario],
    interventions: Sequence[evidence.Intervention], limitations: Sequence[str] = (), created_at: str,
    network_suite: evidence.NetworkSuite | None = None,
) -> evidence.FirmwareEvidence:
    try:
        timestamp = datetime.fromisoformat(created_at)
        if timestamp.utcoffset() is None:
            raise ValueError("created_at requires an offset")
    except (TypeError, ValueError):
        timestamp = None
    if timestamp is None:
        raise ValueError("invalid created_at")
    try:
        exclusions = evidence.merged_exclusions(limitations)
        data = {
            "schema": "trace.firmware-evidence/1", "method": method,
            "subject": subject.model_dump(mode="json", warnings="error"),
            "emulator": emulator.model_dump(mode="json", warnings="error"),
            "models": [model.model_dump(mode="json", warnings="error") for model in models],
            "scenarios": [scenario.model_dump(mode="json", warnings="error") for scenario in scenarios],
            "interventions": [item.model_dump(mode="json", warnings="error") for item in interventions],
            "not_evidence_for": exclusions, "created_at": created_at,
        }
        if network_suite is not None:
            data["network_suite"] = network_suite.model_dump(mode="json", warnings="error")
        return evidence.FirmwareEvidence.model_validate(data)
    except (ValueError, TypeError):
        pass
    raise ValueError("Invalid evidence")


def _serialize(model, parse, digest, limit: int):
    try:
        text = json.dumps(model.model_dump(mode="json", by_alias=True, warnings="error"), sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
        content = text.encode("utf-8")
        if len(content) > limit:
            raise ValueError("Invalid serialized content")
        parsed = parse(text)
        json.dumps(parsed.model_dump(mode="json", by_alias=True), ensure_ascii=False).encode("utf-8")
        name = digest(model)
        if digest(parsed) != name or hashlib.sha256(content).hexdigest() != name:
            raise ValueError("Invalid serialized content")
        return name, content, parsed
    except (ValueError, TypeError, UnicodeError):
        pass
    raise ValueError("Invalid serialized content")


class _Store:
    def __init__(self, path: Path):
        self.path = path
        self.parent = None
        self.directory = None

    def __enter__(self):
        self.parent = os.open(self.path.parent, _DIR_FLAGS)
        try:
            try:
                self.directory = os.open(self.path.name, _DIR_FLAGS, dir_fd=self.parent)
            except FileNotFoundError:
                pass
            except OSError:
                if stat.S_ISLNK(os.stat(self.path.name, dir_fd=self.parent, follow_symlinks=False).st_mode):
                    raise ValueError("Store directory is a symbolic link") from None
                raise
        except BaseException:
            os.close(self.parent)
            raise
        return self

    def __exit__(self, *exc):
        if self.directory is not None:
            os.close(self.directory)
        os.close(self.parent)

    def create(self):
        if self.directory is None:
            try:
                os.mkdir(self.path.name, mode=0o700, dir_fd=self.parent)
            except FileExistsError:
                pass
            self.directory = os.open(self.path.name, _DIR_FLAGS, dir_fd=self.parent)
        self.verify()

    def verify(self):
        current = os.stat(self.path.name, dir_fd=self.parent, follow_symlinks=False)
        opened = os.fstat(self.directory)
        if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
            raise ValueError("Store directory changed")


def _check_existing(store: _Store, name: str, content: bytes) -> bool:
    if store.directory is None:
        return False
    store.verify()
    try:
        # One byte past the expected length is enough to detect a mismatch.
        existing = _read_child(store.directory, name, len(content))
    except FileNotFoundError:
        return False
    except InputTooLarge:
        raise ValueError("stored file content differs") from None
    if existing != content:
        raise ValueError("stored file content differs")
    return True


def _publish(store: _Store, name: str, content: bytes) -> None:
    store.verify()
    temporary = f".evidence-{uuid.uuid4().hex}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=store.directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        store.verify()
        try:
            os.link(temporary, name, src_dir_fd=store.directory, dst_dir_fd=store.directory,
                    follow_symlinks=False)
        except FileExistsError:
            if not _check_existing(store, name, content):
                raise ValueError("stored file disappeared")
        store.verify()
    finally:
        os.unlink(temporary, dir_fd=store.directory)


def write_blob(content: bytes, *, directory: Path) -> str:
    """Publish an observation file under its own SHA-256 in `directory`, with the same no-replace rules."""
    digest = hashlib.sha256(content).hexdigest()
    name = f"{digest}.jsonl"
    _require_dir_fd()
    with _Store(directory) as store:
        if _check_existing(store, name, content):
            return digest
        store.create()
        _publish(store, name, content)
    return digest


def _prepare(item: evidence.FirmwareEvidence, traces: Sequence[pintrace.PinTrace]):
    record_file = _serialize(item, evidence.parse, evidence.digest, lab_evidence.RECORD_LIMIT)
    _, _, parsed = record_file
    trace_files = [_serialize(trace, pintrace.parse, pintrace.digest, lab_evidence.TRACE_LIMIT) for trace in traces]
    try:
        lab_evidence.check_record_bounds(parsed)
    except ValueError:
        bounds_valid = False
    else:
        bounds_valid = True
    if not bounds_valid:
        raise ValueError("Invalid evidence bounds")
    if parsed.not_evidence_for[:len(evidence.FIXED_NOT_EVIDENCE_FOR)] != list(evidence.FIXED_NOT_EVIDENCE_FOR):
        raise ValueError("Missing fixed exclusions")
    referenced = {scenario.pin_trace_sha256 for scenario in parsed.scenarios if scenario.pin_trace_sha256 is not None}
    if referenced != {name for name, _, _ in trace_files}:
        raise ValueError("trace references do not match supplied traces")
    return record_file, trace_files


def validate(item: evidence.FirmwareEvidence, traces: Sequence[pintrace.PinTrace]) -> None:
    _prepare(item, traces)


_DEFAULT_VALIDATE = validate


def write(
    record: evidence.FirmwareEvidence, traces: Sequence[pintrace.PinTrace], *,
    evidence_dir: Path, pin_trace_dir: Path,
) -> str:
    if validate is not _DEFAULT_VALIDATE:
        validate(record, traces)
    (record_hash, record_bytes, _), trace_files = _prepare(record, traces)
    _require_dir_fd()
    with _Store(evidence_dir) as evidence_store, _Store(pin_trace_dir) as trace_store:
        files = [(trace_store, f"{name}.json", content) for name, content, _ in trace_files]
        files.append((evidence_store, f"{record_hash}.json", record_bytes))
        for store, name, content in files:
            _check_existing(store, name, content)
        evidence_store.create()
        trace_store.create()
        for store, name, content in files:
            if not _check_existing(store, name, content):
                _publish(store, name, content)
    return record_hash
