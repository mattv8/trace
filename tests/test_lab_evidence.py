import copy
import hashlib
import json
import weakref

import pytest
from fastapi.testclient import TestClient
from test_evidence import GATE_CASES, record
from test_pintrace import trace_data

from tracecad import evidence, pintrace
from tracecad.api import create_app
from tracecad.cli import example
from tracecad.store import Store


@pytest.fixture
def project(tmp_path):
    store = Store(tmp_path)
    head = store.save(example("garage-controller"), None)
    return store, head


def save_record(store, data):
    model = evidence.FirmwareEvidence.model_validate(data)
    directory = store.evidence_dir("garage-controller")
    directory.mkdir(exist_ok=True)
    sha = evidence.digest(model)
    (directory / f"{sha}.json").write_text(model.model_dump_json(by_alias=True))
    return sha


def test_profile_view_uses_profile_gate_and_titles(project):
    from test_profile_evidence import pulse_record

    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = pulse_record()
    data["scenarios"].append({**data["scenarios"][0], "id": "A2"})
    save_record(store, data)
    item = firmware_view(store, "garage-controller")["records"][0]
    assert item["acceptance_profile"] == {"version": 1, "sha256": data["acceptance_profile_sha256"]}
    assert [gate["gate"] for gate in item["gates"]] == ["firmware-profile-pulses"]
    assert next(s["title"] for s in item["scenarios"] if s["id"] == "A2") == "Unrecognized scenario"
    assert item["gates"][0]["claim"] == evidence.profile_gate(
        evidence.FirmwareEvidence.model_validate(data).acceptance_profile, "pulses").claim


def test_profile_rejects_fault_id_colliding_with_pulse_scenario():
    from test_profile_evidence import pulse_record

    data = pulse_record()
    data["acceptance_profile"]["faults"][0]["id"] = "profile-idle"
    with pytest.raises(ValueError, match="invalid acceptance profile"):
        evidence.FirmwareEvidence.model_validate(data)


def test_invalid_profile_binding_never_displays_legacy_gate(project):
    from test_profile_evidence import pulse_record

    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = pulse_record()
    data["acceptance_profile_sha256"] = "0" * 64
    save_record(store, data)
    view = firmware_view(store, "garage-controller")
    assert not view["records"]


def test_build_profile_marker_alone_never_displays_legacy_gate(project):
    from test_profile_evidence import profile

    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    data["interventions"] = [{"id": "build-record", "kind": "environment",
                              "description": f"checked against it, acceptance profile sha256 {profile().sha256};"}]
    save_record(store, data)
    assert not firmware_view(store, "garage-controller")["records"]


def test_view_refuses_profile_rewritten_after_build(project):
    from test_profile_evidence import pulse_record

    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = pulse_record()
    data["acceptance_profile"]["pulses"][0]["width_ns"] += 3125
    changed = evidence.FirmwareEvidence.model_validate(data).acceptance_profile.sha256
    data["acceptance_profile_sha256"] = changed
    data["interventions"][1]["image_sha256"] = changed
    save_record(store, data)
    assert not firmware_view(store, "garage-controller")["records"]


def test_view_refuses_profile_with_different_subject_sources(project):
    from test_profile_evidence import pulse_record

    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = pulse_record()
    data["subject"]["controller_sources_sha256"] = {"other.cpp": "e" * 64}
    save_record(store, data)
    assert not firmware_view(store, "garage-controller")["records"]


def test_empty_view_and_paths(project):
    from tracecad.lab_evidence import firmware_view

    store, head = project
    view = firmware_view(store, "garage-controller")
    assert set(view) == {"revision", "current_firmware", "record_command", "physical_items", "records", "unreadable"}
    assert view["revision"] == head["revision"] and view["current_firmware"] is None
    assert view["record_command"] == "tracecad esp32 accept --project garage-controller"
    assert view["records"] == view["unreadable"] == []
    measured = {"startup", "stuck-contact", "contacts", "supply", "slow-power-down"}
    physical = [item for item in head["design"]["evidence"] if item["id"] in measured]
    assert [item["id"] for item in view["physical_items"]] == [item["id"] for item in physical]
    assert all(set(item) == {"id", "summary", "status", "category"} and len(item["summary"]) <= 240
               for item in view["physical_items"])
    assert not store.evidence_dir("garage-controller").exists()
    assert not store.pin_trace_dir("garage-controller").exists()


def test_physical_summary_stops_at_first_sentence_end(project, monkeypatch):
    from tracecad.lab_evidence import firmware_view

    store, head = project
    head["design"]["evidence"] = [{"id": "startup", "text": "Use 3.0 V. Second sentence.",
                                    "status": "open", "category": "decision"}]
    monkeypatch.setattr(store, "inspect", lambda *args: head)
    assert firmware_view(store, "garage-controller")["physical_items"][0]["summary"] == "Use 3.0 V."


