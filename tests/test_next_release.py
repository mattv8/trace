import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/next-release.sh"


@pytest.fixture
def git(tmp_path):
    def _git(*args):
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false")
        return subprocess.run(
            ["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    _git("init", "-q")
    return _git


def commit(git):
    git("commit", "-q", "--allow-empty", "-m", "change")
    return git("rev-parse", "HEAD")


def next_release(directory, sha):
    return subprocess.run(
        ["bash", str(SCRIPT)], cwd=directory, env={**os.environ, "SHA": sha}, check=False, capture_output=True, text=True
    )


def test_raises_the_minor_number_of_the_newest_version(git, tmp_path):
    commit(git)
    for tag in ("v0.9.0", "v0.10.2", "v0.11.0-rc1", "vnext"):
        git("tag", tag)
    result = next_release(tmp_path, commit(git))
    assert (result.returncode, result.stdout) == (0, "v0.11.0\n")


def test_skips_commits_that_a_release_already_covers(git, tmp_path):
    older, tagged = commit(git), commit(git)
    git("tag", "v0.10.0")
    for sha in (older, tagged):
        result = next_release(tmp_path, sha)
        assert (result.returncode, result.stdout) == (0, "")


def test_fails_without_an_earlier_version(git, tmp_path):
    assert next_release(tmp_path, commit(git)).returncode != 0
