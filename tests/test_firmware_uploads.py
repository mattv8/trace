"""Direct firmware uploads: prepared over MCP, sent once over HTTP, and assigned only when every byte is right.

Accounts run on SQLite behind psycopg's interface, so that all of these rules are checked without a server. The tests marked
`on_both_databases` repeat the rules that depend on SQL with PostgreSQL, if TRACE_TEST_DATABASE_URL is set.
"""

import base64
import hashlib
import json
import os
import re
import shlex
import sqlite3
import struct
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit

import anyio
import psycopg
import pytest
from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError
from mcp_sign_in import access_token
from psycopg.types.json import Jsonb
from starlette.requests import ClientDisconnect
from test_esp32_flash import esp_image
from test_firmware_arm_image import FLASH, elf, raw

from tracecad import hosted_mcp
from tracecad.api import create_app
from tracecad.cli import example
from tracecad.esp32.flash import BOOTLOADER_OFFSET, PARTITIONS_OFFSET
from tracecad.firmware import routes, service, uploads
from tracecad.firmware.ledger import FIRST_LEDGER_BYTES, Ledger, Reader
from tracecad.firmware.refusals import Conflict, Refusal
from tracecad.firmware.uploads import (
    MAX_MULTIPART_OVERHEAD,
    MAX_PENDING_PER_USER,
    TTL_SECONDS,
    FirmwareUploadStore,
    InflightUploadGate,
    UploadAuthError,
    UploadPartSpec,
    build_curl_command,
    is_upload_path,
    sweep_staging,
)
from tracecad.identity import accounting
from tracecad.identity import db as identity_database
from tracecad.identity.context import Principal, bind
from tracecad.identity.db import connect
from tracecad.identity.scoped_store import ScopedStore
from tracecad.mcp_server import create_server
from tracecad.store import RevisionConflict, Store

MIB = 1024 * 1024
FLASH_BYTES = 4 * MIB
APP_OFFSET = 0x10000
APP_SLOT_BYTES = 0x10000
MAX_BOOTLOADER = 28671
MAX_PARTITIONS = 3072
TOKEN = "secret"
HEADER = "X-Trace-Upload-Token"
BUILD_PARTS = ("bootloader", "partitions", "firmware")
CLASSIC_MPN = "ESP32-MINI-1-N4"
C6_MPN = "ESP32-C6-MINI-1-N4"
BUILD = {
    "bootloader": b"\xe9boot",
    "partitions": struct.pack("<2sBBII16sI", b"\xaa\x50", 0, 0, APP_OFFSET, APP_SLOT_BYTES, b"factory", 0),
    "firmware": b"\xe9first app",
}
NEXT_BUILD = {**BUILD, "firmware": b"\xe9second app"}
UNRELATED_BUILD = {"bootloader": b"\xe9other boot", "partitions": BUILD["partitions"] + b"\xff" * 32,
                   "firmware": b"\xe9third app"}
RAW = {"flash": b"r" * FLASH_BYTES}
OTHER_RAW = {"flash": b"s" * FLASH_BYTES}

on_both_databases = pytest.mark.parametrize("accounts", ["sqlite", "postgres"], indirect=True)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def specs(files: dict[str, bytes]) -> dict[str, dict]:
    return {part: {"size": len(data), "sha256": sha256(data)} for part, data in files.items()}


def assembled(files: dict[str, bytes], size: int = FLASH_BYTES, *, bootloader_offset: int = BOOTLOADER_OFFSET) -> bytes:
    image = bytearray(b"\xff" * size)
    for offset, part in ((bootloader_offset, "bootloader"), (PARTITIONS_OFFSET, "partitions"), (APP_OFFSET, "firmware")):
        image[offset:offset + len(files[part])] = files[part]
    return bytes(image)


def design(name: str = "main", mpn: str = "ESP32-MINI-1-N4", **changes) -> dict:
    board = {**example("led-circuit"), "name": name}
    module = {**board["components"][0], "ref": "U1", "mpn": mpn, "value": mpn,
              "pins": {"7": "SIGNAL", "8": "VCC", "11": "GND"}, **changes}
    return {**board, "components": [*board["components"], module]}


def esp_design(name: str, mpn: str) -> dict:
    if mpn == C6_MPN:
        return design(name, mpn, footprint="RF_Module:ESP32-C6-MINI-1", pins={"5": "SIGNAL"})
    return design(name, mpn)


class Clock:
    def __init__(self):
        self.skipped = 0

    def __call__(self) -> float:
        return time.time() + self.skipped


class Site:
    """The web app and its MCP server on one store, with the image of BUILD's module in the project `main`."""

    def __init__(self, root: Path, monkeypatch, *, token: str | None = None, dsn: str | None = None):
        self.dsn = dsn
        self.clock = Clock()
        self.raw_store = Store(root)
        self.store = ScopedStore(self.raw_store) if dsn else self.raw_store
        self.revisions = {}
        create = hosted_mcp.create_hosted_mcp

        def capture(store, **options):
            self.server, mcp_app = create(store, **options)
            self.tickets = options["upload_store"]
            self.tickets._clock = self.clock
            return self.server, mcp_app

        with monkeypatch.context() as patch:
            patch.setattr(hosted_mcp, "create_hosted_mcp", capture)
            self.app = create_app(self.raw_store, token, identity_db=dsn)
        self.client = TestClient(self.app, base_url="http://localhost")

    def acting_as(self, user: str, grant: str | None = None):
        return bind(Principal(self.dsn, user, "member", "mcp", grant_id=grant) if self.dsn else None)

    def save(self, board: dict, *, user: str = "owner") -> str:
        name = board["name"]
        with self.acting_as(user):
            self.revisions[name] = self.store.save(board, self.revisions.get(name))["revision"]
        return self.revisions[name]

    def revise(self, name: str = "main") -> str:
        with self.acting_as("owner"):
            current = self.store.inspect(name)["design"]
        return self.save({**current, "width": current["width"] + 1})

    def call(self, tool: str, *, user: str = "owner", grant: str | None = None, **arguments) -> dict:
        with self.acting_as(user, grant):
            result = anyio.run(self.server.call_tool, tool, arguments)
        return result[1] if isinstance(result, tuple) else json.loads(result[0].text)

    def prepare(self, files: dict[str, bytes], *, project: str = "main", **options) -> dict:
        return self.prepare_specs(specs(files), project=project, **options)

    def prepare_specs(self, parts: dict[str, dict], *, project: str = "main", ref: str = "U1",
                      expected: str | None = None, **identity) -> dict:
        return self.call("firmware_upload_prepare", name=project, expected=expected or self.revisions[project],
                         ref=ref, **identity, **parts)

    def refusal(self, parts: dict[str, dict], **options) -> Exception:
        with pytest.raises(ToolError) as caught:
            self.prepare_specs(parts, **options)
        return caught.value.__cause__

    def send(self, answer: dict, files: dict[str, bytes], *, parts=None, headers=None, client=None):
        """Do what the answer says. `parts` sends other files than the ones it asks for."""
        client = client or self.client
        sending = answer["upload_parts"] if parts is None else parts
        path = urlsplit(answer["url"]).path
        headers = {answer["header"]: answer["token"], **(headers or {})}
        if answer["method"] == "PUT":
            return client.put(path, content=files["flash"], headers=headers)
        return client.post(path, headers=headers, files=form(files, sending) if sending else None)

    def upload(self, files: dict[str, bytes], **options) -> dict:
        response = self.send(self.prepare(files, **options), files)
        assert response.status_code == 200, response.text
        return response.json()

    def ticket(self, answer: dict):
        return self.tickets._tickets[answer["upload_id"]]

    def lab_root(self, project: str = "main") -> Path:
        return self.raw_store._project(project) / "firmware-lab"

    def images(self, project: str = "main") -> dict[str, Path]:
        return {path.name: path for path in (self.lab_root(project) / "images").glob("*")}

    def rows(self, table: str, project: str = "main") -> list[dict]:
        with closing(sqlite3.connect(self.lab_root(project) / "ledger.sqlite3")) as db:
            db.row_factory = sqlite3.Row
            return sorted((dict(row) for row in db.execute(f"SELECT * FROM {table}")), key=repr)

    def assigned(self, project: str = "main") -> str | None:
        return {row["revision"]: row["image"] for row in self.rows("assignments", project)}.get(self.revisions[project])

    def stored(self, project: str = "main") -> tuple | None:
        if not self.lab_root(project).exists():
            return None
        return sorted(self.images(project)), *(self.rows(table, project) for table in ("assignments", "build_parts", "runs"))

    def staged(self) -> list[Path]:
        root = uploads.staging_root(self.raw_store.root)
        return list(root.iterdir()) if root.exists() else []

    @contextmanager
    def unchanged(self, project: str = "main"):
        before = self.stored(project)
        yield
        assert self.stored(project) == before
        assert self.staged() == []


class SqliteConnection:
    """The few parts of a psycopg connection that Trace uses. A write transaction stands in for every lock."""

    _LOCKS = re.compile(r"\sFOR (?:UPDATE(?: OF \w+)?|KEY SHARE|SHARE)")

    def __init__(self, path: str):
        self.read_only = False
        self._db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self._db.row_factory = lambda cursor, row: dict(zip((column[0] for column in cursor.description), row, strict=True))
        self._db.create_function("hashtextextended", 2, lambda _text, _seed: 0)
        self._db.create_function("pg_advisory_xact_lock", 1, lambda _key: None)

    def __enter__(self):
        return self

    def __exit__(self, kind, _error, _traceback):
        if self._db.in_transaction:
            self._db.execute("COMMIT" if kind is None else "ROLLBACK")
        self._db.close()

    def execute(self, query: str, parameters=()):
        if not self._db.in_transaction:
            self._db.execute(f"PRAGMA query_only={int(self.read_only)}")
            self._db.execute("BEGIN" if self.read_only else "BEGIN IMMEDIATE")
        query = self._LOCKS.sub("", query).replace("::text", "").replace("%s", "?").replace("%%", "%")
        return self._db.execute(query, [json.dumps(value.obj) if isinstance(value, Jsonb) else value for value in parameters])

    def commit(self) -> None:
        self._db.execute("COMMIT")


