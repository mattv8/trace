"""Check order coverage without changing the search."""

from collections.abc import Callable, Sequence

from .corner import Comparison
from .history import Doubt
from .lineage import placed_order
from .variants import Change, Fact, Pair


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
