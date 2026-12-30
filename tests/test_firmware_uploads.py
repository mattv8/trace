"""Binary firmware uploads: prepared through an authorized call, sent once with a ticket."""

import base64
import hashlib
import struct
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.firmware import routes
from tracecad.firmware.refusals import Conflict, Refusal
from tracecad.firmware.service import Lab, ledger_for, read_image
from tracecad.identity import upload_tickets
from tracecad.store import RevisionConflict, Store

PROJECT = "garage-controller"
MIB = 1024 * 1024
FLASH = b"x" * (4 * MIB)
PARTITION = struct.pack("<2sBBII16sI", b"\xaa\x50", 0, 0, 0x10000, 0x10000, b"factory", 0)
BUILD = {"bootloader": b"boot", "partitions": PARTITION, "firmware": b"\xe9app"}
ORIGIN = "http://localhost"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def announce(**files):
    return {key: value for name, data in files.items()
            for key, value in ((f"{name}_bytes", len(data)), (f"{name}_sha256", sha(data)))}


def design(name=PROJECT, target="esp32-mini-1-n4", mpn=None):
    result = {**example("garage-controller"), "name": name}
    component = next(item for item in result["components"] if item["ref"] == "U1")
    component["mcu"] = {
        "target": target, "pads": {"32": "11"},
        "source": "https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf",
    }
    component["mpn"] = mpn or component["mpn"]
    return result


@pytest.fixture(autouse=True)
def no_waiting_uploads():
    upload_tickets._PENDING.clear()
    yield
    upload_tickets._PENDING.clear()


@pytest.fixture
def local(tmp_path):
    store = Store(tmp_path)
    revision = store.save(design(), None)["revision"]
    client = TestClient(create_app(store, None), base_url=ORIGIN)
    return Lab(store, "local"), revision, client


def send(client, prepared, content, method="PUT", **headers):
    return client.request(method, prepared["upload_url"], content=content, headers={**prepared["headers"], **headers})


def assigned(lab, revision):
    return ledger_for(lab.store, PROJECT).snapshot(revision)["assignments"].get("U1")


@pytest.mark.parametrize("method", ["PUT", "POST"])
def test_raw_image_is_uploaded_as_is(local, method):
    lab, revision, client = local
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(flash=FLASH), base_url=ORIGIN + "/")
    path = f"/api/projects/{PROJECT}/firmware/uploads/{prepared['upload_id']}"
    ticket = prepared["headers"]["x-trace-upload-ticket"]
    assert prepared == {
        "upload_id": prepared["upload_id"], "upload_url": ORIGIN + path, "method": "PUT",
        "headers": {"x-trace-upload-ticket": ticket}, "mode": "raw", "total_bytes": len(FLASH),
        "parts": [{"name": "flash", "offset": 0, "bytes": len(FLASH), "sha256": sha(FLASH)}],
        "expires_in_seconds": 300, "deduplicated": False, "target": "esp32-mini-1-n4", "flash_bytes": len(FLASH),
        "curl_example": f"curl -sS --fail-with-body -X PUT {ORIGIN}{path} -H 'x-trace-upload-ticket: {ticket}' --data-binary @flash.bin",
    }
    assert assigned(lab, revision) is None
    response = send(client, prepared, FLASH, method)
    assert response.status_code == 200, response.text
    assert response.json() == {"image": sha(FLASH), "target": "esp32-mini-1-n4", "ref": "U1", "revision": revision}
    assert assigned(lab, revision)["image"] == sha(FLASH)


def test_build_files_are_uploaded_one_after_another_and_match_the_json_build(local):
    lab, revision, client = local
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(**BUILD))
    assert (prepared["mode"], prepared["total_bytes"], prepared["flash_bytes"]) == ("build", 40, 4 * MIB)
    assert [(part["name"], part["offset"], part["bytes"]) for part in prepared["parts"]] == [
        ("bootloader", 0, 4), ("partitions", 4, 32), ("firmware", 36, 4)]
    assert prepared["curl_example"].startswith("cat bootloader.bin partitions.bin firmware.bin | curl -sS --fail-with-body -X PUT ")
    assert prepared["curl_example"].endswith("--data-binary @-")
    response = send(client, prepared, b"".join(BUILD.values()))
    assert response.status_code == 200, response.text
    built = lab.build(PROJECT, revision, "U1", *(base64.b64encode(data).decode() for data in BUILD.values()))
    assert response.json() == built
    assert read_image(ledger_for(lab.store, PROJECT).root, built["image"])[0x10000:0x10004] == b"\xe9app"
    assert not list(lab.store.root.glob(".firmware-build-*"))