def sqlite_identity_db(path: Path, monkeypatch) -> str:
    """The first three migrations hold all that uploads use. Released migrations never change, so this stays true."""
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        for version in (1, 2, 3):
            db.executescript(identity_database._scripts()[version].decode().replace("::jsonb", ""))
    monkeypatch.setattr(psycopg, "connect", lambda dsn, **_options: SqliteConnection(dsn))
    return str(path)


class Accounts(Site):
    """An owner with the projects main, shared and secret, an editor and a viewer of the first two, and a stranger."""

    def __init__(self, dsn: str, root: Path, monkeypatch):
        super().__init__(root, monkeypatch, dsn=dsn)
        for user in ("owner", "editor", "viewer", "stranger"):
            self.change("""INSERT INTO users (id, email, email_normalized, display_name, password_hash,
                                              site_role, status, created_at, updated_at)
                           VALUES (%s, %s, %s, %s, 'hash', 'member', 'active', 1, 1)""", (user,) * 4)
        for project in ("main", "shared", "secret"):
            self.save(design(project))
        for project in ("main", "shared"):
            for role in ("editor", "viewer"):
                self.grant_role(project, role)

    def change(self, query: str, parameters: tuple = ()) -> None:
        with connect(self.dsn, write=True) as conn:
            conn.execute(query, parameters)

    def grant_role(self, project: str, role: str) -> None:
        self.change("""INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
                       SELECT id, %s, %s, 'owner', 1, 1 FROM projects WHERE slug = %s""", (role, role, project))

    def revoke_member(self, project: str, user: str = "editor") -> None:
        self.change("""DELETE FROM project_members WHERE user_id = %s
                       AND project_id = (SELECT id FROM projects WHERE slug = %s)""", (user, project))

    def end_write_access(self, role: str | None) -> None:
        """Leave the editor of main with this role instead, or with none."""
        if role is None:
            self.revoke_member("main")
        else:
            self.change("""UPDATE project_members SET role = %s WHERE user_id = 'editor'
                           AND project_id = (SELECT id FROM projects WHERE slug = 'main')""", (role,))

    def transfer(self, project: str, new_owner: str) -> None:
        self.change("UPDATE projects SET owner_id = %s WHERE slug = %s", (new_owner, project))

    def archive(self, project: str) -> None:
        self.change("UPDATE projects SET state = 'archived', archived_at = 1 WHERE slug = %s", (project,))

    def disable(self, user: str) -> None:
        self.change("UPDATE users SET status = 'disabled' WHERE id = %s", (user,))

    def sign_in(self, user: str) -> tuple[str, str]:
        """An OAuth access token for this user, and the id of its grant."""
        token = access_token(self.dsn, user)
        with connect(self.dsn) as conn:
            return token, conn.execute("SELECT id FROM oauth_grants WHERE user_id = %s", (user,)).fetchone()["id"]

    def revoke_grant(self, grant: str) -> None:
        self.change("UPDATE oauth_grants SET revoked_at = 2 WHERE id = %s", (grant,))

    def owner_bytes(self) -> int:
        return self.call("firmware_storage", name="main")["used_bytes"]


def form(files: dict[str, bytes], parts=None) -> dict:
    return {part: (f"{part}.bin", files[part]) for part in (files if parts is None else parts)}


