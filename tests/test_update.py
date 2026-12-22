import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SHA = "a" * 40
OLD_SHA = "c" * 40
IMAGE = "ghcr.io/mattv8/trace@sha256:" + "b" * 64
OLD_IMAGE = "ghcr.io/mattv8/trace@sha256:" + "d" * 64
HOOK = Path("docker/runner/job-started.sh").resolve()
UPDATE = Path("docker/update.sh").resolve()
RELEASE = {
    "GITHUB_REPOSITORY": "mattv8/trace",
    "GITHUB_EVENT_NAME": "push",
    "GITHUB_WORKFLOW_REF": "mattv8/trace/.github/workflows/release.yml@refs/tags/v1.2.3",
}

needs_flock = pytest.mark.skipif(not all(map(shutil.which, ("flock", "jq"))), reason="needs flock and jq")


def executable(path, text):
    path.write_text(text)
    path.chmod(0o755)


@pytest.fixture
def stack(tmp_path):
    """A stack directory with stand-ins for docker, curl and the signature check."""
    root = tmp_path / "stack"
    root.mkdir()
    (root / ".env").write_text(
        f"TRACE_HOST=trace.example.org\nTRACE_PORT=18301\nTRACE_IMAGE={OLD_IMAGE}\n"
        f"TRACE_RELEASE={OLD_SHA}\nPOSTGRES_PASSWORD=feed\n")
    (root / ".env").chmod(0o600)
    (root / "release.json").write_text(json.dumps({"tag": "v1.2.2"}))
    (root / "release.sigstore.json").write_text("old bundle")
    (root / "verify.py").write_text(
        "import os, sys\n"
        "if os.environ.get('FAIL') == 'verify': sys.exit(1)\n"
        f"print('{IMAGE}')\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    executable(bin_dir / "docker", (
        "#!/bin/sh\n"
        'echo "$*" >> "$CALLS"\n'
        'case "$*" in *"$FAIL"*) [ -n "$FAIL" ] && exit 1;; esac\n'
        "exit 0\n"))
    executable(bin_dir / "curl", (
        "#!/bin/sh\n"
        'for last; do :; done\n'
        'case "$last" in\n'
        '  */ready) printf \'{"status":"ready","release":"%s"}\' "$(sed -n s/^TRACE_RELEASE=//p .env)";;\n'
        '  *) while [ "$1" != -o ]; do shift; done; echo "{\\"tag\\":\\"$MANIFEST_TAG\\"}" > "$2";;\n'
        "esac\n"))
    return root


def update(stack, tag="v1.2.3", fail="", manifest_tag=None):
    calls = stack.parent / "calls"
    calls.write_text("")
    result = subprocess.run(
        ["bash", str(UPDATE), tag, SHA], capture_output=True, text=True, check=False,
        env={"PATH": f"{stack.parent / 'bin'}:{os.environ['PATH']}", "CALLS": str(calls), "FAIL": fail,
             "MANIFEST_TAG": manifest_tag or tag, "TRACE_STACK": str(stack),
             "TRACE_UPDATE_LOG": str(stack.parent / "log")})
    return result, calls.read_text().splitlines()


@needs_flock
def test_update_backs_up_before_it_migrates_and_starts(stack):
    before = (stack / ".env").read_text()
    result, calls = update(stack)
    assert (result.returncode, result.stdout) == (0, "Updated v1.2.2 to v1.2.3.\n")
    assert [call.split(" --")[0] for call in calls] == [
        f"pull {IMAGE}", "compose stop web worker",
        "compose exec -T identity-db pg_dump -U trace -Fc trace", "compose run", "compose run", "compose up -d"]
    assert "tar -C /data" in calls[3] and "accounts migrate" in calls[4]
    env = (stack / ".env").read_text()
    assert env == before.replace(OLD_IMAGE, IMAGE).replace(OLD_SHA, SHA)
    assert (stack / ".env").stat().st_mode & 0o777 == 0o600
    (backup,) = (stack / "backups").iterdir()
    assert (backup / "env").read_text() == before
    assert backup.stat().st_mode & 0o077 == 0
    assert (backup / "release.sigstore.json").read_text() == "old bundle"
    assert not (stack / ".update-pending").exists()
    assert json.loads((stack / "release.json").read_text())["tag"] == "v1.2.3"