def test_the_content_type_that_curl_adds_by_itself_is_accepted(local):
    """curl calls a --data-binary body a form, whatever it holds. The example is also valid shell."""
    lab, revision, client = local
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(**BUILD))
    response = send(client, prepared, b"".join(BUILD.values()), **{"content-type": "application/x-www-form-urlencoded"})
    assert response.status_code == 200
    shell = subprocess.run(["sh", "-n", "-c", prepared["curl_example"]], check=False)
    assert shell.returncode == 0


@pytest.mark.parametrize("arguments", [
    {},
    {"flash_bytes": 4 * MIB},
    {"flash_sha256": "a" * 64},
    announce(flash=FLASH, bootloader=b"boot"),
    announce(flash=FLASH, **BUILD),
    announce(bootloader=b"boot", firmware=b"\xe9app"),
    {"flash_bytes": 4 * MIB, "flash_sha256": "A" * 64},
    {"flash_bytes": 4 * MIB, "flash_sha256": "a" * 63},
    {"flash_bytes": 4 * MIB, "flash_sha256": "a" * 64 + "\n"},
    {"flash_bytes": 8 * MIB, "flash_sha256": "a" * 64},
    {"flash_bytes": 0, "flash_sha256": "a" * 64},
    {"flash_bytes": True, "flash_sha256": "a" * 64},
    {**announce(**BUILD), "bootloader_bytes": 0x7000},
    {**announce(**BUILD), "partitions_bytes": 0xC01},
    {**announce(**BUILD), "firmware_bytes": 16 * MIB + 1},
    {**announce(**BUILD), "firmware_bytes": 0},
])
def test_unusable_announcements_issue_no_ticket(local, arguments):
    lab, revision, _ = local
    with pytest.raises(Refusal):
        lab.upload_prepare(PROJECT, revision, "U1", **arguments)
    assert not upload_tickets._PENDING


@pytest.mark.parametrize(("name", "size"), [
    ("bootloader", 0x7000 - 1), ("partitions", 0xC00), ("firmware", 16 * MIB)])
def test_largest_build_files_can_be_prepared(local, name, size):
    lab, revision, _ = local
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **{**announce(**BUILD), f"{name}_bytes": size})
    assert prepared["total_bytes"] == 40 - len(BUILD[name]) + size


def test_prepare_refuses_an_old_revision_and_an_unknown_chip(local):
    lab, revision, _ = local
    with pytest.raises(RevisionConflict):
        lab.upload_prepare(PROJECT, "0" * 32, "U1", **announce(flash=FLASH))
    with pytest.raises(Refusal, match="MCU not found"):
        lab.upload_prepare(PROJECT, revision, "R1", **announce(flash=FLASH))


def test_a_full_archive_is_reported_before_the_transfer(local, monkeypatch):
    lab, revision, client = local
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(flash=FLASH))
    assert send(client, prepared, FLASH).status_code == 200
    monkeypatch.setattr("tracecad.firmware.service.MAX_IMAGES", 1)
    with pytest.raises(Refusal, match="image archive capacity reached") as refusal:
        lab.upload_prepare(PROJECT, revision, "U1", **announce(flash=b"y" * len(FLASH)))
    assert refusal.value.code == "archive-full"
    assert not upload_tickets._PENDING
    assert lab.upload_prepare(PROJECT, revision, "U1", **announce(flash=FLASH))["deduplicated"] is True
    assert lab.upload_prepare(PROJECT, revision, "U1", **announce(**BUILD))["deduplicated"] is False


def test_a_full_archive_refuses_a_raw_image_deduplicated_from_another_project(hosted, monkeypatch):
    hosted.register("private", FLASH)
    prepared = hosted.prepare("owner", flash=b"y" * len(FLASH))
    assert send(hosted.client, prepared, b"y" * len(FLASH)).status_code == 200
    monkeypatch.setattr("tracecad.firmware.service.MAX_IMAGES", 1)
    with pytest.raises(Refusal, match="image archive capacity reached") as refusal:
        hosted.prepare("owner", flash=FLASH)
    assert refusal.value.code == "archive-full"
    assert not upload_tickets._PENDING


