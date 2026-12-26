"""Verify pinned ngspice patches against source.lock and apply them in order."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

PATCH_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*\.patch$")
HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")
FORBIDDEN_PATCH_OUTPUT = ("offset", "fuzz", "FAILED")
MTIME_BUMP_SECONDS = 2.0


def parse_series(raw: bytes) -> list[str]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("series is not valid UTF-8") from exc
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    entries: list[str] = []
    for line in lines:
        if not line or "\r" in line or line != line.strip():
            raise ValueError(f"Malformed series line: {line!r}")
        if line.startswith("#"):
            continue
        if not PATCH_NAME.fullmatch(line):
            raise ValueError(f"Invalid patch filename in series: {line!r}")
        entries.append(line)
    if len(entries) != len(set(entries)):
        raise ValueError("Duplicate patch entry in series")
    return entries


def read_locked_patches(lock_path: Path) -> list[tuple[str, str]]:
    data = json.loads(lock_path.read_text(encoding="utf-8"))
    raw_list = data["ngspice"]["patches"]
    if not isinstance(raw_list, list):
        raise TypeError("ngspice.patches in source.lock must be a list")
    locked: list[tuple[str, str]] = []
    for entry in raw_list:
        if not isinstance(entry, dict) or set(entry) != {"file", "sha256"}:
            raise ValueError(f"Invalid patch lock entry: {entry!r}")
        name, digest = entry["file"], entry["sha256"]
        if not isinstance(name, str) or not PATCH_NAME.fullmatch(name):
            raise ValueError(f"Invalid locked patch name: {name!r}")
        if not isinstance(digest, str) or not HEX_SHA256.fullmatch(digest):
            raise ValueError(f"Invalid locked patch sha256 for {name!r}")
        locked.append((name, digest))
    return locked


def verify_patch_directory(patches_dir: Path, locked: list[tuple[str, str]]) -> list[Path]:
    series_path = patches_dir / "series"
    if not series_path.is_file() or series_path.is_symlink():
        raise ValueError("Missing regular series file in patches directory")
    series_names = parse_series(series_path.read_bytes())
    locked_names = [name for name, _ in locked]
    if series_names != locked_names:
        raise ValueError(f"patches/series {series_names} does not match source.lock {locked_names}")
    present = sorted(p.name for p in patches_dir.iterdir() if p.name != "series")
    if present != sorted(locked_names):
        raise ValueError(f"Files in patches directory {present} do not match source.lock {sorted(locked_names)}")
    verified: list[Path] = []
    for name, expected_sha in locked:
        path = patches_dir / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Patch {name} must be a regular file")
        actual_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual_sha != expected_sha:
            raise ValueError(f"SHA-256 mismatch for {name}: expected {expected_sha}, got {actual_sha}")
        verified.append(path)
    return verified


def touched_paths(patch_text: str) -> list[str]:
    paths: list[str] = []
    for line in patch_text.splitlines():
        if line.startswith("+++ b/"):
            rel = line[6:].split("\t", 1)[0].strip()
            if rel and rel != "/dev/null":
                paths.append(rel)
    return paths


def apply_one_patch(patch_path: Path, source_dir: Path) -> None:
    patch_bytes = patch_path.read_bytes()
    env = {**os.environ, "LC_ALL": "C"}
    dry = subprocess.run(
        ["patch", "--dry-run", "--forward", "--batch", "--fuzz=0", "-p1"],
        input=patch_bytes,
        cwd=source_dir,
        env=env,
        capture_output=True,
        check=False,
    )
    output = (dry.stdout + dry.stderr).decode("utf-8", "replace")
    if dry.returncode != 0 or any(word in output for word in FORBIDDEN_PATCH_OUTPUT):
        raise RuntimeError(f"Patch {patch_path.name} failed dry-run:\n{output}")
    subprocess.run(
        ["patch", "--forward", "--batch", "--fuzz=0", "-p1"],
        input=patch_bytes,
        cwd=source_dir,
        env=env,
        capture_output=True,
        check=True,
    )
    future = time.time() + MTIME_BUMP_SECONDS
    for rel in touched_paths(patch_bytes.decode("utf-8", "replace")):
        target = source_dir / rel
        if target.is_file():
            os.utime(target, (future, future))


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print("Usage: apply-patches.py SOURCE_LOCK PATCHES_DIR SOURCE_DIR", file=sys.stderr)
        return 2
    lock_path, patches_dir, source_dir = Path(argv[1]), Path(argv[2]), Path(argv[3])
    locked = read_locked_patches(lock_path)
    verified = verify_patch_directory(patches_dir, locked)
    for patch_path in verified:
        apply_one_patch(patch_path, source_dir)
    print(len(verified))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