@pytest.fixture(autouse=True)
def _public_address(monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")


@pytest.fixture
def accounts(request, tmp_path, monkeypatch) -> Accounts:
    if getattr(request, "param", "sqlite") == "postgres":
        dsn = request.getfixturevalue("identity_db")
    else:
        dsn = sqlite_identity_db(tmp_path / "identity.sqlite3", monkeypatch)
    # A thread of the server's start could outlive the test and its database.
    monkeypatch.setattr(accounting, "insist_in_background", lambda write: write())
    return Accounts(dsn, tmp_path / "store", monkeypatch)


@pytest.fixture
def site(tmp_path, monkeypatch) -> Site:
    site = Site(tmp_path / "store", monkeypatch, token=TOKEN)
    site.save(design())
    return site


@pytest.fixture
def local(tmp_path, monkeypatch) -> Site:
    site = Site(tmp_path / "store", monkeypatch)
    site.save(design())
    return site


@pytest.fixture(params=["local", "site", "accounts"])
def any_site(request) -> Site:
    return request.getfixturevalue(request.param)


def outcome(response) -> tuple[int, str]:
    return response.status_code, response.json().get("code")


# Uploads that work


def test_a_build_is_prepared_over_mcp_and_uploaded_over_http(any_site):
    answer = any_site.prepare(BUILD)
    assert not any_site.lab_root().exists() and any_site.staged() == []
    assert (answer["method"], answer["content_type"], answer["mode"]) == ("POST", "multipart/form-data", "build")
    assert (answer["upload_parts"], answer["reused_parts"]) == (list(BUILD_PARTS), [])
    assert (answer["target"], answer["flash_bytes"], answer["ttl_seconds"]) == ("esp32-mini-1-n4", FLASH_BYTES, TTL_SECONDS)

    response = any_site.send(answer, BUILD)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    image = assembled(BUILD)
    result = response.json()
    assert (result["image"], result["ref"], result["revision"]) == (sha256(image), "U1", any_site.revisions["main"])
    assert (result["deduplicated"], result["reused_parts"]) == (False, [])
    assert result["additional_bytes"]["image_bytes"] == FLASH_BYTES
    assert any_site.assigned() == sha256(image)
    stored = any_site.images()[sha256(image)]
    assert stored.read_bytes() == image and not stored.stat().st_mode & 0o222
    offsets = {"bootloader": BOOTLOADER_OFFSET, "partitions": PARTITIONS_OFFSET, "firmware": APP_OFFSET}
    assert {row["part"]: (row["image"], row["sha256"], row["offset"], row["size"]) for row in any_site.rows("build_parts")} == {
        part: (sha256(image), sha256(data), offsets[part], len(data)) for part, data in BUILD.items()}
    assert any_site.staged() == []


def test_the_curl_command_of_a_build_sends_a_form(site):
    answer = site.prepare(BUILD)
    assert answer["curl"].startswith("curl --fail-with-body -sS -X POST -H 'X-Trace-Upload-Token: ")
    assert shlex.split(answer["curl"]) == [
        "curl", "--fail-with-body", "-sS", "-X", "POST", "-H", f"{HEADER}: {answer['token']}",
        "-F", "bootloader=@bootloader.bin", "-F", "partitions=@partitions.bin", "-F", "firmware=@firmware.bin", answer["url"]]


def test_the_curl_command_quotes_what_a_shell_would_read():
    url, token = "http://localhost/a b?x=1&y=$(id)", "it's;`id`"
    words = shlex.split(build_curl_command(url, token, "POST", []))
    assert words == ["curl", "--fail-with-body", "-sS", "-X", "POST", "-H", f"{HEADER}: {token}", url]


@pytest.mark.parametrize(("mpn", "mebibytes"), [
    ("ESP32-MINI-1-N4", 4), ("ESP32-WROOM-32E-N8", 8), ("NINA-W106-10B", 8), ("ESP32-WROOM-32E-N16", 16)])
def test_a_raw_image_of_any_module_size_is_sent_as_it_is(site, mpn, mebibytes):
    site.save(design("board", mpn))
    files = {"flash": bytes([mebibytes]) * (mebibytes * MIB)}
    answer = site.prepare(files, project="board")
    assert (answer["method"], answer["content_type"], answer["mode"]) == ("PUT", "application/octet-stream", "raw")
    words = shlex.split(answer["curl"])
    assert words[words.index("--data-binary") + 1] == "@flash.bin"
    assert "Content-Type: application/octet-stream" in words
    assert not {"-d", "--data", "-F"} & set(words)

    response = site.send(answer, files)

    assert response.status_code == 200, response.text
    assert site.assigned("board") == sha256(files["flash"])
    assert site.images("board")[sha256(files["flash"])].stat().st_size == mebibytes * MIB
    assert site.rows("build_parts", "board") == []


def test_a_raw_image_may_also_come_in_a_form(site):
    answer = site.prepare(RAW)
    response = site.client.post(urlsplit(answer["url"]).path, files=form(RAW), headers={HEADER: answer["token"]})
    assert response.status_code == 200, response.text
    assert site.assigned() == sha256(RAW["flash"])


def esp_build(chip_id: int) -> dict[str, bytes]:
    return {**BUILD, "bootloader": esp_image(chip_id), "firmware": esp_image(chip_id, b"\x01\x02\x03\x05")}


@pytest.mark.parametrize("mode", ["raw", "split"])
def test_c6_upload_can_be_assigned_and_reused(site, mode):
    first = site.save(esp_design("c6", C6_MPN))
    build = esp_build(13)
    raw = assembled(build, bootloader_offset=0)
    files = {"flash": raw} if mode == "raw" else build
    assert site.upload(files, project="c6")["image"] == sha256(raw)
    assert site.images("c6")[sha256(raw)].read_bytes() == raw

    second = site.revise("c6")
    assert site.prepare(files, project="c6")["upload_parts"] == []
    result = site.call("firmware_reuse", name="c6", expected=second, ref="U1", from_revision=first)
    assert result["image"] == site.assigned("c6") == sha256(raw)


@pytest.mark.parametrize("image", [
    raw(),
    elf([(1, FLASH, FLASH, raw(), 10)], extra=bytes(524_288)),
])
def test_stm32_upload_and_cached_reuse(site, image):
    board = design("stm32", "STM32F411CEU6",
                   footprint="Package_QFP:UFQFPN-48-1EP_7x7mm_P0.5mm", pins={"15": "SIGNAL"})
    first = site.save(board)
    files = {"flash": image}
    assert site.upload(files, project="stm32")["image"] == sha256(image)
    site.revise("stm32")
    prepared = site.prepare(files, project="stm32")
    assert prepared["upload_parts"] == []
    response = site.send(prepared, files)
    assert response.status_code == 200, response.text
    assert response.json()["image"] == sha256(image)
    third = site.revise("stm32")
    result = site.call("firmware_reuse", name="stm32", expected=third, ref="U1", from_revision=first)
    assert result["image"] == sha256(image)


@pytest.mark.parametrize("image", [raw() + bytes(524_288), b":00000001FF\n"])
def test_stm32_upload_rejects_invalid_images(site, image):
    site.save(design("stm32", "STM32F411CEU6",
                     footprint="Package_QFP:UFQFPN-48-1EP_7x7mm_P0.5mm", pins={"15": "SIGNAL"}))
    response = site.send(site.prepare({"flash": image}, project="stm32"), {"flash": image})
    assert response.status_code == 400


def test_stm32_prepare_rejects_build_and_oversized_image(site):
    site.save(design("stm32", "STM32F411CEU6",
                     footprint="Package_QFP:UFQFPN-48-1EP_7x7mm_P0.5mm", pins={"15": "SIGNAL"}))
    assert site.refusal(specs(BUILD), project="stm32").code == "upload-invalid"
    oversized = {"flash": {"size": 4_194_305, "sha256": "a" * 64}}
    assert site.refusal(oversized, project="stm32").code == "flash-size"


def test_stm32_reuse_between_projects_uses_actual_image_length(site):
    image = elf([(1, FLASH, FLASH, raw(), 10)], extra=bytes(524_288))
    footprint = "Package_QFP:UFQFPN-48-1EP_7x7mm_P0.5mm"
    source = site.save(design("source", "STM32F411CEU6", footprint=footprint, pins={"15": "SIGNAL"}))
    site.upload({"flash": image}, project="source")
    dest = site.save(design("destination", "STM32F411CEU6", footprint=footprint, pins={"15": "SIGNAL"}))
    result = site.call("firmware_reuse", name="destination", expected=dest, ref="U1",
                       from_project="source", from_revision=source)
    assert result["image"] == sha256(image)
    assert site.images("destination")[sha256(image)].read_bytes() == image


@pytest.mark.parametrize(("source_mpn", "destination_mpn", "chip_id", "offset"), [
    (CLASSIC_MPN, C6_MPN, 0, 0x1000),
    (C6_MPN, CLASSIC_MPN, 13, 0),
])
def test_equal_size_raw_upload_and_revision_reuse_reject_the_other_chip(
    site, source_mpn, destination_mpn, chip_id, offset,
):
    first = site.save(esp_design("board", source_mpn))
    files = {"flash": assembled(esp_build(chip_id), bootloader_offset=offset)}
    site.upload(files, project="board")
    second = site.save(esp_design("board", destination_mpn))

    with site.unchanged("board"):
        answer = site.prepare(files, project="board")
        assert answer["upload_parts"] == ["flash"]
        assert site.send(answer, files).status_code == 400
        with pytest.raises(ToolError) as caught:
            site.call("firmware_reuse", name="board", expected=second, ref="U1", from_revision=first)
        assert caught.value.__cause__.code == "target-changed"


def test_split_cache_does_not_offer_classic_parts_to_c6(site):
    classic = esp_build(0)
    site.upload(classic)
    site.save(esp_design("c6", C6_MPN))
    answer = site.prepare(esp_build(13), project="c6")
    assert answer["upload_parts"] == list(BUILD_PARTS)
    assert answer["reused_parts"] == []


@pytest.mark.parametrize("part", ["bootloader", "firmware"])
def test_c6_split_upload_refuses_a_classic_binary(site, part):
    site.save(esp_design("c6", C6_MPN))
    mixed = {**esp_build(13), part: esp_build(0)[part]}
    with site.unchanged("c6"):
        response = site.send(site.prepare(mixed, project="c6"), mixed)
        assert response.status_code == 400


def test_a_build_fits_the_flash_of_a_larger_module(site):
    site.save(design("large", "ESP32-WROOM-32E-N16"))
    image = site.upload(BUILD, project="large")["image"]
    assert image == sha256(assembled(BUILD, 16 * MIB))


def test_the_older_tools_answer_as_before_and_their_builds_are_reused(site):
    encoded = {f"{part}_b64": base64.b64encode(data).decode() for part, data in BUILD.items()}
    target = {"name": "main", "expected": site.revisions["main"], "ref": "U1"}
    built = site.call("firmware_build", **target, **encoded)
    assert built == {"image": sha256(assembled(BUILD)), "target": "esp32-mini-1-n4", "ref": "U1",
                     "revision": site.revisions["main"]}
    assert {row["part"] for row in site.rows("build_parts")} == set(BUILD_PARTS)
    assert site.prepare(NEXT_BUILD)["upload_parts"] == ["firmware"]

    registered = site.call("firmware_register", **target, flash_b64=base64.b64encode(RAW["flash"]).decode())
    assert registered == {**built, "image": sha256(RAW["flash"])}
    assert site.prepare(RAW)["upload_parts"] == []


@on_both_databases
def test_a_signed_in_agent_uploads_through_the_real_endpoints(accounts):
    token, grant = accounts.sign_in("editor")
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "firmware_upload_prepare",
        "arguments": {"name": "main", "expected": accounts.revisions["main"], "ref": "U1", **specs(BUILD)}}}
    headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {token}"}
    with TestClient(accounts.app, base_url="http://localhost") as client:
        answers = []
        for _ in range(2):
            result = client.post("/mcp", json=message, headers=headers).json()["result"]
            assert not result.get("isError"), result
            answers.append(json.loads(result["content"][0]["text"]))
        assert accounts.ticket(answers[1]).grant_id == grant
        superseded, response = (accounts.send(answer, BUILD, client=client) for answer in answers)
        assert outcome(superseded) == (409, "upload-used")
        assert response.status_code == 200, response.text
    assert accounts.assigned() == sha256(assembled(BUILD))


def test_a_token_client_prepares_over_mcp_http(site):
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "firmware_upload_prepare",
        "arguments": {"name": "main", "expected": site.revisions["main"], "ref": "U1", **specs(RAW)}}}
    headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {TOKEN}"}
    with TestClient(site.app, base_url="http://localhost") as client:
        result = client.post("/mcp", json=message, headers=headers).json()["result"]
        response = site.send(json.loads(result["content"][0]["text"]), RAW, client=client)
    assert response.status_code == 200, response.text


# Refusals before a byte is sent


@contextmanager
def nothing_prepared(site: Site, project: str = "main"):
    yield
    assert not site.lab_root(project).exists()
    assert site.staged() == []
    assert site.tickets._tickets == {}


def test_a_full_budget_is_refused_with_what_is_missing(accounts, monkeypatch):
    budget = MIB
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", budget)
    metadata = service.ASSIGNMENT_BYTES + FIRST_LEDGER_BYTES
    with nothing_prepared(accounts):
        error = accounts.refusal(specs(BUILD))
    assert isinstance(error, Conflict) and error.code == "storage-full"
    assert error.additional_bytes == {"image_bytes": FLASH_BYTES, "metadata_bytes": metadata,
                                      "total_bytes": FLASH_BYTES + metadata}
    assert error.shortfall_bytes == FLASH_BYTES + metadata - budget
    assert f"total={FLASH_BYTES + metadata}" in str(error) and f"shortfall_bytes={error.shortfall_bytes}" in str(error)


def test_a_stale_revision_is_refused(any_site):
    stale = any_site.revisions["main"]
    any_site.revise()
    with nothing_prepared(any_site):
        assert isinstance(any_site.refusal(specs(BUILD), expected=stale), RevisionConflict)


@pytest.mark.parametrize(("board", "ref", "code"), [
    (design("board"), "U9", "no-mcu"),
    (design("board", pins={"1": "GND"}), "U1", "mcu-issues"),
    (design("board", "ESP32-WROOM-32E-N16R2"), "U1", "mcu-unsupported"),
    (design("board", "STM32F103C8", mcu={"target": "stm32f1", "pads": {"1": "7"}, "source": "https://example.com/a.pdf"}),
     "U1", "mcu-unsupported"),
], ids=["missing", "unconnected", "psram", "other-target"])
def test_a_module_that_cannot_run_the_build_is_refused(site, board, ref, code):
    site.save(board)
    with nothing_prepared(site, "board"):
        error = site.refusal(specs(BUILD), project="board", ref=ref)
    assert isinstance(error, Refusal) and error.code == code


def of_size(part: str, size: int) -> dict[str, dict]:
    return {**specs(BUILD), part: {"size": size, "sha256": "a" * 64}}


LARGEST_FIRMWARE = FLASH_BYTES - PARTITIONS_OFFSET - len(BUILD["partitions"])


@pytest.mark.parametrize(("parts", "code"), [
    ({}, "upload-invalid"),
    (specs({**RAW, **BUILD}), "upload-invalid"),
    (specs({**RAW, "firmware": BUILD["firmware"]}), "upload-invalid"),
    (specs({"bootloader": BUILD["bootloader"], "firmware": BUILD["firmware"]}), "upload-invalid"),
    (of_size("bootloader", MAX_BOOTLOADER + 1), "build-too-large"),
    (of_size("partitions", MAX_PARTITIONS + 1), "build-partition-table"),
    (of_size("firmware", LARGEST_FIRMWARE + 1), "build-too-large"),
    (specs({"flash": b"x" * (FLASH_BYTES - 1)}), "flash-size"),
    ({"flash": {"size": 8 * MIB, "sha256": "a" * 64}}, "flash-size"),
], ids=["none", "both", "raw-and-firmware", "two-of-three", "bootloader", "partitions", "firmware", "short-raw", "long-raw"])
def test_parts_that_cannot_become_the_image_are_refused(site, parts, code):
    with nothing_prepared(site):
        error = site.refusal(parts)
    assert isinstance(error, Refusal) and error.code == code


