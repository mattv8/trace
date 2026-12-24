"""The command line of the closed loop, with a stand-in for the emulator."""

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from coupling_fixtures import InvertingGuest, coupling, rc_design

from tracecad.sim.firmware import command, esp32
from tracecad.sim.firmware.circuit import BenchCircuit

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
HORIZON_S = 0.001


@pytest.fixture(name="project")
def fixture_project(tmp_path, monkeypatch):
    """A design file with a reviewed ESP32 module, whose firmware only turns its output on."""
    class Guest(InvertingGuest):
        def __init__(self, firmware, chip, horizon_s):
            super().__init__(horizon_ns=round(horizon_s * 1e9))

        def run(self, inputs):
            run = super().run(inputs)
            return type(run)(run.pads[:2])

    monkeypatch.setattr(esp32, "Esp32Firmware", lambda *_, **__: None)
    monkeypatch.setattr(esp32, "Esp32Guest", Guest)

    def write(limit=None):
        design = rc_design(duration_s=HORIZON_S, step_s=4e-6)
        design["components"][0] |= {"mpn": "ESP32-MINI-1-N4", "value": "ESP32-MINI-1-N4"}
        spec = design["simulation_spec"]
        spec["couplings"] = [coupling(target="esp32-mini-1-n4")]
        if limit is not None:
            spec["requirements"] = {"r": "test"}
            spec["testbenches"][0]["assertions"] = [
                {"id": "charged", "requirement": "r", "probe": "sense", "metric": "max", "maximum": limit}]
        path = tmp_path / "design.json"
        path.write_text(json.dumps(design))
        (tmp_path / "flash.bin").write_bytes(b"")
        return [str(path), "--flash", str(tmp_path / "flash.bin"), "--image", "unused"]

    return write


@pytest.mark.parametrize("limit, status", [(None, 0), (3.0, 0), (1.0, 1)])
def test_exit_status_needs_a_closed_loop_and_passing_checks(project, capsys, limit, status):
    assert command.main(project(limit)) == status
    verdict = json.loads(capsys.readouterr().out)
    assert verdict["status"] == "closed"
    assert verdict["qualifying"] is False


def test_verdict_is_short_and_the_report_is_complete(project, capsys, tmp_path):
    command.main([*project(), "--report", str(tmp_path / "report.json"), "--corner", "nominal"])
    (short,) = json.loads(capsys.readouterr().out)["corners"]
    (complete,) = json.loads((tmp_path / "report.json").read_text())["corners"]
    assert "inputs" not in short
    assert short["estimates"] == complete["estimates"]
    assert short["refinement"] == complete["refinement"]
    assert short["coverage"] == complete["coverage"]
    assert short["coverage"]["verified_observations"] == complete["effort"]["solver_runs"]
    assert [row["drive"] for row in complete["outputs"]] == ["Z", "1"]


@pytest.mark.parametrize("names", [("stale",), ("stale", "valid")])
def test_empty_checks_from_an_invalid_corner_cannot_make_the_command_succeed(project, capsys, monkeypatch, names):
    arguments = project()
    path = Path(arguments[0])
    design = json.loads(path.read_text())
    design["simulation_spec"]["testbenches"][0]["corners"] = [{"id": name} for name in names]
    path.write_text(json.dumps(design))
    solve = BenchCircuit.solve

    def observed(circuit, run, inputs):
        result = solve(circuit, run, inputs)
        return replace(result, end_s=HORIZON_S / 2) if circuit._corner == "stale" else result

    monkeypatch.setattr(BenchCircuit, "solve", observed)
    assert command.main(arguments) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "inconclusive"
    stale, *others = report["corners"]
    assert stale["checks"] == [] and stale["reasons"] and stale["status"] == "inconclusive"
    assert "refinement" not in stale and "coverage" not in stale
    assert [row["status"] for row in others] == ["closed"] * (len(names) - 1)


@pytest.mark.parametrize("changes, message", [
    (["--coupling", "other"], "NO_COUPLING"), (["--corner", "other"], "UNKNOWN_CORNER"), (["--flash", "missing"], "missing"),
    (["--solvers", "0"], "budget.solvers")])
def test_wrong_requests_are_explained(project, capsys, changes, message):
    with pytest.raises(SystemExit) as stopped:
        command.main([*project(), *changes])
    assert stopped.value.code == 2
    assert message in capsys.readouterr().err
