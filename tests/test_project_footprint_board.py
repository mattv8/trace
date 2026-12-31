import hashlib
import json
import shutil
from copy import deepcopy

import pytest
import sexpdata

from tracecad.assembly_checks import assembly_findings
from tracecad.engine import Design, generate
from tracecad.kicad_libraries import prepare_libraries
from tracecad.pcb import write_board
from tracecad.placement import propose
from tracecad.project_footprints import footprint_node
from tracecad.store import Store, _reopen_reviews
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


def legacy_node(identifier, definition):
    """The footprint as boards stored before v0.77 embed it."""
    return footprint_node(identifier, definition, fab_artwork=False)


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


def test_sot666_pad_spacing_on_generated_board(tmp_path):
    from tracecad.pad_spacing import pad_spacing_findings

    data = design()
    data["fabrication"] = {"profile": "pcbway", "pcbway": {
        "process": "standard", "outer_copper_oz": 1, "solder_mask_color": "black"}}
    data["components"][0].update(rotation=90, pins={str(i): f"N{i}" for i in range(1, 7)})
    data["project_footprints"]["part"]["pads"] = [
        {"number": str(i + 1), "x": -0.8 if i < 3 else 0.8, "y": (i % 3 - 1) * 0.5,
         "width": 0.99, "height": 0.30, "shape": "roundrect", "roundrect_rratio": 0.25}
        for i in range(6)
    ]
    path = tmp_path / "board.kicad_pcb"
    write_board(data, path)
    finding = pad_spacing_findings(data, path)[0]
    assert finding["ref"] == "R1"
    assert len(finding["pad_spacing"]["pairs"]) == 4
    assert {pair["gap_mm"] for pair in finding["pad_spacing"]["pairs"]} == {0.2}


def test_roundrect_rotated_placement_roundtrip(tmp_path):
    from tracecad import board_import

    data = design()
    data["layers"] = 4
    data["project_footprints"]["part"]["pads"][0].update(
        shape="roundrect", roundrect_rratio=0.25, angle=30, solder_mask_margin=0.05, paste=False
    )
    first = tmp_path / "first.kicad_pcb"
    second = tmp_path / "second.kicad_pcb"
    write_board(data, first)
    changed = deepcopy(data)
    changed["components"][0]["rotation"] = 90
    write_board(changed, second)
    base = sexpdata.loads(first.read_text())
    edited = sexpdata.loads(second.read_text())
    board_import.import_board(data, base, edited)
    assert data["components"][0]["rotation"] == 90
    board_import.verify_geometry(base, edited, set())


def test_sot666_rotated_pad_clearance_and_board_roundtrip(tmp_path):
    from math import sqrt

    from shapely import affinity
    from shapely.geometry import LineString, box

    from tracecad import board_import, pcb, routed

    data = design()
    data["layers"] = 4
    component = data["components"][0]
    component["rotation"] = 90
    component["pins"] = {str(i): f"N{i}" for i in range(1, 7)}
    definition = data["project_footprints"]["part"]
    definition["pads"] = [
        {"number": str(i + 1), "x": -0.8 if i < 3 else 0.8, "y": (i % 3 - 1) * 0.5,
         "width": 0.99, "height": 0.30, "shape": "roundrect", "roundrect_rratio": 0.25,
         **({"angle": 45} if i == 0 else {})}
        for i in range(6)
    ]
    before = tmp_path / "before.kicad_pcb"
    after = tmp_path / "after.kicad_pcb"
    write_board(data, before)
    changed = deepcopy(data)
    changed["components"][0]["rotation"] = 180
    write_board(changed, after)
    base = sexpdata.loads(before.read_text())
    edited = sexpdata.loads(after.read_text())
    board_import.import_board(data, base, edited)
    board_import.verify_geometry(base, edited, set())
    assert data["components"][0]["rotation"] == 180

    component["rotation"] = 90
    pad = pcb.place_part(component, {"part": definition}).pads[0]
    offset = 0.28 / sqrt(2)
    segment = LineString([(0.495 + offset, 0.15 + offset), (0.5 + offset, 0.155 + offset)])
    segment = affinity.rotate(segment, 45, origin=(0, 0))
    segment = affinity.translate(segment, *pad["center"])
    points = list(segment.coords)
    route = {"segments": [["A", *points[0], *points[1], "F.Cu", 0.2]], "vias": []}
    other = {"net": "A", "shape": box(15, 15, 16, 16), "front": True, "through": False}
    assert not routed.validate(route, [pad, other], [], 20, 20)[2]
    sharp = box(-0.495, -0.15, 0.495, 0.15)
    sharp = affinity.translate(affinity.rotate(sharp, 45, origin=(0, 0)), *pad["center"])
    assert routed.validate(route, [{**pad, "shape": sharp}, other], [], 20, 20)[2]


