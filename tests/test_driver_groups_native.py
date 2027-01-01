import json
import os
import subprocess
import xml.etree.ElementTree as ET

import pytest

from tracecad.engine import generate
from tracecad.kicad_libraries import prepare_libraries


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
def test_grouped_power_pins_keep_native_erc_and_parity(tmp_path):
    design = {"name": "driver-group", "width": 20, "height": 20, "layers": 2, "components": [{
        "ref": "U2", "value": "BQ24074",
        "footprint": "Package_DFN_QFN:VQFN-16-1EP_3x3mm_P0.5mm_EP1.68x1.68mm",
        "x": 10, "y": 10, "pins": {str(n): "VSYS" if n in (10, 11) else "" for n in range(1, 18)},
        "pin_roles": {"source": "https://www.ti.com/lit/ds/symlink/bq24074.pdf", "pins": {
            "10": {"role": "power_out", "driver_group": "out"},
            "11": {"role": "power_out", "driver_group": "out"},
        }},
    }]}
    findings = generate(design, tmp_path)
    assert not [finding for finding in findings if finding["code"] == "pin_driver_conflict"]
    assert not [finding for finding in findings if finding["code"] == "footprint_unavailable"]
    prepare_libraries(tmp_path)
    for command, report in [
        (["sch", "erc", "--format", "json"], "erc.json"),
        (["pcb", "drc", "--format", "json", "--schematic-parity"], "drc.json"),
    ]:
        source = "board.kicad_sch" if command[0] == "sch" else "board.kicad_pcb"
        result = subprocess.run([os.environ["KICAD_CLI"], *command, "--output", str(tmp_path / report),
                                 str(tmp_path / source)], capture_output=True, text=True, timeout=60, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
    parity = json.loads((tmp_path / "drc.json").read_text())["schematic_parity"]
    assert parity == [], parity
    erc = json.loads((tmp_path / "erc.json").read_text())
    assert not [v for sheet in erc["sheets"] for v in sheet["violations"]], erc
    netlist = tmp_path / "netlist.xml"
    subprocess.run([os.environ["KICAD_CLI"], "sch", "export", "netlist", "--format", "kicadxml",
                    "--output", str(netlist), str(tmp_path / "board.kicad_sch")],
                   check=True, capture_output=True, text=True, timeout=60)
    nets = ET.parse(netlist).getroot().findall("./nets/net")
    vsys = next(net for net in nets if net.attrib["name"] == "VSYS")
    assert {(node.attrib["ref"], node.attrib["pin"], node.attrib["pintype"]) for node in vsys} == {
        ("U2", "10", "passive"), ("U2", "11", "passive"),
    }
