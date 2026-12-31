import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("verify", ROOT / "docker/scripts/verify.py")
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)

SHA = "a" * 40
IMAGE = "hub.docker.visnovsky.us/library/trace@sha256:" + "b" * 64
MANIFEST = {
    "repository": "mattv8/trace",
    "environment": "production",
    "sha": SHA,
    "image": IMAGE,
    "tag": "v0.1.0",
}


@pytest.fixture
def release(tmp_path):
    manifest = tmp_path / "release.json"
    manifest.write_text(json.dumps(MANIFEST))
    bundle = tmp_path / "release.sigstore.json"
    bundle.write_text("{}")
    return manifest, bundle


def test_success_prints_only_image_and_verifies_snapshot(release, monkeypatch, capsys):
    manifest, bundle = release
    original = manifest.read_bytes()

    def run(command, **kwargs):
        assert command[:2] == ["cosign", "verify-blob"]
        manifest.write_text("changed after validation")
        assert Path(command[2]) != manifest
        assert Path(command[2]).read_bytes() == original
        assert command[command.index("--bundle") + 1] == str(bundle)
        assert command[command.index("--certificate-identity") + 1] == (
            "https://github.com/mattv8/trace/.github/workflows/release.yml@refs/tags/v0.1.0"
        )
        assert command[command.index("--certificate-oidc-issuer") + 1] == (
            "https://token.actions.githubusercontent.com"
        )
        assert kwargs["stdout"] is sys.stderr
        assert kwargs["check"] is True

    monkeypatch.setattr(verify.subprocess, "run", run)
    assert verify.main([str(manifest), str(bundle), SHA]) == 0
    assert capsys.readouterr().out == IMAGE + "\n"


def test_bad_signature_has_no_stdout(release, monkeypatch, capsys):
    manifest, bundle = release

    def reject(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "cosign")

    monkeypatch.setattr(verify.subprocess, "run", reject)
    assert verify.main([str(manifest), str(bundle), SHA]) != 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err


@pytest.mark.parametrize(
    "change",
    [
        {"sha": "c" * 40},
        {"sha": "A" * 40},
        {"image": "hub.docker.visnovsky.us/library/trace:latest"},
        {"image": "ghcr.io/other/trace@sha256:" + "b" * 64},
        {"repository": "other/trace"},
        {"environment": "staging"},
        {"tag": "main"},
        {"unexpected": "field"},
        {"tag": None},
    ],
)
def test_invalid_manifest_fails_before_verification(release, monkeypatch, capsys, change):
    manifest, bundle = release
    manifest.write_text(json.dumps({**MANIFEST, **change}))
    monkeypatch.setattr(verify.subprocess, "run", lambda *a, **k: pytest.fail("called cosign"))
    assert verify.main([str(manifest), str(bundle), SHA]) != 0
    assert capsys.readouterr().out == ""


def test_duplicate_keys_are_rejected(release, monkeypatch, capsys):
    manifest, bundle = release
    manifest.write_text(json.dumps(MANIFEST)[:-1] + ',"sha":"' + SHA + '"}')
    monkeypatch.setattr(verify.subprocess, "run", lambda *a, **k: pytest.fail("called cosign"))
    assert verify.main([str(manifest), str(bundle), SHA]) != 0
    assert capsys.readouterr().out == ""


def test_missing_file_reports_error(release, capsys):
    manifest, bundle = release
    manifest.unlink()
    assert verify.main([str(manifest), str(bundle), SHA]) != 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err


def test_invalid_arguments_write_only_to_stderr(capsys):
    with pytest.raises(SystemExit) as error:
        verify.main(["--help"])
    assert error.value.code != 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err