@needs_flock
def test_running_release_is_left_alone(stack):
    update(stack)
    result, calls = update(stack)
    assert (result.returncode, result.stdout, calls) == (0, "v1.2.3 is already running.\n", [])


@needs_flock
@pytest.mark.parametrize("change", [
    {"fail": "verify"}, {"tag": "v1.2.1"}, {"manifest_tag": "v9.9.9"}, {"fail": "pull"}])
def test_refused_release_changes_nothing(stack, change):
    before = (stack / ".env").read_text()
    result, calls = update(stack, **change)
    assert result.returncode != 0
    assert "Nothing was changed." in result.stdout
    assert not any(call.startswith("compose") for call in calls)
    assert (stack / ".env").read_text() == before


@needs_flock
@pytest.mark.parametrize("fail", ["pg_dump", "tar -C /data"])
def test_failed_backup_restarts_the_previous_release(stack, fail):
    before = (stack / ".env").read_text()
    result, calls = update(stack, fail=fail)
    assert result.returncode != 0
    assert "previous release is running again" in result.stdout
    assert calls[-1].startswith("compose up") and not any("migrate" in call for call in calls)
    assert (stack / ".env").read_text() == before
    retry, _ = update(stack)
    assert retry.returncode == 0
    assert len(list((stack / "backups").iterdir())) == 2


@needs_flock
def test_failed_backup_and_cleanup_still_restart_the_previous_release(stack):
    executable(stack.parent / "bin" / "rm", "#!/bin/sh\nexit 1\n")
    result, calls = update(stack, fail="pg_dump")
    assert result.returncode != 0
    assert "previous release is running again" in result.stdout
    assert calls[-1].startswith("compose up")


@needs_flock
def test_failed_restart_is_reported(stack):
    result, _ = update(stack, fail="compose")
    assert result.returncode != 0
    assert "previous release did not start" in result.stdout


@needs_flock
def test_failed_migration_does_not_start_the_old_release_on_a_changed_database(stack):
    result, calls = update(stack, fail="migrate")
    assert result.returncode != 0
    assert "Restore the backup" in result.stdout
    assert "migrate" in calls[-1]
    (backup,) = (stack / "backups").iterdir()
    assert (stack / ".update-pending").read_text().strip() == f"backups/{backup.name}"
    retry, calls = update(stack)
    assert retry.returncode != 0
    assert "did not finish" in retry.stdout and calls == []
    assert list((stack / "backups").iterdir()) == [backup]


@pytest.mark.parametrize("arguments", [[], ["v1.2.3"], ["latest", SHA], ["v1.2.3", "abc"], ["v1.2.3;id", SHA]])
def test_update_rejects_malformed_arguments(arguments):
    result = subprocess.run(["bash", str(UPDATE), *arguments], capture_output=True, check=False)
    assert result.returncode == 2


def hook(**changes):
    return subprocess.run(["bash", str(HOOK)], env={"PATH": os.environ["PATH"], **RELEASE, **changes},
                          capture_output=True, check=False).returncode


def test_runner_accepts_only_tagged_releases():
    workflow = RELEASE["GITHUB_WORKFLOW_REF"]
    assert hook() == 0
    assert hook(GITHUB_REPOSITORY="someone/trace") != 0
    assert hook(GITHUB_EVENT_NAME="pull_request") != 0
    assert hook(GITHUB_EVENT_NAME="workflow_dispatch") != 0
    assert hook(GITHUB_WORKFLOW_REF="mattv8/trace/.github/workflows/release.yml@refs/pull/9/merge") != 0
    assert hook(GITHUB_WORKFLOW_REF="mattv8/trace/.github/workflows/release.yml@refs/heads/v1.2.3") != 0
    assert hook(GITHUB_WORKFLOW_REF=workflow.replace("release.yml", "ci.yml")) != 0
    assert hook(GITHUB_WORKFLOW_REF=workflow + "-rc1") != 0