@pytest.mark.parametrize(("part", "size"), [
    ("bootloader", MAX_BOOTLOADER), ("partitions", MAX_PARTITIONS), ("firmware", LARGEST_FIRMWARE)])
def test_a_part_of_the_largest_size_is_accepted(site, part, size):
    assert site.prepare_specs(of_size(part, size))["upload_parts"] == list(BUILD_PARTS)


@pytest.mark.parametrize("flash", [
    {"size": 0, "sha256": "a" * 64}, {"size": 16 * MIB + 1, "sha256": "a" * 64}, {"size": FLASH_BYTES, "sha256": "A" * 64},
    {"size": FLASH_BYTES, "sha256": "a" * 63}, {"size": FLASH_BYTES, "sha256": "a" * 64, "path": "/etc/passwd"}])
def test_a_malformed_size_or_digest_is_refused(site, flash):
    with nothing_prepared(site), pytest.raises(ToolError, match="validation error"):
        site.prepare_specs({"flash": flash})


def test_a_full_archive_of_images_in_use_is_refused(site, monkeypatch):
    site.upload(BUILD)
    monkeypatch.setattr(service, "MAX_IMAGES", 1)
    with site.unchanged():
        error = site.refusal(specs(RAW))
    assert isinstance(error, Refusal) and error.code == "archive-full"
    assert site.prepare(BUILD)["upload_parts"] == []


def leave_no_room(accounts: Accounts, monkeypatch, files: dict[str, bytes], *, missing: int = 1) -> None:
    """Make the budget this many bytes too small for these files, so that their commit has to reclaim."""
    storage = accounts.prepare(files)["storage"]
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES",
                        storage["used_bytes"] + storage["estimated_additional_bytes"] - missing)


@on_both_databases
def test_a_full_archive_takes_an_upload_only_if_its_commit_will_remove_an_image(accounts, monkeypatch):
    old = accounts.upload(RAW)["image"]
    accounts.revise()
    with monkeypatch.context() as patch:
        patch.setattr(service, "MAX_IMAGES", 1)
        with accounts.unchanged():
            error = accounts.refusal(specs(OTHER_RAW))
        assert isinstance(error, Refusal) and error.code == "archive-full"

    leave_no_room(accounts, monkeypatch, OTHER_RAW)
    monkeypatch.setattr(service, "MAX_IMAGES", 1)
    answer = accounts.prepare(OTHER_RAW)
    assert answer["storage"]["reclaim_needed_bytes"] == 1
    assert list(accounts.images()) == [old]
    assert accounts.send(answer, OTHER_RAW).status_code == 200
    assert list(accounts.images()) == [sha256(OTHER_RAW["flash"])]


def test_a_full_archive_is_not_helped_by_runs_that_a_commit_would_remove(accounts, monkeypatch):
    accounts.upload(RAW)
    finished_run(accounts, b"x" * 60_000)
    leave_no_room(accounts, monkeypatch, OTHER_RAW)
    monkeypatch.setattr(service, "MAX_IMAGES", 1)
    with accounts.unchanged():
        assert accounts.refusal(specs(OTHER_RAW)).code == "archive-full"


def full_archive_with_an_unused_image_and_a_run(accounts: Accounts, monkeypatch, *, missing: int) -> None:
    accounts.upload(RAW)
    finished_run(accounts, b"x" * 60_000)
    accounts.revise()
    leave_no_room(accounts, monkeypatch, OTHER_RAW, missing=missing)
    monkeypatch.setattr(service, "MAX_IMAGES", 1)


def test_a_full_archive_is_refused_if_removing_runs_may_spare_its_unused_image(accounts, monkeypatch):
    full_archive_with_an_unused_image_and_a_run(accounts, monkeypatch, missing=1)
    with accounts.unchanged():
        error = accounts.refusal(specs(OTHER_RAW))
    assert isinstance(error, Refusal) and error.code == "archive-full"
    assert len(accounts.rows("runs")) == 1


def test_a_full_archive_takes_an_upload_if_removing_runs_is_not_enough(accounts, monkeypatch):
    full_archive_with_an_unused_image_and_a_run(accounts, monkeypatch, missing=1)
    runs_bytes, _, image_count = Reader(accounts.lab_root()).reclaimable_breakdown(accounts.revisions["main"])
    assert runs_bytes > 0 and image_count == 1
    budget = accounting.FIRMWARE_BUDGET_BYTES + 1
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", budget - runs_bytes)
    assert accounts.refusal(specs(OTHER_RAW)).code == "archive-full"

    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", budget - runs_bytes - 1)
    answer = accounts.prepare(OTHER_RAW)
    assert answer["storage"]["reclaim_needed_bytes"] == runs_bytes + 1
    response = accounts.send(answer, OTHER_RAW)
    assert response.status_code == 200, response.text
    assert list(accounts.images()) == [accounts.assigned()] == [sha256(OTHER_RAW["flash"])]


def test_a_full_archive_gives_up_an_image_that_only_another_owner_shares(accounts, monkeypatch):
    accounts.upload(RAW)
    image = accounts.images()[accounts.upload(RAW, project="shared")["image"]]
    assert image.stat().st_nlink == 2
    accounts.transfer("shared", "stranger")
    accounts.revise()
    leave_no_room(accounts, monkeypatch, OTHER_RAW)
    monkeypatch.setattr(service, "MAX_IMAGES", 1)
    accounts.upload(OTHER_RAW)
    assert list(accounts.images()) == [sha256(OTHER_RAW["flash"])]


@pytest.mark.parametrize("address", [None, "http://trace.example"])
def test_a_server_without_a_safe_public_address_prepares_nothing(any_site, monkeypatch, address):
    if address is None:
        monkeypatch.delenv("TRACE_PUBLIC_URL")
    else:
        monkeypatch.setenv("TRACE_PUBLIC_URL", address)
    monkeypatch.setenv("TRACE_URL", "https://other.example")
    with nothing_prepared(any_site):
        error = any_site.refusal(specs(BUILD))
    assert isinstance(error, Refusal) and error.code == "upload-unavailable"
    assert "TRACE_PUBLIC_URL" in str(error)


@pytest.mark.parametrize("address", ["https://trace.example", "http://localhost:8300"])
def test_a_link_points_to_the_public_address(any_site, monkeypatch, address):
    monkeypatch.setenv("TRACE_PUBLIC_URL", address)
    answer = any_site.prepare(BUILD)
    assert answer["url"] == f"{address}/api/projects/main/firmware/uploads/{answer['upload_id']}"
    assert shlex.split(answer["curl"])[-1] == answer["url"]


def test_a_user_who_is_preparing_does_not_hold_up_others(accounts, monkeypatch):
    preparing, go_on = threading.Event(), threading.Event()
    announced_parts = service._announced_parts

    def hold_the_first(*parts):
        if not preparing.is_set():
            preparing.set()
            assert go_on.wait(timeout=30)
        return announced_parts(*parts)

    monkeypatch.setattr(service, "_announced_parts", hold_the_first)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(accounts.prepare, RAW)
        try:
            assert preparing.wait(timeout=30)
            error = accounts.refusal(specs(RAW))
            assert isinstance(error, Conflict) and error.code == "too-many-uploads"
            assert accounts.prepare(RAW, user="editor")["upload_parts"] == ["flash"]
        finally:
            go_on.set()
        assert first.result(timeout=30)["upload_parts"] == ["flash"]
    assert accounts.prepare(RAW)["upload_parts"] == ["flash"]


def test_a_local_stdio_server_has_no_upload_address(tmp_path):
    store = Store(tmp_path)
    revision = store.save(design(), None)["revision"]
    arguments = {"name": "main", "expected": revision, "ref": "U1", **specs(BUILD)}
    with pytest.raises(ToolError, match="hosted Trace server") as caught:
        anyio.run(create_server(store).call_tool, "firmware_upload_prepare", arguments)
    assert caught.value.__cause__.code == "upload-unavailable"
    assert not (store._project("main") / "firmware-lab").exists()


@on_both_databases
@pytest.mark.parametrize(("user", "error"), [("viewer", PermissionError), ("stranger", FileNotFoundError)])
def test_only_who_may_write_can_prepare(accounts, user, error):
    with nothing_prepared(accounts):
        assert isinstance(accounts.refusal(specs(BUILD), user=user), error)


# Space that only a commit frees


def finished_run(site: Site, serial: bytes, project: str = "main") -> str:
    ledger = Ledger(site.lab_root(project))
    run = ledger.enqueue_session(site.revisions[project], "d" * 64, "U1", {"id": "power-on"}, "start", "hosted")["id"]
    ledger.claim("hosted", run)
    ledger.finish(run, "unknown", [], "test", serial)
    return run


@on_both_databases
@pytest.mark.parametrize("reclaimable", ["image", "run"])
def test_a_commit_frees_what_prepare_only_counts(accounts, monkeypatch, reclaimable):
    old = accounts.upload(RAW)["image"]
    if reclaimable == "image":
        accounts.revise()
    else:
        finished_run(accounts, b"x" * 60_000)
    storage = accounts.prepare(OTHER_RAW)["storage"]
    assert storage["reclaim_needed_bytes"] == 0 and "warning" not in storage
    leave_no_room(accounts, monkeypatch, OTHER_RAW)

    with accounts.unchanged():
        answer = accounts.prepare(OTHER_RAW)
        assert answer["storage"]["reclaim_needed_bytes"] == 1
        assert "reclaim" in answer["storage"]["warning"]
        rejected = accounts.send(answer, {"flash": RAW["flash"]})
        assert outcome(rejected) == (400, "upload-digest-mismatch")

    new = accounts.upload(OTHER_RAW)["image"]
    assert accounts.assigned() == new
    assert accounts.rows("runs") == []
    assert set(accounts.images()) == ({new} if reclaimable == "image" else {old, new})


