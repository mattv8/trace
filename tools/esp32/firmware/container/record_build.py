"""Write build.json for one build, inside the build container. Standard library only.

The record names the inputs and the outputs, and where the manifest target came
from: the image's own target marker, or the source's manifest literal for a commit
from before the marker existed. It holds no timestamps, so a repeat build writes
the same bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pins

ARTIFACTS = pins.ARTIFACTS
DEFAULT_PROFILE_JSON = Path("/profile/profile.json")
DEFAULT_PROFILE_INI = Path("/profile/profile.ini")
TOOL_PIN_NOTE = {
    "toolchain": "linux/aarch64 archive named by locks/linux-arm64.json; one source (the registry API)",
    "wheels": "aarch64 digests recorded from one download each; trust on first use",
}
MARKER = b"garage-door-opener:firmware-target:"
VERSION_MARKER = b"garage-door-opener:firmware-version:"
VERSION_TEXT = re.compile(r"(?:0|[1-9][0-9]{0,3})\.(?:0|[1-9][0-9]{0,3})\.(?:0|[1-9][0-9]{0,3})")
TARGET_NAME = re.compile(r"[a-z0-9](?:[a-z0-9_-]{0,29}[a-z0-9])?")
MANIFEST_TARGET = re.compile(r'snprintf\(manifest, sizeof\(manifest\), "([a-z0-9-]+)\\n%s')


class RecordError(Exception):
    """The build's inputs do not agree; the build fails with this message."""


@dataclass(frozen=True)
class RecordFacts:
    profile: str
    pio_env: str
    subject: str
    commit: str
    verified: bool
    base_image: str
    arch: str
    manifest_target: str | None
    manifest_target_from: str
    tool_sha256: str
    pins_from_tool_lock: dict
    platformio_core_version: str
    packages: list
    outputs: dict
    profile_ini_sha256: str | None = None
    profile_verification: dict | None = None
    source_tree_sha256: str | None = None
    test_key_sha256: str = ""
    substituted: tuple = field(default=())
    fixture: dict | None = None
    firmware_version: str | None = None
    firmware_version_from: str = "unknown"
    production_profile_sha256: str | None = None
    production_pins_sha256: str | None = None
    production_profile: dict | None = None


def marker_names(image: bytes) -> list[bytes]:
    """Every target name the image carries, each read up to the NUL that ends it."""
    names = []
    start = 0
    while (found := image.find(MARKER, start)) != -1:
        begin = found + len(MARKER)
        end = image.find(b"\0", begin)
        if end == -1:
            raise RecordError("the image's target marker is malformed: no NUL byte ends it")
        names.append(image[begin:end])
        start = end
    return names


def firmware_version(image: bytes) -> str | None:
    """The version the image's version marker names: the marker must occur once, and its text,
    up to the NUL that ends it, must be a version. Anything else is None."""
    if image.count(VERSION_MARKER) != 1:
        return None
    begin = image.index(VERSION_MARKER) + len(VERSION_MARKER)
    end = image.find(b"\0", begin)
    if end == -1:
        return None
    text = image[begin:end].decode("ascii", "replace")
    return text if VERSION_TEXT.fullmatch(text) else None


def production_profile(work: Path, env: str) -> tuple[dict, str]:
    try:
        with (work / "trace-production-profile.json").open("rb") as source:
            raw = source.read(4097)
        if len(raw) > 4096:
            raise ValueError("profile too large")

        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate profile key")
                result[key] = value
            return result

        profile = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        if type(profile) is not dict or set(profile) != {"pio_env", "version_marker", "target_marker"}:
            raise ValueError("invalid profile fields")
        if (type(profile["pio_env"]) is not str
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", profile["pio_env"])
                or profile["pio_env"] != env):
            raise ValueError("profile environment does not match")
        markers = [profile["version_marker"], profile["target_marker"]]
        if any(type(marker) is not str or not re.fullmatch(r"[\x20-\x7e]{1,64}", marker) for marker in markers):
            raise ValueError("invalid marker prefix")
        if (markers[0] in markers[1] or markers[1] in markers[0]
                or any(markers[0].endswith(markers[1][:size]) or markers[1].endswith(markers[0][:size])
                       for size in range(1, min(map(len, markers))))):
            raise ValueError("overlapping marker prefixes")
    except (OSError, ValueError, UnicodeError, RecursionError) as error:
        raise RecordError(f"invalid production profile: {error}") from None
    normalized = (json.dumps(profile, sort_keys=True) + "\n").encode("utf-8")
    return profile, hashlib.sha256(normalized).hexdigest()