@pytest.mark.skipif(not shutil.which("kicad-cli"), reason="KiCad CLI unavailable")
@pytest.mark.kicad
@pytest.mark.parametrize("mask_margin", [None, 0.05], ids=["default", "footprint-mask-margin"])
def test_sot666_native_kicad_parity(tmp_path, mask_margin):
    source, output = tmp_path / "source", tmp_path / "output"
    source.mkdir()
    data = design()
    data["components"][0].update(rotation=90, pins={str(i): f"N{i}" for i in range(1, 7)})
    if mask_margin is not None:
        data["project_footprints"]["part"]["solder_mask_margin"] = mask_margin
    data["project_footprints"]["part"]["pads"] = [
        {"number": str(i + 1), "x": -0.8 if i < 3 else 0.8, "y": (i % 3 - 1) * 0.5,
         "width": 0.99, "height": 0.30, "shape": "roundrect", "roundrect_rratio": 0.25,
         **({"angle": 45} if i == 0 else {})}
        for i in range(6)
    ]
    findings = generate(data, source)
    result = run_job(source, output, "checks", findings)
    assert not any(f["code"] in {"kicad_command_failed", "job_failed", "footprint_unavailable", "parity_unavailable"}
                   for f in result["findings"]), result
    report = json.loads((output / "parity.json").read_text())
    assert report["schematic_parity"] == []


def test_project_footprint_artwork_uses_revision_geometry(tmp_path, monkeypatch):
    from tracecad import pcb
    from tracecad.artwork import inspect_artwork
    from tracecad.schematic import generate_schematic

    build_node = pcb.footprint_node

    def with_silkscreen(identifier, definition):
        node = build_node(identifier, definition)
        node.append(sexpdata.loads('(fp_text user "mark" (at 0 1) (layer "F.SilkS"))'))
        return node

    monkeypatch.setattr(pcb, "footprint_node", with_silkscreen)
    data = design()
    inspected = inspect_artwork(data, "R1")
    data["artwork"] = [{"ref": "R1", "source": inspected["source"],
                        "mark": inspected["marks"][0]["mark"], "at": [1, 1]}]
    generate_schematic(data, tmp_path / "board.kicad_sch")
    write_board(data, tmp_path / "board.kicad_pcb")
    (tmp_path / "design.json").write_text(json.dumps(data))
    prepare_libraries(tmp_path)
    board = sexpdata.loads((tmp_path / "board.kicad_pcb").read_text())
    footprint = next(node for node in board if isinstance(node, list) and str(node[0]) == "footprint")
    identifier = footprint[1]
    assert identifier.startswith("TraceArtwork:")
    assert identifier in (tmp_path / "board.kicad_sch").read_text()
    derived = tmp_path / "TraceArtwork.pretty" / f'{identifier.split(":")[1]}.kicad_mod'
    assert "(version 20240108)" in derived.read_text()
    assert (tmp_path / "Project.pretty" / "part.kicad_mod").is_file()


