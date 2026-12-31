import base64
import hashlib
import json
import os
import subprocess

import httpx
import pytest

from tracecad.store import SOURCE_FILES


def git(root, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, env=env).stdout


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    return tmp_path


def snapshot(revision="a" * 32):
    files = {name: name.encode() for name in SOURCE_FILES}
    return {
        "manifest": {
            "version": 1, "project": "demo", "revision": revision,
            "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
            "chips": {"U1": "chip"}, "assignments": {},
        },
        "files": {name: base64.b64encode(data).decode() for name, data in files.items()},
    }


def test_checkout_board_and_detect_modified_hardware(repo):
    from tracecad.git_checkout import check, initialize

    initialize(repo, snapshot(), [])
    check(repo)
    (repo / "hardware" / "design.json").write_text("changed")
    with pytest.raises(ValueError, match="hardware"):
        check(repo)


def test_diagnostic_snapshot_round_trip_and_sync(repo, tmp_path):
    from test_diagnostic_suite import bench, design, make_revision

    from tracecad.git_checkout import check, initialize, sync
    from tracecad.git_tracking import snapshot as export
    from tracecad.sim import diagnostic_suite
    from tracecad.store import Store

    store = Store(tmp_path / "store")
    revision = make_revision(store, design())
    legacy = export(store, "demo", revision)
    initialize(repo, legacy, [])
    git(repo, "add", "trace.json", "hardware")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "legacy")
    diagnostic_suite.apply(store, "demo", revision, {"testbenches": [bench("diagnostic")]})
    populated = export(store, "demo", revision)
    sync(repo, populated)
    path = repo / "hardware" / "diagnostic-suite.json"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == check(repo)["diagnostic_suite"]
    git(repo, "add", "trace.json", "hardware")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "suite")
    sync(repo, legacy)
    assert not path.exists()
    assert "diagnostic_suite" not in check(repo)


def test_diagnostic_snapshot_rejects_forged_content(repo):
    from tracecad.git_checkout import initialize

    data = snapshot()
    data["manifest"]["diagnostic_suite"] = "a" * 64
    data["files"]["diagnostic-suite.json"] = base64.b64encode(b"forged").decode()
    with pytest.raises(ValueError, match="digest"):
        initialize(repo, data, [])


def test_diagnostic_snapshot_checkout_with_autocrlf(repo, tmp_path, monkeypatch, capsys):
    from test_diagnostic_suite import bench, design, make_revision

    from tracecad.cli import main
    from tracecad.git_checkout import initialize
    from tracecad.git_tracking import snapshot as export
    from tracecad.sim import diagnostic_suite
    from tracecad.store import Store

    store = Store(tmp_path / "store")
    revision = make_revision(store, design())
    diagnostic_suite.apply(store, "demo", revision, {"testbenches": [bench("diagnostic")]})
    initialize(repo, export(store, "demo", revision), [])
    attributes = "".join(f"/hardware/{name} -text\n" for name in (*SOURCE_FILES, "diagnostic-suite.json"))
    (repo / ".gitattributes").write_text(attributes + "/trace.json text eol=lf\n")
    git(repo, "config", "core.autocrlf", "true")
    git(repo, "add", ".gitattributes", "trace.json", "hardware")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "suite")
    clone = repo / "fresh-suite"
    git(repo, "-c", "core.autocrlf=true", "clone", "--no-local", str(repo), str(clone))
    git(clone, "config", "core.autocrlf", "true")
    monkeypatch.chdir(clone)
    monkeypatch.setattr("sys.argv", ["tracecad", "git", "check"])
    main()
    assert json.loads(capsys.readouterr().out)["diagnostic_suite"]


def test_index_firmware_digest_and_exclusions(repo):
    from tracecad.git_checkout import check, initialize

    (repo / "src").mkdir()
    (repo / "src" / "main.c").write_text("int main() {}")
    git(repo, "add", "src/main.c")
    initialize(repo, snapshot(), ["U1:.:esp32"])
    check(repo)
    (repo / "src" / "main.c").write_text("changed")
    with pytest.raises(ValueError, match="firmware"):
        check(repo)


