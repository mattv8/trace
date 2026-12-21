import csv
import io
import json
import os
import re
import xml.etree.ElementTree as ET
import zipfile

import pytest

from tracecad.worker import _crop_schematic, run_job


@pytest.fixture
def project(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for suffix in ("kicad_pro", "kicad_sch", "kicad_pcb"):
        (source / f"board.{suffix}").write_text("{}")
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
elif a[:3] == ['sch', 'export', 'svg']:
    out.mkdir(exist_ok=True)
    (out / 'board.svg').write_text('<svg/>')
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
    assert {"erc.json", "drc.json", "parity.json", "schematic.svg", "pcb.svg", "top.png", "board.glb"} <= {p.name for p in output.iterdir()}


def test_manufacturing_is_review_only_and_packaged(project, tmp_path, fake_cli):
    output = tmp_path / "out"
    result = run_job(project, output, "manufacturing")
    assert result["status"] == "partial"
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["review_only"] is True
    with zipfile.ZipFile(output / "pcbway-review.zip") as archive:
        assert {"manifest.json", "board-F_Cu.gtl", "board.drl", "bom.csv", "position.csv", "assembly.pdf", "board.step", "erc.json", "drc.json", "parity.json"} <= set(archive.namelist())


def test_check_violations_are_reported(project, tmp_path, fake_cli, monkeypatch):
    original = fake_cli.read_text()
    fake_cli.write_text(original.replace("'violations': []", "'violations': [{'severity': 'error', 'type': 'bad', 'description': 'bad connection'}]"))
    result = run_job(project, tmp_path / "out", "checks")
    assert result["status"] == "failed"
    assert any(item["message"] == "bad connection" for item in result["findings"])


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
        "out.write_text(json.dumps({'violations': [], 'unconnected_items': [], 'schematic_parity': []}))\n"
        "    if '--schematic-parity' in a: print('Failed to fetch schematic netlist for parity tests', file=sys.stderr)",
    )
    fake_cli.write_text(script)
    result = run_job(project, tmp_path / "out", "checks")
    assert result["status"] == "failed"
    assert any(item["code"] == "parity_unavailable" for item in result["findings"])


def test_preview_exports_cropped_individual_layers(project, tmp_path, fake_cli):
    (project / "design.json").write_text(json.dumps({"layers": 4, "components": []}))
    script = fake_cli.read_text().replace(
        "a = sys.argv[1:]",
        "a = sys.argv[1:]\n"
        "if a[:3] == ['sch', 'export', 'svg']:\n"
        "    assert '--exclude-drawing-sheet' in a and '--no-background-color' in a\n"
        "if a[:3] == ['pcb', 'export', 'svg']:\n"
        "    assert a[a.index('--page-size-mode') + 1] == '2'\n"
        "    assert 'Edge.Cuts' in a[a.index('--layers') + 1]\n",
    )
    fake_cli.write_text(script)
    output = tmp_path / "out"
    assert run_job(project, output, "preview")["status"] == "ready"
    assert {f"pcb-{layer}.svg" for layer in ("F_Cu", "B_Cu", "In1_Cu", "In2_Cu", "F_Silkscreen", "B_Silkscreen")} <= {p.name for p in output.iterdir()}


def test_schematic_crop_includes_implicit_path_points(tmp_path):
    svg = tmp_path / "schematic.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 200"><path d="M 10,20 30,40 Z"/><rect x="5" y="15" width="3" height="4"/></svg>')
    _crop_schematic(svg)
    assert ET.parse(svg).getroot().get("viewBox") == "3 13 29 29"


def test_schematic_crop_rejects_unsupported_geometry(tmp_path):
    svg = tmp_path / "schematic.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"><path d="M 0 0 C 1 1 2 2 3 3"/></svg>')
    with pytest.raises(ValueError, match="unsupported"):
        _crop_schematic(svg)


@pytest.mark.skipif(not os.getenv("KICAD_CLI"), reason="requires KiCad")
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
    assert width < 250
    paths = svg.findall(".//{http://www.w3.org/2000/svg}path")
    assert paths
    for path in paths:
        for px, py in re.findall(r"[ML](-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)", path.attrib["d"]):
            assert x <= float(px) <= x + width
            assert y <= float(py) <= y + height
    pcb = ET.parse(output / "pcb.svg").getroot()
    assert float(pcb.attrib["viewBox"].split()[2]) < 297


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


@pytest.mark.skipif(not os.getenv("KICAD_CLI"), reason="requires KiCad")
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
