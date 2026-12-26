"""Verify pinned ngspice patches against source.lock and apply them in order with zero offset and zero fuzz."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

PATCH_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*\.patch$")
HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")
NON_EXACT_PATCH_DIAGNOSTIC = re.compile(
    r"(?:"
    r"^Hunk #\d+ FAILED|"
    r"\(offset -?\d+ lines?\)|"
    r"\bwith fuzz \d+\b|"
    r"Reversed \(or previously applied\) patch detected|"
    r"saving rejects to file"
    r")",
    re.MULTILINE,
)


def read_locked_patches(lock_path: Path) -> list[tuple[str, str]]:
    data = json.loads(lock_path.read_text(encoding="utf-8"))
    raw_list = data["ngspice"]["patches"]
    if not isinstance(raw_list, list):
        raise TypeError("ngspice.patches in source.lock must be a list")
    locked: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in raw_list:
        if not isinstance(entry, dict) or set(entry) != {"file", "sha256"}:
            raise ValueError(f"Invalid patch lock entry: {entry!r}")
        name, digest = entry["file"], entry["sha256"]
        if not isinstance(name, str) or not PATCH_NAME.fullmatch(name):
            raise ValueError(f"Invalid locked patch name: {name!r}")
        if name in seen:
            raise ValueError(f"Duplicate locked patch name: {name!r}")
        if not isinstance(digest, str) or not HEX_SHA256.fullmatch(digest):
            raise ValueError(f"Invalid locked patch sha256 for {name!r}")
        seen.add(name)
        locked.append((name, digest))
    return locked


def verify_patch_directory(patches_dir: Path, locked: list[tuple[str, str]]) -> list[Path]:
    if not patches_dir.is_dir() or patches_dir.is_symlink():
        raise ValueError("Patches path must be a regular directory")
    locked_names = [name for name, _ in locked]
    present = sorted(p.name for p in patches_dir.iterdir() if p.name != ".gitkeep")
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


def validate_patch_targets(patch_text: str, source_dir: Path) -> None:
    resolved_root = source_dir.resolve()
    lines = patch_text.splitlines()
    for idx, line in enumerate(lines):
        if not line.startswith("+++ ") or idx == 0 or not lines[idx - 1].startswith("--- "):
            continue
        raw_target = line[4:].split("\t", 1)[0].strip()
        if raw_target == "/dev/null":
            continue
        if "/" not in raw_target:
            raise ValueError(f"Patch target lacks -p1 prefix: {raw_target!r}")
        _, rel = raw_target.split("/", 1)
        candidate = source_dir / rel
        current = source_dir
        for part in Path(rel).parts:
            if part in ("", ".", ".."):
                raise ValueError(f"Disallowed path component in patch target: {raw_target!r}")
            current = current / part
            if current.is_symlink():
                raise ValueError(f"Symlink target in patch path: {raw_target!r}")
        if not candidate.resolve().is_relative_to(resolved_root):
            raise ValueError(f"Patch target escapes source directory: {raw_target!r}")


def apply_one_patch(patch_path: Path, source_dir: Path) -> None:
    patch_bytes = patch_path.read_bytes()
    validate_patch_targets(patch_bytes.decode("utf-8"), source_dir)
    env = {**os.environ, "LC_ALL": "C"}
    dry = subprocess.run(
        ["patch", "--dry-run", "--verbose", "--forward", "--batch", "--fuzz=0", "-p1"],
        input=patch_bytes,
        cwd=source_dir,
        env=env,
        capture_output=True,
        check=False,
    )
    output = (dry.stdout + dry.stderr).decode("utf-8", "replace")
    if dry.returncode != 0 or NON_EXACT_PATCH_DIAGNOSTIC.search(output):
        raise RuntimeError(f"Patch {patch_path.name} failed dry-run:\n{output}")
    applied = subprocess.run(
        ["patch", "--verbose", "--forward", "--batch", "--fuzz=0", "-p1"],
        input=patch_bytes,
        cwd=source_dir,
        env=env,
        capture_output=True,
        check=False,
    )
    applied_output = (applied.stdout + applied.stderr).decode("utf-8", "replace")
    if applied.returncode != 0 or NON_EXACT_PATCH_DIAGNOSTIC.search(applied_output):
        raise RuntimeError(f"Patch {patch_path.name} failed apply:\n{applied_output}")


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