def test_declared_unsupported_chip_takes_a_raw_image_but_no_build(tmp_path):
    store = Store(tmp_path)
    revision = store.save(design(target="other-mcu", mpn="STM32F103C8T6"), None)["revision"]
    lab, client = Lab(store, "local"), TestClient(create_app(store, None), base_url=ORIGIN)
    with pytest.raises(Refusal, match="unsupported") as refusal:
        lab.upload_prepare(PROJECT, revision, "U1", **announce(**BUILD))
    assert refusal.value.code == "mcu-unsupported"
    with pytest.raises(Refusal):
        lab.upload_prepare(PROJECT, revision, "U1", flash_bytes=4 * MIB + 1, flash_sha256="a" * 64)
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(flash=b"binary"))
    assert send(client, prepared, b"binary").json()["target"] == "other-mcu"


@pytest.mark.parametrize(("content", "status", "code"), [
    (b"y" * len(FLASH), 400, "digest-mismatch"), (FLASH[:-1], 400, "image-invalid"), (b"", 400, "image-invalid"),
    (FLASH + b"x", 413, None),
])
def test_wrong_bytes_assign_nothing_and_use_up_the_ticket(local, content, status, code):
    lab, revision, client = local
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(flash=FLASH))
    response = send(client, prepared, content)
    assert response.status_code == status
    assert response.json().get("code") == code
    assert send(client, prepared, FLASH).status_code == 401
    assert assigned(lab, revision) is None


def test_each_build_file_is_checked_and_a_bad_build_keeps_its_reason(local):
    lab, revision, client = local
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(**BUILD))
    swapped = BUILD["bootloader"] + PARTITION + b"\xe9apq"
    assert send(client, prepared, swapped).json()["code"] == "digest-mismatch"
    wrong = {**BUILD, "firmware": b"none"}
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(**wrong))
    assert send(client, prepared, b"".join(wrong.values())).json()["code"] == "build-firmware-magic"


def test_changed_design_saves_nothing(local):
    lab, revision, client = local
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(flash=FLASH))
    changed = design()
    changed["components"][0]["value"] = "changed"
    lab.store.save(changed, revision)
    response = send(client, prepared, FLASH)
    assert (response.status_code, response.json()["code"]) == (409, "revision-conflict")
    assert send(client, prepared, FLASH).status_code == 401


def test_a_ticket_works_once(local):
    lab, revision, client = local
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(flash=FLASH))
    assert send(client, prepared, FLASH).status_code == 200
    assert send(client, prepared, FLASH).status_code == 401


def test_only_one_of_two_simultaneous_claims_gets_the_upload():
    prepared, _ = upload_tickets.issue(plan())
    with ThreadPoolExecutor(8) as pool:
        claims = list(pool.map(lambda _: upload_tickets.consume(prepared.upload_id, "demo", "local"), range(32)))
    assert [claim for claim in claims if claim] == [prepared.plan]


def test_a_second_request_during_the_transfer_is_refused_and_no_lock_is_held(local):
    lab, revision, _ = local
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(flash=FLASH))
    app = create_app(lab.store, None)

    async def exercise():
        started, finish = anyio.Event(), anyio.Event()

        async def slow():
            yield FLASH[:MIB]
            started.set()
            await finish.wait()
            yield FLASH[MIB:]

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
            async def first():
                response = await client.put(prepared["upload_url"], content=slow(), headers=prepared["headers"])
                assert response.status_code == 200

            with anyio.fail_after(20):
                async with anyio.create_task_group() as group:
                    group.start_soon(first)
                    await started.wait()
                    second = await client.put(prepared["upload_url"], content=FLASH, headers=prepared["headers"])
                    assert second.status_code == 401
                    await anyio.to_thread.run_sync(
                        lab.scenario, PROJECT, revision, "U1", {"id": "functional", "end_ns": 100})
                    finish.set()

    anyio.run(exercise)


