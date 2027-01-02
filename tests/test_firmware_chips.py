import copy
import json

import pytest

from tracecad.firmware.service import Lab


@pytest.mark.parametrize("mpn", ["ESP32-C6-MINI-1-N4", "ESP32-C6-MINI-1", "ESP32-C6-MINI-1U-N4"])
def test_c6_mini_modules_cannot_be_declared_non_programmable(mpn):
    from tracecad.firmware.chips import chip_overview, with_statements

    design = {"components": [{"ref": "U1", "mpn": mpn, "value": mpn, "footprint": "Project:c6"}]}
    assert chip_overview(design)["open"] == []
    with pytest.raises(ValueError, match="U1"):
        with_statements(design, {"U1": {"reason": "Fixed function", "source": "https://example.com/part"}})


def test_overview_shares_inventory_acceptance_and_covers_undeclared(clear_chip_library, monkeypatch):
    from tracecad.firmware import inventory
    from tracecad.firmware.chips import chip_overview
    from tracecad.firmware.inventory import accepted_chips
    from tracecad.parts.kicad import KICAD

    design = {"components": [
        {"ref": "U1", "mpn": "LM358DR", "value": "LM358"},
        {"ref": "U2", "mpn": "LM358DR", "value": "STM32F103C8T6"},
        {"ref": "U3", "value": "unknown"},
        {"ref": "U4", "mpn": "OTHER123"},
        {"ref": "U5", "mpn": "LM358", "footprint": "Example_Module:Module"},
        {"ref": "U6", "mpn": "LM358", "non_programmable": {
            "mpn": "LM358", "reason": "Amplifier", "source": "https://example.com/lm358"}},
        {"ref": "U7", "mpn": "ESP32-MINI-1-N4"},
        {"ref": "U8", "mpn": "CUSTOM123", "mcu": {"target": "custom"}},
        {"ref": "U9", "mpn": "LM358", "non_programmable": {}},
        {"ref": "U10", "mpn": "LM358", "non_programmable": {
            "mpn": "OTHER", "reason": "old", "source": "https://example.com/other"}},
        {"ref": "Q1", "mpn": "LM358"},
    ]}
    library = KICAD.library()
    overview = chip_overview(design)
    expected = accepted_chips(design)
    monkeypatch.setattr(inventory, "installed_library", lambda: pytest.fail("reloaded supplied library"))
    assert accepted_chips(design, library) == expected
    accepted = {row["ref"] for row in overview["accepted"]}
    opened = {row["ref"] for row in overview["open"]}
    assert accepted == {row["ref"] for row in expected} == {"U1"}
    assert accepted.isdisjoint(opened)
    assert accepted | opened == {"U1", "U2", "U3", "U4", "U5", "U9", "U10"}


def test_saving_does_not_render_proposal_or_note(monkeypatch):
    from tracecad.firmware import chips, inventory

    def unexpected(*args):
        pytest.fail("saving rendered catalog text")

    monkeypatch.setattr(chips, "_proposal", unexpected)
    monkeypatch.setattr(chips, "_note", unexpected)
    class Catalog:
        version = "10.0.9"

        def library(self):
            return self

        def covering(self, mpn):
            return []

    catalog = Catalog()
    monkeypatch.setattr(inventory, "KICAD", catalog)
    monkeypatch.setattr(inventory, "fixed_function", lambda library, mpn: None)
    result = chips.with_statements(Store().design, {
        "U1": {"reason": "No program", "source": "https://example.com/data"},
    })
    assert result["components"][0]["non_programmable"]["mpn"] == "UNKNOWN123"


def test_stm32_cannot_be_declared_non_programmable():
    from tracecad.firmware.chips import with_statements

    design = {"components": [{"ref": "U1", "mpn": "STM32F411CEU6", "value": "STM32F411CEU6"}]}
    with pytest.raises(ValueError, match="U1"):
        with_statements(design, {"U1": {"reason": "Fixed", "source": "https://example.com/part"}})


