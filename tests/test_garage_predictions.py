"""Local numerical fixtures only; these are not physical measurements."""

import hashlib
import shutil
from dataclasses import replace

import pytest
import sexpdata

from tracecad.circuits.garage.correlation import CaptureDeclaration, GaragePlan
from tracecad.circuits.garage.model import GarageSettings
from tracecad.circuits.garage.predictions import compare_frozen, solver_prediction
from tracecad.circuits.garage.rmt import pulses
from tracecad.cli import example
from tracecad.kicad_libraries import EDGE_USB
from tracecad.sim.measurements import Channel, Limit, Metadata, Plan, import_csv
from tracecad.store import Store


@pytest.fixture
def board_setup(tmp_path, monkeypatch):
    """Fabricated footprint and route test fixture; not a production PCB."""
    design = example("garage-controller")
    footprints = {}
    for part in design["components"]:
        if part["footprint"] == "Espressif:ESP32-MINI-1":
            continue
        footprints.setdefault(part["footprint"], set()).update(part["pins"])
    for footprint, pins in footprints.items():
        library_name, name = footprint.split(":")
        library = tmp_path / f"{library_name}.pretty"
        library.mkdir(exist_ok=True)
        pads = " ".join(
            f'(pad "{pin}" smd rect (at {index * 0.3} 0) (size 0.2 0.2) (layers "F.Cu" "F.Paste" "F.Mask"))'
            for index, pin in enumerate(sorted(pins))
        )
        (library / f"{name}.kicad_mod").write_text(
            f'(footprint "{name}" (layer "F.Cu") '
            f'(property "Reference" "REF**" (at 0 0) (layer "F.SilkS")) {pads})'
        )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    edge_library, edge_name = EDGE_USB.split(":")
    edge_fixture = tmp_path / f"{edge_library}.pretty" / f"{edge_name}.kicad_mod"
    from tracecad import pcb

    original_edge = pcb.edge_footprint
    monkeypatch.setattr(pcb, "edge_footprint", lambda name: (
        sexpdata.loads(edge_fixture.read_text()) if name == EDGE_USB else original_edge(name)
    ))
    store = Store(tmp_path / "store")
    saved = store.save(design, None)
    generated = store.source(design["name"], saved["revision"]) / "board.kicad_pcb"
    root = sexpdata.loads(generated.read_text())
    root.append(sexpdata.loads('(segment (start 1 1) (end 2 1) (width 0.2) (layer "F.Cu") (net 1))'))
    board = tmp_path / "routed-test.kicad_pcb"
    board.write_text(sexpdata.dumps(root))
    return design, board


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_native_solver_and_anchored_held_out_comparison(board_setup):
    design, board = board_setup
    channels = (("supply", Channel("rail", "3V3", "V", 0.01)),
                ("converter_input_current", Channel("buck", "buck_input_branch_current", "A", 0.001)),
                ("contact_current", Channel("contact_i", "contact_door", "A", 0)),
                ("contact", Channel("contact_v", "contact_voltage_door", "V", 0)))
    native = solver_prediction(design, GarageSettings().model_dump(), pulses(), [], channels, board=board)
    assert native.board_digest == hashlib.sha256(board.read_bytes()).hexdigest()
    other_board = board.with_name("other.kicad_pcb")
    other_board.write_bytes(board.read_bytes() + b"\n")
    changed = solver_prediction(design, GarageSettings().model_dump(), pulses(), [], channels, board=other_board)
    assert changed.board_digest != native.board_digest
    assert changed.model_digest == native.model_digest
    plan = Plan(native.model_digest, native.board_digest, ("cal",), ("hold",), native.conditions,
                (Limit("3V3", "V", 10), Limit("buck_input_branch_current", "A", 1),
                 Limit("contact_door", "A", 1), Limit("contact_voltage_door", "V", 10)))
    frozen = GaragePlan(plan, tuple(CaptureDeclaration(name, channels, native.digest) for name in ("cal", "hold")))
    def capture(name, value):
        metadata = Metadata(name, plan.board_digest, plan.model_digest, "local test data",
                            name, "test", "test", "test", "test", "test", name, "test",
                            False, plan.conditions, tuple(c for _, c in channels))
        return import_csv(
            f"time_s,rail,buck,contact_i,contact_v\n{native.time_s[0]},{value},0,0,0\n"
            f"{native.time_s[-1]},{value},0,0,0\n".encode(),
            metadata,
        )
    captures = (capture("cal", 0), capture("hold", 0.01))
    report = compare_frozen(frozen, captures, {"cal": native, "hold": native}, frozen.digest)
    assert not report["approved"]
    assert report["garage_plan_digest"] == frozen.digest
    assert report["status"] in ("pass", "fail")
    assert "hold" in report["holdout"]
    assert report["comparison_scope"] == "pointwise_samples_only"
    assert report["prediction_origin"] == "unverified"
    assert report["origin_independence"] == "unverified"
    assert report["sample_coverage"]["hold"]["samples"] == 2
    assert report["sample_coverage"]["hold"]["max_gap_s"] == pytest.approx(native.time_s[-1] - native.time_s[0])
    assert report["sample_coverage"]["hold"]["interval_s"] == (native.time_s[0], native.time_s[-1])
    with pytest.raises(ValueError, match="anchor"):
        compare_frozen(frozen, captures, {"cal": native, "hold": native}, "0" * 64)
    with pytest.raises(ValueError, match="frozen"):
        compare_frozen(frozen, captures, {"cal": replace(native, board_digest="a" * 64), "hold": native},
                       frozen.digest)
    with pytest.raises(ValueError, match="unsupported"):
        solver_prediction(design, GarageSettings().model_dump(), pulses(), [],
                          (("converter_input_current", Channel("x", "accessory", "A", 0)),), board=board)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_contact_and_converter_vectors_are_native_solver_outputs(board_setup):
    from tracecad.circuits.garage.sensitivity import predict

    design, board = board_setup
    settings, timing = GarageSettings().model_dump(), pulses()
    channels = (
        ("contact_current", Channel("a", "contact_door", "A", 0)),
        ("converter_input_current", Channel("b", "buck_input_branch_current", "A", 0)),
        ("converter_output_current", Channel("c", "buck_inductor_current", "A", 0)),
        ("contact", Channel("d", "contact_voltage_door", "V", 0)),
    )
    prediction = solver_prediction(design, settings, timing, [], channels, board=board)
    vectors = predict(design, settings, timing, []).runs[0].vectors
    assert dict(prediction.signals)["contact_door"] == vectors["i(Vloop_door)"]
    assert dict(prediction.signals)["buck_input_branch_current"] == vectors["i(Vbuckin)"]
    assert dict(prediction.signals)["buck_inductor_current"] == vectors["i(Vl1)"]
    assert dict(prediction.signals)["contact_voltage_door"] == vectors["v(DOOR_A,DOOR_B)"]
    declaration = CaptureDeclaration("hold", channels, prediction.digest)
    assert declaration.time_offset_s == 0