def test_reject_untrusted_snapshot_and_existing_hardware(repo):
    from tracecad.git_checkout import initialize

    data = snapshot()
    data["files"]["design.json"] = base64.b64encode(b"forged").decode()
    with pytest.raises(ValueError):
        initialize(repo, data, [])
    assert not (repo / "trace.json").exists()
    (repo / "hardware").mkdir()
    (repo / "hardware" / "design.json").write_text("existing")
    with pytest.raises(ValueError):
        initialize(repo, snapshot(), [])


def test_sync_pins_new_revision_and_staged_firmware(repo):
    from tracecad.git_checkout import check, initialize, sync

    (repo / "src").mkdir()
    source = repo / "src" / "main.c"
    source.write_text("old")
    git(repo, "add", "src/main.c")
    initialize(repo, snapshot(), ["U1:.:esp32"])
    old = check(repo)["firmware"]["U1"]["source_sha256"]
    git(repo, "add", "trace.json", "hardware")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "initial")
    source.write_text("new")
    git(repo, "add", "src/main.c")
    sync(repo, snapshot("b" * 32))
    manifest = check(repo)
    assert manifest["revision"] == "b" * 32
    assert manifest["firmware"]["U1"]["source_sha256"] != old


def test_template_creation_and_safe_paths(repo):
    from tracecad.git_checkout import check, initialize

    initialize(repo, snapshot(), ["U1:firmware/U1:esp32"])
    assert (repo / "firmware/U1/README.md").is_file()
    assert check(repo)["firmware"]["U1"]["provenance"] == "asserted"
    manifest = json.loads((repo / "trace.json").read_text())
    manifest["firmware"]["U1"]["path"] = "../outside"
    (repo / "trace.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="path"):
        check(repo)


def test_check_offline_without_creating_store(repo, monkeypatch, capsys):
    from tracecad.cli import main
    from tracecad.git_checkout import initialize

    initialize(repo, snapshot(), [])
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.argv", ["tracecad", "git", "check"])
    main()
    assert json.loads(capsys.readouterr().out)["project"] == "demo"
    assert not (repo / ".trace").exists()


def test_symlinked_hardware_refused(repo, tmp_path):
    from tracecad.git_checkout import initialize

    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / "hardware").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        initialize(repo, snapshot(), [])


def test_sync_refuses_dirty_managed_files(repo):
    from tracecad.git_checkout import initialize, sync

    initialize(repo, snapshot(), [])
    with pytest.raises(ValueError, match="uncommitted"):
        sync(repo, snapshot("b" * 32))
    assert json.loads((repo / "trace.json").read_text())["revision"] == "a" * 32


def test_firmware_ignores_private_and_generated_files(repo):
    from tracecad.git_checkout import check, initialize

    (repo / "src").mkdir()
    (repo / "src" / ".env").write_text("secret")
    (repo / "src" / "private.key").write_text("key")
    (repo / "src" / "main.c").write_text("source")
    (repo / "src" / "build").mkdir()
    (repo / "src" / "build" / "output.bin").write_text("generated")
    git(repo, "add", "-f", "src")
    initialize(repo, snapshot(), ["U1:.:esp32"])
    (repo / "src" / ".env").write_text("changed")
    (repo / "src" / "private.key").write_text("changed")
    (repo / "src" / "build" / "output.bin").write_text("changed")
    check(repo)


def test_remote_url_refuses_non_loopback_http():
    from tracecad.git_checkout import fetch

    with pytest.raises(ValueError, match="HTTPS"):
        fetch(None, "demo", "a" * 32, "http://example.com")


