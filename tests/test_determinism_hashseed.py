import json
import os
import subprocess
import sys


def test_cad_outputs_are_deterministic_across_hash_seeds(tmp_path):
    script = r'''
import hashlib
import json
import os
from pathlib import Path

from shapely.geometry import box
from tracecad.multilayer import route_multilayer
from tracecad.pcb import generate_pcb
from tracecad.placement import propose
from tracecad.router_exchange import dsn
from tracecad.schematic import generate_schematic

root = Path(os.environ["CASE_DIR"])
library = root / "Test.pretty"
library.mkdir(exist_ok=True)
(library / "Part.kicad_mod").write_text(
    '(footprint "Part" (layer "F.Cu") (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd"))'
    ' (pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu"))'
    ' (pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu")))'
)
os.environ["KICAD10_FOOTPRINT_DIR"] = str(root)
components = [
    {"ref": f"R{i}", "value": "test", "footprint": "Test:Part", "x": x, "y": 5,
     "rotation": 0, "pins": {"1": "SIGNAL", "2": "GND"}}
    for i, x in enumerate((4, 10, 16), 1)
]
design = {"name": "test", "width": 20, "height": 12, "layers": 4,
          "constraints": {}, "components": components}
pads = [{"net": net, "shape": box(x - .25, y - .25, x + .25, y + .25),
         "center": (x, y), "front": True, "through": False}
        for net, y in (("SIGNAL", 3), ("GND", 8)) for x in (3, 10, 17)]
pcb = root / "board.kicad_pcb"
schematic = root / "board.kicad_sch"
generate_pcb(design, pcb)
generate_schematic(design, schematic)
outputs = {
    "multilayer": json.dumps(route_multilayer(pads, [], 20, 12)),
    "pcb": pcb.read_text(),
    "router_exchange": dsn(design),
    "schematic": schematic.read_text(),
    "placement": json.dumps(propose(design, [])),
}
print(json.dumps({name: hashlib.sha256(value.encode()).hexdigest() for name, value in outputs.items()}))
'''
    digests = []
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "CASE_DIR": str(tmp_path)}
        result = subprocess.run([sys.executable, "-c", script], env=env, check=True, capture_output=True, text=True)
        digests.append(json.loads(result.stdout))
    assert digests[0] == digests[1]
