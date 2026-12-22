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


def pins_from_tool_lock(arch: str, wheel_sources: dict[str, str]) -> dict:
    """Which pins came from the tool's own lock rather than the firmware's."""
    if arch != "arm64":
        return {"toolchain": "firmware-lock", "wheels": []}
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
    }
    if facts.arch == "arm64":
        record["tool_pin_provenance"] = dict(TOOL_PIN_NOTE)
    if facts.source_tree_sha256:
        record["source_tree_sha256"] = facts.source_tree_sha256
    if facts.profile_ini_sha256:
        record["profile_ini_sha256"] = facts.profile_ini_sha256
    if facts.profile_verification is not None:
        record["profile_verification"] = facts.profile_verification
    if facts.test_key_sha256:
        record["test_key_public_sha256"] = facts.test_key_sha256
    if facts.substituted:
        record["substituted_headers"] = list(facts.substituted)
    return record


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
    parser.add_argument("--subject", choices=("firmware-image", "test-key-image"), required=True)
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
    if not args.provenance.is_file():
        print(f"error: {args.provenance} is missing; the fetch stage always writes it", file=sys.stderr)
        return 1
    image = (args.build_dir / "firmware.bin").read_bytes()
    try:
        target, origin = resolve_target(image, read_source_literal(args.source_file))
    except RecordError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if target is None:
        print("warning: the image has no target marker and the source has no manifest literal; "
              "manifest_target is recorded as null", file=sys.stderr)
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
        pins_from_tool_lock=pins_from_tool_lock(args.arch, {p["file"]: p["source"] for p in provenance}),
        platformio_core_version=importlib.metadata.version("platformio"),
        packages=locked_packages(args.lock.read_text(encoding="utf-8")),
        outputs=output_records(args.build_dir),
        profile_ini_sha256=None if ini_bytes is None else hashlib.sha256(ini_bytes).hexdigest(),
        profile_verification=None if profile_bytes is None else json.loads(profile_bytes).get("verification"),
        source_tree_sha256=args.source_tree_sha256 or None,
        test_key_sha256=args.test_key_sha256,
        substituted=tuple(args.substituted.split(",")) if args.substituted else (),
    )
    if not facts.verified and facts.source_tree_sha256 is None:
        print("error: an unverified build must record the hash of the source tree it built", file=sys.stderr)
        return 1
    args.out.write_text(json.dumps(build_record(facts), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