@pytest.mark.parametrize("mismatch", ["board", "source", "destination", "missing"])
def test_prediction_rejects_unrelated_calculated_feed(board_setup, mismatch):
    from tracecad.circuits.garage.sensitivity import Input
    from tracecad.sim.characterization.series import Point, RouteIdentity, Series

    design, board = board_setup
    digest = hashlib.sha256(board.read_bytes()).hexdigest()
    route = RouteIdentity("f" * 64 if mismatch == "board" else digest,
                          ("U3", "2" if mismatch == "source" else "7"),
                          ("U1", "4" if mismatch == "destination" else "3"))
    series = Series("feed_r", "U1", "ESP32-MINI-1-N4", "ohm", "calculation", "fixture",
                    "temperature_c", {}, (Point(25, 0.1, 0.01),), route=None if mismatch == "missing" else route)
    with pytest.raises(ValueError, match="feed"):
        solver_prediction(design, {}, pulses(), [Input(series, {"temperature_c": 25})],
                          (("supply", Channel("rail", "3V3", "V", 0)),), board=board)


def test_board_parity_and_placeholders_are_rejected(board_setup, tmp_path):
    design, board = board_setup
    channels = (("supply", Channel("ch", "3V3", "V", 0)),)
    mismatch = {**design, "components": design["components"][:-1]}
    with pytest.raises(ValueError, match="parity"):
        solver_prediction(mismatch, {}, {}, [], channels, board=board)
    placeholder = tmp_path / "placeholder.kicad_pcb"
    placeholder.write_text(board.read_text().replace(design["components"][0]["footprint"], "SCHEMATIC-REVIEW-ONLY:R1", 1))
    with pytest.raises(ValueError, match="placeholder"):
        solver_prediction(design, {}, {}, [], channels, board=placeholder)
    root = sexpdata.loads(board.read_text())
    root = [item for item in root if not (
        isinstance(item, list) and item and str(item[0]) in ("segment", "via", "arc")
    )]
    unrouted = tmp_path / "unrouted.kicad_pcb"
    unrouted.write_text(sexpdata.dumps(root))
    with pytest.raises(ValueError, match="routed"):
        solver_prediction(design, {}, {}, [], channels, board=unrouted)
