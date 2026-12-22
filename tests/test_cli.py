import argparse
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
    assert "TRACE_IDENTITY_DB" in result.stderr


def test_accounts_requires_database(tmp_path):
    result = invoke(tmp_path, "accounts", "migrate")
    assert result.returncode != 0
    assert "TRACE_IDENTITY_DB" in result.stderr


def test_serve_rejects_mixed_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_IDENTITY_DB", "postgresql://localhost/trace")
    monkeypatch.setenv("TRACE_TOKEN_FILE", str(tmp_path / "token"))
    result = invoke(tmp_path, "serve")
    assert result.returncode != 0
    assert "TRACE_TOKEN" in result.stderr


def test_identity_database_reads_secret_file(tmp_path, monkeypatch):
    from tracecad.cli import identity_database

    secret = tmp_path / "dsn"
    secret.write_text("postgresql://trace:secret@identity-db/trace\n")
    monkeypatch.delenv("TRACE_IDENTITY_DB", raising=False)
    monkeypatch.setenv("TRACE_IDENTITY_DB_FILE", str(secret))
    assert identity_database(argparse.ArgumentParser()) == "postgresql://trace:secret@identity-db/trace"


def test_identity_database_rejects_both_sources(tmp_path, monkeypatch):
    from tracecad.cli import identity_database

    monkeypatch.setenv("TRACE_IDENTITY_DB", "postgresql://localhost/trace")
    monkeypatch.setenv("TRACE_IDENTITY_DB_FILE", str(tmp_path / "dsn"))
    with pytest.raises(SystemExit):
        identity_database(argparse.ArgumentParser())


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
