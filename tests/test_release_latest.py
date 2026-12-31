import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/release-latest.sh"
DIGEST = "sha256:" + "a" * 64


@pytest.mark.parametrize(
    ("current", "tag", "result"),
    [
        ("v0.9.0", "v0.10.0", "true"),
        ("v0.10.0", "v0.9.0", "false"),
        ("v0.10.0", "v0.10.0", "true"),
        ("NOT_FOUND", "v1.0.0", "true"),
    ],
)
def test_forward_only_promotion(tmp_path, current, tag, result):
    docker = tmp_path / "docker"
    docker.write_text(
        """#!/bin/sh
case "$*" in
  *"Manifest.Digest"*)
    for arg in "$@"; do target="$arg"; done
    cat "$REGISTRY/${target##*:}" ;;
  *"inspect --format"*latest*)
    case "$CURRENT" in
      NOT_FOUND) echo 'ERROR: manifest unknown' >&2; exit 1 ;;
      ERROR) echo 'ERROR: access denied' >&2; exit 1 ;;
      *) echo "$CURRENT" ;;
    esac ;;
  *"imagetools create"*)
    while [ "$#" -gt 0 ]; do
      if [ "$1" = "--tag" ]; then shift; target="$1"; fi
      source="$1"
      shift
    done
    printf '%s\\n' "${source##*@}" > "$REGISTRY/${target##*:}"
    echo "$target" >> "$LOG" ;;
esac
"""
    )
    docker.chmod(0o755)
    output = tmp_path / "output"
    registry = tmp_path / "registry"
    registry.mkdir()
    (registry / "latest").write_text("sha256:old\n")
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CURRENT": current,
        "DIGEST": DIGEST,
        "LOG": str(tmp_path / "log"),
        "REGISTRY": str(registry),
        "GITHUB_OUTPUT": str(output),
        "IMAGE": "registry/example",
        "IMAGE_DIGEST": f"registry/example@{DIGEST}",
        "TAG": tag,
    }
    process = subprocess.run(
        ["bash", str(SCRIPT)], check=False, env=env, capture_output=True, text=True
    )
    assert process.returncode == 0, process.stderr
    assert output.read_text().strip() == f"latest={result}"
    assert (tmp_path / "log").exists() == (result == "true")
    assert (registry / "latest").read_text().strip() == (DIGEST if result == "true" else "sha256:old")


@pytest.mark.parametrize("current", ["ERROR", "", "<no value>", "v01.0.0"])
def test_rejects_registry_errors_and_invalid_labels(tmp_path, current):
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\nif [ "$CURRENT" = ERROR ]; then echo "access denied" >&2; exit 1; fi\n'
        'printf "%s\\n" "$CURRENT"\n'
    )
    docker.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CURRENT": current,
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "IMAGE": "registry/example",
        "IMAGE_DIGEST": f"registry/example@{DIGEST}",
        "TAG": "v1.0.0",
    }
    process = subprocess.run(
        ["bash", str(SCRIPT)], check=False, env=env, capture_output=True, text=True
    )
    assert process.returncode != 0


def test_rejects_a_promoted_digest_that_was_not_signed(tmp_path):
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\ncase "$*" in\n  *Labels*) echo v0.9.0 ;;\n  *Manifest.Digest*) echo sha256:other ;;\nesac\n'
    )
    docker.chmod(0o755)
    output = tmp_path / "output"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(output),
        "IMAGE": "registry/example",
        "IMAGE_DIGEST": f"registry/example@{DIGEST}",
        "TAG": "v1.0.0",
    }
    process = subprocess.run(
        ["bash", str(SCRIPT)], check=False, env=env, capture_output=True, text=True
    )
    assert process.returncode != 0
    assert "does not match the signed digest" in process.stderr
    assert not output.exists()
