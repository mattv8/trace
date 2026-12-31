import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_fabrication import REVISION, make_design, prepare_qualified, write_artifacts
from test_hosted_mcp import _user

from tracecad import engine, engineering, fabrication
from tracecad.api import create_app
from tracecad.assembly_checks import assembly_findings
from tracecad.cli import example
from tracecad.firmware.inventory import inventory
from tracecad.review import _items
from tracecad.sim import tools
from tracecad.store import Store


def test_fabrication_target_defaults_and_vendor_normalization():
    assert engine.FabricationTarget().model_dump() == {
        "profile": "generic", "scope": "assembly", "vendor": None, "pcbway": None,
    }
    assert engine.FabricationTarget(vendor="  Board house  ").vendor == "Board house"


@pytest.mark.parametrize("weight", [True, 1.0, 1.5, "1", 4])
def test_pcbway_rejects_invalid_copper_weight(weight):
    with pytest.raises(ValidationError):
        engine.FabricationTarget(profile="pcbway", pcbway={"outer_copper_oz": weight})


def test_pcbway_choices_require_profile_and_normalize_empty():
    with pytest.raises(ValidationError):
        engine.FabricationTarget(profile="generic", pcbway={"process": "standard"})
    target = engine.FabricationTarget(profile="pcbway", pcbway={"process": None})
    assert "pcbway" not in target.model_dump(exclude_none=True)


@pytest.mark.parametrize("vendor", ["", " ", "x\nx", "x" * 61, "Generic", "JLCPCB", "PCBWay", "OSHPARK", "Osh Park"])
def test_fabrication_target_rejects_invalid_vendor(vendor):
    with pytest.raises(ValidationError):
        engine.FabricationTarget(vendor=vendor)


def test_fabrication_target_restricts_vendor_and_oshpark_scope():
    with pytest.raises(ValidationError):
        engine.FabricationTarget(profile="pcbway", vendor="Other")
    with pytest.raises(ValidationError, match="oshpark supports bare_board scope only"):
        engine.FabricationTarget(profile="oshpark")
    assert engine.FabricationTarget(profile="oshpark", scope="bare_board").scope == "bare_board"


@pytest.mark.parametrize("profile", ["generic", "jlcpcb", "pcbway", "oshpark"])
def test_fabrication_profile_bare_board_omits_assembly_artifacts(profile):
    design = {"fabrication": {"profile": profile, "scope": "bare_board"}, "components": [
        {"ref": "H1", "assembly": "board-only"},
    ]}
    assert fabrication.excluded_components(design) == []
    assert {item["id"] for item in fabrication.required_evidence(design)} == set(fabrication.FABRICATION_EVIDENCE)
    assert not any("Paste" in name for name in fabrication._gerber_names(2, "bare_board"))


def test_vendor_is_escaped_in_checklist():
    design = {"fabrication": {"profile": "generic", "scope": "bare_board", "vendor": "*shop*"},
              "components": []}
    checklist = fabrication._checklist(design, "revision", [])
    assert "- Profile: Generic" in checklist
    assert "- Vendor: &#42;shop&#42;" in checklist


@pytest.mark.parametrize(
    ("code", "prefix"),
    [
        ("mask_web_narrow", "assembly-mask-"),
        ("thermal_holes_under_paste", "assembly-holes-"),
        ("assembly_export_mismatch", "assembly-export-"),
    ],
)
def test_assembly_decisions_require_sourced_text(code, prefix):
    finding = {"severity": "warning", "code": code, "ref": "U1"}
    identifier = prefix + "u1"
    assert engineering.settled_by(finding) == identifier
    assert engineering.built_in_review(identifier).categories == ("decision",)
    record = {"id": identifier, "status": "resolved", "category": "decision", "text": "Reviewed", "source": "Drawing"}
    assert identifier in engineering.accepted_records({"evidence": [record]})
    for key in ("text", "source"):
        assert identifier not in engineering.accepted_records({"evidence": [{**record, key: ""}]})
    assert identifier not in engineering.accepted_records({"evidence": [{**record, "category": "measurement"}]})


def test_bench_elements_survive_persistence(tmp_path):
    store = Store(tmp_path)
    design = example("amplifier")
    design.pop("simulation_spec")
    revision = store.save(design, None)["revision"]
    elements = [{"id": "load", "kind": "load", "net": "VOUT", "summary": "load"}]
    report = {"bench_elements": elements, "bench_elements_note": "test", "checks": [], "x": []}
    record = tools.persist_submission(store, "amplifier", revision, {"bench": "b"}, report)
    stored = tools.read_result(store, "amplifier", record["id"], revision)
    assert stored["bench_elements"] == elements
    assert stored["bench_elements_note"] == "test"


