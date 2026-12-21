import json
import os
import re

import pytest

from tracecad.cli import example
from tracecad.jobs import Jobs
from tracecad.store import Store

pytestmark = pytest.mark.skipif(
    not os.getenv("KICAD_CLI") or not os.getenv("KICAD10_FOOTPRINT_DIR"),
    reason="requires native KiCad and footprint libraries",
)

GARAGE_FOOTPRINTS = 55
CONTACT_NETS = ["DOOR_A", "DOOR_B", "LIGHT_A", "LIGHT_B", "LOCK_A", "LOCK_B"]


def test_native_garage_generates_fully_routed_board_without_violations(tmp_path):
    store = Store(tmp_path / "store")
    project = store.save(example("garage-controller"), None)

    generation_errors = [f for f in project["findings"] if f.get("severity") == "error"]
    assert not generation_errors, generation_errors
    assert not any(f["code"] == "routing_stale" for f in project["findings"])

    source = store.source(project["name"], project["revision"])
    board = (source / "board.kicad_pcb").read_text()
    assert board.count("(footprint ") == GARAGE_FOOTPRINTS
    for net in CONTACT_NETS:
        assert re.search(rf'\(net \d+ "{net}"\)', board), net

    jobs = Jobs(store)
    queued = jobs.submit(project["name"], project["revision"], "checks")
    assert jobs.run_once()
    key = project["name"], queued["id"]
    result = jobs.get(*key)
    assert result["status"] == "ready", [
        f for f in result["findings"] if f.get("severity") == "error"
    ][:20]

    drc = json.loads(jobs.file(*key, "drc.json").read_text())
    erc = json.loads(jobs.file(*key, "erc.json").read_text())
    assert not drc["unconnected_items"], drc["unconnected_items"][:10]
    assert not drc["violations"], drc["violations"][:10]
    assert not drc["schematic_parity"], drc["schematic_parity"][:10]
    assert not [v for sheet in erc["sheets"] for v in sheet["violations"]]