def test_overview_and_save_each_load_library_once(clear_chip_library, monkeypatch):
    from tracecad.firmware import chips, inventory

    original = inventory.KICAD

    class Counting:
        calls = 0

        def library(self):
            self.calls += 1
            return original.library()

    catalog = Counting()
    monkeypatch.setattr(inventory, "KICAD", catalog)
    design = Store().design
    chips.chip_overview(design)
    assert catalog.calls == 1
    catalog.calls = 0
    chips.with_statements(design, {"U1": {"reason": "No program", "source": "https://example.com"}})
    assert catalog.calls == 1


def test_overview_does_not_retry_unavailable_library(monkeypatch):
    from tracecad.firmware import chips, inventory
    from tracecad.parts.models import SourceError

    class Unavailable:
        calls = 0

        def library(self):
            self.calls += 1
            raise SourceError("unavailable", "unavailable")

    catalog = Unavailable()
    monkeypatch.setattr(inventory, "KICAD", catalog)
    design = {"components": [{"ref": f"U{i}", "mpn": f"UNKNOWN{i:03}"} for i in range(10)]}
    result = chips.chip_overview(design)
    assert result["catalog"]["available"] is False
    assert len(result["open"]) == 10
    assert catalog.calls == 1


def test_supplier_post_required_and_hosted_request_check(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from tracecad.api import create_app
    from tracecad.cli import example
    from tracecad.store import Store as ProjectStore

    class NoCalls:
        def suppliers(self, *args, **kwargs):
            pytest.fail("supplier was contacted")

    monkeypatch.setattr("tracecad.parts.create_lookup", NoCalls)
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    store = ProjectStore(tmp_path)
    store.save(example("garage-controller"), None)
    path = "/api/projects/garage-controller/firmware/chips/U1/suppliers"
    assert TestClient(create_app(store, None), base_url="http://localhost").get(path).status_code == 405
    hosted = TestClient(create_app(store, None, identity_db="unused"), base_url="http://localhost")
    assert hosted.post(path).status_code == 403


def test_http_declare_accepts_maximum_escaped_payload_and_rejects_oversized(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from tracecad.firmware.routes import install

    store = Store()
    store.design["components"] = [{"ref": f"U{i}", "mpn": "UNKNOWN123"} for i in range(1, 257)]
    app = FastAPI()
    install(app, store, "local", hosted_identity=False)
    client = TestClient(app)
    source = "https://example.com/" + "a" * (1024 - len("https://example.com/"))
    data = {"expected": "a" * 32, "statements": {
        f"U{i}": {"reason": "é" * 256, "source": source} for i in range(1, 257)
    }}
    body = json.dumps(data).encode()
    response = client.post("/api/projects/test/firmware/declare", content=body)
    assert response.status_code == 200, response.text
    from tracecad.firmware.routes import MAX_DECLARE_BODY

    assert client.post("/api/projects/test/firmware/declare", content=b" " * (MAX_DECLARE_BODY + 1)).status_code == 413


class Store:
    def __init__(self):
        self.design = {"name": "test", "components": [
            {"ref": "U1", "mpn": "UNKNOWN123", "value": "UNKNOWN123", "pins": {}},
        ]}

    def inspect(self, name, revision=None):
        return {"revision": "a" * 32, "design": copy.deepcopy(self.design)}

    def save(self, design, expected):
        assert expected == "a" * 32
        self.design = design
        return {"revision": "b" * 32, "findings": []}


def test_chips_unknown_part_is_open_without_a_statement():
    result = Lab(Store(), "local").chips("test")
    assert result["revision"] == "a" * 32
    assert result["open"] == [{
        "ref": "U1", "mpn": "UNKNOWN123", "value": "UNKNOWN123", "can_declare": True,
        "found": None, "statement": None, "note": None,
    }]


def test_declare_saves_statement_and_rejects_invalid_batch():
    store = Store()
    lab = Lab(store, "local")
    statement = {"reason": "Fixed interface.", "source": "https://example.com/data"}
    with pytest.raises(ValueError, match="U9"):
        lab.declare("test", "a" * 32, {"U1": statement, "U9": statement})
    assert "non_programmable" not in store.design["components"][0]
    assert lab.declare("test", "a" * 32, {"U1": statement}) == {"revision": "b" * 32, "findings": []}
    assert store.design["components"][0]["non_programmable"] == {"mpn": "UNKNOWN123", **statement}


def test_supplier_lookup_uses_only_online_sources_and_shared_limit():
    from tracecad.parts.lookup import Lookup
    from tracecad.parts.models import Part, Processor

    class Limiter:
        def __init__(self):
            self.count = 0

        def acquire(self, user):
            self.count += 1
            return self.count == 1

    class Source:
        def __init__(self, label, online):
            self.id = label.lower()
            self.label = label
            self.online = online

        def configured(self):
            return True

        def search(self, query, limit):
            return [Part(self.id, query, "exact", Processor("unknown", ""), source_url="https://example.com/data")]

    lookup = Lookup([Source("KiCad", False), Source("Mouser", True)], Limiter())
    assert lookup.supplier_labels() == ["Mouser"]
    result = lookup.suppliers("UNKNOWN123", user="person")
    assert result["matches"] == [{
        "catalog": "Mouser", "name": "UNKNOWN123", "match": "exact", "manufacturer": None,
        "category": None, "description": None, "link": "https://example.com/data",
    }]
    assert lookup.find("UNKNOWN123", user="person")["sources"][1]["status"] == "rate_limited"


def test_firmware_chip_tools_are_exposed(tmp_path):
    from tracecad.mcp_server import create_server
    from tracecad.store import Store as ProjectStore

    names = set(create_server(ProjectStore(tmp_path))._tool_manager._tools)
    assert {"firmware_chips", "firmware_declare"} <= names


def test_supplier_route_reads_design_mpn_and_disables_caching(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from tracecad.api import create_app
    from tracecad.cli import example
    from tracecad.store import Store as ProjectStore

    class NoSources:
        def supplier_labels(self):
            return []

        def suppliers(self, mpn, user):
            return {"mpn": mpn, "matches": [], "sources": []}

    monkeypatch.setattr("tracecad.parts.create_lookup", NoSources)
    store = ProjectStore(tmp_path)
    design = example("garage-controller")
    store.save(design, None)
    component = next(part for part in design["components"] if part.get("mpn"))
    path = f"/api/projects/{design['name']}/firmware/chips/{component['ref']}/suppliers"
    response = TestClient(create_app(store, None), base_url="http://localhost").post(path)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["mpn"] == component["mpn"]


def test_long_catalog_description_keeps_category_and_final_sentence(monkeypatch):
    from tracecad.engine import NonProgrammable
    from tracecad.firmware import chips, inventory
    from tracecad.parts.models import Part, Processor

    class Catalog:
        version = "10.0.9"

        def library(self):
            return self

        def covering(self, mpn):
            return [Part("kicad", mpn, "exact", Processor("unknown", ""), category="Interface_USB",
                         description="long description " * 35, datasheet="https://example.com/data")]

    monkeypatch.setattr(chips, "installed_library", lambda: Catalog())
    monkeypatch.setattr(inventory, "fixed_function", lambda library, mpn: None)
    statement = Lab(Store(), "local").chips("test")["open"][0]["statement"]
    assert len(statement["reason"]) <= 256
    assert statement["reason"].endswith("This design loads no program into it.")
    assert "KiCad: Interface_USB" in statement["reason"]
    assert "… (KiCad: Interface_USB)" in statement["reason"]
    NonProgrammable.model_validate({"mpn": "UNKNOWN123", **statement})


def test_declare_inspects_project_only_once():
    class OneRead(Store):
        calls = 0

        def inspect(self, name, revision=None):
            self.calls += 1
            assert self.calls == 1
            return super().inspect(name, revision)

    Lab(OneRead(), "local").declare("test", "a" * 32, {
        "U1": {"reason": "Fixed interface", "source": "https://example.com/data"},
    })


@pytest.mark.parametrize("statement", [
    {"reason": "contains\nnewline", "source": "https://example.com/data"},
    {"reason": "fixed", "source": "http://example.com/data"},
    {"reason": "fixed", "source": "https://example.com/data", "mpn": "OTHER"},
])
def test_declare_rejects_invalid_statement_without_saving(monkeypatch, statement):
    from tracecad.firmware import chips

    monkeypatch.setattr(chips, "installed_library", lambda: None)
    store = Store()
    with pytest.raises(ValueError, match="U1"):
        Lab(store, "local").declare("test", "a" * 32, {"U1": statement})
    assert "non_programmable" not in store.design["components"][0]


@pytest.mark.parametrize("statements", [{}, {f"U{i}": {} for i in range(257)}])
def test_declare_rejects_invalid_batch_size(statements):
    with pytest.raises(ValueError, match="1 to 256"):
        Lab(Store(), "local").declare("test", "a" * 32, statements)


def test_declare_reports_conflict_for_unknown_old_revision():
    with pytest.raises(RuntimeError, match="revision conflict"):
        Lab(Store(), "local").declare("test", "0" * 32, {
            "U1": {"reason": "Fixed interface", "source": "https://example.com/data"},
        })


def test_open_rows_notes_and_processor_exclusion(monkeypatch):
    from tracecad.firmware import chips, inventory
    from tracecad.parts.models import Part, Processor

    class Catalog:
        version = "10.0.9"

        def library(self):
            return self

        def covering(self, mpn):
            if mpn == "PROCESSOR":
                return [Part("kicad", mpn, "exact", Processor("likely", ""), category="MCU_Test")]
            return []

    monkeypatch.setattr(chips, "installed_library", lambda: Catalog())
    monkeypatch.setattr(inventory, "fixed_function", lambda library, mpn: None)
    store = Store()
    store.design["components"] = [
        {"ref": "U3", "mpn": "CURRENT", "non_programmable": {
            "mpn": "OTHER", "reason": "old", "source": "https://example.com/old"}},
        {"ref": "U1", "value": "unknown"},
        {"ref": "U2", "mpn": "PROCESSOR"},
        {"ref": "U4", "mpn": "ESP32-WROOM-32E-N4"},
        {"ref": "U5", "mpn": "X", "mcu": {"target": "custom"}},
    ]
    rows = Lab(store, "local").chips("test")["open"]
    assert [row["ref"] for row in rows] == ["U1", "U2", "U3"]
    assert rows[0]["note"] == "Add the exact part number (MPN) to the design first."
    assert not rows[0]["can_declare"]
    assert rows[1]["note"] == "KiCad files this part under MCU_Test. If it runs your program, declare it as an MCU."
    assert not rows[1]["can_declare"]
    assert rows[2]["note"] == "The design's statement names OTHER. Confirm a new one for this part."
    assert rows[2]["can_declare"]


def test_supplier_lookup_filters_weak_matches_and_non_citable_links():
    from tracecad.parts.lookup import Lookup
    from tracecad.parts.models import Part, Processor

    class Limiter:
        def acquire(self, user):
            return True

    class Source:
        id, label, online = "supplier", "Supplier", True

        def configured(self):
            return True

        def search(self, query, limit):
            return [Part(self.id, "short", "base", Processor("unknown", ""), datasheet="http://example.com"),
                    Part(self.id, "other", "prefix", Processor("unknown", "")),
                    Part(self.id, "text", "text", Processor("unknown", ""))]

    result = Lookup([Source()], Limiter()).suppliers("PART123")
    assert result == {"mpn": "PART123", "matches": [{
        "catalog": "Supplier", "name": "short", "match": "base", "manufacturer": None,
        "category": None, "description": None, "link": None,
    }], "sources": [{"label": "Supplier", "status": "ok", "message": None}]}


def test_the_best_supplier_match_comes_first_whoever_has_it():
    from tracecad.parts.lookup import Lookup
    from tracecad.parts.models import Part, Processor

    class Limiter:
        def acquire(self, user):
            return True

    class Source:
        online = True

        def __init__(self, label, *kinds):
            self.id, self.label, self.kinds = label.lower(), label, kinds

        def configured(self):
            return True

        def search(self, query, limit):
            return [Part(self.id, f"{self.label}-{kind}", kind, Processor("unknown", "")) for kind in self.kinds]

    sources = [Source("First", "base"), Source("Second", "exact", "base"), Source("Third", "pattern")]
    matches = Lookup(sources, Limiter()).suppliers("PART123")["matches"]
    assert [match["name"] for match in matches] == ["Second-exact", "Third-pattern", "First-base", "Second-base"]


def test_hosted_chip_access_and_attribution(identity_db, tmp_path):
    from test_project_acl import _user

    from tracecad.cli import example
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect, now
    from tracecad.identity.scoped_store import ScopedStore
    from tracecad.store import Store as ProjectStore

    for user in ("owner", "viewer", "outsider"):
        _user(identity_db, user)
    store = ScopedStore(ProjectStore(tmp_path))
    design = example("led-circuit")
    design["components"][0].update(ref="U1", mpn="UNKNOWN123", value="UNKNOWN123")
    with bind(Principal(identity_db, "owner", "member", "web")):
        saved = store.save(design, None)
    with connect(identity_db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug = %s", ("led-circuit",)).fetchone()["id"]
        conn.execute(
            "INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at) "
            "VALUES (%s, 'viewer', 'viewer', 'owner', %s, %s)", (project_id, now(), now()))
    lab = Lab(store, "hosted")
    statement = {"U1": {"reason": "Fixed interface", "source": "https://example.com/data"}}
    with bind(Principal(identity_db, "viewer", "member", "web")):
        assert lab.chips("led-circuit")["open"][0]["ref"] == "U1"
        with pytest.raises(PermissionError):
            lab.declare("led-circuit", saved["revision"], statement)
    with bind(Principal(identity_db, "outsider", "member", "web")), pytest.raises(FileNotFoundError):
        lab.chips("led-circuit")
    with bind(Principal(identity_db, "owner", "member", "web")):
        updated = lab.declare("led-circuit", saved["revision"], statement)
    with connect(identity_db) as conn:
        author = conn.execute(
            "SELECT user_id, source FROM revision_authors WHERE project_id = %s AND revision_id = %s",
            (project_id, updated["revision"]),
        ).fetchone()
    assert author == {"user_id": "owner", "source": "web"}


def test_accepted_chip_is_not_declarable_or_in_capabilities(clear_chip_library, tmp_path):
    store = Store()
    store.root = tmp_path
    store.evidence_dir = lambda name: tmp_path / "evidence"
    store.design["components"] = [{"ref": "U1", "mpn": "LM358", "value": "LM358"}]
    lab = Lab(store, "local")
    assert [row["ref"] for row in lab.chips("test")["accepted"]] == ["U1"]
    assert lab.capabilities("test")["mcus"] == []
    with pytest.raises(ValueError, match="U1"):
        lab.declare("test", "a" * 32, {"U1": {"reason": "analog", "source": "https://example.com"}})
    assert "non_programmable" not in store.design["components"][0]


def test_256_statements_are_saved_together(clear_chip_library):
    store = Store()
    store.design["components"] = [{"ref": f"U{i}", "mpn": "UNKNOWN123"} for i in range(1, 257)]
    statement = {"reason": "No program", "source": "https://example.com/data"}
    Lab(store, "local").declare("test", "a" * 32, {f"U{i}": statement for i in range(1, 257)})
    assert len([item for item in store.design["components"] if item.get("non_programmable")]) == 256


def test_http_declare_conflict_and_bad_statement_do_not_save(tmp_path):
    from fastapi.testclient import TestClient

    from tracecad.api import create_app
    from tracecad.cli import example
    from tracecad.store import Store as ProjectStore

    store = ProjectStore(tmp_path)
    design = example("led-circuit")
    design["components"][0].update(ref="U1", mpn="UNKNOWN123", value="UNKNOWN123")
    revision = store.save(design, None)["revision"]
    client = TestClient(create_app(store, None), base_url="http://localhost")
    path = "/api/projects/led-circuit/firmware/declare"
    good = {"U1": {"reason": "No program", "source": "https://example.com/data"}}
    assert client.post(path, json={"expected": "0" * 32, "statements": good}).status_code == 409
    bad = {"U1": {"reason": "bad\nreason", "source": "https://example.com/data"}}
    assert client.post(path, json={"expected": revision, "statements": bad}).status_code == 400
    assert store.inspect("led-circuit")["revision"] == revision


def test_supplier_route_missing_refs_and_unconfigured_source(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from tracecad.api import create_app
    from tracecad.cli import example
    from tracecad.parts.lookup import Lookup
    from tracecad.store import Store as ProjectStore

    class Unconfigured:
        id, label, online = "supplier", "Supplier", True

        def configured(self):
            return False

        def search(self, query, limit):
            pytest.fail("unconfigured source was contacted")

    class Limiter:
        def acquire(self, user):
            pytest.fail("unconfigured source consumed allowance")

    monkeypatch.setattr("tracecad.parts.create_lookup", lambda: Lookup([Unconfigured()], Limiter()))
    store = ProjectStore(tmp_path)
    design = example("led-circuit")
    design["components"][0].update(ref="U1", mpn="UNKNOWN123")
    design["components"][1].pop("mpn", None)
    store.save(design, None)
    client = TestClient(create_app(store, None), base_url="http://localhost")
    base = "/api/projects/led-circuit/firmware/chips"
    response = client.post(f"{base}/U1/suppliers")
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["sources"] == [{"label": "Supplier", "status": "not_configured", "message": None}]
    assert client.post(f"{base}/{design['components'][1]['ref']}/suppliers").status_code == 400
    assert client.post(f"{base}/U999/suppliers").status_code == 404


def test_http_and_agent_share_supplier_allowance(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_firmware_mcp import call

    from tracecad.api import create_app
    from tracecad.cli import example
    from tracecad.hosted_mcp import create_hosted_mcp
    from tracecad.parts.lookup import Lookup
    from tracecad.parts.models import Part, Processor
    from tracecad.store import Store as ProjectStore

    class Limiter:
        calls = 0

        def acquire(self, user):
            assert user == "local"
            self.calls += 1
            return self.calls == 1

    class Source:
        id, label, online = "supplier", "Supplier", True

        def configured(self):
            return True

        def search(self, query, limit):
            return [Part(self.id, query, "exact", Processor("unknown", ""))]

    servers = []
    def create(store, *, lookup, upload_store=None):
        server, app = create_hosted_mcp(store, lookup=lookup, upload_store=upload_store)
        servers.append(server)
        return server, app

    monkeypatch.setattr("tracecad.parts.create_lookup", lambda: Lookup([Source()], Limiter()))
    monkeypatch.setattr("tracecad.hosted_mcp.create_hosted_mcp", create)
    store = ProjectStore(tmp_path)
    design = example("led-circuit")
    design["components"][0].update(ref="U1", mpn="UNKNOWN123")
    store.save(design, None)
    app = create_app(store, None)
    assert call(servers[0], "component_lookup", part="UNKNOWN123")["sources"][0]["status"] == "ok"
    response = TestClient(app, base_url="http://localhost").post(
        "/api/projects/led-circuit/firmware/chips/U1/suppliers")
    assert response.json()["sources"][0]["status"] == "rate_limited"


def test_hosted_http_chips_permissions(identity_db, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from tracecad.api import create_app
    from tracecad.cli import example
    from tracecad.identity.auth import bootstrap
    from tracecad.store import Store as ProjectStore

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    password = "synthetic test passphrase"
    bootstrap(identity_db, "owner@example.org", password, "Owner")
    app = create_app(ProjectStore(tmp_path), None, identity_db=identity_db)
    clients = {role: TestClient(app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
               for role in ("owner", "viewer", "outsider")}
    assert clients["owner"].post("/api/auth/login", json={
        "email": "owner@example.org", "password": password}).status_code == 200
    for role in ("viewer", "outsider"):
        email = f"{role}@example.org"
        token = clients["owner"].post("/api/admin/invitations", json={"email": email}).json()["token"]
        assert clients[role].post("/api/auth/accept", json={
            "token": token, "password": password, "display_name": role}).status_code == 200
        assert clients[role].post("/api/auth/login", json={"email": email, "password": password}).status_code == 200
    design = example("led-circuit")
    design["components"][0].update(ref="U1", mpn="UNKNOWN123", value="UNKNOWN123")
    saved = clients["owner"].post("/api/snapshots", json={"design": design, "expected": None})
    assert saved.status_code == 200
    assert clients["owner"].post("/api/projects/led-circuit/members",
                                 json={"email": "viewer@example.org", "role": "viewer"}).status_code == 200
    base = "/api/projects/led-circuit/firmware"
    assert clients["viewer"].get(f"{base}/chips").status_code == 200
    body = {"expected": saved.json()["revision"],
            "statements": {"U1": {"reason": "No program", "source": "https://example.com/data"}}}
    assert clients["viewer"].post(f"{base}/declare", json=body).status_code == 403
    assert clients["outsider"].get(f"{base}/chips").status_code == (
        clients["outsider"].get(f"{base}/capabilities").status_code)


def test_hosted_http_permissions_with_scoped_store_stub(tmp_path):
    from contextvars import ContextVar

    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from tracecad.firmware.routes import install

    role = ContextVar("role")

    class Scoped(Store):
        root = tmp_path

        def evidence_dir(self, name):
            return tmp_path / "evidence"

        def inspect(self, name, revision=None):
            if role.get() == "outsider":
                raise FileNotFoundError(name)
            return super().inspect(name, revision)

        def save(self, design, expected):
            if role.get() == "viewer":
                raise PermissionError("read only")
            return super().save(design, expected)

    app = FastAPI()

    @app.middleware("http")
    async def principal(request: Request, call_next):
        token = role.set(request.headers["x-role"])
        try:
            return await call_next(request)
        finally:
            role.reset(token)

    @app.exception_handler(PermissionError)
    async def forbidden(request, error):
        return JSONResponse({}, status_code=403)

    @app.exception_handler(FileNotFoundError)
    async def missing(request, error):
        return JSONResponse({}, status_code=404)

    class Lookup:
        def supplier_labels(self):
            return []

        def suppliers(self, mpn, user):
            return {"mpn": mpn, "matches": [], "sources": []}

    install(app, Scoped(), "hosted", hosted_identity=True, lookup=Lookup())
    client = TestClient(app)
    base = "/api/projects/test/firmware"
    assert client.get(f"{base}/chips", headers={"x-role": "viewer"}).status_code == 200
    assert client.post(f"{base}/chips/U1/suppliers", headers={"x-role": "viewer"}).status_code == 200
    response = client.post(f"{base}/declare", headers={"x-role": "viewer"}, json={
        "expected": "a" * 32,
        "statements": {"U1": {"reason": "No program", "source": "https://example.com/data"}},
    })
    assert response.status_code == 403
    assert client.get(f"{base}/chips", headers={"x-role": "outsider"}).status_code == 404
    assert client.get(f"{base}/capabilities", headers={"x-role": "outsider"}).status_code == 404
