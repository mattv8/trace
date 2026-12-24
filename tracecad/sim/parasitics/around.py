"""What copper around a route over a plane could do to its loops: take inductance from them, and add loss.

Every track counts along the line for which its inductance counts, which in a pad ends at the centre, and every stretch of
it with its own surroundings. So nothing is averaged over a part that does not count.
"""

import math
from collections.abc import Iterable, Mapping
from dataclasses import replace

from .layout import Track
from .linear import Matrix, plus
from .lines import MU0, mean_log_distance
from .loops import Conductors
from .neighbours import Neighbours
from .pairs import Pair, between, lost_together, side_by_side
from .partial import Piece
from .returns import Plane

_NO_CURRENT = 1e-6  # Of one ampere.


class Around:
    """One network of a net over a plane, among all other copper."""

    def __init__(self, copper: Conductors, plane: Plane, heights: Mapping[str, float], neighbours: Neighbours):
        self._copper, self._plane, self._heights, self._neighbours = copper, plane, heights, neighbours
        # Values and currents run over the parts of all tracks first, and then over those of all vias.
        self._parts, self._barrels = copper.parts, _upright(copper.pieces, plane)
        owners = [part.edge for part in self._parts] + [index for _, indices in self._barrels for index in indices]
        self._currents = [[row[index] for index in owners] for row in copper.fast]
        self._pairs = side_by_side([(place, part.track) for place, part in enumerate(self._parts)], heights)

    def taken(self) -> Matrix:
        """H that other nets' copper could take from the loops if every piece of it were a closed turn."""
        return self._with_pairs(self._taken_from_pieces(), self._shared())

    def least_inductance(self) -> Matrix:
        """H that the loops keep with every other piece of copper as a closed turn, and all current of their own where it
        stores the least energy: on the surfaces of the tracks, and all over their pads and turns."""
        lost = self._taken_from_pieces()
        crowding = [0.0] * len(lost)
        for place, (_, track, scale) in enumerate(self._parts):
            surface = self._neighbours.surface_inductance(track)
            crowding[place] = max(0.0, self._even_inductance(track) - surface) * track.length * 1e-3 * scale
            lost[place] += self._neighbours.spread(track) * scale
        kept = self._copper.inductance(self._copper.fast)
        for taken in (self._copper.combined(crowding, self._currents), self._summed([(pair, pair.eased) for pair in self._pairs]),
                      self._with_pairs(lost, self._shared())):
            kept = plus(kept, taken, -1.0)
        return kept

    def detours(self) -> Matrix:
        """H that the loops gain at most where current follows the copper to a track that leaves its pad far from the middle,
        and not the straight line from node to node."""
        longer = [0.0] * len(self._currents[0])
        for place, (_, track, scale) in enumerate(self._parts):
            longer[place] = self._even_inductance(track) * track.length * 1e-3 * (1 - scale)
        return self._copper.combined(longer, self._currents)

    def added_loss(self) -> Matrix:
        """Loss in other nets' copper if all of it were closed turns, in ohms at the highest frequency."""
        losses = [0.0] * len(self._currents[0])
        for place, part in enumerate(self._parts):
            losses[place] = self._neighbours.added_loss(part.track) * part.track.length * 1e-3
        return self._with_pairs(losses)

    def crowded_squares(self) -> Matrix:
        """Squares of copper that the net's own tracks lose more where they run side by side."""
        return self._summed([(pair, pair.squares) for pair in self._pairs])

    def cause(self, loop: int) -> str | None:
        """The copper that takes most from one loop."""
        used = [abs(current) > _NO_CURRENT for current in self._currents[loop]]
        lost = [value * current**2 for value, current in zip(self._taken_from_pieces(), self._currents[loop])]
        count = len(self._parts)
        if sum(lost[count:]) > sum(lost) / 2:
            barrels = (barrel for barrel, indices in self._barrels for _ in indices)
            return self._neighbours.strongest_holes([barrel for barrel, flows in zip(barrels, used[count:]) if flows])
        there, back = ([part.track for part, flows in zip(self._parts, used) if flows and (part.edge < self._copper.outward) == own]
                       for own in (True, False))
        return self._neighbours.longest_beside(there) or self._neighbours.longest_beside(back)

    def _taken_from_pieces(self) -> list[float]:
        return [*(self._neighbours.taken_from_track(part.track) * part.scale for part in self._parts),
                *(self._neighbours.taken_from_via(barrel) / len(indices) for barrel, indices in self._barrels for _ in indices)]

    def _shared(self) -> list[float]:
        """H that the tracks of every pair share, for currents in the same direction."""
        return [abs(pair.mutual * pair.alignment) * pair.length for pair in self._pairs]

    def _with_pairs(self, losses: list[float], shared: list[float] | None = None) -> Matrix:
        """Losses per piece between terminals, with what tracks side by side lose more together."""
        places = [(pair.first, pair.second, pair.alignment) for pair in self._pairs]
        together = lost_together(losses, self._currents, places, shared or [math.inf] * len(places))
        return plus(self._copper.combined(losses, self._currents), together)

    def _summed(self, forms: list[tuple[Pair, Matrix]]) -> Matrix:
        result = [[0.0] * len(self._currents) for _ in self._currents]
        for pair, form in forms:
            result = plus(result, between(self._currents, (pair.first, pair.second, pair.alignment), form), pair.length)
        return result

    def _even_inductance(self, track: Track) -> float:
        """H/m with current spread evenly over the track, returning in the middle of the plane."""
        thickness = self._neighbours.thickness(track.layer)
        own = mean_log_distance(0.0, 0.0, track.width + thickness, track.width + thickness)
        image = mean_log_distance(0.0, 2 * abs(self._heights[track.layer]), track.width, track.width)
        return MU0 / (2 * math.pi) * (image - own)


def _upright(pieces: Iterable[Piece], plane: Plane) -> list[tuple[Piece, list[int]]]:
    """Every via on either side of the plane as one piece, because another via links its parts together, and their indices."""
    places: dict[tuple, list[tuple[int, Piece]]] = {}
    for index, piece in enumerate(pieces):
        if piece.vertical:
            (x, y, upper), (_, _, lower) = piece.start, piece.end
            places.setdefault((x, y, (upper + lower) / 2 > plane.depth), []).append((index, piece))
    barrels = []
    for (x, y, _), parts in places.items():
        ends = [end[2] for _, piece in parts for end in (piece.start, piece.end)]
        barrels.append((replace(parts[0][1], start=(x, y, min(ends)), end=(x, y, max(ends))), [index for index, _ in parts]))
    return barrels
