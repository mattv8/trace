import base64
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.firmware import human_io
from tracecad.firmware.inventory import inventory, non_programmable, target_module
from tracecad.firmware.qualification import digest
from tracecad.firmware.refusals import Refusal
from tracecad.firmware.service import TARGETS, Lab, _injectable, ledger_for
from tracecad.store import Store

ISO = r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z$"
NAME = "garage-controller"


@pytest.fixture
def design():
    result = example(NAME)
    component = next(item for item in result["components"] if item["ref"] == "U1")
    component["mcu"] = {
        "target": "esp32-mini-1-n4", "pads": {"32": "11"},
        "source": "https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf",
    }
    return result


@pytest.fixture
def store(tmp_path, design):
    result = Store(tmp_path)
    result.save(design, None)
    return result


@pytest.fixture
def setup(store):
    project = store.inspect(NAME)
    return Lab(store, "local"), ledger_for(store, NAME), project["revision"], project["design"]


def register(lab, revision):
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    return lab.register(NAME, revision, "U1", flash)


def session(ledger, revision, design, kind):
    return ledger.enqueue_session(revision, digest(design), "U1",
                                  {"id": "power-on", "end_ns": 10_000_000_000}, kind, "local")


def test_capabilities_initial_and_existing_values(setup, store):
    lab, ledger, revision, design = setup
    result = lab.capabilities(NAME)
    snapshot = ledger.snapshot(revision)
    assert {key: result[key] for key in (
        "revision", "origin", "available", "mcus", "targets", "flash",
        "non_programmable", "runs", "assignments", "scenarios",
    )} == {
        "revision": revision, "origin": "local", "available": True, "mcus": inventory(design),
        "targets": list(TARGETS), "flash": {target: target_module(target)["flash_bytes"] for target in TARGETS},
        "non_programmable": non_programmable(design), "runs": ledger.recent(revision),
        "assignments": snapshot["assignments"], "scenarios": snapshot["scenarios"],
    }
    assert result["devices"] == ["U1"]
    assert result["uploads"] == result["times"] == {}
    assert result["limits"] == {"start_ns": 10_000_000_000, "longest_ns": 2**53 - 1, "qualification_ns": 60_000_000_000,
                                "live_seconds": 600.0, "serial_bytes": 65536}
    assert result["human_io"] == human_io.parts(design, inventory(design))
    response = TestClient(create_app(store, None), base_url="http://localhost").get(
        f"/api/projects/{NAME}/firmware/capabilities"
    )
    assert response.status_code == 200
    assert response.json() == result


def test_unclassified_chip_is_not_a_device(store, monkeypatch):
    project = store.inspect(NAME)
    project["design"]["components"].append({"ref": "U9", "value": "MYSTERY",
                                            "footprint": "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", "pins": {}})
    monkeypatch.setattr(store, "inspect", lambda *_args: project)
    result = Lab(store, "local").capabilities(NAME)
    assert "U9" in [row["ref"] for row in result["mcus"]]
    assert "U9" not in result["devices"]


def test_nina_targets_advertised_in_capabilities(setup):
    lab, _, _, _ = setup
    result = lab.capabilities(NAME)
    assert result["flash"]["nina-w106-00b"] == 4 * 1024 * 1024
    assert result["flash"]["nina-w106-10b"] == 8 * 1024 * 1024


def test_upload_and_mismatched_assignment(setup):
    lab, ledger, revision, _ = setup
    image = register(lab, revision)["image"]
    upload = lab.capabilities(NAME)["uploads"]["U1"]
    assert upload["image"] == image
    assert re.fullmatch(ISO, upload["uploaded"])
    assert upload["from_revision"] is None
    with sqlite3.connect(ledger.path) as db:
        db.execute("UPDATE assignments SET image=? WHERE revision=? AND ref=?", ("a" * 64, revision, "U1"))
    assert lab.capabilities(NAME)["uploads"] == {}


def test_run_times(setup):
    lab, ledger, revision, _ = setup
    register(lab, revision)
    lab.scenario(NAME, revision, "U1", {"id": "functional", "end_ns": 100})
    run = lab.run(NAME, revision, "U1", "functional")
    times = lab.capabilities(NAME)["times"][run["id"]]
    assert re.fullmatch(ISO, times["submitted"])
    assert times["started"] is times["finished"] is None
    ledger.claim("local")
    assert re.fullmatch(ISO, lab.capabilities(NAME)["times"][run["id"]]["started"])


def test_status_and_sessions_leave_qualification_unchanged(setup):
    lab, ledger, revision, design = setup
    register(lab, revision)
    lab.scenario(NAME, revision, "U1", {"id": "functional", "end_ns": 100})
    run = lab.run(NAME, revision, "U1", "functional")
    before = lab.qualification(NAME)
    status = lab.status(NAME, run["id"])
    assert status.pop("work")["state"] == "waiting" and status == ledger.get(run["id"])
    start = session(ledger, revision, design, "start")
    assert lab.status(NAME, start["id"]) == {**ledger.get(start["id"]), "work": None}
    live = session(ledger, revision, design, "live")
    assert lab.status(NAME, live["id"])["injectable"] == [32]
    lab.capabilities(NAME)
    assert lab.qualification(NAME) == before


def test_inject_only_interactive_and_unowned_pins(setup):
    lab, ledger, revision, design = setup
    register(lab, revision)
    live = session(ledger, revision, design, "live")
    assert ledger.claim("local")["id"] == live["id"]
    assert lab.inject(NAME, revision, live["id"], 32, 1) == {"queued": True}
    ledger.append(live["id"], [{"at_ns": 1, "kind": "gpio", "gpio": 32, "level": 1}])
    with pytest.raises(Refusal, match="^GPIO cannot be driven now$") as error:
        lab.inject(NAME, revision, live["id"], 32, 1)
    assert error.value.code == "not-injectable"
    start = session(ledger, revision, design, "start")
    lab.scenario(NAME, revision, "U1", {"id": "functional", "end_ns": 100})
    qualification = lab.run(NAME, revision, "U1", "functional")
    for run in (start, qualification):
        with pytest.raises(ValueError, match="^run or GPIO configuration mismatch$") as error:
            lab.inject(NAME, revision, run["id"], 32, 1)
        assert type(error.value) is ValueError


def test_injectable_latest_levels_beyond_one_page(setup):
    lab, ledger, revision, design = setup
    register(lab, revision)
    run = session(ledger, revision, design, "live")
    ledger.claim("local")
    events = [{"at_ns": i, "kind": "gpio", "gpio": 32, "level": 1 if i < 599 else "Z"} for i in range(600)]
    ledger.append(run["id"], events)
    assert _injectable(ledger.root, ledger.get(run["id"]), inventory(design)[0]["pins"]) == [32]


def test_injectable_requires_root_and_pins():
    import inspect

    assert inspect.signature(_injectable).parameters["root"].annotation is __import__("pathlib").Path