def test_hosted_snapshot_without_ticket_uses_server_token(monkeypatch):
    from tracecad.git_checkout import fetch

    monkeypatch.setenv("TRACE_TOKEN", "server-token")

    def respond(request):
        assert request.headers["authorization"] == "Bearer server-token"
        return httpx.Response(401, headers={"WWW-Authenticate": "Bearer"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(httpx, "get", client.get)
        with pytest.raises(httpx.HTTPStatusError):
            fetch(None, "demo", "a" * 32, "https://trace.example")


def test_ticket_unauthorized_suggests_new_ticket(monkeypatch):
    from tracecad.git_checkout import fetch

    def respond(request):
        assert request.headers["x-trace-ticket"] == "expired"
        return httpx.Response(401)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(httpx, "get", client.get)
        with pytest.raises(ValueError, match="project_git_snapshot.*--ticket"):
            fetch(None, "demo", "a" * 32, "https://trace.example", "expired")


@pytest.mark.parametrize("token", [None, "former-api-token"])
def test_server_with_accounts_suggests_ticket_when_none_was_sent(monkeypatch, token):
    from tracecad.git_checkout import fetch

    monkeypatch.delenv("TRACE_TOKEN", raising=False)
    if token:
        monkeypatch.setenv("TRACE_TOKEN", token)
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(401))) as client:
        monkeypatch.setattr(httpx, "get", client.get)
        with pytest.raises(ValueError, match="project_git_snapshot.*--ticket"):
            fetch(None, "demo", "a" * 32, "https://trace.example")


def test_hosted_snapshot_rejects_wrong_pin(monkeypatch):
    from tracecad.git_checkout import fetch

    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=snapshot("b" * 32)))
    with httpx.Client(transport=transport) as client:
        monkeypatch.setattr(httpx, "get", client.get)
        with pytest.raises(ValueError, match="manifest"):
            fetch(None, "demo", "a" * 32, "https://trace.example")


def test_hosted_redirect_does_not_forward_credentials(monkeypatch):
    from tracecad.git_checkout import fetch

    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(302, headers={"location": "https://other.example/steal"})

    transport = httpx.MockTransport(respond)
    monkeypatch.setenv("TRACE_TOKEN", "secret-token")
    with httpx.Client(transport=transport) as client:
        monkeypatch.setattr(httpx, "get", client.get)
        with pytest.raises(httpx.HTTPStatusError):
            fetch(None, "demo", "a" * 32, "https://trace.example", "ticket")
    assert len(requests) == 1
    assert requests[0].headers["x-trace-ticket"] == "ticket"
    assert "authorization" not in requests[0].headers
    assert requests[0].url.host == "trace.example"


def test_missing_firmware_directory_refused_for_check_and_sync(repo):
    from tracecad.git_checkout import check, initialize, sync

    initialize(repo, snapshot(), ["U1:firmware/U1:esp32"])
    (repo / "firmware/U1/README.md").unlink()
    (repo / "firmware/U1").rmdir()
    with pytest.raises(ValueError, match="directory"):
        check(repo)
    with pytest.raises(ValueError, match="directory"):
        sync(repo, snapshot("b" * 32))


def test_check_refuses_firmware_reference_missing_from_chips(repo):
    from tracecad.git_checkout import check, initialize

    initialize(repo, snapshot(), ["U1:.:esp32"])
    path = repo / "trace.json"
    data = json.loads(path.read_text())
    data["chips"] = {}
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="firmware"):
        check(repo)


def test_sync_replaces_managed_hardlinks_without_modifying_other_links(repo, tmp_path):
    from tracecad.git_checkout import initialize, sync

    initialize(repo, snapshot(), [])
    git(repo, "add", "trace.json", "hardware")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "initial")
    external_hardware = tmp_path / "hardware-link"
    external_manifest = tmp_path / "manifest-link"
    os.link(repo / "hardware/design.json", external_hardware)
    os.link(repo / "trace.json", external_manifest)
    hardware_before, manifest_before = external_hardware.read_bytes(), external_manifest.read_bytes()
    data = snapshot("b" * 32)
    content = b"new hardware"
    data["files"]["design.json"] = base64.b64encode(content).decode()
    data["manifest"]["files"]["design.json"] = hashlib.sha256(content).hexdigest()
    sync(repo, data)
    assert external_hardware.read_bytes() == hardware_before
    assert external_manifest.read_bytes() == manifest_before
    assert (repo / "hardware/design.json").read_bytes() == content


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_sync_refuses_hidden_index_flags_and_preserves_edits(repo, flag):
    from tracecad.git_checkout import initialize, sync

    initialize(repo, snapshot(), [])
    git(repo, "add", "trace.json", "hardware")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "initial")
    git(repo, "update-index", flag, "trace.json")
    path = repo / "trace.json"
    data = json.loads(path.read_text())
    data["chips"]["U1"] = "edited"
    edited = json.dumps(data).encode()
    path.write_bytes(edited)
    with pytest.raises(ValueError):
        sync(repo, snapshot("b" * 32))
    assert path.read_bytes() == edited


