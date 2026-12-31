"""Backend side of the shared Web payload contracts in tests/web_contracts.json."""

import json
from pathlib import Path

from parasitics_boards import BoardText
from test_evidence import GATE_CASES, record
from test_fields_exceptions import STEP, _record, _summary
from test_pintrace import trace_data

from tracecad import evidence, lab_evidence, pintrace
from tracecad.cli import example
from tracecad.fields import options as field_options
from tracecad.store import Store

CONTRACTS = json.loads((Path(__file__).resolve().parent / "web_contracts.json").read_text())


def test_firmware_view_and_record_view_match_web_contract(tmp_path):
    store = Store(tmp_path)
    store.save(example("garage-controller"), None)

    model = evidence.FirmwareEvidence.model_validate(record(*GATE_CASES[0][1:]))
    evidence_dir = store.evidence_dir("garage-controller")
    evidence_dir.mkdir(exist_ok=True)
    sha = evidence.digest(model)
    (evidence_dir / f"{sha}.json").write_text(model.model_dump_json(by_alias=True))

    view = lab_evidence.firmware_view(store, "garage-controller")
    assert view is not None
    assert sorted(view.keys()) == CONTRACTS["firmware_view_keys"]
    assert view["physical_items"], "expected physical items in garage-controller firmware view"
    assert sorted(view["physical_items"][0].keys()) == CONTRACTS["physical_item_keys"]

    assert len(view["records"]) == 1
    item = view["records"][0]
    assert sorted(item.keys()) == CONTRACTS["record_view_keys"]
    assert sorted(item["subject"].keys()) == CONTRACTS["record_subject_keys"]
    assert sorted(item["emulator"].keys()) == CONTRACTS["record_emulator_keys"]
    assert item["scenarios"], "expected at least one scenario"
    assert sorted(item["scenarios"][0].keys()) == CONTRACTS["record_scenario_keys"]
    assert item["gates"], "expected at least one gate"
    assert sorted(item["gates"][0].keys()) == CONTRACTS["record_gate_keys"]


def test_pin_trace_view_matches_web_contract(tmp_path):
    store = Store(tmp_path)
    store.save(example("garage-controller"), None)

    trace = pintrace.PinTrace.model_validate(trace_data())
    trace_dir = store.pin_trace_dir("garage-controller")
    trace_dir.mkdir(exist_ok=True)
    sha = pintrace.digest(trace)
    (trace_dir / f"{sha}.json").write_text(trace.model_dump_json(by_alias=True))

    projected = lab_evidence.pin_trace_view(store, "garage-controller", sha)
    assert sorted(projected.keys()) == CONTRACTS["pin_trace_view_keys"]


def test_field_default_heights_match_web_contract():
    assert list(field_options.HEIGHTS_MM) == CONTRACTS["field_heights_mm"]


def test_field_summary_matches_web_contract(tmp_path):
    board = BoardText().part("J1", p1=("SIG", 3, 5)).part("R1", p1=("SIG", 5, 5))
    board.track("SIG", (3, 5), (5, 5))
    summary = _summary(tmp_path, _record({("J1", "1"): STEP, ("R1", "1"): -STEP}), board, mesh_mm=0.4)
    assert set(CONTRACTS["field_summary_required_keys"]) <= summary.keys()
