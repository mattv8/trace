import json
import shutil

import pytest
import sexpdata

from tracecad.engine import Design, generate
from tracecad.kicad_libraries import prepare_libraries
from tracecad.pcb import write_board
from tracecad.placement import propose
from tracecad.worker import run_job


def design():
    return {
        "name": "project-footprint", "width": 20, "height": 20, "layers": 2,
        "components": [{"ref": "R1", "value": "test", "footprint": "Project:part",
                        "x": 5, "y": 5, "pins": {"1": "N"}}],
        "project_footprints": {
            "part": {"source": "Datasheet page 1",
                     "courtyard": {"x": -2, "y": -2, "width": 4, "height": 4},
                     "outline": {"x": -1, "y": -1, "width": 2, "height": 2},
                     "pads": [{"number": "1", "x": 0, "y": 0, "width": 1,
                               "height": 1, "shape": "rect"}]},
        },
    }


def test_design_roundtrip_and_placement():
    data = design()
    assert Design.model_validate(data).model_dump(exclude_none=True)["project_footprints"] == data["project_footprints"]
    assert propose(data, [])["unplaced"] == []


def test_board_uses_project_geometry(tmp_path):
    data = design()
    result = write_board(data, tmp_path / "board.kicad_pcb")
    assert not any(f["code"] == "footprint_unavailable" for f in result.findings)
    board = sexpdata.loads((tmp_path / "board.kicad_pcb").read_text())
    assert any(isinstance(node, list) and str(node[0]) == "footprint"
               and node[1] == "Project:part" for node in board)


def test_missing_project_never_loads_library(tmp_path, monkeypatch):
    library = tmp_path / "Project.pretty"
    library.mkdir()
    (library / "part.kicad_mod").write_text('(footprint "part" (layer "F.Cu") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))')
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    data = design()
    data.pop("project_footprints")
    result = write_board(data, tmp_path / "board.kicad_pcb")
    assert any(f["code"] == "footprint_unavailable" for f in result.findings)


def test_project_footprint_routes(tmp_path):
    data = design()
    data["autoroute"] = True
    data["components"].append({**data["components"][0], "ref": "R2", "x": 12})
    result = write_board(data, tmp_path / "board.kicad_pcb")
    assert not any(f["code"] in {"footprint_unavailable", "route_blocked"} for f in result.findings)
    assert "(segment " in (tmp_path / "board.kicad_pcb").read_text()


def _items(node, tag):
    return [part for part in node if isinstance(part, list) and str(part[0]) == tag]


def test_worker_library_uses_revision_geometry(tmp_path):
    data = design()
    generate(data, tmp_path)
    prepare_libraries(tmp_path)
    assert '(name "Project")' in (tmp_path / "fp-lib-table").read_text()
    library = sexpdata.loads((tmp_path / "Project.pretty/part.kicad_mod").read_text())
    board = sexpdata.loads((tmp_path / "board.kicad_pcb").read_text())
    placed, = _items(board, "footprint")
    assert library[1] == "part"
    assert placed[1] == "Project:part"
    assert _items(library, "version") == _items(board, "version")
    assert json.loads((tmp_path / "design.json").read_text())["project_footprints"] == data["project_footprints"]

    for tag in ("fp_rect", "pad"):
        placed_geometry = [
            [item for item in part if not isinstance(item, list) or str(item[0]) not in {"uuid", "net"}]
            for part in _items(placed, tag)
        ]
        assert placed_geometry == _items(library, tag)


@pytest.mark.skipif(not shutil.which("kicad-cli"), reason="KiCad CLI unavailable")
@pytest.mark.kicad
@pytest.mark.parametrize(("rotation", "drill"), [(0, None), (90, 0.4)], ids=["smd", "rotated-through-hole"])
def test_native_checks_accept_project_footprint(tmp_path, rotation, drill):
    source, output = tmp_path / "source", tmp_path / "output"
    source.mkdir()
    data = design()
    data["components"][0]["rotation"] = rotation
    pad = data["project_footprints"]["part"]["pads"][0]
    pad.update(x=0.5, y=-0.25, width=1.5, height=0.75)
    if drill is not None:
        pad["drill"] = drill
    findings = generate(data, source)
    result = run_job(source, output, "checks", findings)
    assert not any(f["code"] in {"kicad_command_failed", "job_failed", "footprint_unavailable", "parity_unavailable"}
                   for f in result["findings"]), result
    report = json.loads((output / "parity.json").read_text())
    assert report["violations"] == report["unconnected_items"] == report["schematic_parity"] == []


@pytest.mark.skipif(not shutil.which("kicad-cli"), reason="KiCad CLI unavailable")
@pytest.mark.kicad
def test_native_checks_report_project_footprint_geometry_drift(tmp_path):
    source, output = tmp_path / "source", tmp_path / "output"
    source.mkdir()
    data = design()
    findings = generate(data, source)
    # Change only the worker's library input; leave the generated board intact.
    design_path = source / "design.json"
    revision = json.loads(design_path.read_text())
    revision["project_footprints"]["part"]["pads"][0]["width"] = 1.5
    design_path.write_text(json.dumps(revision))

    result = run_job(source, output, "checks", findings)
    report = json.loads((output / "parity.json").read_text())
    assert [violation["type"] for violation in report["violations"]] == ["lib_footprint_mismatch"]
    assert any(f["code"] == "lib_footprint_mismatch" for f in result["findings"]), result
