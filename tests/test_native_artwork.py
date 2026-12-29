import json
import re

import pytest
import sexpdata

from tracecad.artwork import inspect_artwork
from tracecad.engine import generate
from tracecad.worker import run_job


def design(component):
    return {"name": "native-artwork", "width": 30, "height": 30, "layers": 2,
            "autoroute": False, "components": [component]}


def component(ref, value, footprint, pins):
    return {"ref": ref, "value": value, "footprint": footprint, "pins": pins,
            "x": 15, "y": 15, "rotation": 270}


def board_footprint(source):
    board = sexpdata.loads((source / "board.kicad_pcb").read_text())
    return next(node for node in board if isinstance(node, list) and str(node[0]) == "footprint")


def parts(node, kind):
    return [part for part in node if isinstance(part, list) and part and str(part[0]) == kind]


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
def test_native_package_datasheet_parity_and_pcb_tampering(tmp_path):
    part = component("U1", "THVD1410DGKR", "Package_SO:Texas_S-PDSO-G8_3x3mm_P0.65mm",
                     {str(n): "" for n in range(1, 9)})
    source = tmp_path / "source"
    source.mkdir()
    findings = generate(design(part), source)
    normal = run_job(source, tmp_path / "normal", "checks", findings)
    parity = json.loads((tmp_path / "normal" / "parity.json").read_text())["schematic_parity"]
    assert not any("datasheet" in json.dumps(item).lower() for item in parity), normal["findings"]

    board = source / "board.kicad_pcb"
    text = board.read_text()
    changed, count = re.subn(r'(\(property "Datasheet" ")[^"]*(")', r'\1tampered\2', text, count=1)
    assert count == 1
    board.write_text(changed)
    tampered = run_job(source, tmp_path / "tampered", "checks", findings)
    parity = json.loads((tmp_path / "tampered" / "parity.json").read_text())["schematic_parity"]
    assert any("datasheet" in json.dumps(item).lower() and "tampered" in json.dumps(item).lower()
               for item in parity), tampered["findings"]


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
def test_rotated_led_pin_one_artwork_survives_native_exports(tmp_path):
    part = component("D12", "WS2812B", "LED_SMD:LED_WS2812B_PLCC4_5.0x5.0mm_P3.2mm",
                     {str(n): "" for n in range(1, 5)})
    plain = design(part)
    inspected = inspect_artwork(plain, "D12")
    mark = next(m for m in inspected["marks"] if m.get("text") == "1")
    edited = {**plain, "artwork": [{"ref": "D12", "source": inspected["source"],
                                    "mark": mark["mark"], "at": [-5.0, -1.6]}]}
    sources = []
    for name, data in (("plain", plain), ("edited", edited)):
        source = tmp_path / name
        source.mkdir()
        findings = generate(data, source)
        sources.append((source, findings))
    original, changed = (board_footprint(source) for source, _ in sources)
    assert parts(original, "pad") == parts(changed, "pad")
    text = next(p for p in parts(changed, "fp_text") if len(p) > 2 and p[2] == "1")
    assert parts(text, "at")[0][1:3] == [-5.0, -1.6]

    for name, (source, findings) in zip(("plain", "edited"), sources):
        preview_dir = tmp_path / f"{name}-preview"
        production_dir = tmp_path / f"{name}-production"
        preview = run_job(source, preview_dir, "preview", findings)
        production = run_job(source, production_dir, "manufacturing", findings)
        assert (preview_dir / "pcb.svg").is_file(), preview["findings"]
        assert (production_dir / "board-F_Silkscreen.gto").is_file(), production["findings"]

    assert (tmp_path / "plain-preview/pcb.svg").read_text() != (tmp_path / "edited-preview/pcb.svg").read_text()
    gerbers = [(tmp_path / f"{name}-production/board-F_Silkscreen.gto").read_text()
               for name in ("plain", "edited")]
    drawn = [set(re.findall(r"^X(-?\d+)Y(-?\d+)D01\*", gerber, re.MULTILINE)) for gerber in gerbers]
    assert drawn[1] - drawn[0]