def image_marker(image: bytes, prefix: str, pattern: re.Pattern, limit: int) -> str:
    marker = prefix.encode("ascii")
    found = image.find(marker)
    if found == -1 or image.find(marker, found + 1) != -1:
        raise RecordError(f"the image must contain marker {prefix!r} exactly once")
    begin = found + len(marker)
    end = image.find(b"\0", begin, begin + limit + 1)
    if end == -1:
        raise RecordError(f"the image's marker {prefix!r} is malformed")
    value = image[begin:end].decode("ascii", "replace")
    if not pattern.fullmatch(value):
        raise RecordError(f"the image's marker {prefix!r} is malformed")
    return value


def literal_target(source_text: str) -> str | None:
    found = MANIFEST_TARGET.search(source_text)
    return None if found is None else found.group(1)


def resolve_target(image: bytes, source_text: str) -> tuple[str | None, str]:
    """(target, origin). Origin is image-marker, source-literal, or unknown (target None)."""
    names = marker_names(image)
    if len(names) > 1:
        raise RecordError("the image holds more than one target marker")
    literal = literal_target(source_text)
    if names:
        name = names[0].decode("ascii", "replace")
        if TARGET_NAME.fullmatch(name) is None:
            raise RecordError(f"the image's target marker is malformed: {name!r}")
        if literal is not None and literal != name:
            raise RecordError(
                f"the image's target marker ({name}) and the source's manifest literal ({literal}) disagree"
            )
        return name, "image-marker"
    if literal is not None:
        return literal, "source-literal"
    return None, "unknown"


PRODUCTION_PIN_FILES = (
    "esptool-ci.txt", "install_toolchain.py", "linux-arm64.json", "platformio-ci.lock",
    "requirements-ci.txt", "requirements-pio.txt",
)