def test_space_lost_after_prepare_is_reported_by_the_upload(accounts, monkeypatch):
    accounts.upload(RAW)
    answer = accounts.prepare(OTHER_RAW)
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", FLASH_BYTES)
    with accounts.unchanged():
        response = accounts.send(answer, OTHER_RAW)
    assert outcome(response) == (409, "storage-full")
    assert response.json()["additional_bytes"]["image_bytes"] == FLASH_BYTES
    assert response.json()["shortfall_bytes"] > 0


@on_both_databases
@pytest.mark.parametrize("files", [BUILD, RAW], ids=["build", "raw"])
def test_an_image_of_this_project_needs_no_free_space(accounts, monkeypatch, files):
    image = accounts.upload(files)["image"]
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", accounts.owner_bytes() - 1)
    answer = accounts.prepare(files)
    assert answer["storage"]["reclaim_needed_bytes"] == answer["storage"]["estimated_additional_bytes"] == 0
    assert answer["upload_parts"] == [] and "warning" not in answer["storage"]
    response = accounts.send(answer, files)
    assert response.status_code == 200, response.text
    assert accounts.assigned() == image


def test_reclaiming_forgets_the_parts_of_removed_images_only(tmp_path):
    ledger = Ledger(tmp_path)
    old_revision, revision = "a" * 32, "b" * 32
    removed, unneeded, assigned = (sha256(name) for name in (b"removed", b"unneeded", b"assigned"))
    (tmp_path / "images").mkdir()
    for age, (image, used_by) in enumerate([(assigned, revision), (unneeded, old_revision), (removed, old_revision)]):
        path = tmp_path / "images" / image
        path.write_bytes(b"x" * 8)
        os.utime(path, (1000 - age, 1000 - age))
        ledger.assign(used_by, "U1", "x", image, parts=[(part, sha256(part.encode()), 0, 1) for part in BUILD_PARTS])

    assert ledger.reclaim(revision, 8) == 8

    assert {path.name for path in (tmp_path / "images").iterdir()} == {unneeded, assigned}
    with closing(sqlite3.connect(tmp_path / "ledger.sqlite3")) as db:
        assert sorted(db.execute("SELECT image, part FROM build_parts")) == sorted(
            (image, part) for image in (unneeded, assigned) for part in BUILD_PARTS)


# Uploads that change nothing


@pytest.fixture
def assigned_site(site) -> Site:
    site.upload(BUILD)
    return site


def chunks(*parts: bytes):
    """A generator makes the client send no Content-Length."""
    yield from parts


def put(site: Site, answer: dict, content, **headers):
    return site.client.put(urlsplit(answer["url"]).path, content=content, headers={HEADER: answer["token"], **headers})


def test_an_expired_link_is_refused(assigned_site):
    answer = assigned_site.prepare(RAW)
    assigned_site.clock.skipped = TTL_SECONDS
    with assigned_site.unchanged():
        assert outcome(assigned_site.send(answer, RAW)) == (410, "upload-expired")


def test_a_link_works_once(assigned_site):
    answer = assigned_site.prepare(RAW)
    assert assigned_site.send(answer, RAW).status_code == 200
    assigned_site.upload(NEXT_BUILD)
    with assigned_site.unchanged():
        assert outcome(assigned_site.send(answer, RAW)) == (409, "upload-used")


def test_a_second_request_during_the_transfer_is_refused(assigned_site):
    answer = assigned_site.prepare(RAW)
    during = []

    def slow_body():
        yield RAW["flash"][:MIB]
        during.append(outcome(assigned_site.send(answer, RAW)))
        yield RAW["flash"][MIB:]

    assert put(assigned_site, answer, slow_body()).status_code == 200
    assert during == [(409, "upload-in-progress")]
    assert assigned_site.assigned() == sha256(RAW["flash"])


@on_both_databases
def test_of_two_requests_at_once_one_is_taken(accounts):
    answer = accounts.prepare(BUILD)
    start = threading.Barrier(2)

    def send():
        start.wait(timeout=10)
        return accounts.send(answer, BUILD).status_code

    with ThreadPoolExecutor(2) as pool:
        attempts = [pool.submit(send) for _ in range(2)]
        assert sorted(attempt.result(timeout=30) for attempt in attempts) == [200, 409]
    assert accounts.assigned() == sha256(assembled(BUILD))


@pytest.mark.parametrize(("body", "refusal"), [
    (RAW["flash"] + b"x", (413, "upload-too-large")),
    (chunks(RAW["flash"], b"x"), (413, "upload-too-large")),
    (RAW["flash"][:-1], (400, "upload-size-mismatch")),
    (chunks(RAW["flash"][:-1]), (400, "upload-size-mismatch")),
    (b"", (400, "upload-size-mismatch")),
    (OTHER_RAW["flash"], (400, "upload-digest-mismatch")),
], ids=["declared-long", "chunked-long", "short", "chunked-short", "empty", "other-bytes"])
def test_a_raw_image_that_differs_from_its_announcement_is_refused(assigned_site, body, refusal):
    answer = assigned_site.prepare(RAW)
    with assigned_site.unchanged():
        assert outcome(put(assigned_site, answer, body)) == refusal
        assert outcome(assigned_site.send(answer, RAW)) == (409, "upload-used")


def test_an_oversized_declaration_is_refused_before_the_body_is_stored(assigned_site, monkeypatch):
    monkeypatch.setattr(uploads, "_stage_raw", lambda *_args: pytest.fail("the body was staged"))
    answer = assigned_site.prepare(RAW)
    assert outcome(put(assigned_site, answer, RAW["flash"] + b"x")) == (413, "upload-too-large")


@pytest.mark.parametrize("length", ["-1", "1_0", "x"])
def test_an_invalid_content_length_is_refused(assigned_site, length):
    answer = assigned_site.prepare(RAW)
    with assigned_site.unchanged():
        assert outcome(put(assigned_site, answer, b"", **{"Content-Length": length})) == (400, "upload-invalid")


@pytest.mark.parametrize(("files", "refusal"), [
    (form({**UNRELATED_BUILD, "firmware": b"\xe9Third app"}), (400, "upload-digest-mismatch")),
    (form({**UNRELATED_BUILD, "firmware": b"\xe9third ap"}), (400, "upload-size-mismatch")),
    (form({**UNRELATED_BUILD, "firmware": b"\xe9third app!"}), (413, "upload-too-large")),
    (form({**UNRELATED_BUILD, "extra": b"x"}), (400, "upload-invalid")),
    (form({**UNRELATED_BUILD, "../firmware": b"x"}), (400, "upload-invalid")),
    ([*form(UNRELATED_BUILD).items(), ("firmware", ("again.bin", UNRELATED_BUILD["firmware"]))], (400, "upload-invalid")),
    (form(UNRELATED_BUILD, ["bootloader", "firmware"]), (400, "upload-missing-part")),
], ids=["digest", "short", "long", "unknown", "path", "repeated", "missing"])
def test_a_form_that_differs_from_its_announcement_is_refused(assigned_site, files, refusal):
    answer = assigned_site.prepare(UNRELATED_BUILD)
    assert answer["upload_parts"] == list(BUILD_PARTS)
    with assigned_site.unchanged():
        response = assigned_site.client.post(urlsplit(answer["url"]).path, files=files, headers={HEADER: answer["token"]})
        assert outcome(response) == refusal
    assert assigned_site.ticket(answer).state == "failed"


def multipart(*parts: tuple[str, bytes], ending: bytes = b"--b--\r\n") -> bytes:
    return b"".join(b"--b\r\n%s\r\n\r\n%s\r\n" % (headers.encode(), data) for headers, data in parts) + ending


FIRMWARE_FIELD = 'Content-Disposition: form-data; name="firmware"; filename="f"'


@pytest.mark.parametrize(("content_type", "body", "refusal"), [
    ("multipart/form-data", b"", (400, "upload-invalid")),
    ("application/json", b"{}", (400, "upload-invalid")),
    ("multipart/form-data; boundary=b", b"not a form", (400, "upload-invalid")),
    ("multipart/form-data; boundary=b", multipart((FIRMWARE_FIELD, NEXT_BUILD["firmware"]), ending=b""), (400, "upload-invalid")),
    ("multipart/form-data; boundary=b", multipart(("X-Name: firmware", b"x")), (400, "upload-invalid")),
    ("multipart/form-data; boundary=b", multipart((f"X-Long: {'x' * 5000}\r\n{FIRMWARE_FIELD}", b"x")), (400, "upload-invalid")),
    ("multipart/form-data; boundary=b", b"x" * (sum(map(len, NEXT_BUILD.values())) + MAX_MULTIPART_OVERHEAD + 1),
     (413, "upload-too-large")),
], ids=["no-boundary", "json", "no-form", "cut-off", "no-name", "long-header", "overhead"])
def test_a_malformed_form_is_refused(assigned_site, content_type, body, refusal):
    answer = assigned_site.prepare(NEXT_BUILD)
    with assigned_site.unchanged():
        response = assigned_site.client.post(urlsplit(answer["url"]).path, content=body,
                                             headers={HEADER: answer["token"], "Content-Type": content_type})
        assert outcome(response) == refusal


