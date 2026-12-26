"""The committed correction keeps the circuit's actual observation."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from coupling_fixtures import DRIVE, ExactCircuit, ScriptedGuest, coupling

import tracecad.sim.firmware.verify as verify_module
from tracecad.sim.firmware.corner import Loops, Setup
from tracecad.sim.firmware.history import PadChange
from tracecad.sim.firmware.lineage import _spell_pairs, match_refined
from tracecad.sim.firmware.margins import Margins
from tracecad.sim.firmware.variants import NOMINAL
from tracecad.sim.firmware.verify import Verification


def steps(initial, *jumps):
    points = [(0.0, initial)]
    for time_us, voltage in jumps:
        points.extend(((time_us * 1e-6 - 1e-10, points[-1][1]), (time_us * 1e-6 + 1e-10, voltage)))
    return [*points, (1.0, points[-1][1])]


@pytest.mark.parametrize("shifted", [True, False])
def test_nominal_corrected_solve(monkeypatch, shifted):
    levels = {name: {"volts": 1} for name in ("low", "high", "rising", "falling")}
    chip = coupling(step_ratio=2, pins=[
        {"gpio": 18, "pad": "30", "output": DRIVE},
        {"gpio": 35, "pad": "8", "input": levels},
    ])
    captured = []

    class CapturedMargins(Margins):
        def __init__(self, *args):
            super().__init__(*args)
            captured.append(self)

    monkeypatch.setattr(verify_module, "Margins", CapturedMargins)

    def answer(events):
        signal = next((event.at_ns for event in events if event.channel == "gpio35" and event.value), None)
        return [] if signal is None else [PadChange(150_000 if signal < 100_100 else 200_000, 18, "1", "N")]

    def make(variant):
        at = 100.15 if shifted and variant.refined else 100
        return ExactCircuit(chip, 0.03, lambda _: {"supply": steps(3.3), 35: steps(0.0, (at, 3.3))}, variant,
                            checks=lambda drives: [{"id": "always", "status": "pass", "drives": drives}])

    verification = Verification(Setup(chip, ScriptedGuest(chip, answer), make), 0.03)
    verification.verify()
    assert len(captured) == 1
    corrected = captured[0].corrected
    if shifted:
        assert corrected is not None
        drives = corrected.observation.solution.checks()[0]["drives"]
        assert drives[18][-1] == (pytest.approx(250e-6), "1")
    else:
        assert corrected is None


@pytest.mark.parametrize("sliding", [True, False])
def test_moved_solve_confirms_only_a_sliding_spell(sliding):
    supply = {"pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": [3.0, 3.6],
              "settle_s": 0.0, "below_range": {"longest_s": 100e-6, "reason": "test"}}
    chip = coupling(supply=supply, step_ratio=2, pins=[{"gpio": 18, "pad": "30", "output": DRIVE}])

    def make(variant):
        def lines(drives):
            at = drives[18][-1][0] * 1e6
            start = 300 + (at - 150 if sliding else (50 if at > 150.1 else 0))
            return {"supply": steps(3.3, (start, 2.5), (start + 20, 1.7))}
        return ExactCircuit(chip, 0.003, lines, variant)

    loops = Loops(Setup(chip, ScriptedGuest(chip, lambda _: [PadChange(150_000, 18, "1", "N")]), make), 0.003)
    nominal = loops.nominal.closure
    fixed = loops.solve(loops.circuit_for(NOMINAL), nominal)
    finer_run = replace(nominal.run, pads=tuple(replace(pad, at_ns=200_000) if pad.at_ns == 150_000 else pad
                                                 for pad in nominal.run.pads))
    finer = loops.solve(loops.circuit_for(NOMINAL), replace(nominal, run=finer_run))
    corrected, _ = loops.solve_moved(loops.nominal, replace(NOMINAL, moves={(18, 1): 100_000}))
    assert corrected.observation.view.waves is None
    result = match_refined(nominal, fixed, finer, corrected, tolerance_s=chip["tolerance_s"],
                           ratio=2, end_ns=nominal.horizon_ns, supply=supply)
    assert bool(result.spells) is sliding
    assert bool(result.unconfirmed_spells) is not sliding


def test_spell_pairs_do_not_take_another_boots_position():
    def closure(starts):
        view = SimpleNamespace(on=((0, 50e-6), (100e-6, 150e-6)), waves=None, _spell_starts=starts)
        return SimpleNamespace(observation=SimpleNamespace(view=view), run=SimpleNamespace(pads=()), inputs=(), horizon_ns=200_000)

    nominal = closure(((10_000, 0), (110_000, 1)))
    finer = closure(((110_000, 1),))
    pairs, unconfirmed = _spell_pairs(nominal, nominal, finer, nominal, {0: 0, 1: 1}, tolerance_ns=1000,
                                      ratio=2, end_ns=200_000, supply={}, spell_evidence=None)
    assert pairs == {110_000: 110_000}
    assert unconfirmed == {10_000}