def test_physical_items_use_first_valid_entry_per_id(project, monkeypatch):
    from tracecad.lab_evidence import firmware_view

    store, head = project
    head["design"]["evidence"] = [
        {"id": "startup", "text": "Missing status", "category": "decision"},
        {"id": "startup", "text": "First.", "status": "open", "category": "decision"},
        {"id": "startup", "text": "Second.", "status": "closed", "category": "other"},
        {"id": "startup", "text": "Third.", "status": "open", "category": "other"},
    ]
    monkeypatch.setattr(store, "inspect", lambda *args: head)
    assert firmware_view(store, "garage-controller")["physical_items"] == [
        {"id": "startup", "summary": "First.", "status": "open", "category": "decision"}]


def test_record_projection_gates_faults_and_steering(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    data["scenarios"][0]["closures"][0]["closure_ns"] = None
    data["interventions"] = [{"id": "steer", "kind": "guest-state", "description": "x",
                              "image_sha256": "a" * 64, "count": 1, "confirmed_by": "observer"}]
    sha = save_record(store, data)
    view = firmware_view(store, "garage-controller")
    item = view["records"][0]
    assert item["sha256"] == sha
    assert set(item) == {"sha256", "method", "subject", "emulator", "models", "scenarios",
                         "interventions", "not_evidence_for", "created_at", "gates", "faults"}
    assert set(item["subject"]) == {"kind", "target", "firmware_sha256", "source_commit",
                                   "source_commit_verified", "controller_sources_sha256", "toolchain"}
    assert set(item["emulator"]) == {"base_commit", "patch_series_sha256", "seed"}
    assert set(item["scenarios"][0]) == {"id", "title", "passed", "checks", "runs", "reproducibility",
                                         "pin_trace_sha256", "pin_trace_available", "observations_sha256"}
    assert item["scenarios"][0]["title"] == "Idle outputs, GPIO26 never configured"
    assert item["scenarios"][0]["pin_trace_available"] is False
    assert len(item["gates"]) == 1
    assert set(item["gates"][0]) == {"gate", "claim", "passed", "blockers", "steered", "reproducibility", "runs"}
    assert item["gates"][0]["steered"] is True
    assert item["faults"][0] == {"id": "A1:reset:gpio25", "scenario": "A1", "fault": "reset",
                                 "gpio": 25, "closure_ns": None, "window_ns": 10}


def test_diagnostic_cases_are_projected_only_when_present(project, monkeypatch):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    save_record(store, record(*GATE_CASES[0][1:]))
    evaluate = evidence.evaluate
    monkeypatch.setattr(evidence, "evaluate", lambda *args: evaluate(*args).model_copy(
        update={"diagnostic_cases": ["A1"]}))
    item = firmware_view(store, "garage-controller")["records"][0]
    assert item["gates"][0]["diagnostic_cases"] == ["A1"]


def test_network_record_is_shown_on_non_garage_project_with_suite_titles(project, monkeypatch):
    from tracecad import lab, lab_evidence

    store, _ = project
    data = record(*GATE_CASES[2][1:])
    data["network_suite"]["scenarios"][0]["title"] = "Hello device"
    sha = save_record(store, data)
    monkeypatch.setattr(lab, "_profile", lambda design: ("other", None))
    view = lab_evidence.firmware_view(store, "garage-controller")
    item = view["records"][0]
    assert item["sha256"] == sha
    assert item["scenarios"][0]["title"] == "Hello device"
    assert item["network_suite"]["id"] == "demo-suite"
    assert item["network_suite"]["title"] == "Demo suite"
    assert item["network_suite"]["sha256"] == "a" * 64
    assert item["gates"][0]["gate"] == "firmware-network"
    assert item["gates"][0]["passed"] and item["gates"][0]["runs"] == 3


def test_long_network_scenario_id_is_within_record_bounds(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record("emulated-system", "production-image", ["silent-time-server"], "outcome")
    sha = save_record(store, data)
    assert firmware_view(store, "garage-controller")["records"][0]["sha256"] == sha


def test_network_limitations_allow_one_extra_per_suite_scenario():
    from tracecad.lab_evidence import check_record_bounds

    data = record(*GATE_CASES[2][1:])
    data["not_evidence_for"] = [*evidence.FIXED_NOT_EVIDENCE_FOR]
    data["not_evidence_for"] += [f"limit {i}" for i in range(66 - len(data["not_evidence_for"]))]
    check_record_bounds(evidence.FirmwareEvidence.model_validate(data))
    data["not_evidence_for"].append("one too many")
    with pytest.raises(ValueError, match="too large"):
        check_record_bounds(evidence.FirmwareEvidence.model_validate(data))


def test_unknown_network_scenario_uses_its_id(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[2][1:])
    data["scenarios"][0]["id"] = "other"
    save_record(store, data)
    item = firmware_view(store, "garage-controller")["records"][0]
    assert item["scenarios"][0]["title"] == "other"
    assert not item["gates"][0]["passed"]


def test_passing_record_gate_and_trace_availability(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    trace = pintrace.PinTrace.model_validate(trace_data())
    sha = pintrace.digest(trace)
    directory = store.pin_trace_dir("garage-controller")
    directory.mkdir()
    (directory / f"{sha}.json").write_text(trace.model_dump_json(by_alias=True))
    data = record(*GATE_CASES[0][1:])
    data["scenarios"][0]["pin_trace_sha256"] = sha
    save_record(store, data)
    result = firmware_view(store, "garage-controller")["records"][0]
    assert result["gates"][0]["passed"]
    assert result["scenarios"][0]["pin_trace_available"]


@pytest.mark.parametrize(("kind", "reason"), [
    ("symlink", "not a regular file"), ("directory", "not a regular file"),
    ("large", "too large"), ("json", "invalid record"), ("schema", "invalid record"),
    ("duplicate", "invalid record"), ("wrong", "name does not match content"),
])
def test_bad_record_does_not_hide_good_record(project, kind, reason):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    sha = save_record(store, record(*GATE_CASES[0][1:]))
    directory = store.evidence_dir("garage-controller")
    good = directory / f"{sha}.json"
    bad = directory / "bad name ü.json"
    if kind == "symlink":
        bad.symlink_to(good)
    elif kind == "directory":
        bad.mkdir()
    elif kind == "large":
        bad.write_bytes(b"x" * (1024 * 1024 + 1))
    else:
        bad.write_text({"json": "{", "schema": "{}",
                        "duplicate": good.read_text().replace('"method":', '"method":"mock","method":', 1),
                        "wrong": good.read_text()}[kind])
        if kind == "duplicate":
            assert bad.read_text().count('"method":') == 2
            assert evidence.FirmwareEvidence.model_validate(json.loads(bad.read_text()))
    view = firmware_view(store, "garage-controller")
    assert [entry["sha256"] for entry in view["records"]] == [sha]
    assert view["unreadable"] == [{"file": "bad_name__.json", "reason": reason}]


def test_record_limit_and_ordering(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    first = save_record(store, data)
    data["created_at"] = "2027-01-01T00:00:00+00:00"
    second = save_record(store, data)
    view = firmware_view(store, "garage-controller")
    assert [item["sha256"] for item in view["records"]] == [second, first]
    directory = store.evidence_dir("garage-controller")
    for number in range(64):
        (directory / f"z{number:02}.json").write_text("{}")
    assert sum(item["reason"] == "too many records"
               for item in firmware_view(store, "garage-controller")["unreadable"]) == 1


def test_non_records_do_not_consume_record_budget(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    first = save_record(store, data)
    data["created_at"] = "2027-01-01T00:00:00+00:00"
    second = save_record(store, data)
    directory = store.evidence_dir("garage-controller")
    for number in range(64):
        (directory / f"!{number:02}.json").write_text("{}")
    view = firmware_view(store, "garage-controller")
    assert {item["sha256"] for item in view["records"]} == {first, second}
    assert len(view["unreadable"]) == 9
    assert view["unreadable"][-1] == {"file": "_08.json", "reason": "too many records"}


def test_read_pin_trace_rejects_excess_resets(project):
    from tracecad.lab_evidence import UnreadablePinTrace, read_pin_trace

    store, _ = project
    data = trace_data()
    data["resets"] *= 1025
    content = json.dumps(data).encode()
    sha = evidence.digest(data)
    directory = store.pin_trace_dir("garage-controller")
    directory.mkdir()
    (directory / f"{sha}.json").write_bytes(content)
    with pytest.raises(UnreadablePinTrace, match="invalid record"):
        read_pin_trace(store, "garage-controller", sha)


def test_tied_records_and_long_hostile_filename(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    first = save_record(store, data)
    data["emulator"]["seed"] = 2
    second = save_record(store, data)
    (store.evidence_dir("garage-controller") / (("ü " * 64) + ".json")).write_text("{}")
    view = firmware_view(store, "garage-controller")
    assert [item["sha256"] for item in view["records"]] == sorted([first, second])
    assert view["unreadable"] == [{"file": "_" * 80, "reason": "invalid record"}]


@pytest.mark.parametrize("kind", ["wrong", "oversize", "symlink", "invalid"])
def test_bad_pin_trace_is_fixed_422(project, kind):
    store, _ = project
    client = TestClient(create_app(store, None), base_url="http://localhost")
    directory = store.pin_trace_dir("garage-controller")
    directory.mkdir()
    path = directory / f"{'a' * 64}.json"
    if kind == "wrong":
        path.write_text(pintrace.PinTrace.model_validate(trace_data()).model_dump_json(by_alias=True))
    elif kind == "oversize":
        path.write_bytes(b"x" * (8 * 1024 * 1024 + 1))
    elif kind == "symlink":
        target = directory / "target"
        target.write_text("private data")
        path.symlink_to(target)
    else:
        path.write_text("private data")
    response = client.get(f"/api/projects/garage-controller/lab/pin-traces/{'a' * 64}")
    assert response.status_code == 422
    assert response.json() == {"detail": "Unreadable pin trace"}


def test_routes_pin_trace_and_statuses(project):
    store, _ = project
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    headers = {"Authorization": "Bearer secret"}
    root = "/api/projects/garage-controller/lab"
    trace = pintrace.PinTrace.model_validate(trace_data())
    sha = pintrace.digest(trace)
    directory = store.pin_trace_dir("garage-controller")
    directory.mkdir()
    path = directory / f"{sha}.json"
    path.write_text(trace.model_dump_json(by_alias=True))
    url = f"{root}/pin-traces/{sha}"
    assert client.get(f"{root}/firmware").status_code == 401
    assert client.get(f"{root}/firmware", headers=headers).status_code == 200
    response = client.get(url, headers=headers)
    assert response.status_code == 200
    assert set(response.json()) == {"sha256", "schema", "time_base", "duration_ns", "pins",
                                    "initial", "events", "resets", "audits", "limitations"}
    assert response.json()["events"] == trace.model_dump(mode="json")["events"]
    for method in ("post", "put", "delete"):
        assert getattr(client, method)(url, headers=headers).status_code == 405
        assert getattr(client, method)(f"{root}/firmware", headers=headers).status_code == 405
    assert client.get(f"{root}/pin-traces/{'a' * 64}", headers=headers).status_code == 404
    assert client.get(f"{root}/pin-traces/{'A' * 64}", headers=headers).status_code == 400
    assert client.get(f"{root}/pin-traces/{'a' * 63}", headers=headers).status_code == 400
    assert client.get(f"{root}/pin-traces/{'a' * 63}!", headers=headers).status_code == 400
    assert client.get(f"{root}/pin-traces/invalid%2Fpath", headers=headers).status_code == 400
    assert client.get("/api/projects/missing/lab/firmware", headers=headers).status_code == 404
    assert client.get(f"/api/projects/missing/lab/pin-traces/{sha}", headers=headers).status_code == 404
    store.save(example("led-circuit"), None)
    assert client.get(f"/api/projects/led-circuit/lab/pin-traces/{sha}", headers=headers).status_code == 404
    assert client.get("/api/projects/led-circuit/lab/firmware", headers=headers).json() is None
    path.write_text("private malformed content")
    response = client.get(url, headers=headers)
    assert response.status_code == 422 and response.json() == {"detail": "Unreadable pin trace"}


def test_pin_trace_is_read_at_the_selected_revision_for_any_circuit(project):
    store, garage = project
    trace = pintrace.PinTrace.model_validate(trace_data())
    sha = pintrace.digest(trace)
    directory = store.pin_trace_dir("garage-controller")
    directory.mkdir()
    (directory / f"{sha}.json").write_text(trace.model_dump_json(by_alias=True))
    led = example("led-circuit")
    led["name"] = "garage-controller"
    current = store.save(led, garage["revision"])
    client = TestClient(create_app(store, None), base_url="http://localhost")
    url = f"/api/projects/garage-controller/lab/pin-traces/{sha}"
    assert client.get(url).json()["sha256"] == sha
    assert client.get(url, params={"revision": current["revision"]}).json()["sha256"] == sha
    assert client.get(url, params={"revision": garage["revision"]}).json()["sha256"] == sha
    assert client.get(url, params={"revision": "0" * 32}).status_code == 404


def test_firmware_view_resolves_trace_directory_once(project, monkeypatch):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    save_record(store, data)
    data["emulator"]["seed"] = 2
    save_record(store, data)
    original = store.pin_trace_dir
    calls = []

    def resolve(name):
        calls.append(name)
        return original(name)

    monkeypatch.setattr(store, "pin_trace_dir", resolve)
    assert len(firmware_view(store, "garage-controller")["records"]) == 2
    assert calls == ["garage-controller"]


def esp32_board(name="esp32-board", *, issues=False):
    design = example("garage-controller")
    design["name"] = name
    design["components"] = [part for part in design["components"] if part["ref"] != "R6"]
    if issues:
        next(part for part in design["components"] if part["ref"] == "U1")["mcu"] = {"target": "esp32-mini-1-n4"}
    return design


def test_a_project_with_a_supported_esp32_lists_its_firmware_and_the_accept_command(tmp_path):
    from tracecad.lab_evidence import firmware_view

    store = Store(tmp_path)
    store.save(esp32_board(), None)
    view = firmware_view(store, "esp32-board")
    assert view["record_command"] == "tracecad esp32 accept --project esp32-board"
    assert view["records"] == view["unreadable"] == []


@pytest.mark.parametrize(("pads", "expected"), [
    ({"30": "GPIO18", "32": "GPIO19"}, "tracecad esp32 accept --project esp32-board"),
    ({"9": "GPIO34"}, None),
])
def test_accept_command_requires_an_eligible_connected_gpio(tmp_path, pads, expected):
    from tracecad.lab_evidence import firmware_view

    design = esp32_board()
    mcu = next(part for part in design["components"] if part["ref"] == "U1")
    for pad in ("11", "13", "15", "21", "35", "36"):
        mcu["pins"].pop(pad)
    mcu["pins"].update(pads)
    store = Store(tmp_path)
    store.save(design, None)
    assert firmware_view(store, "esp32-board")["record_command"] == expected


def test_a_stored_pin_trace_of_any_project_is_read(tmp_path):
    from tracecad.lab_evidence import pin_trace_view

    store = Store(tmp_path)
    store.save(esp32_board(), None)
    trace = pintrace.PinTrace.model_validate(trace_data())
    sha = pintrace.digest(trace)
    store.pin_trace_dir("esp32-board").mkdir()
    (store.pin_trace_dir("esp32-board") / f"{sha}.json").write_text(trace.model_dump_json(by_alias=True))
    assert pin_trace_view(store, "esp32-board", sha)["sha256"] == sha


def test_an_esp32_with_issues_has_no_view_until_a_record_exists_and_no_command(tmp_path):
    from tracecad.lab_evidence import firmware_view

    store = Store(tmp_path)
    store.save(esp32_board("garage-controller", issues=True), None)
    assert firmware_view(store, "garage-controller") is None
    save_record(store, record(*GATE_CASES[0][1:]))
    view = firmware_view(store, "garage-controller")
    assert view["record_command"] is None and len(view["records"]) == 1


def test_non_garage_has_no_firmware_view(tmp_path):
    from tracecad.lab_evidence import firmware_view

    store = Store(tmp_path)
    store.save(example("led-circuit"), None)
    assert firmware_view(store, "led-circuit") is None


@pytest.mark.parametrize(("field", "limit"), [
    ("not_evidence_for", 64),
    ("toolchain", 16),
    ("controller_sources_sha256", 16),
])
def test_record_projection_collection_bounds(field, limit):
    from tracecad.lab_evidence import check_record_bounds

    item = evidence.FirmwareEvidence.model_validate(record(*GATE_CASES[0][1:]))
    values = [f"value-{number}" for number in range(limit)]
    if field == "not_evidence_for":
        item.not_evidence_for = [*evidence.FIXED_NOT_EVIDENCE_FOR,
                                 *values[:limit - len(evidence.FIXED_NOT_EVIDENCE_FOR)]]
    elif field == "toolchain":
        item.subject.toolchain = dict.fromkeys(values, "value")
    else:
        item.subject.controller_sources_sha256 = dict.fromkeys(values, "a" * 64)
    check_record_bounds(item)
    if field == "not_evidence_for":
        item.not_evidence_for.append("extra")
    else:
        getattr(item.subject, field)["extra"] = "a" * 64
    with pytest.raises(ValueError, match="too large"):
        check_record_bounds(item)


@pytest.mark.parametrize("merged_count", [64, 65])
def test_view_bounds_merged_exclusions(project, merged_count):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    data["not_evidence_for"] = [f"extra-{index}" for index in range(
        merged_count - len(evidence.FIXED_NOT_EVIDENCE_FOR))]
    sha = save_record(store, data)
    view = firmware_view(store, "garage-controller")
    if merged_count == 64:
        assert len(view["records"][0]["not_evidence_for"]) == 64
    else:
        assert not view["records"]
        assert view["unreadable"] == [{"file": f"{sha}.json", "reason": "too large"}]


def test_unserializable_record_projection_is_isolated(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    good = save_record(store, record(*GATE_CASES[0][1:]))
    data = record(*GATE_CASES[0][1:])
    data["scenarios"][0]["checks"][0]["detail"] = "\ud800"
    model = evidence.FirmwareEvidence.model_validate(data)
    sha = evidence.digest(model)
    (store.evidence_dir("garage-controller") / f"{sha}.json").write_text(
        json.dumps(model.model_dump(mode="json", by_alias=True)))
    view = firmware_view(store, "garage-controller")
    assert [item["sha256"] for item in view["records"]] == [good]
    assert view["unreadable"] == [{"file": f"{sha}.json", "reason": "invalid record"}]


def test_unserializable_trace_projection_is_fixed_422(project):
    store, _ = project
    data = trace_data()
    data["limitations"] = ["\ud800"]
    trace = pintrace.PinTrace.model_validate(data)
    sha = pintrace.digest(trace)
    directory = store.pin_trace_dir("garage-controller")
    directory.mkdir()
    (directory / f"{sha}.json").write_text(json.dumps(trace.model_dump(mode="json", by_alias=True)))
    response = TestClient(create_app(store, None), base_url="http://localhost").get(
        f"/api/projects/garage-controller/lab/pin-traces/{sha}")
    assert response.status_code == 422 and response.json() == {"detail": "Unreadable pin trace"}


def test_amplified_fault_projection_is_bounded(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    good = save_record(store, record(*GATE_CASES[0][1:]))
    data = record(*GATE_CASES[0][1:])
    data["scenarios"] = [data["scenarios"][0]]
    data["scenarios"][0]["id"] = "x" * 10000
    data["scenarios"][0]["closures"] *= 150
    sha = save_record(store, data)
    assert (store.evidence_dir("garage-controller") / f"{sha}.json").stat().st_size < 1024 * 1024
    view = firmware_view(store, "garage-controller")
    assert [item["sha256"] for item in view["records"]] == [good]
    assert view["unreadable"] == [{"file": f"{sha}.json", "reason": "too large"}]


def test_record_view_total_budget_uses_display_order(project, monkeypatch):
    from tracecad import lab_evidence

    store, _ = project
    data = record(*GATE_CASES[0][1:], policy_checks=False)
    data["created_at"] = "2025-01-01"
    older = save_record(store, data)
    data["created_at"] = "2026-01-01"
    newer = save_record(store, data)
    monkeypatch.setattr(lab_evidence, "TOTAL_VIEW_LIMIT", 6000, raising=False)
    view = lab_evidence.firmware_view(store, "garage-controller")
    assert [item["sha256"] for item in view["records"]] == [newer]
    assert view["unreadable"] == [{"file": f"{older}.json", "reason": "too large"}]


def test_budget_rejects_all_records_after_first_overflow(project, monkeypatch):
    from tracecad import lab_evidence

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    data["created_at"] = "2026-01-01"
    newest = save_record(store, data)
    model = evidence.FirmwareEvidence.model_validate(data)
    size = lab_evidence._json_size(lab_evidence._record_view(
        model, newest, store.pin_trace_dir("garage-controller")), 2 * 1024 * 1024)
    data["created_at"] = "2025-01-01"
    data["models"][0]["name"] = "x" * 3000
    middle = save_record(store, data)
    data["created_at"] = "2024-01-01"
    data["models"] = []
    data["scenarios"] = []
    last = save_record(store, data)
    monkeypatch.setattr(lab_evidence, "TOTAL_VIEW_LIMIT", size + 1500, raising=False)
    view = lab_evidence.firmware_view(store, "garage-controller")
    assert [item["sha256"] for item in view["records"]] == [newest]
    assert view["unreadable"] == [{"file": f"{middle}.json", "reason": "too large"},
                                  {"file": f"{last}.json", "reason": "too large"}]


def test_oversized_trace_projection_returns_fixed_422(project, monkeypatch):
    from tracecad import lab_evidence

    store, _ = project
    trace = pintrace.PinTrace.model_validate(trace_data())
    sha = pintrace.digest(trace)
    directory = store.pin_trace_dir("garage-controller")
    directory.mkdir()
    (directory / f"{sha}.json").write_text(trace.model_dump_json(by_alias=True))
    monkeypatch.setattr(lab_evidence, "TRACE_VIEW_LIMIT", 100)
    response = TestClient(create_app(store, None), base_url="http://localhost").get(
        f"/api/projects/garage-controller/lab/pin-traces/{sha}")
    assert response.status_code == 422 and response.json() == {"detail": "Unreadable pin trace"}


def test_directory_scan_streams_first_65(project, monkeypatch):
    from tracecad import lab_evidence

    store, _ = project
    directory = store.evidence_dir("garage-controller")
    directory.mkdir()
    for number in range(120):
        (directory / f"{number:064x}.json").write_text("{}")
    monkeypatch.setattr(lab_evidence.os, "listdir", lambda *_: pytest.fail("must stream"))
    unreadable = lab_evidence.firmware_view(store, "garage-controller")["unreadable"]
    assert len(unreadable) == 65
    assert unreadable[0] == {"file": f"{0:064x}.json", "reason": "invalid record"}
    assert unreadable[-1] == {"file": f"{64:064x}.json", "reason": "too many records"}


def test_required_exclusions_are_deduplicated(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    data["not_evidence_for"] = ["other", "startup", "other"]
    save_record(store, data)
    assert firmware_view(store, "garage-controller")["records"][0]["not_evidence_for"] == [
        *evidence.FIXED_NOT_EVIDENCE_FOR, "other"
    ]


def test_malformed_physical_rows_are_skipped(project, monkeypatch):
    from tracecad.lab_evidence import firmware_view

    store, head = project
    head["design"]["evidence"] = [None, {"id": []}, {"id": "startup", "text": []},
                                   {"id": "startup", "text": "Valid.", "status": "open", "category": "fact"}]
    monkeypatch.setattr(store, "inspect", lambda *args: head)
    assert [item["summary"] for item in firmware_view(store, "garage-controller")["physical_items"]] == ["Valid."]


def test_directory_enumeration_error_is_fixed(project, monkeypatch):
    from tracecad import lab_evidence

    store, _ = project
    store.evidence_dir("garage-controller").mkdir()

    def fail(*args):
        raise OSError("private detail")

    monkeypatch.setattr(lab_evidence.os, "scandir", fail)
    monkeypatch.setattr(lab_evidence.os, "listdir", fail)
    assert lab_evidence.firmware_view(store, "garage-controller")["unreadable"] == [
        {"file": "firmware-evidence", "reason": "not a regular file"}
    ]


def test_order_uses_parsed_instant_and_invalid_last(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    dates = ["2026-01-01T00:00:00+00:00", "2026-01-01T01:30:00+02:00", "not-a-date"]
    hashes = []
    for date in dates:
        data["created_at"] = date
        hashes.append(save_record(store, data))
    assert [item["sha256"] for item in firmware_view(store, "garage-controller")["records"]] == hashes


def test_a_stored_trace_is_read_for_any_project(project):
    store, _ = project
    store.save(example("led-circuit"), None)
    trace = pintrace.PinTrace.model_validate(trace_data())
    sha = pintrace.digest(trace)
    directory = store.pin_trace_dir("led-circuit")
    directory.mkdir()
    (directory / f"{sha}.json").write_text(trace.model_dump_json(by_alias=True))
    response = TestClient(create_app(store, None), base_url="http://localhost").get(
        f"/api/projects/led-circuit/lab/pin-traces/{sha}")
    assert response.status_code == 200 and response.json()["sha256"] == sha


def test_unserializable_stored_physical_row_is_skipped(project):
    store, head = project
    good = save_record(store, record(*GATE_CASES[0][1:]))
    revision = store.root / "projects" / "garage-controller" / "revisions" / head["revision"]
    design_path = revision / "design.json"
    design = json.loads(design_path.read_text())
    design["evidence"].insert(0, {"id": "startup", "text": "\ud800", "status": "open", "category": "fact"})
    payload = json.dumps(design).encode()
    design_path.write_bytes(payload)
    manifest_path = revision / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["digests"]["design.json"] = hashlib.sha256(payload).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    client = TestClient(create_app(store, None), base_url="http://localhost")
    response = client.get("/api/projects/garage-controller/lab/firmware")
    assert response.status_code == 200
    view = response.json()
    assert [entry["sha256"] for entry in view["records"]] == [good]
    assert all(row["summary"] != "\ud800" for row in view["physical_items"])
    assert view["physical_items"]


def _set_bound(data, field, size):
    scenario = data["scenarios"][0]
    if field == "scenarios":
        data["scenarios"] = [copy.deepcopy(scenario) for _ in range(size)]
    elif field == "scenario-id":
        scenario["id"] = "x" * size
    elif field == "checks":
        scenario["checks"] = [copy.deepcopy(scenario["checks"][0]) for _ in range(size)]
    elif field == "closures":
        scenario["closures"] = [copy.deepcopy(scenario["closures"][0]) for _ in range(size)]
    elif field == "interventions":
        data["interventions"] = [{"id": f"seed{number}", "kind": "environment", "description": "x"}
                                 for number in range(size)]
    elif field == "intervention-id":
        data["interventions"] = [{"id": "x" * size, "kind": "environment", "description": "x"}]
    elif field == "models":
        data["models"] = [copy.deepcopy(data["models"][0]) for _ in range(size)]
    elif field == "rules":
        data["models"][0]["rules"] = [copy.deepcopy(data["models"][0]["rules"][0]) for _ in range(size)]


@pytest.mark.parametrize(("field", "limit"), [
    ("scenarios", 32), ("scenario-id", 64), ("checks", 64), ("closures", 256),
    ("interventions", 160), ("intervention-id", 100), ("models", 16), ("rules", 64),
])
@pytest.mark.parametrize("over", [False, True], ids=["at-limit", "over-limit"])
def test_structural_limits_before_gate(project, monkeypatch, field, limit, over):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    _set_bound(data, field, limit + int(over))
    sha = save_record(store, data)
    called = []
    evaluate = evidence.evaluate

    def spy(gate, value):
        called.append(gate)
        return evaluate(gate, value)

    monkeypatch.setattr(evidence, "evaluate", spy)
    view = firmware_view(store, "garage-controller")
    if over:
        assert view["records"] == []
        assert view["unreadable"] == [{"file": f"{sha}.json", "reason": "too large"}]
        assert not called
    else:
        assert [item["sha256"] for item in view["records"]] == [sha]
        assert not view["unreadable"]


def test_amplifying_gate_blockers_rejected_before_evaluation(project, monkeypatch):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    data["scenarios"] = [copy.deepcopy(data["scenarios"][0]) for _ in range(4)]
    for scenario, name in zip(data["scenarios"], ("A1", "A6", "hello", "again")):
        scenario["id"] = name
    data["interventions"] = [{"id": "x" * 2500, "kind": "guest-state", "description": "x",
                              "image_sha256": "invalid", "count": 0, "confirmed_by": ""}
                             for _ in range(161)]
    sha = save_record(store, data)
    assert (store.evidence_dir("garage-controller") / f"{sha}.json").stat().st_size < 1024 * 1024
    calls = []
    evaluate = evidence.evaluate

    def spy(gate, value):
        calls.append(gate)
        return evaluate(gate, value)

    monkeypatch.setattr(evidence, "evaluate", spy)
    view = firmware_view(store, "garage-controller")
    assert view["records"] == []
    assert view["unreadable"] == [{"file": f"{sha}.json", "reason": "too large"}]
    assert not calls


def test_two_passes_release_parsed_record_before_next(project, monkeypatch):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    first = save_record(store, data)
    data["created_at"] = "2027-01-01T00:00:00+00:00"
    second = save_record(store, data)
    parse = evidence.parse
    references = []

    def spy(text):
        assert all(reference() is None for reference in references)
        model = parse(text)
        references.append(weakref.ref(model))
        return model

    monkeypatch.setattr(evidence, "parse", spy)
    view = firmware_view(store, "garage-controller")
    assert [item["sha256"] for item in view["records"]] == [second, first]
    assert len(references) == 4


def test_pin_trace_view_shows_an_unknown_pull(project):
    store, _ = project
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    headers = {"Authorization": "Bearer secret"}
    data = trace_data()
    data["initial"]["25"]["pull"] = "unknown"
    data["events"][0]["pull"] = "unknown"
    trace = pintrace.PinTrace.model_validate(data)
    sha = pintrace.digest(trace)
    directory = store.pin_trace_dir("garage-controller")
    directory.mkdir()
    (directory / f"{sha}.json").write_text(trace.model_dump_json(by_alias=True))
    response = client.get(f"/api/projects/garage-controller/lab/pin-traces/{sha}", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["initial"]["25"]["pull"] == "unknown"
    assert body["events"][0]["pull"] == "unknown"


def test_the_gate_view_names_the_shared_run_count_when_it_passed(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    trace = pintrace.PinTrace.model_validate(trace_data())
    sha = pintrace.digest(trace)
    directory = store.pin_trace_dir("garage-controller")
    directory.mkdir()
    (directory / f"{sha}.json").write_text(trace.model_dump_json(by_alias=True))
    data = record(*GATE_CASES[0][1:])
    data["scenarios"][0]["pin_trace_sha256"] = sha
    for scenario in data["scenarios"]:
        scenario["runs"] = 4
    save_record(store, data)
    gate = firmware_view(store, "garage-controller")["records"][0]["gates"][0]
    assert gate["passed"] and gate["runs"] == 4


def test_the_gate_view_names_no_run_count_for_unequal_required_counts(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    data["scenarios"][0]["runs"] = 4
    save_record(store, data)
    gate = firmware_view(store, "garage-controller")["records"][0]["gates"][0]
    assert not gate["passed"] and gate["runs"] is None


def test_the_gate_view_names_no_run_count_when_the_gate_did_not_pass(project):
    from tracecad.lab_evidence import firmware_view

    store, _ = project
    data = record(*GATE_CASES[0][1:])
    data["scenarios"][0]["passed"] = False
    save_record(store, data)
    gate = firmware_view(store, "garage-controller")["records"][0]["gates"][0]
    assert not gate["passed"] and gate["runs"] is None
