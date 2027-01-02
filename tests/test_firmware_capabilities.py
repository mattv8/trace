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


def test_c6_gpio_zero_is_not_the_classic_boot_strap():
    board = {"components": [{"ref": "SW1", "footprint": "Button_Switch_SMD:SW", "pins": {"1": "KEY", "2": "GND"}}]}
    mcu = {"ref": "U1", "target": "esp32-c6-mini-1-n4", "pins": {"0": "KEY"}}
    button, = human_io.parts(board, [mcu])
    assert button["traced"] and not button["strap"]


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


def test_stm32_profile_upload_metadata(setup):
    lab, _, _, _ = setup
    result = lab.capabilities(NAME)
    profile = result["profiles"]["stm32f411ceu6"]
    assert result["flash"]["stm32f411ceu6"] == 524_288
    assert profile["emulator"] == "renode-stm32f4"
    assert profile["bootloader_offset"] is profile["bootloader_limit"] is None
    assert not any(profile[key] for key in ("live", "interactive", "uart_input", "analog", "feedback"))
    assert profile["upload"] == {
        "mode": "single", "family": "STM32F4", "roles": ["elf", "raw"],
        "accept": ".elf,.bin,application/octet-stream", "max_flash_bytes": 524_288,
        "max_transfer_bytes": 4_194_304, "flash_base": 0x0800_0000,
        "sram_base": 0x2000_0000, "sram_bytes": 131_072,
    }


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


def test_analog_injection_payload_requires_exactly_one_valid_value():
    from pydantic import ValidationError

    from tracecad.firmware.routes import Inject

    base = {"expected": "a" * 32, "run_id": "b" * 32, "gpio": 32}
    assert Inject(**base, mv=3300).mv == 3300
    assert Inject(**base, level=0).level == 0
    for invalid in ({}, {"level": 0, "mv": 0}, {"mv": -1}, {"mv": 3301}, {"mv": True}):
        with pytest.raises(ValidationError):
            Inject(**base, **invalid)
    with pytest.raises(ValidationError):
        Inject(**{**base, "gpio": 31}, mv=0)


def test_analog_live_injection_blocks_digital_after_observation(setup):
    lab, ledger, revision, design = setup
    register(lab, revision)
    run = session(ledger, revision, design, "live")
    ledger.claim("local")
    assert lab.inject(NAME, revision, run["id"], 32, mv=1200) == {"queued": True}
    ledger.append(run["id"], [{"at_ns": 1, "kind": "analog", "pin": 32, "mv": 1200}])
    with pytest.raises(Refusal, match="GPIO cannot be driven now"):
        lab.inject(NAME, revision, run["id"], 32, 1)


def test_analog_eligibility_uses_summary_after_many_events(setup, monkeypatch):
    import sqlite3
    from contextlib import contextmanager

    from tracecad.firmware.ledger import Reader
    from tracecad.firmware.service import _injectable

    lab, ledger, revision, design = setup
    register(lab, revision)
    run = session(ledger, revision, design, "live")
    ledger.claim("local")
    events = [{"at_ns": n, "kind": "gpio", "gpio": 32, "level": "Z"} for n in range(600)]
    events.append({"at_ns": 600, "kind": "analog", "pin": 32, "mv": 900})
    ledger.record(run["id"], events, b"")

    original = Reader._db

    @contextmanager
    def without_event_reads(reader):
        with original(reader) as db:
            db.set_authorizer(lambda action, table, *_: (
                sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == "events" else sqlite3.SQLITE_OK
            ))
            yield db

    monkeypatch.setattr(Reader, "_db", without_event_reads)
    mcu = next(row for row in inventory(design) if row["ref"] == "U1")
    assert 32 not in _injectable(ledger.root, run, mcu["pins"])


def test_scenario_notes_leave_digest_and_snapshot_unchanged(setup):
    lab, ledger, revision, _ = setup
    scenario = {"id": "functional", "end_ns": 100}
    plain = lab.scenario(NAME, revision, "U1", scenario)
    noted = lab.scenario(NAME, revision, "U1", {**scenario, "title": "Embedded"}, title="Chosen", summary="Summary")
    assert plain == noted
    capabilities = lab.capabilities(NAME)
    assert capabilities["scenarios"] == ledger.snapshot(revision)["scenarios"]
    assert capabilities["scenario_notes"]["U1"]["functional"] == {"title": "Chosen", "summary": "Summary"}
    assert "U1" in capabilities["io_guide"]


def test_scenario_note_partial_updates_are_visible_in_capabilities(setup):
    lab, _, revision, _ = setup
    scenario = {"id": "functional", "end_ns": 100}
    saved = lab.scenario(NAME, revision, "U1", scenario, title="Boot check", summary="Checks LED")
    assert lab.scenario(NAME, revision, "U1", scenario)["digest"] == saved["digest"]
    assert lab.capabilities(NAME)["scenario_notes"]["U1"]["functional"] == {
        "title": "Boot check", "summary": "Checks LED",
    }
    lab.scenario(NAME, revision, "U1", scenario, title="Updated")
    assert lab.capabilities(NAME)["scenario_notes"]["U1"]["functional"] == {
        "title": "Updated", "summary": "Checks LED",
    }
    lab.scenario(NAME, revision, "U1", scenario, title="", summary="")
    assert lab.capabilities(NAME)["scenario_notes"] == {}


def test_live_seeds_analog(setup, monkeypatch):
    from tracecad.firmware import service

    lab, _, revision, _ = setup
    register(lab, revision)
    monkeypatch.setattr(service.human_io, "parts", lambda *_: [
        {"kind": "analog", "traced": True, "mcu": "U1", "gpio": 32, "net": "analog", "default_mv": 1650},
    ])
    run = lab.live(NAME, revision, "U1")
    assert run["scenario"]["analog"] == [{"at_ns": 0, "gpio": 32, "mv": 1650}]


def test_scenario_warns_for_startup_pin_checks(setup):
    lab, _, revision, _ = setup
    saved = lab.scenario(NAME, revision, "U1", {
        "id": "functional", "end_ns": 100, "checks": [{"kind": "quiet", "gpio": 32}],
    })
    assert saved["warnings"]