def test_compare_detects_charge_direction_change(tmp_path):
    store = Store(tmp_path)
    design = example("amplifier")
    spec = design.pop("simulation_spec")
    revision = store.save(design, None)["revision"]
    bench = {"id": "charge", "analysis": "tran", "duration_s": 0.001, "step_s": 0.00001}
    spec["testbenches"] = [bench]
    spec.pop("assumed_requirements", None)
    bench["sources"] = [{"id": "supply", "net": "VOUT", "kind": "dc", "value": 1}]
    bench["probes"] = [{"id": "current", "kind": "current", "source": "supply"}]
    bench["assertions"] = [{"id": "charge", "requirement": "charge", "probe": "current",
                             "metric": "net_charge", "maximum": 1}]
    spec["requirements"] = {"charge": "Bound the charge"}
    records, revisions = [], []
    for direction in ("forward", "reverse"):
        bench["assertions"][0]["positive_direction"] = direction
        revision = tools.testbench_apply(store, "amplifier", revision, spec)["revision"]
        revisions.append(revision)
        elements = [{"id": "supply", "kind": "source", "net": "VOUT", "summary": "1 V dc"}]
        report = {"bench_elements": elements, "checks": [], "x": []}
        record = tools.persist_submission(store, "amplifier", revision, {"bench": bench["id"]}, report)
        assert tools.read_result(store, "amplifier", record["id"], revision)["bench_elements"] == elements
        records.append(record)
    result = tools.compare(store, "amplifier", records[0]["id"], records[1]["id"], *revisions)
    assert result["changed_baselines"] == [{"name": "charge", "fields": ["positive_direction"]}]


def test_nina_assembly_decision_and_manufacturing(tmp_path):
    design = make_design()
    design["components"][0].update(
        value="NINA-W106-00B", mpn="NINA-W106-00B", footprint="RF_Module:NINA-W106",
        pins={"7": "SIGNAL"}, mcu={"target": "nina-w106-00b", "pads": {"32": "7"},
                                   "source": "https://example.com/nina-integration-manual"},
    )
    design["components"][1].update(value="SOT-666", footprint="Project:sot666")
    design["project_footprints"] = {
        "sot666": {"outline": {"x": 0.7, "y": -1, "width": 2, "height": 2},
                   "pads": [{"number": str(number)} for number in range(1, 7)]}
    }
    assert inventory(design)[0]["target"] == "nina-w106-00b"
    write_artifacts(tmp_path, design)
    pads = "".join(
        f'(pad "{n}" smd roundrect (at {1.0 if n <= 3 else 2.4} {((n - 1) % 3 - 1) * 0.6}) (size 0.3 0.3) '
        f'(roundrect_rratio 0.25) (layers "F.Cu" "F.Paste" "F.Mask") (net {n} "N{n}"))'
        for n in range(1, 7)
    )
    board = tmp_path / "board.kicad_pcb"
    board.write_text(f'''(kicad_pcb (setup (solder_mask_margin 0.05))
      (footprint "RF_Module:NINA-W106" (at 7 12.6) (property "Reference" "U1")
        (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu" "F.Paste" "F.Mask"))
        (pad "1" thru_hole circle (at 0 0) (size 0.4 0.4) (drill 0.3) (layers "*.Cu" "*.Mask")))
      (footprint "Project:sot666" (at 16.81 0.85) (property "Reference" "R1" (layer "F.Fab"))
        (fp_rect (start 0.2 -1.5) (end 3.2 1.5) (layer "F.CrtYd"))
        (fp_circle (center 1.0 -0.7) (end 1.05 -0.7) (layer "F.Fab"))
        {pads}))''')
    findings = assembly_findings(design, board, tmp_path)
    assert [item["code"] for item in findings] == ["thermal_holes_under_paste"]
    assert engineering.settled_by(findings[0]) == "assembly-holes-u1"
    items = _items({"design": design}, findings, None, {}, True)
    assert next(item for item in items if item["id"] == "assembly-holes-u1")["state"] == "open"
    design["evidence"].append({"id": "assembly-holes-u1", "category": "decision",
                               "status": "open", "text": "Review thermal holes"})
    assert any(item.get("evidence") == "assembly-holes-u1" for item in engine.review_findings(design))
    reasons = prepare_qualified(tmp_path, design, REVISION, findings)
    assert not any("finding thermal_holes_under_paste" in reason for reason in reasons)
    assert not any(reason.startswith("firmware:") for reason in reasons), reasons
    design["evidence"][-1].update(status="resolved", source="Assembler approval", text="Plug and fill holes")
    assert not any(item.get("evidence") == "assembly-holes-u1" for item in engine.review_findings(design))
    items = _items({"design": design}, findings, None, {}, True)
    item = next(item for item in items if item["id"] == "assembly-holes-u1")
    assert item["state"] == "resolved" and item["findings"][0]["accepted"]
    reasons = prepare_qualified(tmp_path, design, REVISION, findings)
    assert not any("finding thermal_holes_under_paste" in reason for reason in reasons)
    assert not any(reason.startswith("firmware:") for reason in reasons), reasons


