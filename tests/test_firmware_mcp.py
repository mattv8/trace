import base64
import contextvars
import json
import struct
import threading
from contextlib import contextmanager

import anyio
import pytest

from tracecad.cli import example
from tracecad.firmware.routes import OPERATIONS
from tracecad.identity.scoped_store import ScopedStore
from tracecad.identity.tool_policy import HOSTED_TOOLS
from tracecad.mcp_server import create_server
from tracecad.store import Store

TOOLS = {
    "firmware_capabilities", "firmware_register", "firmware_build", "firmware_scenario",
    "firmware_record", "firmware_run", "firmware_status", "firmware_trace", "firmware_serial", "firmware_results",
    "firmware_qualification", "firmware_chips", "firmware_declare", "firmware_reuse",
    "firmware_upload_prepare",
}
PAGE_ONLY = {"live", "inject", "exception"}
TOOLS_OF_OTHER_NAMES = {"start": "firmware_record", "stop": "lab_run_stop"}


@pytest.mark.parametrize("name", ["firmware_register", "firmware_build"])
def test_upload_tools_refuse_busy_slots_and_release_after_error(monkeypatch, name):
    from tracecad.firmware import tools

    registered = {}
    def expose(function):
        registered[function.__name__] = function
        return function
    tools.register_tools(expose, object(), hosted=True)
    args = ("demo", "a" * 32, "U1", "eA==")
    if name == "firmware_build":
        args += ("eA==", "eA==")
    with (tools.UPLOAD_SLOTS, tools.UPLOAD_SLOTS,
          pytest.raises(RuntimeError, match="Too many uploads; try again")):
        registered[name](*args)
    def fail(*_args):
        raise ValueError("test failure")
    monkeypatch.setattr(tools.Lab, "register" if name == "firmware_register" else "build", fail)
    with pytest.raises(ValueError, match="test failure"):
        registered[name](*args)
    assert tools.UPLOAD_SLOTS.acquire(blocking=False)
    assert tools.UPLOAD_SLOTS.acquire(blocking=False)
    tools.UPLOAD_SLOTS.release()
    tools.UPLOAD_SLOTS.release()


def call(server, tool_name, **arguments):
    result = anyio.run(server.call_tool, tool_name, arguments)
    if isinstance(result, tuple):
        return result[1].get("result", result[1])
    return result if isinstance(result, dict) else json.loads(result[0].text)


def test_firmware_registry_and_local_calls(tmp_path):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    for hosted in (False, True):
        server = create_server(store, hosted=hosted)
        names = {tool.name for tool in anyio.run(server.list_tools)}
        assert TOOLS <= names
        assert "firmware_exception" not in names
        assert call(server, "firmware_capabilities", name="led-circuit")["origin"] == (
            "hosted" if hosted else "local"
        )
    server = create_server(store)
    assert call(server, "firmware_qualification", name="led-circuit")["status"] == "not-applicable"
    with pytest.raises(Exception, match="conflict"):
        call(server, "firmware_register", name="led-circuit", expected="0" * 32, ref="U1", flash_b64="!")
    assert revision


def test_local_server_refuses_to_prepare_an_upload(tmp_path):
    """Its process is not the one that would receive the upload, so the ticket could never be used."""
    store = Store(tmp_path)
    revision = store.save(example("garage-controller"), None)["revision"]
    with pytest.raises(Exception, match="require a hosted or HTTP Trace server; use firmware_build or firmware_register"):
        call(create_server(store), "firmware_upload_prepare", name="garage-controller", expected=revision, ref="U1",
             flash_bytes=4 * 1024 * 1024, flash_sha256="a" * 64)


@pytest.mark.parametrize(("public_url", "origin"), [(None, ""), ("https://trace.example", "https://trace.example")])
def test_prepared_upload_url_has_the_public_origin_when_there_is_one(tmp_path, monkeypatch, public_url, origin):
    if public_url is None:
        monkeypatch.delenv("TRACE_PUBLIC_URL", raising=False)
    else:
        monkeypatch.setenv("TRACE_PUBLIC_URL", public_url)
    store = Store(tmp_path)
    revision = store.save(example("garage-controller"), None)["revision"]
    prepared = call(create_server(store, hosted=True), "firmware_upload_prepare", name="garage-controller",
                    expected=revision, ref="U1", flash_bytes=4 * 1024 * 1024, flash_sha256="a" * 64)
    path = f"/api/projects/garage-controller/firmware/uploads/{prepared['upload_id']}"
    assert prepared["upload_url"] == origin + path