def test_an_endless_body_stops_at_the_prepared_size_and_a_stalled_one_at_the_deadline(local, monkeypatch):
    lab, revision, _ = local
    app = create_app(lab.store, None)
    sent = 0

    async def endless():
        nonlocal sent
        while True:
            sent += MIB
            yield b"x" * MIB

    async def stalled():
        yield b"x"
        await anyio.sleep(30)

    async def upload(content):
        prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(flash=FLASH))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
            with anyio.fail_after(10):
                return await client.put(prepared["upload_url"], content=content, headers=prepared["headers"])

    assert anyio.run(upload, endless()).status_code == 413
    assert sent <= len(FLASH) + 2 * MIB
    monkeypatch.setattr(routes, "UPLOAD_READ_SECONDS", 0.05)
    assert anyio.run(upload, stalled()).status_code == 408
    assert routes._inflight_uploads == 0


def test_a_busy_server_leaves_the_ticket_usable(local, monkeypatch):
    lab, revision, client = local
    prepared = lab.upload_prepare(PROJECT, revision, "U1", **announce(flash=FLASH))
    with monkeypatch.context() as patch:
        patch.setattr(routes, "_inflight_uploads", routes._MAX_INFLIGHT_UPLOADS)
        assert send(client, prepared, FLASH).status_code == 429
    assert send(client, prepared, FLASH).status_code == 200