def production_pins_digest(directory: Path) -> str:
    """Hash the staged inputs with the same path and byte framing as the host tree digest."""
    digest = hashlib.sha256()
    for name in PRODUCTION_PIN_FILES:
        data = (directory / name).read_bytes()
        digest.update(name.encode() + b"\0" + len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()


def pins_from_tool_lock(arch: str, wheel_sources: dict[str, str], *, project_production: bool = False) -> dict:
    """Which pins came from the tool's own lock rather than the firmware's."""
    if arch != "arm64":
        return {"toolchain": "tool-lock" if project_production else "firmware-lock", "wheels": []}
    return {
        "toolchain": "tool-lock",
        "wheels": sorted(name for name, source in wheel_sources.items() if source == "tool"),
    }


def locked_packages(lock_text: str) -> list[dict]:
    packages = []
    for line in lock_text.splitlines():
        fields = line.split()
        if not fields:
            continue
        package_id, digest, url = fields
        parts = url.split("/")
        packages.append({"id": int(package_id), "name": parts[-3], "version": parts[-2], "sha256": digest})
    return sorted(packages, key=lambda package: package["name"])


def output_records(build_dir: Path) -> dict[str, dict]:
    records = {}
    for name in ARTIFACTS:
        data = (build_dir / name).read_bytes()
        records[name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    return records


def build_record(facts: RecordFacts) -> dict:
    record = {
        "build_arch": facts.arch,
        "manifest_target": facts.manifest_target,
        "manifest_target_from": facts.manifest_target_from,
        "outputs": facts.outputs,
        "packages": facts.packages,
        "pins_from_tool_lock": facts.pins_from_tool_lock,
        "pio_env": facts.pio_env,
        "platformio_core_version": facts.platformio_core_version,
        "profile": facts.profile,
        "source_commit": facts.commit or None,
        "source_commit_verified": facts.verified,
        "source_dirty": not facts.verified,
        "base_image": facts.base_image,
        "subject": facts.subject,
        "tool_content_sha256": facts.tool_sha256,
        "firmware_version": facts.firmware_version,
        "firmware_version_from": facts.firmware_version_from,
    }
    if facts.arch == "arm64":
        record["tool_pin_provenance"] = dict(TOOL_PIN_NOTE)
    if facts.source_tree_sha256:
        record["source_tree_sha256"] = facts.source_tree_sha256
    if facts.profile_ini_sha256:
        record["profile_ini_sha256"] = facts.profile_ini_sha256
    if facts.profile_verification is not None:
        record["profile_verification"] = facts.profile_verification
    if facts.production_profile_sha256 is not None:
        record["production_profile_sha256"] = facts.production_profile_sha256
    if facts.production_profile is not None:
        record["production_profile"] = facts.production_profile
    if facts.production_pins_sha256 is not None:
        record["production_pins_sha256"] = facts.production_pins_sha256
    if facts.test_key_sha256:
        record["test_key_public_sha256"] = facts.test_key_sha256
    if facts.substituted:
        record["substituted_headers"] = list(facts.substituted)
    if facts.fixture is not None:
        collisions = sorted(set(facts.fixture) & set(record))
        if collisions:
            raise RecordError("the fixture's keys collide with the record's own keys: " + ", ".join(collisions))
        record.update(facts.fixture)
    return record


def fixture_facts(work: Path, export: Path, commit: str, verified: bool) -> dict:
    """The fixture's inputs as built: its own files by SHA-256, and the controller sources, hashed and
    copied into the export's sources/ from the same bytes."""
    fixture_files = {name: hashlib.sha256((work / name).read_bytes()).hexdigest()
                     for name in pins.FIXTURE_FILES}
    sources = export / "sources"
    sources.mkdir(parents=True, exist_ok=True)
    controllers = {}
    for name in pins.CONTROLLER_FILES:
        data = (work / "src" / name).read_bytes()
        controllers[name] = hashlib.sha256(data).hexdigest()
        (sources / name).write_bytes(data)
    return {"fixture_commit": commit or None, "fixture_commit_verified": verified,
            "fixture_files": fixture_files, "controller_sources": controllers}


def profile_fixture_facts(work: Path, export: Path, commit: str, verified: bool) -> dict:
    declaration = json.loads((work / "trace-profile.json").read_text(encoding="utf-8"))
    controllers = {}
    for name in declaration["sources"]:
        data = (work / name).read_bytes()
        destination = export / "sources" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        controllers[name] = hashlib.sha256(data).hexdigest()
    (export / "acceptance.json").write_bytes((work / "acceptance.json").read_bytes())
    return {"fixture_commit": commit or None, "fixture_commit_verified": verified,
            "fixture_files": {}, "controller_sources": controllers,
            "acceptance_profile": {"sha256": declaration["sha256"], "file_sha256": declaration["file_sha256"]}}


def count_trace_line(image: bytes) -> int:
    return len(pins.TRACE_TARGET_PATTERN.findall(image))


def optional_file(path: Path | None) -> bytes | None:
    if path is None or not path.is_file():
        return None
    return path.read_bytes()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--source-file", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--env", required=True)
    parser.add_argument("--commit", default="")
    parser.add_argument("--verified", choices=("true", "false"), required=True)
    parser.add_argument("--arch", choices=("arm64", "amd64"), required=True)
    parser.add_argument("--tool-sha256", required=True)
    parser.add_argument("--source-tree-sha256", default="")
    parser.add_argument("--base-image", required=True)
    parser.add_argument("--subject", choices=pins.SUBJECTS, required=True)
    parser.add_argument("--fixture-commit", default="")
    parser.add_argument("--fixture-verified", choices=("true", "false"), default="false")
    parser.add_argument("--work", type=Path, default=Path("/work"))
    parser.add_argument("--test-key-sha256", default="")
    parser.add_argument("--substituted", default="")
    parser.add_argument("--provenance", type=Path, default=Path("/pins/wheel-provenance.json"))
    parser.add_argument("--profile-json", type=Path, default=DEFAULT_PROFILE_JSON)
    parser.add_argument("--profile-ini", type=Path, default=DEFAULT_PROFILE_INI)
    return parser.parse_args()


def read_source_literal(path: Path) -> str:
    """The source's manifest text when it has one; a source that moved the file has none."""
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def main() -> int:
    args = parse_args()
    if args.verified == "true" and not args.commit:
        print("error: a verified build needs its source commit", file=sys.stderr)
        return 1
    if args.fixture_verified == "true" and not args.fixture_commit:
        print("error: a verified fixture needs its fixture commit", file=sys.stderr)
        return 1
    if not args.provenance.is_file():
        print(f"error: {args.provenance} is missing; the fetch stage always writes it", file=sys.stderr)
        return 1
    image = (args.build_dir / "firmware.bin").read_bytes()
    export = args.work / "export"
    export.mkdir(parents=True, exist_ok=True)
    fixture = None
    profile_sha256 = None
    production = None
    pins_sha256 = None
    version, version_origin = None, "not-applicable"
    if args.profile == "project-production":
        try:
            if args.subject != "firmware-image" or args.verified != "true":
                raise RecordError("project production profile requires a verified production build")
            profile, profile_sha256 = production_profile(args.work, args.env)
            production = profile
            version = image_marker(image, profile["version_marker"], VERSION_TEXT, 14)
            target = image_marker(image, profile["target_marker"], TARGET_NAME, 31)
            version_origin = origin = "image-marker"
            pins_sha256 = production_pins_digest(args.lock.parent)
        except (OSError, RecordError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
    elif args.subject == "fixture":
        if count_trace_line(image) != 1:
            print("error: a fixture image must contain TRACE_TARGET native-rmt exactly once", file=sys.stderr)
            return 1
        target, origin = None, "not-applicable"
        fixture_reader = profile_fixture_facts if args.profile == "fixture-profile-rmt" else fixture_facts
        fixture = fixture_reader(args.work, export, args.fixture_commit, args.fixture_verified == "true")
    else:
        try:
            target, origin = resolve_target(image, read_source_literal(args.source_file))
        except RecordError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        if target is None:
            print("warning: the image has no target marker and the source has no manifest literal; "
                  "manifest_target is recorded as null", file=sys.stderr)
        version = firmware_version(image)
        version_origin = "image-marker" if version else "unknown"
    profile_bytes = optional_file(args.profile_json)
    ini_bytes = optional_file(args.profile_ini)
    provenance = json.loads(args.provenance.read_text(encoding="utf-8"))
    facts = RecordFacts(
        profile=args.profile,
        pio_env=args.env,
        subject=args.subject,
        commit=args.commit,
        verified=args.verified == "true",
        base_image=args.base_image,
        arch=args.arch,
        manifest_target=target,
        manifest_target_from=origin,
        tool_sha256=args.tool_sha256,
        pins_from_tool_lock=pins_from_tool_lock(args.arch, {p["file"]: p["source"] for p in provenance},
                                              project_production=args.profile == "project-production"),
        platformio_core_version=importlib.metadata.version("platformio"),
        packages=locked_packages(args.lock.read_text(encoding="utf-8")),
        outputs=output_records(args.build_dir),
        profile_ini_sha256=None if ini_bytes is None else hashlib.sha256(ini_bytes).hexdigest(),
        profile_verification=None if profile_bytes is None else json.loads(profile_bytes).get("verification"),
        source_tree_sha256=args.source_tree_sha256 or None,
        test_key_sha256=args.test_key_sha256,
        substituted=tuple(args.substituted.split(",")) if args.substituted else (),
        fixture=fixture,
        firmware_version=version,
        firmware_version_from=version_origin,
        production_profile_sha256=profile_sha256,
        production_pins_sha256=pins_sha256,
        production_profile=production,
    )
    if not facts.verified and facts.source_tree_sha256 is None:
        print("error: an unverified build must record the hash of the source tree it built", file=sys.stderr)
        return 1
    try:
        record = build_record(facts)
    except RecordError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    args.out.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