def test_non_programmable_schema_edit_restore_and_capabilities(tmp_path):
    store = Store(tmp_path)
    server = create_server(store)
    schema = call(server, "design_schema")
    assert "datasheet" in schema["$defs"]["Component"]["properties"]["non_programmable"]["description"]
    design = example("led-circuit")
    statement = {"mpn": "LM358", "reason": "Analog amplifier", "source": "https://example.com/a.pdf"}
    part = design["components"][0]
    part.update(mpn="LM358", non_programmable=statement)
    saved = call(server, "project_create", design=design)
    assert saved["design"]["components"][0]["non_programmable"] == statement
    replacement = {**saved["design"]["components"][0], "value": "LM358"}
    changed = call(server, "schematic_apply", name=design["name"], expected=saved["revision"],
                   upsert=[replacement], remove=[])
    assert changed["design"]["components"][0]["non_programmable"] == statement
    restored = call(server, "project_restore", name=design["name"], revision=saved["revision"],
                    expected=changed["revision"])
    assert restored["design"]["components"][0]["non_programmable"] == statement
    expected = [{"ref": part["ref"], **statement}]
    assert call(server, "firmware_capabilities", name=design["name"])["non_programmable"] == expected
    assert call(server, "firmware_qualification", name=design["name"])["non_programmable"] == expected


def test_firmware_capabilities_have_project_permissions():
    assert {name: HOSTED_TOOLS[name] for name in TOOLS} == {
        "firmware_capabilities": "read", "firmware_register": "write", "firmware_build": "write",
        "firmware_scenario": "write", "firmware_record": "run", "firmware_run": "run", "firmware_status": "read",
        "firmware_trace": "read", "firmware_serial": "run", "firmware_results": "read",
        "firmware_qualification": "read", "firmware_chips": "read", "firmware_declare": "write",
        "firmware_reuse": "write", "firmware_upload_prepare": "write",
    }


def test_every_firmware_operation_is_a_tool_or_belongs_to_the_page():
    """Agents that find an operation over HTTP but no tool for it ask the user for a token."""
    tools = {TOOLS_OF_OTHER_NAMES.get(operation, f"firmware_{operation}") for operation in OPERATIONS.keys() - PAGE_ONLY}
    assert tools <= HOSTED_TOOLS.keys()


def test_firmware_returns_to_a_changed_design_through_tools_alone(tmp_path):
    server = create_server(Store(tmp_path), hosted=True)
    name = "garage-controller"
    old = call(server, "project_create", design=example(name))["revision"]
    chip = {"name": name, "ref": "U1"}
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    image = call(server, "firmware_register", **chip, expected=old, flash_b64=flash)["image"]
    call(server, "firmware_scenario", **chip, expected=old, scenario={"id": "functional", "end_ns": 100})
    assert call(server, "firmware_capabilities", name=name)["reusable"] == {}

    head = call(server, "project_record", name=name, expected=old, note="Rated for indoor use")["revision"]
    changed = call(server, "firmware_capabilities", name=name)
    assert changed["assignments"] == {}
    source = changed["reusable"]["U1"]
    assert (source["revision"], source["scenarios"]) == (old, ["functional"])

    copied = call(server, "firmware_reuse", **chip, expected=head, from_revision=source["revision"])
    assert (copied["image"], copied["scenarios"], copied["skipped"]) == (image, ["functional"], [])
    current = call(server, "firmware_capabilities", name=name)
    assert current["assignments"]["U1"]["image"] == image
    assert current["reusable"] == {}
    assert call(server, "firmware_capabilities", name=name, revision=old)["reusable"] == {}
    with pytest.raises(Exception, match="already assigned"):
        call(server, "firmware_reuse", **chip, expected=head, from_revision=old)


def test_hosted_scoped_server_requires_principal(tmp_path):
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)
    with pytest.raises(Exception, match="Sign in required"):
        call(server, "firmware_status", name="demo", run_id="a" * 32)
    with pytest.raises(Exception, match="Sign in required"):
        call(server, "firmware_register", name="demo", expected="a" * 32, ref="U1", flash_b64="!")


