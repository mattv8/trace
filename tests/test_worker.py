import csv
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile

import pytest

from tracecad.worker import _crop_schematic, _ground_plane_findings, _Job, run_job


@pytest.mark.parametrize(("wires", "style", "path", "missing"), [
    ('(wire (pts (xy 1 2) (xy 3 4)))', 'stroke:#009600;stroke-width:0.1524', 'M 1 2 L 3 4', 0),
    ('(wire (pts (xy 1 2) (xy 3 4)))', 'stroke:none;stroke-width:0.1524', 'M 1 2 L 3 4', 1),
    ('(wire (pts (xy 1 2) (xy 3 4)))', 'stroke:#009600;stroke-width:0', 'M 1 2 L 3 4', 1),
    ('(wire (pts (xy 1 2) (xy 3 4)))', 'stroke:#009600;stroke-width:1', 'M 1 2 L 4 4', 1),
    ('(wire (pts (xy 1 2) (xy 3 4)))', 'stroke:#009600;stroke-width:1', 'M 3 4 L 1 2', 0),
    ('', 'stroke:none;stroke-width:0', 'M 1 2 L 3 4', 0),
])
def test_schematic_wire_render_check(tmp_path, wires, style, path, missing):
    from tracecad.worker import _schematic_wire_counts

    schematic, svg = tmp_path / "board.kicad_sch", tmp_path / "schematic.svg"
    schematic.write_text(f'(kicad_sch {wires})')
    svg.write_text(f'<svg><g style="{style}"><g><path d="{path}"/></g></g></svg>')
    total, drawn = _schematic_wire_counts(schematic, svg)
    assert total == bool(wires)
    assert total - drawn == missing


def test_preview_rejects_invisible_schematic_wires(project, tmp_path, fake_cli):
    (project / "board.kicad_sch").write_text('(kicad_sch (wire (pts (xy 1 2) (xy 3 4))))')
    fake_cli.write_text(fake_cli.read_text().replace(
        "'<svg/>'", "'<svg><g style=\"stroke:none;stroke-width:0\"><path d=\"M 1 2 L 3 4\"/></g></svg>'",
    ))
    result = run_job(project, tmp_path / "out", "preview")
    assert result["status"] == "failed"
    assert any(f["code"] == "schematic_render" and f["severity"] == "error" for f in result["findings"])


@pytest.mark.parametrize(("outer", "path_attrs", "expected"), [
    ('opacity="0"', '', 0),
    ('', 'stroke="none"', 0),
    ('', 'stroke="#ff0000"', 0),
    ('', 'stroke-width="0.1524mm"', 0),
    ('', 'style="stroke-width:0.1524mm"', 1),
    ('', 'style="stroke-width:0.1524px"', 1),
    ('style="display:none"', '', 0),
    ('visibility="hidden"', '', 0),
    ('stroke-opacity="0"', '', 0),
    ('', 'stroke="none" style="stroke:#009600"', 0),
])
def test_schematic_wire_effective_visibility(tmp_path, outer, path_attrs, expected):
    from tracecad.worker import _schematic_wire_counts

    schematic, svg = tmp_path / "board.kicad_sch", tmp_path / "schematic.svg"
    schematic.write_text('(kicad_sch (wire (pts (xy 1 2) (xy 3 4))))')
    svg.write_text(f'<svg {outer}><g style="stroke:#009600;stroke-width:1">'
                   f'<path {path_attrs} d="M 1 2 L 3 4"/></g></svg>')
    assert _schematic_wire_counts(schematic, svg) == (1, expected)


@pytest.mark.parametrize(("group_attrs", "group_style", "path_attrs", "expected"), [
    ('', '', 'style="display:none!important"', 0),
    ('', '', 'style="stroke-dasharray:0 1;stroke-linecap:butt"', 0),
    ('', 'stroke-opacity:0', 'style="stroke-opacity:1"', 1),
    ('mask="url(#m)"', '', '', 0),
    ('filter="url(#f)"', '', '', 0),
    ('', 'unknown:value', '', 0),
    ('', 'stroke-width:1;broken', '', 0),
    ('', 'stroke:url(#x)', '', 0),
    ('', '', 'style="stroke-width:var(--width)"', 0),
    ('transform="translate(0 0) scale(1 1)"', '', '', 1),
    ('transform="translate(1 0)"', '', '', 0),
])
def test_schematic_wire_style_allowlist(tmp_path, group_attrs, group_style, path_attrs, expected):
    from tracecad.worker import _schematic_wire_counts

    schematic, svg = tmp_path / "board.kicad_sch", tmp_path / "schematic.svg"
    schematic.write_text('(kicad_sch (wire (pts (xy 1 2) (xy 3 4))))')
    svg.write_text(f'<svg><g {group_attrs} style="stroke:#009600;stroke-width:1;{group_style}">'
                   f'<path {path_attrs} d="M 1 2 L 3 4"/></g></svg>')
    assert _schematic_wire_counts(schematic, svg) == (1, expected)


