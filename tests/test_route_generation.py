import json

import pytest

from tracecad.engine import generate, generate_route_candidate


def candidate_design(tmp_path, monkeypatch):
    library = tmp_path / "library" / "X.pretty"
    library.mkdir(parents=True)
    (library / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(library.parent))
    return {
        "name": "candidate", "width": 30, "height": 30, "layers": 4,
        "autoroute": True,
        "components": [
            {"ref": "R1", "value": "R", "footprint": "X:Y", "x": 5, "y": 5, "pins": {"1": "N"}},
            {"ref": "R2", "value": "R", "footprint": "X:Y", "x": 15, "y": 5, "pins": {"1": "N"}},
            {"ref": "R3", "value": "R", "footprint": "X:Y", "x": 20, "y": 5, "pins": {"1": "N"}},
        ],
    }


def test_candidate_retains_copper_and_regenerates(tmp_path, monkeypatch):
    design = candidate_design(tmp_path, monkeypatch)
    added = design["components"].pop()
    routing = {"segments": [["N", 5, 5, 8, 5, "F.Cu"], ["N", 8, 5, 12, 5, "B.Cu"],
                            ["N", 12, 5, 15, 5, "F.Cu"]],
               "vias": [["N", 8, 5], ["N", 12, 5]]}
    initial = tmp_path / "initial"
    initial.mkdir()
    assert not [f for f in generate_route_candidate(design, routing, initial) if f["severity"] == "error"]
    initial_routing = json.loads((initial / "design.json").read_text())["routing"]
    design["components"].append(added)
    routing["segments"].append(["N", 15, 5, 20, 5, "F.Cu"])
    dest = tmp_path / "candidate"
    dest.mkdir()
    stale = {**routing, "fingerprint": initial_routing["fingerprint"]}
    assert any(f["severity"] == "error" for f in generate_route_candidate(design, stale, dest))
    findings = generate_route_candidate(design, routing, dest)
    assert not [f for f in findings if f["severity"] == "error"]
    saved = json.loads((dest / "design.json").read_text())
    assert len(saved["routing"]["fingerprint"]) == 64
    assert saved["routing"]["segments"] == routing["segments"]
    assert saved["routing"]["vias"] == routing["vias"]
    board = (dest / "board.kicad_pcb").read_text()
    assert board.count("(segment ") == 4
    assert board.count("(via ") == 2
    regen = tmp_path / "regen"
    regen.mkdir()
    assert not [f for f in generate(saved, regen) if f["severity"] == "error"]
    assert (regen / "board.kicad_pcb").read_text() == board
    assert not [f for f in generate_route_candidate(design, saved["routing"], regen) if f["severity"] == "error"]


def test_candidate_rejects_stale_fingerprint_and_invalid_copper(tmp_path, monkeypatch):
    design = candidate_design(tmp_path, monkeypatch)
    dest = tmp_path / "candidate"
    dest.mkdir()
    routing = {"fingerprint": "0" * 64, "segments": [], "vias": []}
    assert any(f["severity"] == "error" for f in generate_route_candidate(design, routing, dest))
    routing = {"segments": [["UNKNOWN", 5, 5, 10, 5, "F.Cu"]], "vias": []}
    assert any(f["severity"] == "error" for f in generate_route_candidate(design, routing, dest))


@pytest.mark.parametrize("routing", [
    {"segments": [["N", 5, 5, 5, 5, "F.Cu"]], "vias": []},
    {"segments": [["N", 5, 5, 10, 5, "In1.Cu"]], "vias": []},
    {"segments": [["N", -1, 5, 10, 5, "F.Cu"]], "vias": []},
    {"segments": [], "vias": []},
    {"segments": [], "vias": [], "extra": "unsupported"},
])
def test_candidate_rejects_invalid_or_unsupported_routing(tmp_path, monkeypatch, routing):
    design = candidate_design(tmp_path, monkeypatch)
    dest = tmp_path / "candidate"
    dest.mkdir()
    assert any(f["severity"] == "error" for f in generate_route_candidate(design, routing, dest))


def test_candidate_reports_skipped_copper_for_missing_footprint(tmp_path, monkeypatch):
    design = candidate_design(tmp_path, monkeypatch)
    design["components"][0]["footprint"] = "X:Missing"
    dest = tmp_path / "candidate"
    dest.mkdir()
    findings = generate_route_candidate(
        design, {"segments": [["N", 5, 5, 20, 5, "F.Cu"]], "vias": []}, dest
    )
    assert any(f["severity"] == "error" for f in findings)
