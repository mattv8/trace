import copy
import json
import os
import shutil

import pytest
from fastapi.testclient import TestClient

from tracecad import engineering
from tracecad.api import create_app
from tracecad.jobs import Jobs
from tracecad.store import Store


def passive_design():
    decisions = [
        "engineering-review", "pin-review", "pcbway-stackup", "pcbway-assembly",
        "pcbway-pinout", "pcbway-footprints", "pcbway-placement-origin",
    ]
    return {
        "name": "passive-divider", "width": 40, "height": 30, "layers": 2,
        "autoroute": True,
        "simulation": {
            "supply": "VIN", "output": "OUT", "voltage": 5.0,
            "duration_s": 0.01, "min_v": 2.4, "max_v": 2.6,
        },
        "components": [
            {"ref": "R1", "value": "1k", "mpn": "CFR-25JB-52-1K",
             "footprint": "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal",
             "x": 10, "y": 9, "rotation": 0, "pins": {"1": "VIN", "2": "OUT"}},
            {"ref": "R2", "value": "1k", "mpn": "CFR-25JB-52-1K",
             "footprint": "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal",
             "x": 10, "y": 20, "rotation": 0, "pins": {"1": "GND", "2": "OUT"}},
            {"ref": "R3", "value": "1k", "mpn": "CFR-25JB-52-1K",
             "footprint": "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal",
             "x": 4, "y": 9, "rotation": 90, "pins": {"1": "VIN", "2": "GND"}},
        ],
        "evidence": [
            {"id": item, "category": "decision", "text": "Synthetic fixture review only",
             "status": "resolved", "source": "Synthetic test fixture"}
            for item in decisions
        ],
    }


def test_passive_engineering_review_requires_valid_target_and_sourced_decision():
    design = passive_design()
    assert not engineering.validate(design)
    design["evidence"][0]["source"] = " "
    assert engineering.validate(design)
    design["evidence"][0]["source"] = "Synthetic test fixture"
    design["evidence"][0]["category"] = "task"
    assert engineering.validate(design)
    design["evidence"][0]["category"] = "decision"
    design["simulation"]["output"] = "MISSING"
    assert engineering.validate(design)
    del design["simulation"]
    assert engineering.validate(design)


def test_design_changes_reopen_approvals_but_evidence_edits_preserve_them(tmp_path):
    store = Store(tmp_path)
    original = store.save(passive_design(), None)
    design = original["design"]
    design["evidence"].append({"id": "source", "category": "datasheet", "text": "Rating",
                               "source": "Manufacturer", "status": "resolved"})
    recorded = store.save(design, original["revision"])
    assert recorded["design"]["evidence"] == design["evidence"]
    design["simulation"]["max_v"] = 2.7
    changed = store.save(design, recorded["revision"])
    entries = changed["design"]["evidence"]
    assert all(entry["status"] == "open" for entry in entries[:-1])
    assert entries[-1] == design["evidence"][-1]
    assert all(entry["status"] == "resolved" for entry in design["evidence"])


def test_board_notes_edits_preserve_approvals(tmp_path):
    store = Store(tmp_path)
    original = store.save(passive_design(), None)
    design = original["design"]
    design["notes"] = ["A board note"]
    changed = store.save(design, original["revision"])
    assert changed["revision"] != original["revision"]
    assert all(entry["status"] == "resolved" for entry in changed["design"]["evidence"])


@pytest.mark.parametrize("route_field", ["segments", "vias"])
def test_routed_evidence_edits_preserve_approvals_but_route_edits_reopen_them(tmp_path, route_field):
    design = passive_design()
    design["layers"] = 4
    design["routing"] = {
        "fingerprint": "0" * 64,
        "segments": [["VIN", 1, 1, 2, 1, "F.Cu"]],
        "vias": [["VIN", 2, 1]],
    }
    store = Store(tmp_path)
    original = store.save(design, None)
    design = original["design"]
    design["evidence"].append({"id": "source", "category": "datasheet", "text": "Rating",
                               "source": "Manufacturer", "status": "resolved"})

    recorded = store.save(design, original["revision"])
    assert all(entry["status"] == "resolved" for entry in recorded["design"]["evidence"])

    design = recorded["design"]
    design["routing"][route_field][0][1] += 0.1
    changed = store.save(design, recorded["revision"])
    assert all(entry["status"] == "open" for entry in changed["design"]["evidence"][:-1])
    assert changed["design"]["evidence"][-1]["status"] == "resolved"


