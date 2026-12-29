from dataclasses import replace
from types import SimpleNamespace

import pytest

from tests.test_coupling_chip import ENABLE, HORIZON_S, STEADY, US, declaration, waves
from tracecad.sim.firmware.chip import ChipBoundary, placed_time
from tracecad.sim.firmware.enactment import unmatched_orders
from tracecad.sim.firmware.variants import Change, Pair, Variant


@pytest.mark.parametrize(("moved_s", "moved_first", "expected_s"), [
    (15e-9, True, 9e-9),
    (8e-9, True, 8e-9),
    (5e-9, False, 11e-9),
    (12e-9, False, 12e-9),
])
def test_placed_time_moves_only_when_needed(moved_s, moved_first, expected_s):
    assert placed_time(moved_s, 10e-9, 1, moved_first) == pytest.approx(expected_s, abs=1e-18)


@pytest.mark.parametrize("first_index", [0, 1])
def test_pair_placement_retains_raw_and_physical_switches(first_index):
    enable = [(0, 3.3), (0.05 - 1e-9, 3.3), (0.05 + 1e-9, 0.0), (HORIZON_S, 0.0)]
    rise = 0.05 + 1.5 * US
    pin = [(0, 0.0), (rise - 1e-9, 0.0), (rise + 1e-9, 3.3), (HORIZON_S, 3.3)]
    chip = {"enable": {"pad": "8", "thresholds": ENABLE, "minimum_low_s": 0.0}}
    pair = Pair(Change("enable", 0), Change("gpio34", 0), at_s=0.0)
    first = pair.outcomes[first_index]
    view = ChipBoundary(declaration(**chip), HORIZON_S, Variant("test", {pair: first})).observe(
        waves(STEADY, enable, pin)
    )

    placement = view._placed_pairs[pair]
    assert (placement.first, placement.fixed, placement.moved) == (first, pair.one, pair.two)
    assert placement.lead_ns == (2000 if first == pair.two else 1)
    assert placement.moved_to_s == placed_time(placement.moved_from_s, placement.anchor_s, placement.lead_ns, first == pair.two)
    assert view._raw_switches[pair.two].time_s == pytest.approx(rise, abs=1e-9)
    assert {Change(channel, number): at for channel, switches in view.switches.items()
            for number, at, _ in switches}[pair.two] == placement.moved_to_s
    assert replace(view, _raw_switches={}, _placed_pairs={}) == view
    assert "_placed_pairs" not in repr(view)


def test_coverage_is_per_finding_and_needs_a_confirmed_credited_loop(monkeypatch):
    pair = Pair(Change("gpio34", 0), Change("gpio35", 0), at_s=0.25)
    first = SimpleNamespace(open_facts=[pair])
    second = SimpleNamespace(open_facts=[pair])
    a = SimpleNamespace(open_facts=[])
    b = SimpleNamespace(open_facts=[])
    credited = {(id(first), id(a), pair.one), (id(first), id(b), pair.one),
                (id(second), id(a), pair.one), (id(second), id(b), pair.two)}
    confirmed = {(id(first), id(b))}
    monkeypatch.setattr("tracecad.sim.firmware.enactment.placed_order",
                        lambda pair, base, item, *, tolerance_s: (id(base), id(item)) in confirmed)
    doubts = unmatched_orders([first, second, a, b], lambda item, base, pair, way: (id(base), id(item), way) in credited, 1e-6)
    assert len(doubts) == 1
    assert doubts[0].start_s == 0.25
    assert doubts[0].text == ("no loop that was credited with gpio34 before gpio35 at 0.25 s was shown "
                              "to place them in that order, so nobody tried that order")


def test_no_legacy_credit_produces_no_new_reason(monkeypatch):
    pair = Pair(Change("gpio34", 0), Change("gpio35", 0), at_s=0.25)
    finding = SimpleNamespace(open_facts=[pair])
    monkeypatch.setattr("tracecad.sim.firmware.enactment.placed_order",
                        lambda *args, **kwargs: pytest.fail("an uncredited loop was inspected"))
    assert unmatched_orders([finding], lambda *args: False, 1e-6) == []


def test_a_triple_setting_cached_for_one_finding_does_not_settle_another():
    from tracecad.sim.firmware.enactment import unmatched_triples
    from tracecad.sim.firmware.variants import Triple, TripleOrder

    order = TripleOrder((0, 1, 2))
    changes = (Change("detector", 0), Change("enable", 0), Change("detector", 1))
    first = Triple(changes, (order,), at_s=0.25)
    later = replace(first, at_s=0.75)
    base_one = SimpleNamespace(found_facts=[first], variant=Variant("first"))
    base_two = SimpleNamespace(found_facts=[later], variant=Variant("second"))
    cached = SimpleNamespace(found_facts=[first], variant=Variant("cached", {first: order}))

    def settles(item, base, fact, choice):
        assert fact == first and choice == order
        return item is cached and base is not base_two

    doubts = unmatched_triples([base_one, base_two, cached], settles)
    assert [doubt.start_s for doubt in doubts] == [0.75]