def test_sync_refuses_ignored_untracked_managed_file(repo):
    from tracecad.git_checkout import initialize, sync

    initialize(repo, snapshot(), [])
    (repo / ".gitignore").write_text("trace.json\n")
    git(repo, "add", ".gitignore", "hardware")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "initial")
    before = (repo / "trace.json").read_bytes()
    with pytest.raises(ValueError):
        sync(repo, snapshot("b" * 32))
    assert (repo / "trace.json").read_bytes() == before


@pytest.mark.parametrize("path,mappings", [
    ("trace.json", []), ("hardware/design.json", []),
    ("firmware/U1/README.md", ["U1:firmware/U1:esp32"]),
])
@pytest.mark.parametrize("staged_delete", [False, True])
def test_init_refuses_deleted_paths_reserved_by_git(repo, path, mappings, staged_delete):
    from tracecad.git_checkout import initialize

    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("preserve in Git")
    git(repo, "add", path)
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "initial")
    target.unlink()
    if staged_delete:
        git(repo, "add", "-u")
    if mappings:
        target.parent.rmdir()
    with pytest.raises(ValueError):
        initialize(repo, snapshot(), mappings)
    assert not target.exists()


@pytest.mark.parametrize("path", [
    ".ssh/project", "nested/.env.local/project", "nested/private.key/project", "nested/build/project",
])
def test_mapping_rejects_private_directories(repo, path):
    from tracecad.git_checkout import initialize

    (repo / path).mkdir(parents=True)
    with pytest.raises(ValueError):
        initialize(repo, snapshot(), [f"U1:{path}:esp32"])


def test_loopback_fetch_disables_environment_proxy(monkeypatch):
    from tracecad.git_checkout import fetch

    options = {}

    def get(url, **kwargs):
        options.update(kwargs)
        return httpx.Response(200, json=snapshot(), request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    fetch(None, "demo", "a" * 32, "http://127.0.0.1:8300")
    assert options["trust_env"] is False


def test_fetch_checks_shape_without_decoding_bytes(repo, monkeypatch):
    from tracecad.git_checkout import fetch, initialize

    data = snapshot()
    data["files"]["design.json"] = "invalid base64!"
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(
        200, json=data, request=httpx.Request("GET", url)
    ))
    assert fetch(None, "demo", "a" * 32, "https://trace.example") == data
    with pytest.raises(ValueError):
        initialize(repo, data, [])
    assert not (repo / "trace.json").exists()


def test_init_refuses_index_only_output_in_unborn_repository(repo):
    from tracecad.git_checkout import initialize

    path = repo / "trace.json"
    path.write_text("staged data")
    git(repo, "add", "trace.json")
    path.unlink()
    with pytest.raises(ValueError, match="reserved"):
        initialize(repo, snapshot(), [])
    assert not path.exists()


def test_checkout_attributes_preserve_snapshot_bytes_with_autocrlf(repo):
    from tracecad.git_checkout import check, initialize, sync

    data = snapshot()
    contents = {name: f"{name}\nsecond line\n".encode() for name in SOURCE_FILES}
    data["files"] = {name: base64.b64encode(content).decode() for name, content in contents.items()}
    data["manifest"]["files"] = {name: hashlib.sha256(content).hexdigest() for name, content in contents.items()}
    initialize(repo, data, [])
    attributes = "".join(f"/hardware/{name} -text\n" for name in SOURCE_FILES) + "/trace.json text eol=lf\n"
    (repo / ".gitattributes").write_text(attributes)
    git(repo, "add", ".gitattributes", "trace.json", "hardware")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "snapshot")
    clone = repo / "fresh-checkout"
    git(repo, "-c", "core.autocrlf=true", "clone", "--no-local", str(repo), str(clone))
    assert all((clone / "hardware" / name).read_bytes() == content for name, content in contents.items())
    assert b"\r\n" not in (clone / "trace.json").read_bytes()
    assert check(clone)["revision"] == "a" * 32
    assert sync(clone, snapshot("b" * 32))["revision"] == "b" * 32
    assert check(clone)["revision"] == "b" * 32