def test_retry_http_project_roles(identity_db, tmp_path, monkeypatch):
    from tracecad.identity.auth import hash_password
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect, now
    from tracecad.identity.scoped_store import ScopedStore

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    users = {role: _user(identity_db, f"{role}@retry-http.example") for role in ("owner", "editor", "viewer")}
    raw = Store(tmp_path)
    with bind(Principal(db=identity_db, user_id=users["owner"], site_role="member", source="web")):
        revision = ScopedStore(raw).save(example("amplifier"), None)["revision"]
    with connect(identity_db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug = %s", ("amplifier",)).fetchone()["id"]
        for role in ("viewer", "editor"):
            conn.execute(
                """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (project_id, users[role], role, users["owner"], now(), now()),
            )
        encoded = hash_password("secure password")
        for user in users.values():
            conn.execute("UPDATE users SET password_hash=%s WHERE id=%s", (encoded, user))
    identifier = "a" * 32
    directory = raw.job_dir("amplifier", identifier)
    directory.mkdir(parents=True)
    old = {"id": identifier, "revision": revision, "kind": "preview", "status": "failed",
           "termination": {"kind": "memory", "transient": True}}
    path = directory / "job.json"
    path.write_text(json.dumps(old))
    app = create_app(raw, None, identity_db=identity_db)
    clients = {}
    for role in users:
        client = TestClient(app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
        assert client.post("/api/auth/login", json={"email": f"{role}@retry-http.example",
                                                     "password": "secure password"}).status_code == 200
        clients[role] = client
    url = f"/api/projects/amplifier/jobs/{identifier}/retry"
    assert clients["viewer"].post(url).status_code == 403
    for role in ("editor", "owner"):
        response = clients[role].post(url)
        assert response.status_code in (200, 202)
        assert response.json()["status"] == "queued" and response.json()["id"] != identifier
        queued = raw.job_dir("amplifier", response.json()["id"]) / "job.json"
        assert json.loads(queued.read_text())["status"] == "queued"
    assert json.loads(path.read_text()) == old
    path.write_text(json.dumps({**old, "termination": {"transient": False}}))
    assert clients["editor"].post(url).status_code == 400


def test_design_edit_reopens_assembly_decisions(tmp_path):
    store = Store(tmp_path)
    ids = ("assembly-mask-u1", "assembly-holes-u1", "assembly-export-u1")
    design = example("amplifier")
    design["evidence"] = [
        {"id": identifier, "category": "decision", "status": "resolved",
         "text": "Reviewed with vendor", "source": "Vendor email"}
        for identifier in ids
    ]
    saved = store.save(design, None)
    items = {item["id"]: item for item in _items(saved, [], None, {}, True)}
    assert all(items[identifier]["reopens"] is True for identifier in ids)

    noted = {**saved["design"], "notes": ["Note only"]}
    after_note = store.save(noted, saved["revision"])
    assert {entry["id"]: entry["status"] for entry in after_note["design"]["evidence"]} == dict.fromkeys(ids, "resolved")

    moved = {**after_note["design"], "components": [
        {**part, "x": part["x"] + 1} if index == 0 else part
        for index, part in enumerate(after_note["design"]["components"])
    ]}
    after_move = store.save(moved, after_note["revision"])
    assert {entry["id"]: entry["status"] for entry in after_move["design"]["evidence"]} == dict.fromkeys(ids, "open")
