"""Exercise the importer against boards saved by the native KiCad worker."""

import os
import shutil
from copy import deepcopy

import pytest
import sexpdata

from tracecad import artwork, board_import
from tracecad.board_edits import _propose
from tracecad.engine import generate_route_candidate
from tracecad.jobs import Jobs
from tracecad.store import Store
from tracecad.worker import run_job


@pytest.fixture
def native_board(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD_CLI", os.environ.get("KICAD_CLI") or shutil.which("kicad-cli"))
    library = tmp_path / "Test.pretty"
    library.mkdir()
    (library / "Point.kicad_mod").write_text(
        '(footprint "Point" (layer "F.Cu") (property "Reference" "P") (property "Value" "Pin") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))')
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    store = Store(tmp_path)
    point = {"ref": "J1", "value": "Pin", "footprint": "Test:Point", "x": 5, "y": 5, "pins": {"1": "SIGNAL"}}
    head = store.save({"name": "sensor", "width": 30, "height": 20, "layers": 4, "autoroute": True,
                       "components": [point, dict(point, ref="J2", x=15)]}, None)
    source = store.source("sensor", head["revision"])
    output = tmp_path / "base"
    result = run_job(source, output, "checks")
    assert (output / "board.kicad_pcb").is_file(), result
    return head["design"], source, output / "board.kicad_pcb", tmp_path


@pytest.mark.kicad(path_fallback=True)
def test_native_saved_placement_and_copper_round_trip(native_board):
    design, source, base_path, tmp_path = native_board
    base = board_import.parse(base_path.read_text())
    edited = deepcopy(base)
    for item in edited:
        if isinstance(item, list) and str(item[0]) in {"footprint", "segment"}:
            for prop in item:
                if isinstance(prop, list) and str(prop[0]) in {"at", "start", "end"} and prop[1] > 14:
                    prop[1] += 2
    edited_source = tmp_path / "edited-source"
    shutil.copytree(source, edited_source)
    (edited_source / "board.kicad_pcb").write_text(sexpdata.dumps(edited))
    output = tmp_path / "edited"
    result = run_job(edited_source, output, "checks")
    assert (output / "board.kicad_pcb").is_file(), result
    saved = board_import.parse((output / "board.kicad_pcb").read_text())
    routing = board_import.import_board(design, base, saved)
    assert design["components"][1]["x"] == 17
    assert routing["segments"]
    generated = tmp_path / "generated"
    generated.mkdir()
    assert not [f for f in generate_route_candidate(design, routing, generated) if f["severity"] == "error"]
    board_import.verify(design, board_import.parse((generated / "board.kicad_pcb").read_text()), routing)
    store = Store(tmp_path)
    project = store.inspect("sensor")
    jobs = Jobs(store)
    jobs.submit("sensor", project["revision"], "checks")
    assert jobs.run_once()
    assert jobs.filled_board("sensor", project["revision"]) is not None
    candidate = _propose(store, jobs, project, board=sexpdata.dumps(saved), routing=None, nets=None,
                         area=None, artwork=None, housing=None)
    assert candidate["changes"]["moved"] == ["J2"]
    assert candidate["changes"]["nets"] == ["SIGNAL"]


@pytest.mark.kicad(path_fallback=True)
def test_native_named_net_and_changed_uuids_are_accepted(native_board):
    design, _, base_path, _ = native_board
    base = board_import.parse(base_path.read_text())
    edited = deepcopy(base)

    def normalize(node):
        if isinstance(node, list):
            if node and str(node[0]) == "uuid":
                node[1] = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
            for item in node:
                normalize(item)

    normalize(edited)
    for item in edited:
        if isinstance(item, list) and item and str(item[0]) == "segment":
            next(prop for prop in item if isinstance(prop, list) and str(prop[0]) == "net")[1:] = ["SIGNAL"]
    assert board_import.import_board(design, base, edited)["segments"]


@pytest.mark.kicad(path_fallback=True)
def test_native_saved_via_round_trips_and_rejects_unsupported_drill(native_board):
    design, source, base_path, tmp_path = native_board
    base = board_import.parse(base_path.read_text())
    edited = deepcopy(base)
    edited.append(sexpdata.loads('(via (at 10 5) (size 0.6) (drill 0.3) '
                                 '(layers "F.Cu" "B.Cu") (net "SIGNAL"))'))
    edited_source = tmp_path / "via-source"
    shutil.copytree(source, edited_source)
    (edited_source / "board.kicad_pcb").write_text(sexpdata.dumps(edited))
    output = tmp_path / "via-output"
    result = run_job(edited_source, output, "checks")
    assert (output / "board.kicad_pcb").is_file(), result
    saved = board_import.parse((output / "board.kicad_pcb").read_text())
    routing = board_import.import_board(deepcopy(design), base, saved)
    assert routing["vias"] == [["SIGNAL", 10, 5]]
    generated = tmp_path / "generated-via"
    generated.mkdir()
    assert not [f for f in generate_route_candidate(design, routing, generated) if f["severity"] == "error"]
    board_import.verify(design, board_import.parse((generated / "board.kicad_pcb").read_text()), routing)
    via = next(item for item in saved if isinstance(item, list) and item and str(item[0]) == "via")
    via.append(sexpdata.loads("(remove_unused_layers yes)"))
    with pytest.raises(ValueError):
        board_import.import_board(deepcopy(design), base, saved)
    via.pop()
    drill = next(item for item in via if isinstance(item, list) and str(item[0]) == "drill")
    drill[1] = 0.4
    with pytest.raises(ValueError):
        board_import.import_board(deepcopy(design), base, saved)


@pytest.mark.kicad(path_fallback=True)
@pytest.mark.parametrize("tag,field,value", [
    ("pad", "size", [2, 1]),
    ("segment", "width", [0.25]),
])
def test_native_saved_unsupported_edits_are_rejected(native_board, tag, field, value):
    design, _, base_path, _ = native_board
    base = board_import.parse(base_path.read_text())
    edited = deepcopy(base)

    def nodes(node, name):
        if isinstance(node, list):
            if node and str(node[0]) == name:
                yield node
            for child in node:
                yield from nodes(child, name)

    node = next(nodes(edited, tag))
    next(nodes(node, field))[1:] = value
    with pytest.raises(ValueError):
        board_import.import_board(design, base, edited)


def test_geometry_rejects_changed_pad_even_when_artwork_is_edited():
    base = board_import.parse('''(kicad_pcb (layers (0 "F.Cu" signal))
      (footprint "Lib:Part" (at 1 2) (property "Reference" "J1")
        (fp_line (start 0 0) (end 1 0) (layer "F.SilkS"))
        (pad "1" thru_hole circle (at 0 0) (size 1 1) (drill 0.5)
          (layers "*.Cu" "*.Mask") (net 1 "N"))))''')
    candidate = deepcopy(base)
    footprint = next(item for item in candidate if isinstance(item, list) and str(item[0]) == "footprint")
    footprint[1] = "TraceArtwork:adjusted"
    line = next(item for item in footprint if isinstance(item, list) and str(item[0]) == "fp_line")
    next(item for item in line if isinstance(item, list) and str(item[0]) == "end")[1] = 2
    with pytest.raises(ValueError):
        board_import.verify_geometry(base, candidate, {"J1"})
    expected = deepcopy(base)
    expected_line = next(item for item in expected[2] if isinstance(item, list) and str(item[0]) == "fp_line")
    next(item for item in expected_line if isinstance(item, list) and str(item[0]) == "end")[1] = 2
    board_import.verify_geometry(expected, candidate, {"J1"})
    pad = next(item for item in footprint if isinstance(item, list) and str(item[0]) == "pad")
    next(item for item in pad if isinstance(item, list) and str(item[0]) == "drill")[1] = 0.8
    with pytest.raises(ValueError):
        board_import.verify_geometry(expected, candidate, {"J1"})


@pytest.mark.parametrize("change", [
    '(pad "2" smd rect (at 0 0) (size 1 1) (layers "F.Cu"))',
    '(mystery 42)',
    '(zone (net 1) (polygon (pts (xy 0 0) (xy 1 0) (xy 0 1))))',
])
def test_geometry_rejects_new_footprint_nodes(change):
    base = board_import.parse('(kicad_pcb (footprint "Lib:P" (at 0 0) (property "Reference" "J1")))')
    candidate = deepcopy(base)
    candidate[1].append(sexpdata.loads(change))
    with pytest.raises(ValueError):
        board_import.verify_geometry(base, candidate, {"J1"})


def test_geometry_allows_placement_and_copper_but_rejects_stackup_changes():
    base = board_import.parse('''(kicad_pcb (layers (0 "F.Cu" signal))
      (footprint "Lib:P" (at 1 2) (property "Reference" "J1")
        (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))
      (segment (start 0 0) (end 1 1)))''')
    candidate = deepcopy(base)
    footprint = candidate[2]
    next(item for item in footprint if isinstance(item, list) and str(item[0]) == "at")[1:] = [3, 4]
    candidate.append(sexpdata.loads('(via (at 1 1))'))
    board_import.verify_geometry(base, candidate, set())
    candidate[1][1][1] = "B.Cu"
    with pytest.raises(ValueError):
        board_import.verify_geometry(base, candidate, set())


@pytest.mark.kicad(path_fallback=True)
def test_native_geometry_regeneration(native_board):
    design, source, _, tmp_path = native_board
    base = board_import.parse((source / "board.kicad_pcb").read_text())
    generated = tmp_path / "geometry"
    generated.mkdir()
    routing = board_import.copper(base)
    assert not [f for f in generate_route_candidate(design, routing, generated) if f["severity"] == "error"]
    candidate = board_import.parse((generated / "board.kicad_pcb").read_text())
    board_import.verify_geometry(base, candidate, set())


def test_saved_native_geometry_with_combined_placement_and_artwork(tmp_path, monkeypatch):
    library = tmp_path / "Test.pretty"
    library.mkdir()
    (library / "Point.kicad_mod").write_text(
        '(footprint "Point" (layer "F.Cu") (property "Reference" "P") (property "Value" "Pin") '
        '(fp_line (start 0 1) (end 1 1) (stroke (width 0.1) (type default)) (layer "F.SilkS")) '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))')
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    store = Store(tmp_path)
    head = store.save({"name": "geometry", "width": 30, "height": 20, "layers": 4,
                       "components": [{"ref": "J1", "value": "Pin", "footprint": "Test:Point",
                                       "x": 5, "y": 5, "pins": {"1": "SIGNAL"}}]}, None)
    design = deepcopy(head["design"])
    base = board_import.parse((store.source("geometry", head["revision"]) / "board.kicad_pcb").read_text())
    mark = artwork.inspect_artwork(design, "J1")
    design["artwork"] = [{"ref": "J1", "source": mark["source"], "mark": mark["marks"][0]["mark"],
                          "end": [2, 1]}]
    design["components"][0].update(x=8, rotation=90)
    generated = tmp_path / "combined"
    generated.mkdir()
    assert not [f for f in generate_route_candidate(design, {"segments": [], "vias": []}, generated)
                if f["severity"] == "error"]
    candidate = board_import.parse((generated / "board.kicad_pcb").read_text())
    expected = deepcopy(base)
    footprint = next(item for item in expected if isinstance(item, list) and str(item[0]) == "footprint")
    line = next(item for item in footprint if isinstance(item, list) and str(item[0]) == "fp_line")
    next(item for item in line if isinstance(item, list) and str(item[0]) == "end")[1:3] = [2, 1]
    board_import.verify_geometry(expected, candidate, {"J1"})