def test_hosted_firmware_reuse_respects_project_permissions(identity_db, tmp_path, monkeypatch):
    from tracecad.firmware import presence
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect, now, uid

    monkeypatch.setattr(presence, "available", lambda *_args: True)
    owner, editor, viewer = uid(), uid(), uid()
    with connect(identity_db, write=True) as conn:
        for user in (owner, editor, viewer):
            email = f"{user}@example.test"
            conn.execute(
                """INSERT INTO users (id,email,email_normalized,display_name,password_hash,site_role,status,created_at,updated_at)
                   VALUES (%s,%s,%s,%s,'x','member','active',%s,%s)""",
                (user, email, email, email, now(), now()),
            )
    store = ScopedStore(Store(tmp_path))
    server = create_server(store, hosted=True)
    name, other = "garage-controller", "other-project"
    design = example(name)
    with bind(Principal(identity_db, owner, "member", "mcp")):
        old = store.save(design, None)["revision"]
        other_revision = store.save({**design, "name": other}, None)["revision"]
    with connect(identity_db, write=True) as conn:
        for project in conn.execute("SELECT id,slug FROM projects").fetchall():
            for user, role in ((editor, "editor" if project["slug"] == name else "viewer"), (viewer, "viewer")):
                conn.execute(
                    """INSERT INTO project_members (project_id,user_id,role,granted_by,created_at,updated_at)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    (project["id"], user, role, owner, now(), now()),
                )
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    with bind(Principal(identity_db, owner, "member", "mcp")):
        image = call(server, "firmware_register", name=name, expected=old, ref="U1", flash_b64=flash)["image"]
        call(server, "firmware_register", name=other, expected=other_revision, ref="U1", flash_b64=flash)
        head = store.save({**design, "width": design["width"] + 1}, old)["revision"]
    with (bind(Principal(identity_db, viewer, "member", "mcp")),
          pytest.raises(Exception, match="[Pp]ermission|[Ff]orbidden")):
        call(server, "firmware_reuse", name=name, expected=head, ref="U1", from_revision=old)
    with bind(Principal(identity_db, editor, "member", "mcp")):
        with pytest.raises(Exception, match="[Nn]o firmware to reuse"):
            call(server, "firmware_reuse", name=name, expected=head, ref="U1", from_revision=other_revision)
        reused = call(server, "firmware_reuse", name=name, expected=head, ref="U1", from_revision=old)
        assert reused["image"] == image


def test_cross_project_firmware_reuse_reports_additional_bytes_and_shortfall(tmp_path, monkeypatch):
    from tracecad.firmware.refusals import Conflict
    from tracecad.firmware.service import ledger_for
    from tracecad.identity.accounting import _FirmwareAccount

    store = Store(tmp_path)
    server = create_server(store, hosted=True)
    design = example("garage-controller")
    source_rev = call(server, "project_create", design=design)["revision"]
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    image = call(server, "firmware_register", name="garage-controller", expected=source_rev, ref="U1", flash_b64=flash)["image"]
    dest_rev = call(server, "project_create", design={**design, "name": "destination-project"})["revision"]

    reused = call(server, "firmware_reuse", name="destination-project", expected=dest_rev, ref="U1",
                  from_revision=source_rev, from_project="garage-controller")
    assert reused["image"] == image
    assert reused["from_project"] == "garage-controller"
    assert reused["additional_bytes"]["total_bytes"] == (
        reused["additional_bytes"]["image_bytes"] + reused["additional_bytes"]["metadata_bytes"]
    )

    refused_rev = call(server, "project_create", design={**design, "name": "budget-project"})["revision"]

    def admit(_self, _ledger, _amount, **_kwargs):
        error = Conflict("storage-full", "firmware storage budget reached")
        error.shortfall_bytes = 42
        error.image_bytes = 4 * 1024 * 1024
        raise error

    monkeypatch.setattr(_FirmwareAccount, "admit_bytes", admit)
    with pytest.raises(Exception) as exc_info:
        call(server, "firmware_reuse", name="budget-project", expected=refused_rev, ref="U1",
             from_revision=source_rev, from_project="garage-controller")
    message = str(exc_info.value)
    assert "firmware storage budget reached" in message
    assert "additional_bytes total=" in message
    assert f"image={4 * 1024 * 1024}" in message
    assert "metadata=" in message
    assert "shortfall_bytes=42" in message
    assert ledger_for(store, "budget-project").snapshot(refused_rev)["assignments"] == {}
    assert not (ledger_for(store, "budget-project").root / "images" / image).exists()


def test_hosted_firmware_guard_and_service_run_off_event_loop_with_context(tmp_path, monkeypatch):
    from tracecad.firmware.service import Lab
    from tracecad.identity import tool_policy

    context = contextvars.ContextVar("test_principal")
    release = threading.Event()
    entered = threading.Event()
    observed = []

    def authorize(tool, arguments):
        observed.append(("guard", threading.get_ident(), context.get()))

    def capabilities(self, name, revision=None):
        observed.append(("service", threading.get_ident(), context.get()))
        entered.set()
        return {"revision": "a" * 32, "released": release.wait(2)}

    monkeypatch.setattr(tool_policy, "authorize_call", authorize)
    monkeypatch.setattr(Lab, "capabilities", capabilities)
    monkeypatch.setattr(Lab, "history", lambda *_: {"reusable": {}})
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)

    async def run():
        context.set("principal")
        loop_thread = threading.get_ident()
        result = {}

        async def invoke():
            result["value"] = await server.call_tool("firmware_capabilities", {"name": "demo"})

        async with anyio.create_task_group() as group:
            group.start_soon(invoke)
            with anyio.fail_after(3):
                while not entered.is_set():
                    await anyio.sleep(0.01)
            release.set()
        value = result["value"]
        structured = value[1] if isinstance(value, tuple) else json.loads(value[0].text)
        assert structured["released"] is True
        assert [item[0] for item in observed] == ["guard", "service"]
        assert all(thread != loop_thread and principal == "principal" for _, thread, principal in observed)

    anyio.run(run)


def test_hosted_firmware_schemas_match_local(tmp_path):
    local = create_server(Store(tmp_path))
    hosted = create_server(Store(tmp_path), hosted=True)
    local_tools = {tool.name: tool for tool in anyio.run(local.list_tools)}
    hosted_tools = {tool.name: tool for tool in anyio.run(hosted.list_tools)}
    for name in TOOLS:
        assert hosted_tools[name].inputSchema == local_tools[name].inputSchema
        assert hosted_tools[name].outputSchema == local_tools[name].outputSchema


def test_real_firmware_workflow_over_mcp(tmp_path):
    from tracecad.firmware.service import ledger_for

    class ProjectStore:
        root = tmp_path
        revision = "a" * 32

        def __init__(self):
            self.design = {"name": "test", "components": [
                {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "signal"},
                 "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "source": "https://example.com/mcu"}}
            ]}

        def inspect(self, name, revision=None):
            return {"revision": revision or self.revision, "design": self.design, "history": [self.revision]}

        def evidence_dir(self, name):
            return tmp_path / "firmware-evidence"

        @contextmanager
        def firmware_write(self, name, expected, capability):
            if expected != self.revision:
                raise ValueError("revision conflict")
            yield self.design

    store = ProjectStore()
    server = create_server(store)
    args = {"name": "test", "expected": store.revision, "ref": "U1"}
    def encoded(value):
        return base64.b64encode(value).decode()
    partition = struct.pack("<2sBBII16sI", b"\xaa\x50", 0, 0, 0x10000, 0x10000, b"factory", 0)
    built = call(server, "firmware_build", **args, bootloader_b64=encoded(b"boot"),
                 partitions_b64=encoded(partition), firmware_b64=encoded(b"\xe9app"))
    registered = call(server, "firmware_register", **args, flash_b64=encoded(b"x" * (4 * 1024 * 1024)))
    assert built["image"] != registered["image"]
    scenario = {"id": "functional", "end_ns": 100}
    assert call(server, "firmware_scenario", **args, scenario=scenario)["scenario"]["id"] == "functional"
    run = call(server, "firmware_run", **args, scenario_id="functional")
    assert run["image"] == registered["image"]
    assert call(server, "firmware_status", name="test", run_id=run["id"])["id"] == run["id"]
    assert call(server, "firmware_results", name="test", run_id=run["id"])["status"] == "queued"
    assert call(server, "firmware_trace", name="test", run_id=run["id"])["events"] == []
    ledger = ledger_for(store, "test")
    ledger.claim("local")
    ledger.finish(run["id"], "pass", [], "engine", serial=b"private marker")
    assert call(server, "firmware_serial", name="test", run_id=run["id"]) == {
        "text": "private marker", "bytes": 14, "truncated": False,
    }
    hosted = create_server(store, hosted=True)
    assert call(hosted, "firmware_serial", name="test", run_id=run["id"])["text"] == "private marker"
    for tool in ("firmware_status", "firmware_results", "firmware_trace"):
        assert "private marker" not in json.dumps(call(server, tool, name="test", run_id=run["id"]))
    for tool in ("firmware_capabilities", "firmware_qualification"):
        assert "private marker" not in json.dumps(call(server, tool, name="test"))