def test_ticket_replaces_the_bearer_token_for_its_upload_only(tmp_path):
    store = Store(tmp_path)
    revision = store.save(design(), None)["revision"]
    client = TestClient(create_app(store, "secret"), base_url=ORIGIN)
    prepared = Lab(store, "hosted").upload_prepare(PROJECT, revision, "U1", **announce(**BUILD))
    content = b"".join(BUILD.values())
    path, bearer = prepared["upload_url"], {"Authorization": "Bearer secret"}
    assert client.put(path, content=content).status_code == 401
    assert client.put(path, content=content, headers=bearer).status_code == 401
    assert send(client, prepared, content, **bearer).status_code == 403
    assert send(client, prepared, content, Cookie="trace_session=x").status_code == 403
    assert send(client, prepared, content, Origin="https://evil.example").status_code == 403
    assert send(client, prepared, content, **{"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert send(client, prepared, content, Host="evil.example").status_code == 400
    assert send(client, {**prepared, "upload_url": path[:-32] + "0" * 32}, content).status_code == 401
    assert send(client, {**prepared, "upload_url": path.replace(PROJECT, "other")}, content).status_code == 401
    assert client.get(f"/api/projects/{PROJECT}", headers=prepared["headers"]).status_code == 401
    assert client.post(f"/api/projects/{PROJECT}/firmware/build", json={}, headers=prepared["headers"]).status_code == 401
    assert send(client, prepared, content).status_code == 200


def plan(user_id="local", **changes):
    part = upload_tickets.UploadPart("flash", 0, 1, "a" * 64)
    return replace(upload_tickets.UploadPlan("demo", user_id, "b" * 32, "U1", "raw", 1, (part,)), **changes)


def ticketed(ticket, path, method="PUT"):
    from starlette.requests import Request

    return Request({"type": "http", "method": method, "path": path, "query_string": b"", "scheme": "http",
                    "server": ("localhost", 80), "headers": [(b"x-trace-upload-ticket", ticket.encode("latin-1"))]})


def test_forged_expired_and_restarted_tickets_are_refused(monkeypatch):
    prepared, ticket = upload_tickets.issue(plan())
    upload_id, expires, signature = ticket.split(".")
    assert upload_tickets.authenticate_local(ticketed(ticket, prepared.path))
    for forged in ("", "x", f"{upload_id}.{int(expires) + 1}.{signature}", f"{'d' * 32}.{expires}.{signature}",
                   f"{upload_id}.{expires}.{'0' * 64}", ticket[:-1] + "é", f"{upload_id}.²²²².{signature}"):
        assert not upload_tickets.authenticate_local(ticketed(forged, prepared.path))
    for method in ("GET", "DELETE", "PATCH"):
        assert not upload_tickets.authenticate_local(ticketed(ticket, prepared.path, method))
    with monkeypatch.context() as patch:
        patch.setattr(upload_tickets, "_KEY", b"another start")
        assert not upload_tickets.authenticate_local(ticketed(ticket, prepared.path))
    monkeypatch.setattr(upload_tickets, "now", lambda: int(expires))
    assert not upload_tickets.authenticate_local(ticketed(ticket, prepared.path))
    assert upload_tickets.consume(upload_id, "demo", "local") is None


@pytest.mark.parametrize("change", [
    {"expected": "c" * 32}, {"ref": "U2"}, {"mode": "build"}, {"user_id": "other"}, {"parts": ()}])
def test_a_ticket_is_bound_to_everything_that_was_prepared(change):
    prepared, ticket = upload_tickets.issue(plan())
    upload_tickets._PENDING[prepared.upload_id] = replace(prepared, plan=plan(**change))
    assert not upload_tickets.authenticate_local(ticketed(ticket, prepared.path))


@pytest.mark.parametrize(("name", "user"), [("other", "local"), ("demo", "stranger")])
def test_a_claim_for_another_project_or_user_gets_nothing(name, user):
    prepared, _ = upload_tickets.issue(plan())
    assert upload_tickets.consume(prepared.upload_id, name, user) is None


def test_waiting_uploads_are_limited_until_they_expire(monkeypatch):
    for _ in range(upload_tickets.MAX_PENDING_PER_USER):
        prepared, _ = upload_tickets.issue(plan("greedy"))
    with pytest.raises(Conflict) as refusal:
        upload_tickets.issue(plan("greedy"))
    assert refusal.value.code == "too-many-uploads"
    for index in range(upload_tickets.MAX_PENDING - upload_tickets.MAX_PENDING_PER_USER):
        upload_tickets.issue(plan(f"user-{index}"))
    with pytest.raises(Conflict):
        upload_tickets.issue(plan("late"))
    monkeypatch.setattr(upload_tickets, "now", lambda: prepared.expires + 1)
    upload_tickets.issue(plan("late"))
    assert len(upload_tickets._PENDING) == 1


@pytest.fixture
def hosted(identity_db, tmp_path, monkeypatch):
    """Two projects of one owner: an editor may write in the first, and at first sees nothing of the second."""
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect, now
    from tracecad.identity.scoped_store import ScopedStore

    monkeypatch.setenv("TRACE_PUBLIC_URL", ORIGIN)
    raw_store = Store(tmp_path)
    store = ScopedStore(raw_store)
    users = {role: Principal(identity_db, role * 4, "member", "mcp") for role in ("owner", "editor", "viewer")}
    with connect(identity_db, write=True) as conn:
        for user in users.values():
            conn.execute(
                """INSERT INTO users (id, email, email_normalized, display_name, password_hash, site_role,
                   status, created_at, updated_at) VALUES (%s, %s, %s, 'U', 'x', 'member', 'active', %s, %s)""",
                (user.user_id, user.user_id, user.user_id, now(), now()))
    with bind(users["owner"]):
        revisions = {name: store.save(design(name), None)["revision"] for name in (PROJECT, "private")}

    def grant(role, project):
        with connect(identity_db, write=True) as conn:
            conn.execute(
                """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
                   SELECT id, %s, %s, owner_id, %s, %s FROM projects WHERE slug=%s""",
                (users[role].user_id, role, now(), now(), project))

    grant("editor", PROJECT)
    grant("viewer", PROJECT)
    client = TestClient(create_app(raw_store, None, identity_db=identity_db), base_url=ORIGIN)

    class Hosted:
        lab = Lab(store, "hosted", "agent")

        def prepare(self, role, name=PROJECT, **files):
            with bind(users[role]):
                return self.lab.upload_prepare(name, revisions[name], "U1", **announce(**files))

        def register(self, name, data):
            with bind(users["owner"]):
                self.lab.register(name, revisions[name], "U1", base64.b64encode(data).decode())

        def image(self, name, data):
            return raw_store.evidence_dir(name).parent / "firmware-lab" / "images" / sha(data)

    result = Hosted()
    result.client, result.db, result.grant, result.revisions = client, identity_db, grant, revisions
    return result


def test_account_uploads_with_its_ticket_alone(hosted):
    from tracecad.identity.db import connect

    prepared = hosted.prepare("editor", flash=FLASH)
    assert hosted.client.put(prepared["upload_url"], content=FLASH).status_code == 403
    assert send(hosted.client, prepared, FLASH, Cookie="trace_session=x").status_code == 403
    assert send(hosted.client, prepared, FLASH, Authorization="Bearer x").status_code == 403
    response = send(hosted.client, prepared, FLASH)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert send(hosted.client, prepared, FLASH).status_code == 401

    prepared = hosted.prepare("editor", flash=FLASH)
    with connect(hosted.db, write=True) as conn:
        conn.execute("UPDATE users SET status='disabled' WHERE id=%s", ("editor" * 4,))
    assert send(hosted.client, prepared, FLASH).status_code == 401


def test_write_access_is_checked_at_both_steps(hosted):
    from tracecad.identity.db import connect

    with pytest.raises(PermissionError):
        hosted.prepare("viewer", flash=FLASH)
    with pytest.raises(FileNotFoundError):
        hosted.prepare("editor", "private", flash=FLASH)
    prepared = hosted.prepare("editor", flash=FLASH)
    with connect(hosted.db, write=True) as conn:
        conn.execute("DELETE FROM project_members WHERE user_id=%s", ("editor" * 4,))
    assert send(hosted.client, prepared, b"not read").status_code == 404


def test_image_of_an_unreadable_project_is_neither_revealed_nor_shared(hosted):
    hosted.register("private", FLASH)
    prepared = hosted.prepare("editor", flash=FLASH)
    assert prepared["deduplicated"] is False
    assert send(hosted.client, prepared, FLASH).status_code == 200
    assert not hosted.image(PROJECT, FLASH).samefile(hosted.image("private", FLASH))


@pytest.mark.parametrize("role", ["owner", "editor"])
def test_image_of_a_runnable_project_is_shared_after_its_bytes_were_sent(hosted, role, monkeypatch):
    from tracecad.identity import accounting
    from tracecad.identity.db import connect

    hosted.register("private", FLASH)
    if role == "editor":
        hosted.grant("editor", "private")
    with connect(hosted.db) as conn:
        used = sum(accounting._firmware_totals(conn, hosted.lab.store._store, "owner" * 4))
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", used + MIB)
    prepared = hosted.prepare(role, flash=FLASH)
    assert prepared["deduplicated"] is True
    assert send(hosted.client, prepared, b"y" * len(FLASH)).json()["code"] == "digest-mismatch"
    assert not hosted.image(PROJECT, FLASH).exists()
    prepared = hosted.prepare(role, flash=FLASH)
    assert send(hosted.client, prepared, FLASH).status_code == 200
    assert hosted.image(PROJECT, FLASH).samefile(hosted.image("private", FLASH))
    assert not list(hosted.image(PROJECT, FLASH).parent.parent.glob(".stage-*"))


def test_assembled_build_shares_the_same_image(hosted):
    prepared = hosted.prepare("owner", "private", **BUILD)
    image = send(hosted.client, prepared, b"".join(BUILD.values())).json()["image"]
    prepared = hosted.prepare("owner", **BUILD)
    assert prepared["deduplicated"] is False
    assert send(hosted.client, prepared, b"".join(BUILD.values())).json()["image"] == image
    images = [hosted.image(name, b"").with_name(image) for name in (PROJECT, "private")]
    assert images[0].samefile(images[1])


@pytest.mark.parametrize("damage", ["archived", "content", "link"])
def test_unusable_stored_images_are_not_shared(hosted, damage, tmp_path):
    from tracecad.identity.db import connect

    hosted.register("private", FLASH)
    stored = hosted.image("private", FLASH)
    if damage == "archived":
        with connect(hosted.db, write=True) as conn:
            conn.execute("UPDATE projects SET state='archived', archived_at=1 WHERE slug='private'")
    else:
        stored.unlink()
        if damage == "content":
            stored.write_bytes(b"y" * len(FLASH))
        else:
            (tmp_path / "elsewhere").write_bytes(FLASH)
            stored.symlink_to(tmp_path / "elsewhere")
    assert hosted.prepare("owner", flash=FLASH)["deduplicated"] is False


def test_full_storage_is_reported_before_the_transfer(hosted, monkeypatch):
    from tracecad.firmware.ledger import FIRST_LEDGER_BYTES
    from tracecad.identity import accounting

    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", MIB)
    metadata = 16 * 1024 + FIRST_LEDGER_BYTES
    with pytest.raises(Conflict) as refusal:
        hosted.prepare("editor", flash=FLASH)
    assert refusal.value.code == "storage-full"
    assert refusal.value.shortfall_bytes == 3 * MIB + metadata
    assert refusal.value.additional_bytes == {
        "image_bytes": 4 * MIB, "metadata_bytes": metadata, "total_bytes": 4 * MIB + metadata}
    assert not upload_tickets._PENDING
    assert not hosted.image(PROJECT, FLASH).parent.parent.exists()