def test_an_endless_form_without_a_length_is_refused(assigned_site):
    answer = assigned_site.prepare(NEXT_BUILD)
    preamble = b"\r\n" * 32 * 1024
    with assigned_site.unchanged():
        response = assigned_site.client.post(
            urlsplit(answer["url"]).path, content=chunks(preamble, preamble, preamble),
            headers={HEADER: answer["token"], "Content-Type": "multipart/form-data; boundary=b"})
        assert outcome(response) == (413, "upload-too-large")


def test_files_that_make_no_image_are_refused(assigned_site):
    files = {**BUILD, "firmware": b"no ESP32 application"}
    answer = assigned_site.prepare(files)
    with assigned_site.unchanged():
        assert outcome(assigned_site.send(answer, files)) == (400, "build-firmware-magic")


@pytest.mark.parametrize(("files", "method", "allowed"), [(BUILD, "PUT", "POST"), (RAW, "POST", "PUT"), (RAW, "GET", None)])
def test_a_wrong_method_does_not_use_up_the_link(site, files, method, allowed):
    answer = site.prepare(files)
    # Only uploads may carry the token, so a GET comes with the usual sign-in.
    headers = {HEADER: answer["token"]} if method != "GET" else {"Authorization": f"Bearer {TOKEN}"}
    response = site.client.request(method, urlsplit(answer["url"]).path, headers=headers)
    assert response.status_code == 405
    assert response.headers["allow"] == (allowed or "POST, PUT")
    assert site.send(answer, files).status_code == 200


@pytest.fixture
def only_place(monkeypatch) -> InflightUploadGate:
    gate = InflightUploadGate(max_total=1)
    monkeypatch.setattr(routes, "_UPLOAD_GATE", gate)
    return gate


def test_too_many_transfers_do_not_use_up_the_link(site, only_place):
    answer = site.prepare(BUILD)
    assert only_place.try_acquire("somebody")
    assert site.send(answer, BUILD).status_code == 429
    assert site.ticket(answer).state == "pending"
    only_place.release("somebody")
    assert site.send(answer, BUILD).status_code == 200
    assert only_place.try_acquire("somebody")


def test_each_user_has_a_limited_number_of_transfers():
    gate = InflightUploadGate(max_total=3, max_per_user=2)
    assert [gate.try_acquire("a") for _ in range(3)] == [True, True, False]
    assert [gate.try_acquire("b") for _ in range(2)] == [True, False]
    gate.release("a")
    assert gate.try_acquire("b")


def put_scope(raw_path: str, token: str) -> dict:
    """The request as Uvicorn hands it on: its path is decoded once. TestClient would decode it twice."""
    return {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT", "scheme": "http",
            "path": unquote(raw_path), "raw_path": raw_path.encode(), "query_string": b"",
            "root_path": "", "client": ("127.0.0.1", 1), "server": ("localhost", 80),
            "headers": [(b"host", b"localhost"), (HEADER.lower().encode(), token.encode())]}


def test_a_client_that_disconnects_leaves_nothing_behind(assigned_site, only_place):
    answer = assigned_site.prepare(RAW)
    messages = [{"type": "http.request", "body": RAW["flash"][:MIB], "more_body": True}, {"type": "http.disconnect"}]
    seen_while_receiving = []

    async def receive():
        seen_while_receiving.append(len(assigned_site.staged()))
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(_message):
        pass

    scope = put_scope(urlsplit(answer["url"]).path, answer["token"])
    with assigned_site.unchanged(), pytest.raises(ClientDisconnect):
        anyio.run(assigned_site.app, scope, receive, send)
    assert seen_while_receiving[:2] == [1, 1]
    assert assigned_site.ticket(answer).state == "failed"
    assert outcome(assigned_site.send(answer, RAW)) == (409, "upload-used")
    assert only_place.try_acquire("somebody")


def test_a_stalled_transfer_ends(assigned_site, monkeypatch):
    monkeypatch.setattr(uploads, "UPLOAD_CHUNK_IDLE_SECONDS", 0)
    answer = assigned_site.prepare(RAW)

    async def never():
        await anyio.sleep_forever()
        yield b""

    class Stalled:
        def __init__(self):
            self.headers, self.stream = {}, never

    with pytest.raises(UploadAuthError) as caught:
        anyio.run(uploads.receive_raw_upload, Stalled(), assigned_site.ticket(answer), Path("unused"))
    assert (caught.value.status_code, caught.value.code) == (408, "upload-timeout")


def test_a_design_changed_since_prepare_is_not_assigned(any_site):
    any_site.upload(BUILD)
    answer = any_site.prepare(NEXT_BUILD)
    any_site.revise()
    with any_site.unchanged():
        assert outcome(any_site.send(answer, NEXT_BUILD)) == (409, "revision-conflict")


def test_an_image_is_removed_if_its_assignment_fails(assigned_site, monkeypatch):
    def locked(*_args, **_options):
        raise sqlite3.OperationalError("database is locked")

    answer = assigned_site.prepare(RAW)
    monkeypatch.setattr(Ledger, "assign", locked)
    with assigned_site.unchanged():
        assert assigned_site.send(answer, RAW).status_code == 503


def test_a_staged_file_that_changes_before_it_is_stored_is_refused(assigned_site, monkeypatch):
    commit = service.Lab.commit_prepared_upload

    def commit_changed(lab, ticket, staged_parts, scratch):
        staged_parts["flash"].write_bytes(OTHER_RAW["flash"])
        return commit(lab, ticket, staged_parts, scratch)

    monkeypatch.setattr(service.Lab, "commit_prepared_upload", commit_changed)
    answer = assigned_site.prepare(RAW)
    with assigned_site.unchanged():
        assert assigned_site.send(answer, RAW).status_code == 400