def test_schematic_wire_deep_nesting(tmp_path):
    from tracecad.worker import _schematic_wire_counts

    schematic, svg = tmp_path / "board.kicad_sch", tmp_path / "schematic.svg"
    schematic.write_text('(kicad_sch (wire (pts (xy 1 2) (xy 3 4))))')
    svg.write_text('<svg><g style="stroke:#009600;stroke-width:1">' + '<g>' * 2000
                   + '<path d="M 1 2 L 3 4"/>' + '</g>' * 2001 + '</svg>')
    assert _schematic_wire_counts(schematic, svg) == (1, 1)


@pytest.mark.parametrize(("schematic", "svg", "message"), [
    ('(kicad_sch (wire (pts (xy 1 2) (xy 3 4))))',
     '<svg><g style="stroke:#009600;stroke-width:1em"><path d="M 1 2 L 3 4"/></g></svg>', "1 of 1"),
    ('(kicad_sch (wire (pts (xy bad 2) (xy 3 4))))', '<svg/>', ""),
    ('(kicad_sch (wire (pts (xy 1 2) (xy 3 4))))', '<svg>', ""),
])
def test_preview_reports_unverifiable_schematic(project, tmp_path, fake_cli, schematic, svg, message):
    (project / "board.kicad_sch").write_text(schematic)
    fake_cli.write_text(fake_cli.read_text().replace("'<svg/>'", repr(svg)))
    result = run_job(project, tmp_path / "out", "preview")
    errors = [f for f in result["findings"] if f["code"] == "schematic_render"]
    assert result["status"] == "failed" and errors
    assert message in errors[0]["message"].lower()


def test_schematic_wire_counts_rejects_truncated_schematic(tmp_path):
    from tracecad.worker import _schematic_wire_counts

    schematic, svg = tmp_path / "board.kicad_sch", tmp_path / "schematic.svg"
    schematic.write_text('(kicad_sch (wire (pts (xy 1 2) (xy 3 4))')
    svg.write_text('<svg/>')
    with pytest.raises(ValueError, match="malformed schematic"):
        _schematic_wire_counts(schematic, svg)


def test_minimum_plane_cutout_overlap_is_reported(tmp_path):
    board = tmp_path / "board"
    board.write_text('(kicad_pcb (zone (net "GND") (layer "In1.Cu") '
                     '(filled_polygon (layer "In1.Cu") (pts (xy 0 0) (xy 2 0) (xy 2 2) (xy 0 2)))))')
    design = {"layers": 4, "components": [{"pins": {"1": "GND"}}],
              "constraints": {"plane_cutouts": [{"x": 1, "y": 1, "width": 0.5, "height": 0.5}]}}
    assert any(f["code"] == "plane_cutout" for f in _ground_plane_findings(board, design))


@pytest.mark.parametrize(("count", "expected"), [(0, "no filled regions"), (1, None), (3, "3 regions")])
def test_ground_plane_regions(tmp_path, count, expected):
    board = tmp_path / "board"
    polygons = ''.join(
        f'(filled_polygon (layer "In1.Cu") (pts (xy {x} 0) (xy {x + 2} 0) '
        f'(xy {x + 2} 2) (xy {x} 2)))' for x in range(0, count * 10, 10)
    )
    vias = ''.join(
        f'(via (at {x + 1} 1) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))'
        for x in range(0, count * 10, 10)
    )
    board.write_text('(kicad_pcb (zone (net "GND") (layer "In1.Cu") '
                     + polygons + ')' + vias
                     + ('(segment (start 1 1) (end 21 1) (width 0.2) (layer "B.Cu") (net "GND"))'
                        if count == 3 else '') + ')')
    design = {"layers": 4, "components": [{"pins": {"1": "GND"}}]}
    findings = _ground_plane_findings(board, design)
    assert bool(findings) == (expected is not None)
    if expected:
        assert findings[0]["code"] == "ground_plane"
        assert expected in findings[0]["message"]


@pytest.mark.parametrize(("x", "expected"), [(1, True), (2, False), (1.999, False)])
def test_ground_plane_cutout_overlap(tmp_path, x, expected):
    board = tmp_path / "board"
    board.write_text('(kicad_pcb (zone (net "GND") (layer "In1.Cu") '
                     '(filled_polygon (layer "In1.Cu") (pts (xy 0 0) (xy 2 0) (xy 2 2) (xy 0 2)))))')
    design = {"layers": 4, "components": [{"pins": {"1": "GND"}}],
              "constraints": {"plane_cutouts": [{"x": x, "y": 0, "width": 1, "height": 1}]}}
    findings = _ground_plane_findings(board, design)
    assert any(f["code"] == "plane_cutout" and f["severity"] == "warning" for f in findings) is expected