def test_changed_library_pad_reopens_reviews_and_refreshes_findings(tmp_path, monkeypatch):
    library = tmp_path / "library" / "Test.pretty"
    library.mkdir(parents=True)
    footprint = library / "Resistor.kicad_mod"
    footprint.write_text(
        '(footprint "Resistor" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask")) '
        '(pad "2" smd rect (at 2 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(library.parent))
    design = passive_design()
    design["autoroute"] = False
    for component in design["components"]:
        component["footprint"] = "Test:Resistor"
    store = Store(tmp_path / "store")
    original = store.save(design, None)
    old_board = (store.source(original["name"], original["revision"]) / "board.kicad_pcb").read_bytes()
    footprint.write_text(footprint.read_text().replace("(size 1 1)", "(size 1.5 1)", 1))

    changed = store.save(original["design"], original["revision"])

    new_board = (store.source(changed["name"], changed["revision"]) / "board.kicad_pcb").read_bytes()
    assert new_board != old_board
    assert all(entry["status"] == "open" for entry in changed["design"]["evidence"])
    assert any(finding["code"] == "open_decision" for finding in changed["findings"])
    assert engineering.validate(changed["design"])
    assert all(finding in changed["findings"] for finding in engineering.validate(changed["design"]))


def test_changed_schematic_reopens_reviews(tmp_path, monkeypatch):
    from tracecad import engine

    store = Store(tmp_path)
    design = passive_design()
    design["autoroute"] = False
    original = store.save(design, None)
    generate_schematic = engine.generate_schematic

    def changed_schematic(data, destination):
        generate_schematic(data, destination)
        with destination.open("a") as stream:
            stream.write("\n")

    monkeypatch.setattr(engine, "generate_schematic", changed_schematic)
    changed = store.save(original["design"], original["revision"])
    assert all(entry["status"] == "open" for entry in changed["design"]["evidence"])
    assert any(finding["code"] == "open_decision" for finding in changed["findings"])


@pytest.mark.parametrize("net, invalid", [("", False), ("3V3", True)])
def test_garage_unused_module_pad(tmp_path, net, invalid):
    from tracecad.cli import example
    from tracecad.lab import _profile

    design = example("garage-controller")
    design.pop("routing", None)
    design["autoroute"] = False
    next(c for c in design["components"] if c["ref"] == "U1")["pins"]["14"] = net
    project = Store(tmp_path).save(design, None)
    wiring = [f["message"] for f in project["findings"] if f["code"] == "wiring_rule"]
    assert bool(wiring) is invalid
    assert wiring == (["U1.14 must be unconnected; it is on 3V3."] if invalid else [])
    assert _profile(project["design"])[0] == ("unsupported" if invalid else "garage")


def test_garage_assumptions_remain_blocking():
    from tracecad.cli import example

    design = example("garage-controller")
    design["evidence"] = passive_design()["evidence"]
    assert any(finding["code"] == "unverified_assumptions" for finding in engineering.validate(design))


def test_garage_assumptions_require_sourced_evidence():
    from tracecad.cli import example

    design = example("garage-controller")
    design["evidence"] = []

    def message():
        return next((f["message"] for f in engineering.validate(design)
                     if f["code"] == "unverified_assumptions"), "")

    for identifier in ("contacts", "led-drive", "component-values", "isolation"):
        assert identifier in message()
    assert message().endswith("connectivity alone does not establish safety.")
    design["evidence"] = [
        {"id": identifier, "category": category, "status": "resolved", "source": "source"}
        for identifier, category in (
            ("contacts", "calculation"), ("led-drive", "calculation"),
            ("component-values", "datasheet"), ("isolation", "decision"),
        )
    ]
    assert "contacts" in message()
    assert all(identifier not in message() for identifier in ("led-drive", "component-values", "isolation"))
    design["evidence"][0]["category"] = "question"
    assert "contacts" in message()
    design["evidence"][0]["category"] = "measurement"
    design["evidence"][0]["source"] = " "
    assert "contacts" in message()
    design["evidence"][0]["source"] = "Panel measurement"
    design["evidence"][0]["text"] = "24 V, 8 mA"
    assert not message()
    design["evidence"][1]["category"] = "datasheet"
    design["evidence"][2]["category"] = "decision"
    assert not message()
    design["evidence"][3]["status"] = "open"
    assert "isolation" in message()


@pytest.mark.parametrize("source_changed", [False, True])
def test_assumption_reviews_reopen_on_design_or_generated_source_change(tmp_path, source_changed):
    from tracecad.store import _reopen_reviews

    design = passive_design()
    design["rules"] = {"evidence": [
        {"id": "led-drive", "about": "LED drive", "categories": ["calculation", "datasheet"]},
        {"id": "component-values", "about": "values", "categories": ["datasheet", "decision"]},
        {"id": "isolation", "about": "isolation", "categories": ["decision"]},
        {"id": "contacts", "about": "contacts", "categories": ["measurement"],
         "max_voltage_v": 48, "max_current_a": 0.5},
    ]}
    design["evidence"].extend(
        {"id": identifier, "category": category, "text": "Reviewed",
         "source": "Source", "status": "resolved"}
        for identifier, category in (
            ("overhang-u1", "decision"), ("led-drive", "calculation"),
            ("component-values", "datasheet"), ("isolation", "decision"),
            ("contacts", "measurement"),
        )
    )
    store = Store(tmp_path)
    original = store.save(design, None)
    design = original["design"]
    previous = store.source(original["name"], original["revision"])
    design["evidence"][-1]["text"] = "Measured panel"
    assert all(e["status"] == "resolved" for e in _reopen_reviews(design, previous)["evidence"])
    if not source_changed:
        design["width"] += 1
    entries = {e["id"]: e for e in _reopen_reviews(design, previous, source_changed=source_changed)["evidence"]}
    assert all(entries[i]["status"] == "open" for i in ("overhang-u1", "led-drive", "component-values", "isolation"))
    assert entries["contacts"]["status"] == "resolved"


@pytest.mark.skipif(
    not shutil.which(os.getenv("KICAD_CLI", "kicad-cli")) or not shutil.which("ngspice")
    or not os.getenv("KICAD10_FOOTPRINT_DIR"),
    reason="requires KiCad and ngspice",
)
def test_real_passive_submission_http_and_staleness(tmp_path):
    store = Store(tmp_path / "store")
    project = store.save(passive_design(), None)
    jobs = Jobs(store)
    client = TestClient(create_app(store, None), base_url="http://localhost")
    base = f"/api/projects/{project['name']}/jobs"
    response = client.post(base, json={"revision": project["revision"], "kind": "manufacturing"})
    assert response.status_code == 200
    job_id = response.json()["id"]
    assert jobs.run_once()
    result = jobs.get(project["name"], job_id)
    assert result["gate"]["status"] == "eligible", result["gate"]["blockers"][:5]
    url = f"{base}/{job_id}/files/pcbway-submission.zip"
    response = client.get(url)
    assert response.status_code == 200
    archive = store.job_dir(project["name"], job_id) / "files" / "pcbway-submission.zip"
    original = archive.read_bytes()
    archive.write_bytes(original + b"tampered")
    assert client.get(url).status_code == 404
    archive.write_bytes(original)
    assert client.get(url).status_code == 200
    design = project["design"]
    design["components"][0].update(x=11, mpn="CHANGED")
    changed = store.save(design, project["revision"])
    assert client.get(url).status_code == 404
    attempt = jobs.submit(project["name"], changed["revision"], "manufacturing")
    assert jobs.run_once()
    result = jobs.get(project["name"], attempt["id"])
    assert result["gate"]["status"] == "blocked"
    assert "pcbway-submission.zip" not in result["files"]
    assert any("pcbway-footprints" in str(reason) for reason in result["gate"]["blockers"])


def _unverified(project):
    return next((f["message"] for f in project["findings"] if f["code"] == "unverified_assumptions"), "")


def test_a_raised_contacts_limit_saved_with_a_230_volt_measurement_is_still_refused(tmp_path):
    from tracecad.cli import example

    design = example("garage-controller")
    next(rule for rule in design["rules"]["evidence"] if rule["id"] == "contacts")["max_voltage_v"] = 1000
    for entry in design["evidence"]:
        if entry["id"] == "contacts":
            entry.update(category="measurement", status="resolved", source="panel", text="230 V, 0.2 A")
    project = Store(tmp_path).save(design, None)
    assert "48 V voltage limit exceeded" in _unverified(project)


def test_removing_a_rule_then_moving_a_relay_reopens_its_review(tmp_path):
    from tracecad.cli import example

    store = Store(tmp_path)
    first = store.save(example("garage-controller"), None)
    removed = copy.deepcopy(first["design"])
    removed["rules"]["evidence"] = [rule for rule in removed["rules"]["evidence"] if rule["id"] != "isolation"]
    removed["evidence"] = [entry for entry in removed["evidence"] if entry["id"] != "isolation"]
    second = store.save(removed, first["revision"])
    moved = copy.deepcopy(second["design"])
    next(part for part in moved["components"] if part["ref"] == "K1")["x"] += 1
    moved["evidence"].append({"id": "isolation", "category": "decision", "status": "resolved",
                              "text": "Confirmed for the old layout", "source": "Datasheet"})
    third = store.save(moved, second["revision"])
    isolation = next(entry for entry in third["design"]["evidence"] if entry["id"] == "isolation")
    assert isolation["status"] == "open"
    assert "physical isolation between logic and contact circuits (isolation)" in _unverified(third)


def test_an_evidence_only_edit_of_an_old_project_reopens_nothing(tmp_path):
    from tracecad.cli import example

    design = example("garage-controller")
    design.pop("rules")
    store = Store(tmp_path)
    first = store.save(design, None)
    edited = copy.deepcopy(first["design"])
    next(entry for entry in edited["evidence"] if entry["id"] == "supply")["text"] += " Read on the bench."
    second = store.save(edited, first["revision"])
    statuses = {entry["id"]: entry["status"] for entry in first["design"]["evidence"]}
    assert {entry["id"]: entry["status"] for entry in second["design"]["evidence"]} == statuses


@pytest.mark.parametrize("previous", [
    "[]",
    '{"name": "relay"}',
    '{"name": "x", "components": "bad", "rules": {"evidence": [3]}, "evidence": []}',
    '{"components": [{"ref": "U1"}], "rules": {"nets": 5}}',
])
def test_a_malformed_previous_design_does_not_break_reopening(tmp_path, previous):
    from tracecad.store import _reopen_reviews

    revision = tmp_path / "revision"
    revision.mkdir()
    (revision / "design.json").write_text(previous, encoding="utf-8")
    design = passive_design()
    design["evidence"] = [{"id": "engineering-review", "category": "decision", "status": "resolved",
                           "text": "Confirmed", "source": "Source"}]
    reopened = _reopen_reviews(design, revision)
    assert reopened["evidence"][0]["status"] == "open"


def test_an_unreadable_rule_of_the_previous_design_does_not_hide_the_others(tmp_path):
    from tracecad.store import _reopen_reviews

    revision = tmp_path / "revision"
    revision.mkdir()
    rules = [{"about": "no ID"}, 3, {"id": "isolation", "about": "isolation", "categories": ["decision"]}]
    (revision / "design.json").write_text(json.dumps({"components": [{"pins": []}], "rules": {"evidence": rules}}))
    design = passive_design()
    design["evidence"] = [{"id": "isolation", "category": "decision", "status": "resolved",
                           "text": "Confirmed", "source": "Source"}]
    assert _reopen_reviews(design, revision)["evidence"][0]["status"] == "open"