def test_nothing_is_staged_behind_a_link(site, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    uploads.staging_root(site.raw_store.root).symlink_to(outside, target_is_directory=True)
    assert site.send(site.prepare(RAW), RAW).status_code == 409
    assert list(outside.iterdir()) == [] and not site.lab_root().exists()


# Who may use a link


@pytest.mark.parametrize(("method", "path"), [
    ("POST", "/mcp"), ("GET", "/api/projects/main"), ("GET", "/api/system-notes"), ("POST", "/api/projects/main/firmware/register"),
    ("DELETE", "{upload}"), ("GET", "{upload}")])
def test_the_token_opens_nothing_but_its_upload(any_site, method, path):
    answer = any_site.prepare(BUILD)
    response = any_site.client.request(method, path.format(upload=urlsplit(answer["url"]).path), headers={
        HEADER: answer["token"], "X-Trace-Request": "1"})
    assert outcome(response) == (401, "upload-invalid")
    assert any_site.ticket(answer).state == "pending"


def test_a_token_belongs_to_one_project_and_one_upload(any_site):
    answer = any_site.prepare(BUILD)
    other = any_site.tickets.create(user_id="owner", grant_id=None, owner_id=None, project="shared", expected="a" * 32,
                                    ref="U1", target="x", flash_bytes=1, mode="raw", parts={}, reused_sources={})[0]
    path = urlsplit(answer["url"]).path
    for wrong in (path.replace("/main/", "/shared/"), path.replace(answer["upload_id"], other.upload_id)):
        response = any_site.client.post(wrong, files=form(BUILD), headers={HEADER: answer["token"]})
        assert outcome(response) == (401, "upload-invalid")
    assert any_site.send(answer, BUILD).status_code == 200


@pytest.mark.parametrize("credential", [
    {"Cookie": "trace_session=x"}, {"Authorization": f"Bearer {TOKEN}"}, {"Authorization": "Basic x"}, {"X-Trace-Ticket": "x"}])
def test_a_token_among_other_credentials_is_refused(any_site, credential):
    answer = any_site.prepare(BUILD)
    response = any_site.send(answer, BUILD, headers=credential)
    assert (response.status_code, response.json()["detail"]) == (403, "Mixed credentials denied")
    assert any_site.send(answer, BUILD).status_code == 200


@pytest.mark.parametrize("credential", [
    {}, {"Cookie": "trace_session=x", "X-Trace-Request": "1"}, {"Authorization": f"Bearer {TOKEN}"}, {HEADER: ""}])
def test_an_upload_needs_its_token(any_site, credential):
    answer = any_site.prepare(BUILD)
    for method in ("POST", "PUT"):
        response = any_site.client.request(method, urlsplit(answer["url"]).path, headers=credential)
        assert outcome(response) == (401, "upload-invalid")
    assert any_site.ticket(answer).state == "pending"


def test_a_page_of_another_site_cannot_upload(site):
    answer = site.prepare(BUILD)
    assert site.send(answer, BUILD, headers={"Origin": "https://evil.example"}).status_code == 403
    assert site.ticket(answer).state == "pending"


def test_a_link_from_before_a_restart_asks_for_a_new_one(accounts, tmp_path, monkeypatch):
    answer = accounts.prepare(BUILD)
    restarted = Site(tmp_path / "store", monkeypatch, dsn=accounts.dsn)
    unknown = {**answer, "token": "never issued"}
    for response in (restarted.send(answer, BUILD), accounts.send(unknown, BUILD)):
        assert outcome(response) == (401, "upload-invalid")
        assert "firmware_upload_prepare" in response.json()["detail"]
        assert "Sign in to Trace" not in response.text


@on_both_databases
@pytest.mark.parametrize("state", ["pending", "expired", "used"])
@pytest.mark.parametrize("loss", ["account", "grant"])
def test_who_lost_access_learns_nothing_about_the_link(accounts, state, loss):
    _, grant = accounts.sign_in("editor")
    answer = accounts.prepare(BUILD, user="editor", grant=grant)
    if state == "used":
        assert accounts.send(answer, BUILD).status_code == 200
    if state == "expired":
        accounts.clock.skipped = TTL_SECONDS
    if loss == "account":
        accounts.disable("editor")
    else:
        accounts.revoke_grant(grant)
    with accounts.unchanged():
        assert outcome(accounts.send(answer, BUILD)) == (401, "upload-invalid")


@on_both_databases
@pytest.mark.parametrize(("role", "status"), [("viewer", 403), (None, 404)])
def test_lost_write_access_is_noticed_before_the_body_is_read(accounts, role, status):
    answer = accounts.prepare(RAW, user="editor")
    accounts.end_write_access(role)
    was_read = []

    def body():
        was_read.append(True)
        yield RAW["flash"]

    assert put(accounts, answer, body()).status_code == status
    assert was_read == [] and accounts.ticket(answer).state == "pending"
    assert not accounts.lab_root().exists()


@on_both_databases
def test_write_access_lost_during_the_transfer_saves_nothing(accounts):
    accounts.upload(BUILD)
    answer = accounts.prepare(RAW, user="editor")

    def body():
        yield RAW["flash"][:MIB]
        accounts.revoke_member("main")
        yield RAW["flash"][MIB:]

    with accounts.unchanged():
        assert put(accounts, answer, body()).status_code == 404


@on_both_databases
@pytest.mark.parametrize("change", ["grant", "account", "owner"])
def test_a_link_revoked_during_the_transfer_saves_nothing(accounts, change):
    accounts.upload(BUILD)
    _, grant = accounts.sign_in("editor")
    answer = accounts.prepare(RAW, user="editor", grant=grant)
    revoke = {"grant": lambda: accounts.revoke_grant(grant), "account": lambda: accounts.disable("editor"),
              "owner": lambda: accounts.transfer("main", "stranger")}[change]
    was_staged = []

    def body():
        yield RAW["flash"][:MIB]
        was_staged.append(bool(accounts.staged()))
        revoke()
        yield RAW["flash"][MIB:]

    with accounts.unchanged():
        assert outcome(put(accounts, answer, body())) == (401, "upload-invalid")
    assert was_staged == [True]
    assert accounts.assigned() == sha256(assembled(BUILD))


@on_both_databases
@pytest.mark.parametrize(("role", "refusal"), [("viewer", 403), (None, 404)])
@pytest.mark.parametrize(("state", "known"), [("expired", 410), ("used", 409), ("wrong-method", 405)])
def test_who_lost_write_access_does_not_learn_the_state_of_the_link(accounts, state, known, role, refusal):
    answer = accounts.prepare(BUILD, user="editor")
    if state == "used":
        assert accounts.send(answer, BUILD).status_code == 200
    if state == "expired":
        accounts.clock.skipped = TTL_SECONDS
    method = "PUT" if state == "wrong-method" else "POST"

    def ask():
        return accounts.client.request(method, urlsplit(answer["url"]).path, headers={HEADER: answer["token"]})

    assert ask().status_code == known
    accounts.end_write_access(role)
    response = ask()
    assert response.status_code == refusal
    assert "allow" not in response.headers and "upload" not in response.text


def test_an_unreachable_database_does_not_use_up_the_link(accounts, monkeypatch):
    answer = accounts.prepare(BUILD)

    def refuse(*_args, **_options):
        raise psycopg.OperationalError("connection refused")

    with monkeypatch.context() as patch:
        patch.setattr(psycopg, "connect", refuse)
        assert accounts.send(answer, BUILD).status_code == 503
    assert accounts.send(answer, BUILD).status_code == 200


# Bytes that need not be sent


def test_only_the_changed_part_is_sent(site):
    site.upload(BUILD)
    answer = site.prepare(NEXT_BUILD)
    assert (answer["upload_parts"], answer["reused_parts"]) == (["firmware"], ["bootloader", "partitions"])
    assert "bootloader=" not in answer["curl"] and "firmware=@firmware.bin" in answer["curl"]
    result = site.send(answer, NEXT_BUILD).json()
    assert result["image"] == sha256(assembled(NEXT_BUILD))
    assert result["reused_parts"] == ["bootloader", "partitions"]
    assert {row["image"] for row in site.rows("build_parts")} == {sha256(assembled(files)) for files in (BUILD, NEXT_BUILD)}


@pytest.mark.parametrize("files", [BUILD, NEXT_BUILD], ids=["all-stored", "firmware-new"])
def test_a_script_that_always_sends_every_part_still_works(site, files):
    site.upload(BUILD)
    result = site.send(site.prepare(files), files, parts=BUILD_PARTS)
    assert result.status_code == 200, result.text
    assert (result.json()["image"], result.json()["reused_parts"]) == (sha256(assembled(files)), [])


@pytest.mark.parametrize("files", [BUILD, RAW], ids=["build", "raw"])
def test_a_stored_image_is_assigned_again_without_a_body(site, files):
    image = site.upload(files)["image"]
    site.revise()
    answer = site.prepare(files)
    assert (answer["method"], answer["upload_parts"], answer["reused_parts"]) == ("POST", [], list(files))
    assert not {"-F", "--data-binary"} & set(shlex.split(answer["curl"]))
    result = site.send(answer, files)
    assert result.status_code == 200, result.text
    assert (result.json()["image"], result.json()["deduplicated"]) == (image, True)
    assert result.json()["additional_bytes"]["image_bytes"] == 0
    assert site.assigned() == image and list(site.images()) == [image]


def test_a_stored_raw_image_may_be_sent_again(site):
    site.upload(RAW)
    answer = site.prepare(RAW)
    assert put(site, answer, RAW["flash"]).json()["image"] == sha256(RAW["flash"])


def test_stored_parts_are_checked_when_they_are_sent_again(assigned_site):
    changed = {**BUILD, "bootloader": b"\xe9BOOT"}
    with assigned_site.unchanged():
        response = assigned_site.send(assigned_site.prepare(NEXT_BUILD), {**NEXT_BUILD, "bootloader": changed["bootloader"]},
                                      parts=BUILD_PARTS)
        assert outcome(response) == (400, "upload-digest-mismatch")
        assert outcome(assigned_site.send(assigned_site.prepare(BUILD), changed, parts=BUILD_PARTS)) == (
            400, "upload-digest-mismatch")


def test_a_stored_build_takes_no_other_body(assigned_site):
    answer = assigned_site.prepare(BUILD)
    with assigned_site.unchanged():
        response = assigned_site.client.post(urlsplit(answer["url"]).path, content=b"x", headers={HEADER: answer["token"]})
        assert outcome(response) == (400, "upload-unexpected-body")


def test_a_damaged_image_is_not_reused(site):
    digest = site.upload(BUILD)["image"]
    image = site.images()[digest]
    image.chmod(0o644)
    image.write_bytes(b"\0" * FLASH_BYTES)
    assert site.prepare(NEXT_BUILD)["upload_parts"] == list(BUILD_PARTS)


def damage(image: Path) -> None:
    image.chmod(0o644)
    image.write_bytes(b"damaged")
    image.chmod(0o444)


@pytest.mark.parametrize("files", [BUILD, RAW], ids=["build", "raw"])
def test_an_upload_repairs_a_damaged_image(any_site, files):
    digest = any_site.upload(files)["image"]
    image = any_site.images()[digest]
    damage(image)
    answer = any_site.prepare(files)
    assert (answer["upload_parts"], answer["reused_parts"]) == (list(files), [])

    with image.open("rb") as opened_before:
        response = any_site.send(answer, files)
        assert opened_before.read() == b"damaged"  # The file was replaced, not written over.

    assert response.status_code == 200, response.text
    assert (response.json()["image"], response.json()["deduplicated"]) == (digest, False)
    assert sha256(image.read_bytes()) == digest and not image.stat().st_mode & 0o222
    assert list(any_site.images()) == [digest] and any_site.assigned() == digest


def test_a_raw_upload_repairs_a_damaged_image_in_a_full_archive(any_site, monkeypatch):
    digest = any_site.upload(RAW)["image"]
    image = any_site.images()[digest]
    damage(image)
    monkeypatch.setattr(service, "MAX_IMAGES", 1)
    any_site.upload(RAW)
    assert sha256(image.read_bytes()) == digest
    assert list(any_site.images()) == [digest] and any_site.assigned() == digest


def test_a_repaired_image_stays_if_its_assignment_fails(any_site, monkeypatch):
    digest = any_site.upload(RAW)["image"]
    image = any_site.images()[digest]
    damage(image)
    answer = any_site.prepare(RAW)

    def locked(*_args, **_options):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Ledger, "assign", locked)
    with any_site.unchanged():
        assert any_site.send(answer, RAW).status_code == 503
    assert sha256(image.read_bytes()) == digest


def test_a_link_in_place_of_an_image_is_not_repaired(site, tmp_path, monkeypatch):
    digest = site.upload(RAW)["image"]
    image = site.images()[digest]
    outside = tmp_path / "outside"
    outside.write_bytes(b"kept")
    image.unlink()
    image.symlink_to(outside)
    answer = site.prepare(RAW)
    assert answer["upload_parts"] == ["flash"]
    with site.unchanged():
        assert site.send(answer, RAW).status_code == 400
    assert image.is_symlink() and outside.read_bytes() == b"kept"
    monkeypatch.setattr(service, "MAX_IMAGES", 1)
    assert site.refusal(specs(RAW)).code == "archive-full"


@on_both_databases
def test_parts_come_from_another_project_the_member_may_run(accounts):
    accounts.upload(BUILD, project="shared")
    before = accounts.owner_bytes()

    answer = accounts.prepare(NEXT_BUILD, user="editor")
    assert (answer["upload_parts"], answer["reused_parts"]) == (["firmware"], ["bootloader", "partitions"])
    whole = accounts.prepare(BUILD, user="editor")
    assert whole["upload_parts"] == []
    assert not accounts.lab_root().exists()

    result = accounts.send(whole, BUILD).json()
    assert result["deduplicated"] and result["additional_bytes"]["image_bytes"] == 0
    image = result["image"]
    assert accounts.images()[image].stat().st_ino == accounts.images("shared")[image].stat().st_ino
    assert accounts.owner_bytes() - before < MIB
    assert len(accounts.rows("build_parts")) == len(BUILD_PARTS)


