import json
import os
import subprocess

import pytest

from tracecad.store import Store


def invoke(directory, *args):
    return subprocess.run(["tracecad", *args], env={**os.environ, "TRACE_HOME": str(directory),
                          "TRACE_TOKEN": ""}, timeout=30, capture_output=True, text=True, check=False)


def test_demo_integrates_power_and_usb_without_overwriting(tmp_path):
    result = invoke(tmp_path, "demo")
    assert result.returncode == 0, result.stderr
    store = Store(tmp_path)
    garage = store.inspect("garage-controller")
    refs = {p["ref"] for p in garage["design"]["components"]}
    assert {"U1", "U2", "U3", "K1", "K2", "K3", "J1", "J2", "J3"} <= refs
    assert garage["jobs"][0]["kind"] == "preview"
    assert invoke(tmp_path, "demo").returncode == 0
    assert store.inspect("garage-controller") == garage


def test_serve_blocks_unauthenticated_external_address(tmp_path):
    result = invoke(tmp_path, "serve", "--host", "0.0.0.0")
    assert result.returncode != 0
    assert "TRACE_TOKEN" in result.stderr


@pytest.mark.skipif(not os.getenv("KICAD_CLI"), reason="requires KiCad")
def test_native_garage_footprints_parse(tmp_path):
    from tracecad.cli import example

    store = Store(tmp_path)
    project = store.save(example("garage-controller"), None)
    if os.getenv("KICAD10_FOOTPRINT_DIR"):
        assert not [item for item in project["findings"] if item["code"] in {
            "placement_overlap", "placement_out_of_bounds", "placement_keepout", "footprint_unavailable"
        }]
    board = store.source(project["name"], project["revision"]) / "board.kicad_pcb"
    report = tmp_path / "report.json"
    subprocess.run([os.environ["KICAD_CLI"], "pcb", "drc", "--format", "json",
                    str(board), "-o", str(report)], timeout=30, check=True)
    if os.getenv("KICAD10_FOOTPRINT_DIR"):
        violations = {item["type"] for item in json.loads(report.read_text())["violations"]}
        assert not violations.intersection({"shorting_items", "copper_edge_clearance", "courtyards_overlap"})


@pytest.mark.skipif(not os.getenv("KICAD_CLI"), reason="requires KiCad")
def test_native_led_preview_and_fabrication(tmp_path):
    from tracecad.cli import example
    from tracecad.jobs import Jobs

    store = Store(tmp_path)
    project = store.save(example("led-circuit"), None)
    jobs = Jobs(store)
    for kind, files in [
        ("preview", ["schematic.svg", "pcb.svg", "top.png", "board.glb"]),
        ("manufacturing", ["pcbway-review.zip", "board.step", "bom.csv", "position.csv"]),
    ]:
        job = jobs.submit("led-circuit", project["revision"], kind)
        assert jobs.run_once()
        result = jobs.get("led-circuit", job["id"])
        assert result["status"] != "failed", result["findings"][:10]
        for file in files:
            assert jobs.file("led-circuit", job["id"], file).stat().st_size > 0