@pytest.fixture
def project(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for suffix in ("kicad_pro", "kicad_sch", "kicad_pcb"):
        (source / f"board.{suffix}").write_text("{}")
    (source / "board.kicad_pcb").write_text('(kicad_pcb)')
    (source / "design.json").write_text(json.dumps({"layers": 2, "components": []}))
    return source


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    cli = tmp_path / "kicad-cli"
    cli.write_text("""#!/usr/bin/env python3
import json, pathlib, sys
a = sys.argv[1:]
out = pathlib.Path(a[a.index('-o') + 1])
if a[:2] == ['sch', 'erc']:
    out.write_text(json.dumps({'sheets': [{'violations': []}]}))
elif a[:2] == ['pcb', 'drc']:
    out.write_text(json.dumps({'violations': [], 'unconnected_items': [], 'schematic_parity': []}))
    board = pathlib.Path('board.kicad_pcb')
    text = board.read_text()
    if '--save-board' in a and '(zone ' in text:
        board.write_text(text.replace('(zone ', '(zone (filled_polygon (layer "In1.Cu") (pts (xy 0 0) (xy 1 0) (xy 0 1))) ', 1))
elif a[:3] == ['sch', 'export', 'svg']:
    out.mkdir(exist_ok=True)
    (out / 'board.svg').write_text('<svg/>')
elif a[:3] == ['pcb', 'export', 'svg'] and '--mode-multi' in a:
    out.mkdir(exist_ok=True)
    if 'no-fill-board/board.kicad_pcb' in a:
        assert 'filled_polygon' not in pathlib.Path('no-fill-board/board.kicad_pcb').read_text()
        assert 'filled_polygon' in pathlib.Path('board.kicad_pcb').read_text()
    for layer in a[a.index('--layers') + 1].split(','):
        (out / ('board-' + layer.replace('.', '_') + '.svg')).write_text('<svg/>')
    (out / 'board-unexpected.svg').write_text('<svg/>')
elif a[:3] in (['pcb', 'export', 'gerbers'], ['pcb', 'export', 'drill']):
    out.mkdir(exist_ok=True)
    (out / ('board-F_Cu.gtl' if a[2] == 'gerbers' else 'board.drl')).write_text('generated')
else:
    out.write_text('generated')
""")
    cli.chmod(0o755)
    monkeypatch.setenv("KICAD_CLI", str(cli))
    return cli


def test_missing_cli_is_failed(project, tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD_CLI", str(tmp_path / "missing"))
    result = run_job(project, tmp_path / "out", "checks")
    assert result["status"] == "failed"
    assert any(item["code"] == "kicad_unavailable" for item in result["findings"])


def test_checks_and_preview_produce_flat_outputs(project, tmp_path, fake_cli):
    output = tmp_path / "out"
    result = run_job(project, output, "preview")
    assert result["status"] == "ready"
    assert {"erc.json", "drc.json", "parity.json", "schematic.svg", "pcb.svg", "top.png", "iso.png", "board.glb"} <= {p.name for p in output.iterdir()}


@pytest.mark.parametrize(("kind", "name"), [("preview", "iso.png"), ("manufacturing", "board.step")])
def test_a_failed_optional_export_is_only_a_warning(project, tmp_path, fake_cli, kind, name):
    fake_cli.write_text(fake_cli.read_text().replace(
        "if a[:2] == ['sch', 'erc']:",
        f"if out.name == {name!r}:\n    sys.exit(1)\nelif a[:2] == ['sch', 'erc']:",
    ))
    result = run_job(project, tmp_path / "out", kind)
    assert result["status"] == "partial"
    assert [f["severity"] for f in result["findings"] if name in f["message"]] == ["warning"]


def test_the_assembly_drawing_is_missing_when_its_bottom_page_fails(project, tmp_path, fake_cli):
    (project / "board.kicad_pcb").write_text('(kicad_pcb (gr_text "GND" (at 1 1) (layer "B.SilkS")))')
    (project / "design.json").write_text(json.dumps(
        {"layers": 2, "components": [], "silkscreen": [{"id": "ground", "side": "bottom"}]}))
    fake_cli.write_text(fake_cli.read_text().replace(
        "if a[:2] == ['sch', 'erc']:",
        "if '--mirror' in a:\n    sys.exit(1)\nelif a[:2] == ['sch', 'erc']:",
    ))
    result = run_job(project, tmp_path / "out", "manufacturing")
    assert result["status"] == "failed"
    assert not list((tmp_path / "out").glob("assembly*"))


@pytest.mark.parametrize("kind", ["preview", "manufacturing"])
def test_board_exports_follow_refill(project, tmp_path, fake_cli, kind):
    log = tmp_path / "commands.jsonl"
    fake_cli.write_text(fake_cli.read_text().replace(
        "a = sys.argv[1:]",
        f"a = sys.argv[1:]\nwith open({str(log)!r}, 'a') as log: log.write(json.dumps(a) + '\\n')",
    ))
    run_job(project, tmp_path / "out", kind)
    commands = [json.loads(line) for line in log.read_text().splitlines()]
    drc_index = next(i for i, args in enumerate(commands) if args[:2] == ["pcb", "drc"])
    assert {"--refill-zones", "--save-board"} <= set(commands[drc_index])
    assert any(args[:2] in (["pcb", "export"], ["pcb", "render"]) for args in commands)
    assert all("--include-silkscreen" in args for args in commands if args[:3] == ["pcb", "export", "glb"])
    assert all(i > drc_index for i, args in enumerate(commands)
               if args[:2] in (["pcb", "export"], ["pcb", "render"]))


def test_board_exports_stop_when_refill_does_not_save(project, tmp_path, fake_cli):
    (project / "board.kicad_pcb").write_text('(kicad_pcb (zone (net 1) (layer "In1.Cu")))')
    fake_cli.write_text(fake_cli.read_text().replace(
        "if '--save-board' in a and '(zone ' in text:",
        "if False:",
    ))
    output = tmp_path / "out"
    result = run_job(project, output, "preview")
    assert result["status"] == "failed"
    assert not (output / "pcb.svg").exists()
    assert not (output / "board.kicad_pcb").exists()


def test_manufacturing_is_review_only_and_packaged(project, tmp_path, fake_cli):
    output = tmp_path / "out"
    result = run_job(project, output, "manufacturing")
    assert result["status"] == "partial"
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["review_only"] is True
    assert result["gate"]["status"] == "blocked"
    assert not (output / "pcbway-submission.zip").exists()
    assert not json.loads((output / "simulation.json").read_text())["passed"]
    with zipfile.ZipFile(output / "pcbway-review.zip") as archive:
        assert {"manifest.json", "board-F_Cu.gtl", "board.drl", "bom.csv", "position.csv", "assembly.pdf", "board.step", "erc.json", "drc.json", "parity.json"} <= set(archive.namelist())


def test_manufacturing_runs_simulation_for_exact_revision(tmp_path, fake_cli):
    from tracecad.cli import example
    from tracecad.jobs import Jobs
    from tracecad.store import Store

    store = Store(tmp_path / "store")
    project = store.save(example("led-circuit"), None)
    jobs = Jobs(store)
    args = project["name"], project["revision"]
    queued = jobs.submit(*args, "manufacturing")
    assert jobs.run_once()
    key = project["name"], queued["id"]
    gate = jobs.get(*key)["gate"]
    assert gate["job_id"] == queued["id"]
    assert gate["revision"] == project["revision"]
    assert gate["status"] == "blocked" and not gate["submission_files"]
    assert any(b["step"] == "simulation" for b in gate["blockers"])
    with zipfile.ZipFile(jobs.file(*key, "pcbway-review.zip")) as archive:
        report = json.loads(archive.read("simulation.json"))
        assert not report["passed"] and report["revision"] == project["revision"]
        assert "pcbway-checklist.md" in archive.namelist()
        assert "pcbway-submission.zip" not in archive.namelist()


@pytest.mark.parametrize(("severity", "status"), [("warning", "partial"), ("error", "failed")])
def test_only_an_error_of_the_simulation_board_check_fails_a_job(project, tmp_path, fake_cli, monkeypatch, severity, status):
    design = json.loads((project / "design.json").read_text())
    (project / "design.json").write_text(json.dumps({**design, "simulation_spec": {}}))
    finding = {"severity": severity, "code": "board_check", "message": "Board check"}
    monkeypatch.setattr("tracecad.worker.board_parity", lambda design, board: [finding])
    result = run_job(project, tmp_path / "out", "checks")
    assert (result["status"], result["findings"]) == (status, [finding])


@pytest.mark.parametrize(("saved_net", "status", "errors"), [
    ("GND", "partial", []),
    ("VCC", "failed", ["The PCB does not match the simulation design: R1.1 is on VCC, not on GND."]),
])
def test_the_board_that_kicad_saved_is_checked_too(project, tmp_path, fake_cli, saved_net, status, errors):
    (project / "design.json").write_text(json.dumps(
        {"layers": 2, "components": [{"ref": "R1", "pins": {"1": "GND"}}], "simulation_spec": {}}))
    (project / "board.kicad_pcb").write_text(
        '(kicad_pcb (footprint "x" (property "Reference" "R1") (pad "1" (net "GND")) (pad "MP")))')
    fake_cli.write_text(fake_cli.read_text().replace(
        "    text = board.read_text()\n",
        f"    text = board.read_text().replace('GND', '{saved_net}')\n    board.write_text(text)\n"))
    result = run_job(project, tmp_path / "out", "checks")
    assert result["status"] == status
    assert [finding["code"] for finding in result["findings"] if finding["severity"] == "warning"] == ["unlisted_pads"]
    assert [finding["message"] for finding in result["findings"] if finding["severity"] == "error"] == errors


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("kind", ["checks", "manufacturing"])
def test_warnings_about_simulated_copper_are_listed_once_and_signed_off(project, tmp_path, fake_cli, monkeypatch, kind, fails):
    if fails:
        fake_cli.write_text(fake_cli.read_text().replace(
            "'violations': []", "'violations': [{'severity': 'error', 'type': 'bad', 'description': 'one violation'}]"))
    monkeypatch.setattr("tracecad.worker.board_findings", lambda design, board: [])
    plain = run_job(project, tmp_path / "plain", kind)
    warning = {"severity": "warning", "code": "interconnect_differs", "message": "Extract the copper again"}
    boards = []

    def compare(design, board):
        boards.append(board)
        return [dict(warning)]

    monkeypatch.setattr("tracecad.worker.board_findings", compare)
    result = run_job(project, tmp_path / "out", kind)
    assert len(boards) == 1
    assert result["status"] == plain["status"] == ("failed" if fails else "ready" if kind == "checks" else "partial")
    assert result["findings"].count(warning) == 1
    assert [f for f in result["findings"] if f != warning] == plain["findings"]
    if kind == "manufacturing":
        point, = [point for point in result["gate"]["points"] if point.get("code") == warning["code"]]
        assert (point["kind"], point["message"], point["count"]) == ("warning", warning["message"], 1)
        assert warning["message"] in (tmp_path / "out/pcbway-checklist.md").read_text()
        with zipfile.ZipFile(tmp_path / "out/pcbway-review.zip") as archive:
            assert json.loads(archive.read("manifest.json"))["findings"].count(warning) == 1


def test_check_violations_are_reported(project, tmp_path, fake_cli, monkeypatch):
    original = fake_cli.read_text()
    fake_cli.write_text(original.replace("'violations': []", "'violations': [{'severity': 'error', 'type': 'bad', 'description': 'bad connection'}]"))
    result = run_job(project, tmp_path / "out", "checks")
    assert result["status"] == "failed"
    assert any(item["message"] == "bad connection" for item in result["findings"])


def test_native_findings_include_distinct_item_identity_and_position(tmp_path):
    job = _Job("kicad-cli", tmp_path, tmp_path)
    items = [
        {"description": "Segment of U1 on F.Silkscreen", "pos": {"x": 3.4, "y": 13.8}, "uuid": "first"},
        {"description": "Pad 1 [3V3] of R28 on F.Cu", "pos": {"x": 11.02, "y": 29.15}, "uuid": "second"},
    ]
    report = {"violations": [], "unconnected_items": [
        {"severity": "error", "type": "unconnected_items", "description": "Missing connection between items", "items": items}
    ], "schematic_parity": []}
    job._report_findings(report, "drc.json")
    message = job.findings[0]["message"]
    for text in ("Missing connection", "Segment of U1", "3.4", "13.8", "first", "Pad 1", "R28", "second"):
        assert text in message


@pytest.mark.parametrize("sheets", [[], [None], [{}], [{"violations": None}], [{"violations": ["bad"]}]])
def test_invalid_erc_sheets_fail_closed(project, tmp_path, fake_cli, sheets):
    fake_cli.write_text(fake_cli.read_text().replace(
        "{'sheets': [{'violations': []}]}", repr({"sheets": sheets}),
    ))
    result = run_job(project, tmp_path / "out", "checks")
    assert result["status"] == "failed"
    assert any(f["code"] == "invalid_report" for f in result["findings"])


def test_single_combined_drc_outputs_both_reports_and_blocks_parity_error(project, tmp_path, fake_cli):
    log = tmp_path / "commands.jsonl"
    script = fake_cli.read_text().replace(
        "a = sys.argv[1:]",
        f"a = sys.argv[1:]\nwith open({str(log)!r}, 'a') as log: log.write(json.dumps(a) + '\\n')",
    ).replace(
        "'schematic_parity': []",
        "'schematic_parity': [{'severity': 'error', 'type': 'parity_error', 'description': 'Mismatch'}]",
    )
    fake_cli.write_text(script)
    output = tmp_path / "out"
    result = run_job(project, output, "manufacturing")
    commands = [json.loads(line) for line in log.read_text().splitlines()]
    drc = [args for args in commands if args[:2] == ["pcb", "drc"]]
    assert len(drc) == 1 and "--schematic-parity" in drc[0]
    assert {"--refill-zones", "--save-board"} <= set(drc[0])
    assert commands.index(drc[0]) < next(i for i, args in enumerate(commands) if args[:2] == ["pcb", "export"])
    assert (output / "drc.json").read_bytes() == (output / "parity.json").read_bytes()
    assert result["status"] == "failed"
    assert any(f["code"] == "parity_error" for f in result["gate"]["blockers"])


def test_unknown_job_rejected(project, tmp_path):
    result = run_job(project, tmp_path / "out", "unknown")
    assert result["status"] == "failed"


def test_cli_failure_is_not_success(project, tmp_path, fake_cli):
    fake_cli.write_text("#!/bin/sh\nexit 1\n")
    result = run_job(project, tmp_path / "out", "checks")
    assert result["status"] == "failed"


def test_parity_failure_reported_even_with_zero_exit(project, tmp_path, fake_cli):
    script = fake_cli.read_text().replace(
        "out.write_text(json.dumps({'violations': [], 'unconnected_items': [], 'schematic_parity': []}))",
        "out.write_text(json.dumps({'violations': [{'severity': 'warning', 'type': 'silk', 'description': 'Silk issue'}], "
        "'unconnected_items': [{'severity': 'error', 'type': 'open', 'description': 'Physical open'}], 'schematic_parity': []}))\n"
        "    if '--schematic-parity' in a: print('Failed to fetch schematic netlist for parity tests', file=sys.stderr)",
    )
    fake_cli.write_text(script)
    output = tmp_path / "out"
    result = run_job(project, output, "manufacturing")
    assert result["status"] == "failed"
    assert any(item["code"] == "parity_unavailable" for item in result["findings"])
    assert {"silk", "open"} <= {item["code"] for item in result["findings"]}
    assert any(item["code"] == "parity_unavailable" for item in result["gate"]["blockers"])
    assert (output / "drc.json").read_bytes() == (output / "parity.json").read_bytes()


@pytest.mark.parametrize("layers", [2, 4])
def test_preview_exports_cropped_individual_layers(project, tmp_path, fake_cli, layers):
    (project / "design.json").write_text(json.dumps({"layers": layers, "components": []}))
    log = tmp_path / "commands.jsonl"
    script = fake_cli.read_text().replace(
        "a = sys.argv[1:]",
        "a = sys.argv[1:]\n"
        f"with open({str(log)!r}, 'a') as log: log.write(json.dumps(a) + '\\n')\n"
        "if a[:3] == ['sch', 'export', 'svg']:\n"
        "    assert '--exclude-drawing-sheet' in a and '--no-background-color' in a\n"
        "if a[:3] == ['pcb', 'export', 'svg']:\n"
        "    assert a[a.index('--page-size-mode') + 1] == '2'\n"
        "    assert '--exclude-drawing-sheet' in a\n",
    )
    fake_cli.write_text(script)
    output = tmp_path / "out"
    assert run_job(project, output, "preview")["status"] == "ready"
    expected = ["F_Cu", "B_Cu", *(f"In{i}_Cu" for i in range(1, layers - 1)),
                *(f"{side}_{layer}" for layer in ("Mask", "Paste", "Silkscreen", "Courtyard", "Fab")
                  for side in ("F", "B")), "Edge_Cuts"]
    assert {p.name for p in output.glob("pcb-*.svg")} == {f"pcb-{layer}.svg" for layer in expected}
    commands = [json.loads(line) for line in log.read_text().splitlines()]
    pcb_commands = [args for args in commands if args[:3] == ["pcb", "export", "svg"]]
    assert len(pcb_commands) == 2
    assert sum("--mode-multi" in args for args in pcb_commands) == 1


def test_preview_nofill_only_for_filled_layers_and_preserves_board(project, tmp_path, fake_cli):
    (project / "design.json").write_text(json.dumps({"layers": 4, "components": []}))
    (project / "board.kicad_pcb").write_text('(kicad_pcb (zone (net 1) (layer "In1.Cu")))')
    output = tmp_path / "out"
    assert run_job(project, output, "preview")["status"] == "ready"
    assert {p.name for p in output.glob("*-nofill.svg")} == {"pcb-In1_Cu-nofill.svg"}
    assert "filled_polygon" in (output / "board.kicad_pcb").read_text()
    assert not any("no-fill" in p.name for p in output.iterdir())


def test_preview_reports_missing_layer(project, tmp_path, fake_cli):
    fake_cli.write_text(fake_cli.read_text().replace(
        "for layer in a[a.index('--layers') + 1].split(','):",
        "for layer in [item for item in a[a.index('--layers') + 1].split(',') if item != 'F.Mask']:",
    ))
    result = run_job(project, tmp_path / "out", "preview")
    assert result["status"] == "failed"
    assert any(f["code"] == "missing_output" and "pcb-F_Mask.svg" in f["message"] for f in result["findings"])


def test_schematic_crop_includes_implicit_path_points(tmp_path):
    svg = tmp_path / "schematic.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 200"><path d="M 10,20 30,40 Z"/><rect x="5" y="15" width="3" height="4"/></svg>')
    _crop_schematic(svg)
    assert ET.parse(svg).getroot().get("viewBox") == "3 13 29 29"


def test_schematic_crop_includes_wire_junction_radius(tmp_path):
    svg = tmp_path / "schematic.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"><circle cx="10" cy="15" r="0.5"/></svg>')
    _crop_schematic(svg)
    assert ET.parse(svg).getroot().get("viewBox") == "7.5 12.5 5 5"


def test_schematic_crop_rejects_unsupported_geometry(tmp_path):
    svg = tmp_path / "schematic.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"><path d="M 0 0 C 1 1 2 2 3 3"/></svg>')
    with pytest.raises(ValueError, match="unsupported"):
        _crop_schematic(svg)


@pytest.mark.kicad
@pytest.mark.parametrize("name", ["led-circuit", "garage-controller"])
def test_native_preview_fits_schematic_and_pcb_content(tmp_path, name):
    from tracecad.cli import example
    from tracecad.store import Store

    store = Store(tmp_path / "store")
    saved = store.save(example(name), None)
    output = tmp_path / "out"
    run_job(store.source(saved["name"], saved["revision"]), output, "preview")
    svg = ET.parse(output / "schematic.svg").getroot()
    x, y, width, height = map(float, svg.attrib["viewBox"].split())
    source = store.source(saved["name"], saved["revision"]) / "board.kicad_sch"
    paper = re.search(r'\(paper "User" ([\d.]+) ([\d.]+)\)', source.read_text())
    assert paper and width < float(paper[1]) and height < float(paper[2])
    if name == "garage-controller":
        assert svg.findall(".//{http://www.w3.org/2000/svg}circle")
    paths = svg.findall(".//{http://www.w3.org/2000/svg}path")
    assert paths
    for path in paths:
        for px, py in re.findall(r"[ML](-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)", path.attrib["d"]):
            assert x <= float(px) <= x + width
            assert y <= float(py) <= y + height
    pcb = ET.parse(output / "pcb.svg").getroot()
    assert float(pcb.attrib["viewBox"].split()[2]) < 297
    for path in output.glob("pcb*.svg"):
        text = path.read_text()
        assert "<desc>Title:" not in text and "KiCad E.D.A." not in text
        assert ET.parse(path).getroot().attrib["viewBox"] == pcb.attrib["viewBox"]


def test_review_includes_source_findings_and_safe_mpn_bom(project, tmp_path, fake_cli):
    design = {"layers": 2, "components": [{"ref": "R1", "value": "=cmd", "footprint": "Resistor:R", "mpn": "+ABC"}], "notes": ["assumption"]}
    (project / "design.json").write_text(json.dumps(design))
    output = tmp_path / "out"
    finding = {"severity": "warning", "code": "generation", "message": "assumption"}
    run_job(project, output, "manufacturing", generation_findings=[finding])
    with zipfile.ZipFile(output / "pcbway-review.zip") as archive:
        assert json.loads(archive.read("design.json")) == design
        manifest = json.loads(archive.read("manifest.json"))
        assert finding in manifest["findings"]
        assert "not" in manifest["notice"].lower()
        row = next(csv.DictReader(io.StringIO(archive.read("bom.csv").decode())))
        assert row["MPN"] == "'+ABC"
        assert row["Value"] == "'=cmd"


def test_cli_errors_and_duplicate_drc_findings(project, tmp_path, fake_cli):
    script = fake_cli.read_text().replace(
        "'violations': []",
        "'violations': [{'severity': 'error', 'type': 'bad', 'description': 'one violation'}]",
    ).replace("a = sys.argv[1:]", "a = sys.argv[1:]\nif a[:3] == ['pcb', 'export', 'step']:\n    print('step failed detail')\n    sys.exit(1)")
    fake_cli.write_text(script)
    output = tmp_path / "out"
    result = run_job(project, output, "manufacturing")
    assert sum(f["message"] == "one violation" for f in result["findings"]) == 2  # ERC and DRC
    assert any("step failed detail" in f["message"] for f in result["findings"])
    with zipfile.ZipFile(output / "pcbway-review.zip") as archive:
        assert any("step failed detail" in f["message"] for f in json.loads(archive.read("manifest.json"))["findings"])


def test_cli_does_not_inherit_secret_environment(project, tmp_path, fake_cli, monkeypatch):
    monkeypatch.setenv("TRACE_TEST_SECRET", "secret")
    script = fake_cli.read_text().replace(
        "a = sys.argv[1:]",
        "import os\nassert 'TRACE_TEST_SECRET' not in os.environ\na = sys.argv[1:]",
    )
    fake_cli.write_text(script)
    assert run_job(project, tmp_path / "out", "checks")["status"] == "ready"


@pytest.mark.kicad
def test_native_review_contains_actual_gerber(tmp_path):
    from tracecad.cli import example
    from tracecad.store import Store

    store = Store(tmp_path / "store")
    saved = store.save(example("led-circuit"), None)
    source = store.source(saved["name"], saved["revision"])
    output = tmp_path / "out"
    run_job(source, output, "manufacturing", generation_findings=saved["findings"])
    with zipfile.ZipFile(output / "pcbway-review.zip") as archive:
        gerbers = [name for name in archive.namelist() if name.endswith(".gtl")]
        assert gerbers
        assert b"M02" in archive.read(gerbers[0])


ROUTED_HEADER = '(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal)) (net 1 "VCC") (net 2 "GND")'
ROUTED_U17 = (
    '(footprint "test" (at 0 0) (property "Reference" "U17")'
    ' (pad "3" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "VCC"))'
    ' (pad "4" smd rect (at -2 -1) (size 0.5 0.5) (layers "F.Cu") (net 2 "GND")))'
)
ROUTED_C33 = (
    '(footprint "test" (at 0 0) (property "Reference" "C33")'
    ' (pad "1" smd rect (at 2 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "VCC"))'
    ' (pad "2" smd rect (at 2 -1) (size 0.5 0.5) (layers "F.Cu") (net 2 "GND")))'
)
DIRECT_TRACE = '(segment (start 0 0) (end 2 0) (width 0.2) (layer "F.Cu") (net 1))'
ROUTED_ZONE = '(zone (net 2) (layer "B.Cu") (polygon (pts (xy -10 -10) (xy 10 -10) (xy 10 10) (xy -10 10))))'
DETOUR_TRACE = (
    '(segment (start 0 0) (end 0 -2) (width 0.2) (layer "F.Cu") (net 1))',
    '(via (at 0 -2) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))',
    '(segment (start 0 -2) (end 2 -2) (width 0.2) (layer "B.Cu") (net 1))',
    '(via (at 2 -2) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))',
    '(segment (start 2 -2) (end 2 0) (width 0.2) (layer "F.Cu") (net 1))',
)


def routed_rule(rule_id="supply", **changes):
    return {"id": rule_id, "from_pad": "U17.3", "to_pad": "C33.1", "max_length_mm": 5.0, "max_vias": 0, **changes}


def routed_project(project, copper, *rules):
    board = f"{ROUTED_HEADER} {ROUTED_U17} {ROUTED_C33} {' '.join(copper)})"
    (project / "board.kicad_pcb").write_text(board)
    (project / "design.json").write_text(json.dumps(
        {"layers": 2, "components": [], "rules": {"routed_paths": list(rules)}}))
    return project


def routed_findings(result):
    return [finding for finding in result["findings"] if finding["code"] == "routed_path"]


def test_checks_attach_a_passing_routed_path_without_a_finding(project, tmp_path, fake_cli):
    routed_project(project, [DIRECT_TRACE], routed_rule())
    result = run_job(project, tmp_path / "out", "checks", revision="rev-1")
    [item] = result["routed_paths"]["rules"]
    assert item["status"] == "pass"
    assert result["routed_paths"]["revision"] == "rev-1"
    assert routed_findings(result) == []


def test_checks_report_a_failing_detour_as_an_error_with_its_geometry(project, tmp_path, fake_cli):
    routed_project(project, DETOUR_TRACE, routed_rule())
    result = run_job(project, tmp_path / "out", "checks", revision="rev-1")
    [finding] = routed_findings(result)
    assert finding["severity"] == "error"
    assert finding["rule_id"] == "supply"
    assert finding["routed_path"]["status"] == "fail"
    assert finding["routed_path"]["geometry"]["segments"]
    assert result["routed_paths"]["rules"][0]["status"] == "fail"
    assert result["status"] == "partial"


def test_an_unknown_routed_path_is_a_warning(project, tmp_path, fake_cli):
    routed_project(project, [DIRECT_TRACE], routed_rule("ground", to_pad="C99.1"))
    result = run_job(project, tmp_path / "out", "checks", revision="rev-1")
    [finding] = routed_findings(result)
    assert finding["severity"] == "warning"
    assert finding["rule_id"] == "ground"
    assert finding["routed_path"]["status"] == "unknown"


def test_route_candidate_measures_routed_paths_but_stays_ready(project, tmp_path, fake_cli):
    routed_project(project, DETOUR_TRACE, routed_rule())
    result = run_job(project, tmp_path / "out", "route_candidate", revision="rev-1")
    assert result["status"] == "ready"
    assert result["routed_paths"]["rules"][0]["status"] == "fail"
    assert routed_findings(result) == []


def test_manufacturing_keeps_a_failing_routed_path_as_a_signable_error_in_engineering_checks(
        project, tmp_path, fake_cli):
    routed_project(project, DETOUR_TRACE, routed_rule())
    result = run_job(project, tmp_path / "out", "manufacturing", revision="rev-1")
    [point] = [point for point in result["gate"]["points"] if point.get("code") == "routed_path"]
    assert point["kind"] == "error"
    assert point["signable"] is True
    [checks] = [step for step in result["gate"]["steps"] if step["id"] == "checks"]
    assert checks["status"] == "fail"


def test_preview_measures_routed_paths_without_emitting_findings(project, tmp_path, fake_cli):
    routed_project(project, DETOUR_TRACE, routed_rule())
    result = run_job(project, tmp_path / "out", "preview", revision="rev-1")
    assert result["routed_paths"]["rules"][0]["status"] == "fail"
    assert routed_findings(result) == []


def test_routed_paths_are_not_measured_when_the_refill_is_not_verified(project, tmp_path, fake_cli):
    # KiCad rewrites the work board with filled copper, then exits without a report, so the refill is unverified.
    routed_project(project, [DIRECT_TRACE, ROUTED_ZONE], routed_rule())
    fake_cli.write_text(fake_cli.read_text().replace(
        "elif a[:2] == ['pcb', 'drc']:",
        "elif a[:2] == ['pcb', 'drc']:\n    rewritten = pathlib.Path('board.kicad_pcb')\n"
        "    rewritten.write_text(rewritten.read_text().replace('(zone ', '(zone (filled_polygon (layer \"B.Cu\") "
        "(pts (xy 0 0) (xy 1 0) (xy 0 1))) ', 1))\n    sys.exit(1)",
    ))
    for kind in ("checks", "preview", "route_candidate"):
        result = run_job(project, tmp_path / f"out-{kind}", kind, revision="rev-1")
        assert "routed_paths" not in result, kind
        assert routed_findings(result) == []


def test_designs_without_routed_paths_have_no_routed_result(project, tmp_path, fake_cli):
    result = run_job(project, tmp_path / "out", "checks", revision="rev-1")
    assert "routed_paths" not in result