@on_both_databases
@pytest.mark.parametrize("files", [BUILD, RAW], ids=["build", "raw"])
@pytest.mark.parametrize("project", ["secret", "shared"])
def test_an_upload_does_not_reveal_what_the_member_cannot_run(accounts, project, files):
    if project == "shared":
        accounts.change("UPDATE project_members SET role = 'viewer' WHERE user_id = 'editor' AND project_id = "
                        "(SELECT id FROM projects WHERE slug = 'shared')")
    image = accounts.upload(files, project=project)["image"]
    before = accounts.owner_bytes()

    answer = accounts.prepare(files, user="editor")
    assert (answer["upload_parts"], answer["reused_parts"]) == (list(files), [])
    assert answer["storage"]["estimated_additional_bytes"] > FLASH_BYTES
    assert project not in json.dumps(answer)

    result = accounts.send(answer, files).json()
    assert (result["image"], result["deduplicated"]) == (image, False)
    extra = result["additional_bytes"]
    assert extra["image_bytes"] == FLASH_BYTES
    assert extra["total_bytes"] == FLASH_BYTES + extra["metadata_bytes"]
    linked, source = (accounts.images(name)[image].stat() for name in ("main", project))
    assert (linked.st_dev, linked.st_ino, linked.st_nlink) == (source.st_dev, source.st_ino, 2)
    assert accounts.owner_bytes() - before < MIB


@on_both_databases
def test_a_refused_upload_does_not_reveal_what_the_member_cannot_run(accounts, monkeypatch):
    accounts.upload(RAW, project="secret")
    answer = accounts.prepare(RAW, user="editor")
    used = accounts.owner_bytes()
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", used)
    response = accounts.send(answer, RAW)
    assert outcome(response) == (409, "storage-full")
    metadata = service.ASSIGNMENT_BYTES + FIRST_LEDGER_BYTES
    assert response.json()["additional_bytes"] == {"image_bytes": FLASH_BYTES, "metadata_bytes": metadata,
                                                   "total_bytes": FLASH_BYTES + metadata}
    assert response.json()["shortfall_bytes"] == FLASH_BYTES + metadata
    assert accounts.owner_bytes() == used and not accounts.lab_root().exists()


@on_both_databases
@pytest.mark.parametrize("loss", ["access", "archived", "image"])
@pytest.mark.parametrize("files", [BUILD, NEXT_BUILD, RAW], ids=["image", "parts", "raw"])
def test_a_source_that_is_gone_at_commit_assigns_nothing(accounts, files, loss):
    accounts.upload(UNRELATED_BUILD)
    for source in (BUILD, RAW):
        accounts.upload(source, project="shared")
    answer = accounts.prepare(files, user="editor")
    assert answer["reused_parts"]
    if loss == "access":
        accounts.revoke_member("shared")
    elif loss == "archived":
        accounts.archive("shared")
    else:
        for image in accounts.images("shared").values():
            image.unlink()
    with accounts.unchanged():
        assert outcome(accounts.send(answer, files)) == (409, "upload-source-gone")


def test_a_full_upload_does_not_need_its_former_source(accounts):
    accounts.upload(BUILD, project="shared")
    answer = accounts.prepare(NEXT_BUILD, user="editor")
    accounts.revoke_member("shared")
    assert accounts.send(answer, NEXT_BUILD, parts=BUILD_PARTS).status_code == 200


# Tickets


def ticket_for(store: FirmwareUploadStore, *, user: str = "user", ref: str = "U1"):
    return store.create(user_id=user, grant_id=None, owner_id=None, project="main", expected="a" * 32, ref=ref, target="x",
                        flash_bytes=FLASH_BYTES, mode="raw", parts={"flash": UploadPartSpec(**specs(RAW)["flash"])},
                        reused_sources={})


def test_a_new_link_replaces_the_pending_one_of_the_same_chip(site):
    answers = [site.prepare(RAW) for _ in range(MAX_PENDING_PER_USER + 2)]
    assert Counter(site.ticket(answer).state for answer in answers) == {"failed": len(answers) - 1, "pending": 1}
    assert outcome(site.send(answers[0], RAW)) == (409, "upload-used")
    assert site.send(answers[-1], RAW).status_code == 200


def test_the_links_for_different_chips_are_limited(site):
    module = design()["components"][-1]
    refs = [f"U{number}" for number in range(1, MAX_PENDING_PER_USER + 2)]
    board = design("many")
    site.save({**board, "components": [*board["components"][:-1], *({**module, "ref": ref} for ref in refs)]})
    first, *_ = [site.prepare(RAW, project="many", ref=ref) for ref in refs[:-1]]
    error = site.refusal(specs(RAW), project="many", ref=refs[-1])
    assert isinstance(error, Conflict) and error.code == "too-many-uploads"
    assert site.send(first, RAW).status_code == 200
    assert site.prepare(RAW, project="many", ref=refs[-1])


def test_the_links_of_all_users_are_limited(monkeypatch):
    monkeypatch.setattr(uploads, "MAX_PENDING_TOTAL", 2)
    clock = Clock()
    store = FirmwareUploadStore(clock)
    for user in ("a", "b"):
        ticket_for(store, user=user)
    with pytest.raises(Conflict, match="Too many firmware uploads"):
        ticket_for(store, user="c")
    clock.skipped = TTL_SECONDS
    assert ticket_for(store, user="c")


def test_used_links_are_remembered_up_to_a_limit(monkeypatch):
    monkeypatch.setattr(uploads, "MAX_RETAINED_REPLAY_STUBS", 2)
    store = FirmwareUploadStore()
    issued = [ticket_for(store, ref=f"U{number}") for number in range(3)]
    codes = []
    for ticket, token in issued:
        store.claim(ticket.upload_id, token, "main")
        store.finish(ticket.upload_id, succeeded=True)
    for ticket, token in issued:
        with pytest.raises(UploadAuthError) as caught:
            store.claim(ticket.upload_id, token, "main")
        codes.append(caught.value.code)
    assert codes == ["upload-invalid", "upload-used", "upload-used"]
    assert all(ticket.parts == {} for ticket, _ in issued)


def test_the_store_does_not_keep_the_token():
    ticket, token = ticket_for(FirmwareUploadStore())
    assert ticket.token_hash == sha256(token.encode())
    assert token not in repr(vars(ticket)) and ticket.token_hash not in repr(ticket)


@pytest.mark.parametrize(("path", "place"), [
    ("/api/projects/main/firmware/uploads/" + "a" * 32, ("main", "a" * 32)),
    ("/api/projects/my-board-2/firmware/uploads/" + "a" * 32, ("my-board-2", "a" * 32)),
    ("/api/projects/my%20board/firmware/uploads/" + "a" * 32, None),
    ("/api/projects/my board/firmware/uploads/" + "a" * 32, None),
    ("/api/projects/a/b/firmware/uploads/" + "a" * 32, None),
    ("/api/projects/a%2Fb/firmware/uploads/" + "a" * 32, None),
    ("/api/projects/%2e%2e/firmware/uploads/" + "a" * 32, None),
    ("/api/projects/a%00/firmware/uploads/" + "a" * 32, None),
    ("/api/projects/main/firmware/uploads/" + "A" * 32, None),
    ("/api/projects/main/firmware/uploads/" + "a" * 31, None),
    ("/api/projects/main/firmware/uploads/" + "a" * 32 + "\n", None),
    ("/api/projects/main/firmware/uploads/" + "a" * 32 + "/", None),
])
def test_upload_paths_are_exact(path, place):
    assert is_upload_path(path) == place


@pytest.mark.parametrize("escape", ["%0A", "%09", "%0D", "%2570", "%2f", "%20"])
@pytest.mark.parametrize("place", ["main", "uploads", "end"])
def test_an_escaped_character_in_an_upload_path_is_refused_at_the_gate(any_site, monkeypatch, escape, place):
    answer = any_site.prepare(RAW)
    path = urlsplit(answer["url"]).path
    escaped = path + escape if place == "end" else path.replace(place, place + escape)
    monkeypatch.setattr(uploads.FirmwareUploadStore, "_identify", lambda *_args: pytest.fail("the gate let it through"))
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    anyio.run(any_site.app, put_scope(escaped, answer["token"]), receive, send)

    assert sent[0]["status"] == 401
    assert json.loads(b"".join(message.get("body", b"") for message in sent)) == {
        "detail": "Invalid upload token", "code": "upload-invalid"}
    assert any_site.ticket(answer).state == "pending"


# What interrupted uploads leave


def test_a_start_removes_interrupted_uploads_only(assigned_site, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept").write_bytes(b"kept")
    staging = uploads.staging_root(assigned_site.raw_store.root)
    (staging / "up-old").mkdir(parents=True)
    (staging / "up-old" / "flash.bin").write_bytes(b"x")
    (staging / "up-old" / "link").symlink_to(outside)
    (staging / "file").write_bytes(b"x")
    (staging / "link").symlink_to(outside, target_is_directory=True)
    with assigned_site.unchanged(), TestClient(assigned_site.app, base_url="http://localhost"):
        assert list(staging.iterdir()) == []
    assert (outside / "kept").read_bytes() == b"kept"


def test_a_staging_folder_that_is_a_link_is_left_alone(tmp_path):
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "kept").write_bytes(b"kept")
    root = tmp_path / "store"
    root.mkdir()
    sweep_staging(root)
    uploads.staging_root(root).symlink_to(tmp_path / "outside", target_is_directory=True)
    sweep_staging(root)
    assert (tmp_path / "outside" / "kept").exists()
