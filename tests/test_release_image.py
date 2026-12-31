import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/release-image.sh"
IMAGE = "registry/example"
DIGEST = "sha256:" + "a" * 64


@pytest.fixture
def run(tmp_path):
    def executable(name, body):
        path = tmp_path / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def _run(*, inspect_error="", cosign_exit=0):
        executable(
            "docker",
            'echo "$*" >> "$LOG"\ncase "$*" in *inspect*)\n'
            '  [ -z "$INSPECT_ERROR" ] || { echo "$INSPECT_ERROR" >&2; exit 1; }\n'
            '  echo "$DIGEST" ;;\nesac',
        )
        executable("cosign", f'echo "cosign $*" >> "$LOG"\nprintf "%s\\n" "$@" > "$COSIGN_LOG"\nexit {cosign_exit}')
        log, github_env = tmp_path / "log", tmp_path / "env"
        github_env.touch()
        env = {
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "LOG": str(log),
            "COSIGN_LOG": str(tmp_path / "cosign-log"),
            "GITHUB_ENV": str(github_env),
            "INSPECT_ERROR": inspect_error,
            "DIGEST": DIGEST,
            "IMAGE": IMAGE,
            "TAG": "v1.0.0",
            "SHA": "b" * 40,
            "GITHUB_REPOSITORY": "mattv8/trace",
        }
        process = subprocess.run(
            ["bash", str(SCRIPT)], check=False, env=env, capture_output=True, text=True
        )
        if not inspect_error:
            assert (tmp_path / "cosign-log").read_text().splitlines() == [
                "verify", f"{IMAGE}@{DIGEST}",
                "--certificate-identity",
                "https://github.com/mattv8/trace/.github/workflows/release.yml@refs/tags/v1.0.0",
                "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com",
                "--certificate-github-workflow-sha", "b" * 40,
            ]
        return process, github_env.read_text(), log.read_text()

    return _run


def test_reuses_a_signed_image(run):
    process, github_env, calls = run()
    assert process.returncode == 0, process.stderr
    assert github_env == f"IMAGE_DIGEST={IMAGE}@{DIGEST}\n"
    lines = calls.splitlines()
    verify = next(i for i, line in enumerate(lines) if line.startswith("cosign verify "))
    tag = lines.index(f"tag {IMAGE}@{DIGEST} {IMAGE}:v1.0.0")
    assert verify < tag


@pytest.mark.parametrize(
    "outcome",
    [{"inspect_error": f"ERROR: {IMAGE}:v1.0.0: not found"}, {"cosign_exit": 10}],
    ids=["absent", "unsigned"],
)
def test_builds_when_nothing_was_signed(run, outcome):
    process, github_env, calls = run(**outcome)
    assert process.returncode == 0, process.stderr
    assert github_env == ""
    assert not any(line.startswith("tag ") for line in calls.splitlines())


@pytest.mark.parametrize(
    "outcome",
    [{"inspect_error": "ERROR: 502 Bad Gateway"}, {"cosign_exit": 1}],
    ids=["registry error", "verification error"],
)
def test_stops_when_the_answer_is_unclear(run, outcome):
    process, github_env, calls = run(**outcome)
    assert process.returncode != 0
    assert github_env == ""
    assert not any(line.startswith("tag ") for line in calls.splitlines())
