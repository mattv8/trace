"""Settled orders survive transient crowded observations."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from coupling_fixtures import (
    EXACT_LEVELS,
    ExactCircuit,
    ScriptedGuest,
    coupling,
    exact_loop,
)
from test_coupling_chip import HORIZON_S, US, declaration, events, waves
from test_coupling_soundness import chip as two_inputs
from test_coupling_soundness import edge, stays_low

from tracecad.sim.firmware.chip import ChipBoundary
from tracecad.sim.firmware.corner import limits, other_edges
from tracecad.sim.firmware.history import PadChange
from tracecad.sim.firmware.loop import HistoryChanged, close
from tracecad.sim.firmware.margins import Margins
from tracecad.sim.firmware.variants import Change, Pair, Variant


def observation(*, crowded=True, margin=False, detector_us=137.15):
    supply_spec = {"pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": [2.4, 3.6],
                   "settle_s": 0.0, "detector_v": [2.8]}
    supply = [(0, 3.3), ((detector_us - 0.001) * US, 3.3), ((detector_us + 0.001) * US, 2.6), (HORIZON_S, 2.6)]
    enable = [(0, 3.3), (137.999 * US, 3.3), (138.001 * US, 0), (HORIZON_S, 0)]
    pin_at = (138.5 if crowded else 145) * US
    pin = [(0, 0), (pin_at - 0.001 * US, 0), (pin_at + 0.001 * US, 3.3), (HORIZON_S, 3.3)]
    pair = Pair(Change("detector", 0), Change("enable", 0), 0)
    variant = Variant("test", {pair: pair.two})
    if margin:
        variant = replace(variant, margin=True)
    chip = ChipBoundary(declaration(supply=supply_spec, enable={"pad": "8", "thresholds": {
        name: {"volts": 1.65} for name in ("low", "high", "falling", "rising")}, "minimum_low_s": 0}), HORIZON_S, variant)
    return chip.observe(waves(supply, enable, pin))


def test_settled_pair_stays_placed_in_crowded_group():
    view = observation()
    assert events(view, "detector") == [(0, "detector", 1)]
    assert any("more than two changes can come in more orders" in doubt.text for doubt in view.doubts)


def test_empty_margin_move_does_not_keep_crowded_order():
    view = observation(margin=True)
    assert len(events(view, "detector")) == 2


def test_empty_margin_replay_reports_detector_other_edges():
    def closure(view):
        return SimpleNamespace(observation=SimpleNamespace(events=view.events, view=view),
                               solution=SimpleNamespace(checks=list), inputs=view.events)

    usual = closure(observation(crowded=False, detector_us=137.15))
    moved = closure(observation(margin=True, detector_us=136.85))
    hidden = closure(observation(detector_us=136.85))
    assert "detector" in other_edges(usual, moved, 100_000_000)
    assert "detector" not in other_edges(usual, hidden, 100_000_000)

    reasons = []
    item = SimpleNamespace(closure=usual)
    loop = SimpleNamespace(item=item, pads=SimpleNamespace(unseen_s=US), schedule={}, kinds={}, usual=[])
    judge = Margins.__new__(Margins)
    judge._rates = {}
    judge._loops = SimpleNamespace(nominal=item, limits=SimpleNamespace(until_ns=100_000_000), reasons=reasons,
                                   add=lambda at, text: reasons.append((at, text)))
    judge._holds(loop, moved, "all outputs come together")
    assert len(reasons) == 1
    assert "detector and gpio34 may see other edges" in reasons[0][1]


def test_margin_task_factory_marks_empty_move(monkeypatch):
    item = SimpleNamespace(variant=Variant("settled"))
    loop = SimpleNamespace(item=item, usual=[], corrected_ns={}, kinds={}, schedule={}, around_ns={},
                           moves=lambda _: {}, pads_after=lambda *_: ())
    judge = Margins.__new__(Margins)
    monkeypatch.setattr(judge, "_prepared", lambda *_: loop)
    monkeypatch.setattr(judge, "_pre_reasons", lambda *_: ())
    monkeypatch.setattr(judge, "_history_of", lambda *_: ())
    monkeypatch.setattr(judge, "_is_known", lambda *_: False)
    tasks = []
    judge._stage_item(item, None, True, set(), tasks)
    assert len(tasks) == 1
    assert tasks[0].variant.margin
    assert tasks[0].variant.moves == {}
    assert tasks[0].variant.shortest_ns == 0


@pytest.mark.parametrize("times_us", [(100, 101.8, 103.6), (506.3, 506.5, 506.7)])
def test_no_placement_for_a_distant_pair_or_an_unjudged_group(times_us):
    base = two_inputs(EXACT_LEVELS, EXACT_LEVELS)
    chip = coupling(pins=[*base["pins"], {"gpio": 36, "pad": "11", "input": EXACT_LEVELS}])
    pair = Pair(Change("gpio34", 0), Change("gpio36", 0), 0)
    variant = Variant("test", {pair: pair.two})
    lines = {"supply": [(0, 3.3), (1, 3.3)],
             **{gpio: edge(time * US) for gpio, time in zip((34, 35, 36), times_us, strict=True)}}
    guest = ScriptedGuest(chip, lambda _: [])
    view = ExactCircuit(chip, 500 * US, lambda _: lines, variant).solve(guest.idle, ()).view
    assert view.switches["gpio36"][0][1] == pytest.approx(times_us[2] * US, abs=1e-9)


def scenario(persistent=False):
    supply_spec = {"pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": [2.4, 3.6],
                   "settle_s": 0.0, "detector_v": [2.8]}
    thresholds = {name: {"volts": 1.65} for name in ("low", "high", "falling", "rising")}
    chip = declaration(supply=supply_spec, enable={"pad": "8", "thresholds": thresholds, "minimum_low_s": 0})

    def answer(inputs):
        off = next((event.at_ns for event in inputs if event.channel == "enable" and event.value == 0), None)
        return [PadChange(50_000, 18, "1", "N"), *([PadChange(off, 18, "Z", "N")] if off else [])]

    def lines(drives):
        driven_at_off = next((level for time, level in reversed(drives[18]) if time <= 138 * US), "Z") == "1"
        pin_at = (138.5 if persistent or driven_at_off else 145) * US
        return {"supply": [(0, 3.3), (137.149 * US, 3.3), (137.151 * US, 2.6), (1, 2.6)],
                "enable": [(0, 3.3), (137.999 * US, 3.3), (138.001 * US, 0), (1, 0)],
                34: [(0, 0), (pin_at - 0.001 * US, 0), (pin_at + 0.001 * US, 3.3), (1, 3.3)]}

    guest = ScriptedGuest(chip, answer)
    nominal = close(guest, ExactCircuit(chip, HORIZON_S, lines), limits(chip, HORIZON_S))
    pair = Pair(Change("detector", 0), Change("enable", 0), 0)
    variant = Variant("enable before detector", {pair: pair.two})
    return chip, guest, lines, nominal, variant, answer


def test_reset_removes_third_edge_and_loop_closes(monkeypatch):
    chip, guest, lines, nominal, variant, _ = scenario()
    circuit = ExactCircuit(chip, HORIZON_S, lines, variant)
    with monkeypatch.context() as old:
        old.setattr(ChipBoundary, "_keep_orders", lambda *_: None)
        with pytest.raises(HistoryChanged):
            close(guest, circuit, limits(chip, HORIZON_S), nominal)
    closure = close(guest, circuit, limits(chip, HORIZON_S), nominal)
    assert closure.unfinished is None
    assert not closure.observation.view.doubts


def test_persistent_third_edge_changes_unchecked_event_history(monkeypatch):
    chip, _, lines, _, _, answer = scenario(persistent=True)
    with monkeypatch.context() as old:
        old.setattr(ChipBoundary, "_keep_orders", lambda *_: None)
        before = exact_loop(chip, answer, HORIZON_S, lines)
    after = exact_loop(chip, answer, HORIZON_S, lines)
    assert before["status"] == after["status"] == "inconclusive"
    assert before["reasons"] == after["reasons"]
    assert any(item["finished"] and not item["same_events"] and item["problem"] == "leads to another conclusion"
               for item in after["variants"])


def test_other_conclusion_names_the_settled_order():
    def answer(inputs):
        order = [event.channel for event in inputs if event.value and event.channel.startswith("gpio")]
        return [PadChange(300_000, 18, "1", "N")] if order[:2] == ["gpio35", "gpio34"] else []

    corner = exact_loop(two_inputs(), answer, 500 * US,
                        lambda _: {"supply": [(0, 3.3), (1, 3.3)], 34: edge(100 * US), 35: edge(100.5 * US)},
                        checks=stays_low)
    assert corner["status"] == "inconclusive"
    assert any("gpio35 before gpio34" in reason["text"] and "leads to another conclusion" in reason["text"]
               for reason in corner["reasons"])