def test_silkscreen_edits_on_a_stored_board_keep_its_fab_artwork(tmp_path, monkeypatch):
    from tracecad import kicad_libraries, pcb
    from tracecad.artwork import inspect_artwork

    def with_silkscreen(identifier, definition, *, fab_artwork=False):
        node = footprint_node(identifier, definition, fab_artwork=fab_artwork)
        node.append(sexpdata.loads('(fp_text user "mark" (at 0 1) (layer "F.SilkS"))'))
        return node

    data = design()
    with monkeypatch.context() as stored:
        stored.setattr(pcb, "footprint_node", with_silkscreen)
        inspected = inspect_artwork(data, "R1")
        data["artwork"] = [{"ref": "R1", "source": inspected["source"],
                            "mark": inspected["marks"][0]["mark"], "at": [1, 1]}]
        generate(data, tmp_path)
    monkeypatch.setattr(kicad_libraries, "footprint_node", with_silkscreen)
    prepare_libraries(tmp_path)
    placed, = _items(sexpdata.loads((tmp_path / "board.kicad_pcb").read_text()), "footprint")
    derived = tmp_path / "TraceArtwork.pretty" / f'{placed[1].split(":")[1]}.kicad_mod'
    assert "fp_circle" not in derived.read_text()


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


def test_retired_footprint_review_remains_in_history_and_reuse_requires_review(tmp_path):
    from tracecad.engineering import validate

    data = design()
    data["evidence"] = [{"id": "footprint-part", "category": "decision", "text": "Reviewed",
                         "source": "Drawing", "status": "resolved"}]
    store = Store(tmp_path)
    original = store.save(data, None)
    replacement = deepcopy(original["design"])
    replacement["components"][0]["footprint"] = "Resistor_SMD:R_0603_1608Metric"
    retired = store.save(replacement, original["revision"])
    assert not any(e["id"] == "footprint-part" for e in retired["design"]["evidence"])
    history = json.loads((store.source(original["name"], original["revision"]) / "design.json").read_text())
    assert history["evidence"] == original["design"]["evidence"]

    reused = deepcopy(retired["design"])
    reused["components"][0]["footprint"] = "Project:part"
    again = store.save(reused, retired["revision"])
    assert any("footprint-part" in str(finding) for finding in validate(again["design"]))
    reused["evidence"] = deepcopy(original["design"]["evidence"])
    reopened = _reopen_reviews(reused, store.source(retired["name"], retired["revision"]))
    assert reopened["evidence"][0]["status"] == "open"


@pytest.mark.parametrize("case", ["still-used", "changed", "rule", "prior-rule", "failed", "non-decision", "unrelated"])
def test_retirement_preserves_independent_records(tmp_path, case):
    data = design()
    data["evidence"] = [{"id": "footprint-part", "category": "decision", "text": "Reviewed",
                         "source": "Drawing", "status": "resolved"}]
    if case == "failed":
        data["evidence"][0]["category"] = "measurement"
        data["evidence"][0]["result"] = "fail"
    if case == "non-decision":
        data["evidence"][0]["category"] = "datasheet"
    if case == "unrelated":
        data["evidence"][0]["id"] = "footprint-other"
    if case == "prior-rule":
        data["rules"] = {"evidence": [{"id": "footprint-part", "about": "Independent", "categories": ["decision"]}]}
    store = Store(tmp_path)
    original = store.save(data, None)
    current = deepcopy(original["design"])
    current["components"][0]["footprint"] = "Resistor_SMD:R_0603_1608Metric"
    if case == "still-used":
        current["components"].append({**current["components"][0], "ref": "R2", "footprint": "Project:part"})
    if case == "changed":
        current["evidence"][0]["text"] = "Changed"
    if case == "rule":
        current["rules"] = {"evidence": [{"id": "footprint-part", "about": "Independent", "categories": ["decision"]}]}
    if case == "prior-rule":
        del current["rules"]
    reopened = _reopen_reviews(current, store.source(original["name"], original["revision"]))
    assert len(reopened["evidence"]) == 1


