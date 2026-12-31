"""A bench whose steps may be so long that the solver cannot take the short ones that a part needs."""

import shutil

import pytest
from test_device_supervisor import _supervised
from test_sim_allowance import Allowed

from tracecad.sim import service
from tracecad.sim.backends import ngspice

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
FAST = {"glitch_immunity": 1e-6, "assertion_delay": 3e-6}  # Decides within 0.38 ns.
NOTE = "U1: the solver may stop at a short event here"


def _with_steps(longest: float, allowance=None) -> dict:
    """One dip of 100 us in a run of 20 steps."""
    dip = [(0.0, 3.3), (10 * longest, 2.6), (10 * longest + 1e-4, 3.3)]
    return service.run(_supervised("tlv803ea29", dip, parameters=FAST, duration_s=20 * longest, step_s=longest), {}, allowance)


@pytest.mark.parametrize(("longest", "noted"), [(0.1, False), (0.5, True)])
def test_a_bench_with_very_long_steps_names_the_part_and_the_step_that_it_needs(longest, noted):
    report = _with_steps(longest)
    notes = [line for line in report["limitations"] if line.startswith(NOTE)]
    assert report["status"] == "simulated"
    assert bool(notes) is noted
    assert all("a step may last 0.5 s" in note and "set max_step_s to 0.1 s or less" in note for note in notes)


@pytest.mark.parametrize("metered", [False, True])
def test_a_run_that_stopped_still_shows_the_note(tmp_path, monkeypatch, metered):
    def fail(*args, **kwargs):
        raise ngspice.TimestepTooSmall()

    if metered:
        monkeypatch.setattr("tracecad.sim.metered._Solver.run", fail)
    else:
        monkeypatch.setattr(ngspice, "run_sensed", fail)
    report = _with_steps(0.5, Allowed(tmp_path) if metered else None)
    assert report["status"] == "unavailable"
    assert report["diagnostics"][-1]["code"] == "CONVERGENCE"
    assert "Timestep too small" in report["diagnostics"][-1]["message"]
    assert report["checks"] == report["traces"] == report["x"] == []
    assert any(line.startswith(NOTE) for line in report["limitations"])
