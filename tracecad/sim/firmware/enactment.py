"""Check order coverage without changing the search."""

from collections.abc import Callable, Sequence

from .corner import Comparison
from .history import Doubt
from .lineage import placed_order
from .variants import Change, Choice, Fact, Pair, Triple


def unmatched_orders(items: Sequence[Comparison], settles: Callable[[Comparison, Comparison, Fact, Change], bool],
                     tolerance_s: float) -> list[Doubt]:
    """Find credited orders for which no credited loop confirms its placement."""
    unmatched: dict[Pair, Doubt] = {}
    for finding in items:
        for pair in (fact for fact in finding.open_facts if isinstance(fact, Pair)):
            for order in pair.outcomes:
                credited = [item for item in items if settles(item, finding, pair, order)]
                if credited and not any(placed_order(pair, finding, item, tolerance_s=tolerance_s) is True for item in credited):
                    text = (f"no loop that was credited with {order.channel} before {pair.other(order).channel} "
                            f"at {pair.at_s:.9g} s was shown to place them in that order, so nobody tried that order")
                    doubt = Doubt(pair.at_s, text)
                    if pair not in unmatched or doubt.start_s < unmatched[pair].start_s:
                        unmatched[pair] = doubt
    return list(unmatched.values())


def unmatched_triples(items: Sequence[Comparison], settles: Callable[[Comparison, Comparison, Fact, Choice], bool]) -> list[Doubt]:
    """A cached setting is no proof for a finding; audit every required witness at balance."""
    unmatched = []
    for finding in items:
        for triple in sorted((fact for fact in finding.found_facts if isinstance(fact, Triple)), key=str):
            if (chosen := finding.variant.settled.get(triple)) is not None:
                missing = [] if settles(finding, finding, triple, chosen) else [chosen]
            else:
                missing = [order for order in triple.outcomes if not any(settles(item, finding, triple, order) for item in items)]
            if missing:
                unmatched.append(Doubt(triple.at_s, f"no verified joint placement for {triple.named(missing[0])} "
                                       f"in the finding loop with {finding.variant.name} ({len(missing)} missing)"))
    return unmatched