def test_checked_route_retirement_preserves_native_files_and_rejects_mismatch(tmp_path, monkeypatch):
    from tracecad.engine import generate_route_candidate
    from tracecad.store import SOURCE_FILES, RevisionConflict

    library = tmp_path / "library" / "Test.pretty"
    library.mkdir(parents=True)
    (library / "Part.kicad_mod").write_text(
        '(footprint "Part" (layer "F.Cu") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(library.parent))
    data = design()
    data["evidence"] = [{"id": "footprint-part", "category": "decision", "text": "Reviewed",
                         "source": "Drawing", "status": "resolved"}]
    store = Store(tmp_path / "store")
    original = store.save(data, None)
    candidate = deepcopy(original["design"])
    candidate["components"][0]["footprint"] = "Test:Part"
    candidate["layers"] = 4
    candidate["autoroute"] = True
    directory = tmp_path / "checked"
    directory.mkdir()
    findings = generate_route_candidate(candidate, {"segments": [["N", 5, 5, 6, 5, "F.Cu"]], "vias": []}, directory)
    assert not [finding for finding in findings if finding["severity"] == "error"]
    checked = json.loads((directory / "design.json").read_text())
    digests = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in SOURCE_FILES}
    bad = {**digests, "board.kicad_pcb": "0" * 64}
    with pytest.raises(RevisionConflict):
        store.save(checked, original["revision"], checked_route=bad)
    saved = store.save(checked, original["revision"], checked_route=digests)
    assert not saved["design"]["evidence"]
    assert saved["design"]["routing"]["fingerprint"] == checked["routing"]["fingerprint"]
    for name in SOURCE_FILES:
        if name != "design.json":
            assert hashlib.sha256((store.source(saved["name"], saved["revision"]) / name).read_bytes()).hexdigest() == digests[name]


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


@pytest.mark.parametrize("stored", [True, False], ids=["before-v0.77", "current"])
def test_worker_library_follows_the_fab_artwork_of_the_stored_board(tmp_path, monkeypatch, stored):
    if stored:
        monkeypatch.setattr("tracecad.pcb.footprint_node", legacy_node)
    data = design()
    generate(data, tmp_path)
    prepare_libraries(tmp_path)
    library = sexpdata.loads((tmp_path / "Project.pretty/part.kicad_mod").read_text())
    expected = footprint_node("part", data["project_footprints"]["part"], fab_artwork=not stored)
    for tag in ("property", "fp_circle", "fp_rect", "pad"):
        assert _items(library, tag) == _items(expected, tag)


@pytest.mark.skipif(not shutil.which("kicad-cli"), reason="KiCad CLI unavailable")
@pytest.mark.kicad
@pytest.mark.parametrize("rotation", [0, 90])
@pytest.mark.parametrize("drifted", [False, True], ids=["same-pads", "changed-pads"])
def test_native_checks_accept_a_board_stored_before_fab_artwork(tmp_path, monkeypatch, rotation, drifted):
    source, output = tmp_path / "source", tmp_path / "output"
    source.mkdir()
    data = design()
    data["components"][0]["rotation"] = rotation
    monkeypatch.setattr("tracecad.pcb.footprint_node", legacy_node)
    findings = generate(data, source)
    if drifted:
        design_path = source / "design.json"
        revision = json.loads(design_path.read_text())
        revision["project_footprints"]["part"]["pads"][0]["width"] = 1.5
        design_path.write_text(json.dumps(revision))
    run_job(source, output, "checks" if drifted else "manufacturing", findings)
    report = json.loads((output / "parity.json").read_text())
    assert [violation["type"] for violation in report["violations"]] == (["lib_footprint_mismatch"] if drifted else [])
    if not drifted:
        assert (output / "position.csv").is_file()
        assert assembly_findings(data, output / "board.kicad_pcb", output) == []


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
