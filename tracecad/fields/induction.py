"""Eddy currents in planes: how the return current leaves its resistive path and gathers under the tracks.

The unknown currents close on themselves: a stream function on every plane, and loops through two connections between copper
layers. With resistance R and inductance M between them, x + 1 / R d(M x) / dt follows from the changing circuit currents.
R and M do not depend on frequency. Solutions at a few real rates s of (R + s M) x = b span a small space that holds the
answer at every frequency and in time, with the error that a further rate shows.
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

import numpy as np
from scipy import linalg, sparse

from .crew import side_by_side
from .kernels import Space, between_cells
from .raster import OUTSIDE, Grid, Sheet

MU0_PER_MM = 4e-10 * np.pi
_THICKNESS_DISTANCE = 0.2235  # Mean logarithmic distance of a line from itself: exp(-1.5).
_SAME_DIRECTION = 1e-7  # Below this share two directions of a search count as one.
_MOST_STEPS = 300
_PROGRESS = 0.1
_COMPLEX = 8  # Bytes of a number in single precision.
_TRANSFORMS = 3


@dataclass(frozen=True)
class Plane:
    """A copper layer with the depth of its middle, its thickness in mm and its resistance in ohm per square."""

    copper: Sheet
    depth: float
    thickness: float
    sheet_ohm: float


@dataclass(frozen=True)
class Loops:
    """Currents through two connections each. `paths` holds their amperes on the faces of all planes.

    `other_paths` holds those in copper off the grid, which act on the planes but whose resistance is in `resistance`.
    `through_holes` tells the amperes of each loop in every hole.
    `estimate` is roughly what the planes leave of each loop: ohm and henry.
    """

    paths: sparse.csr_array
    other_paths: sparse.csr_array
    through_holes: np.ndarray
    resistance: np.ndarray
    inductance: np.ndarray
    estimate: tuple[np.ndarray, np.ndarray]

    @property
    def count(self) -> int:
        return self.paths.shape[1]


class Eddies:
    """The system above for one board. Currents are arrays [x or y, plane, i, j] of amperes through the faces of cells."""

    def __init__(self, grid: Grid, planes: Sequence[Plane], loops: Loops | None = None, steady: Collection[int] = ()):
        """Planes in `steady` keep their resistive current and have no eddies."""
        nx, ny = grid.size
        self.grid, self.planes, self.loops = grid, planes, loops
        self.shape = (2, len(planes), nx + 1, ny + 1)
        self._space = Space((nx + 1, ny + 1), grid.pitch)
        self._ohm = np.zeros(self.shape, np.float32)
        numbers, self._corners = [], 0
        for index, plane in enumerate(planes):
            for axis, share in enumerate((plane.copper.open_x, plane.copper.open_y)):
                place = self._ohm[axis, index, :share.shape[0], :share.shape[1]]
                np.divide(plane.sheet_ohm, share, out=place, where=share > 0)
            groups = np.full((nx + 1, ny + 1), OUTSIDE) if index in steady else plane.copper.groups()
            numbers.append(np.where(groups == OUTSIDE, OUTSIDE, groups + self._corners))
            self._corners += int(groups.max()) + 1
        self._group = np.stack(numbers)
        self._sharing = np.bincount(self._group.ravel() + 1, minlength=self._corners + 1)[1:]
        self._kernels = self._inductances()
        if loops:
            self._all_paths = sparse.csr_array(loops.paths + loops.other_paths)
            self._from_paths, self._from_all_paths = sparse.csr_array(loops.paths.T), sparse.csr_array(self._all_paths.T)
        self._active = self._planes_with_eddies()
        self.unknowns = self._corners + (loops.count if loops else 0)

    @property
    def part_bytes(self) -> int:
        """What the work on one vector of unknowns holds at once, mostly the transforms of both components on every plane."""
        return _TRANSFORMS * _COMPLEX * 2 * len(self.planes) * self._space.frequencies

    def _planes_with_eddies(self) -> list[int]:
        """Planes whose currents can change. The others neither add flux nor feel it."""
        active = (self._group != OUTSIDE).any(axis=(1, 2))
        if self.loops:
            _, plane, _, _ = np.unravel_index(np.flatnonzero(np.diff(self._all_paths.indptr)), self.shape)
            active[plane] = True
        return np.flatnonzero(active).tolist()

    def _inductances(self) -> list[list[np.ndarray]]:
        known: dict[float, np.ndarray] = {}

        def kernel(one: Plane, other: Plane) -> np.ndarray:
            distance = abs(one.depth - other.depth) or _THICKNESS_DISTANCE * one.thickness
            if distance not in known:
                known[distance] = MU0_PER_MM * self._space.transform(
                    lambda x, y: between_cells(x, y, distance, self.grid.pitch))
            return known[distance]
        return [[kernel(one, other) for other in self.planes] for one in self.planes]

    def currents(self, unknowns: np.ndarray) -> np.ndarray:
        """Amperes through the faces."""
        result = self._curl(unknowns)
        if self.loops:
            result += (self.loops.paths @ unknowns[self._corners:]).reshape(self.shape)
        return result

    def _curl(self, unknowns: np.ndarray) -> np.ndarray:
        values = np.append(unknowns[:self._corners], 0.0).astype(np.float32)[self._group]
        result = np.zeros(self.shape, np.float32)
        result[0, :, :, :-1] = values[:, :, 1:] - values[:, :, :-1]
        result[1, :, :-1, :] = values[:, :-1, :] - values[:, 1:, :]
        return result

    def _gathered(self, corners: np.ndarray, group: np.ndarray) -> np.ndarray:
        """The sum over all corners that share a value."""
        return np.bincount((group + 1).ravel(), corners.ravel(), self._corners + 1)[1:]

    def _circulation(self, faces: np.ndarray) -> np.ndarray:
        """The transpose of `_curl`."""
        corners = np.zeros(self._group.shape, np.float32)
        corners[:, :, 1:] += faces[0, :, :, :-1]
        corners[:, :, :-1] -= faces[0, :, :, :-1]
        corners[:, :-1, :] += faces[1, :, :-1, :]
        corners[:, 1:, :] -= faces[1, :, :-1, :]
        return self._gathered(corners, self._group)

    def flux(self, currents: np.ndarray) -> np.ndarray:
        """Volt seconds along every face of planes with eddies from currents in all planes."""
        return self._flux(currents, range(len(self.planes)))

    def _flux(self, currents: np.ndarray, sources: Collection[int]) -> np.ndarray:
        spectra = dict(zip(sources, side_by_side(lambda source: self._space.forward(currents[:, source]), sources)))

        def onto(plane: int) -> np.ndarray:
            return self._space.back(sum(self._kernels[plane][source] * spectrum for source, spectrum in spectra.items()))

        result = np.zeros(self.shape, np.float32)
        for plane, flux in zip(self._active, side_by_side(onto, self._active)):
            result[:, plane] = flux
        return result

    def resistive(self, unknowns: np.ndarray) -> np.ndarray:
        currents = self.currents(unknowns)
        drops = self._ohm * currents
        result = self._circulation(drops)
        if self.loops:
            amperes = unknowns[self._corners:]
            result = np.append(result, self._from_paths @ drops.ravel() + self.loops.resistance @ amperes)
        return result

    def inductive(self, unknowns: np.ndarray) -> np.ndarray:
        currents = self._curl(unknowns)
        if self.loops:
            currents += (self._all_paths @ unknowns[self._corners:]).reshape(self.shape)
        linked = self.linked(self._flux(currents, self._active))
        if self.loops:
            linked[self._corners:] += self.loops.inductance @ unknowns[self._corners:]
        return linked

    def linked(self, flux: np.ndarray) -> np.ndarray:
        """The flux through every unknown current from the flux along all faces."""
        result = self._circulation(flux)
        if self.loops:
            result = np.append(result, self._from_all_paths @ flux.ravel())
        return result

    def solve(self, rate: float, targets: np.ndarray, starts: np.ndarray, tolerance: float) -> np.ndarray:
        """x with (R + rate M) x = target for every column, by conjugate gradients that search in the directions of all at once.

        The last step may miss `tolerance` of a solution, measured as the root of its energy. A start that is as good already
        still gets ten times better, down to a hundredth of that.
        """
        precondition = self._preconditioner(rate)

        def apply(columns: np.ndarray) -> np.ndarray:
            return np.stack(list(side_by_side(lambda column: self.resistive(column) + rate * self.inductive(column), columns.T, self.part_bytes)), axis=1)

        def better(columns: np.ndarray) -> np.ndarray:
            return np.stack(list(side_by_side(precondition, columns.T, self.part_bytes)), axis=1)

        def sizes(rests: np.ndarray, improved: np.ndarray) -> np.ndarray:
            return np.sqrt(np.maximum(np.einsum("ij,ij->j", rests, improved), 0.0))

        x = starts.astype(float)
        rest = targets - apply(x) if x.any() else targets.copy()
        improved = better(rest)
        whole = tolerance * np.maximum(sizes(targets, better(targets)), 1e-300)
        goal = np.clip(_PROGRESS * sizes(rest, improved), whole / 100, whole)
        direction = improved
        self.steps = 0
        while (sizes(rest, improved) > goal).any():
            self.steps += 1
            if self.steps > _MOST_STEPS:
                raise ValueError("the currents in the planes could not be calculated: their copper is too intricate for this mesh")
            direction = direction / np.maximum(np.linalg.norm(direction, axis=0), 1e-300)
            image = apply(direction)
            inverse = linalg.pinvh(direction.T @ image, rtol=_SAME_DIRECTION)
            step = inverse @ (direction.T @ rest)
            x += direction @ step
            rest = rest - image @ step
            improved = better(rest)
            direction = improved - direction @ (inverse @ (image.T @ improved))
        return x

    def _preconditioner(self, rate: float) -> Callable[[np.ndarray], np.ndarray]:
        """The solution as if every plane had copper everywhere, and as if loops did not act on planes."""
        kx = 2 * np.pi * np.fft.fftfreq(self._space.padded[0])[:, None]
        ky = 2 * np.pi * np.fft.rfftfreq(self._space.padded[1])[None, :]
        bends = 4 * np.sin(kx / 2) ** 2 + 4 * np.sin(ky / 2) ** 2
        bends[0, 0] = bends[0, 1]
        # The endless plane's own transform is never negative, unlike that of a kernel cut off at the board.
        frequency = np.hypot(kx, ky) / self.grid.pitch
        frequency[0, 0] = frequency[0, 1]
        spread = MU0_PER_MM * (np.sinc(kx / 2 / np.pi) * np.sinc(ky / 2 / np.pi)) ** 2 / (2 * frequency)
        filled = [index for index, group in enumerate(self._group) if (group != OUTSIDE).any()]
        count = len(filled)
        matrix = np.empty((*bends.shape, count, count), np.float32)
        for one, plane in enumerate(filled):
            for other, source in enumerate(filled):
                distance = abs(self.planes[plane].depth - self.planes[source].depth)
                matrix[..., one, other] = rate * spread * np.exp(-frequency * distance)
            matrix[..., one, one] += self.planes[plane].sheet_ohm
        scale = self.planes[0].sheet_ohm  # Keeps single precision clear of its smallest numbers.
        inverse = (np.linalg.inv(matrix / scale) / scale / bends[..., None, None]).astype(np.float32)
        if self.loops:
            ohm, henry = self.loops.estimate
            factor = linalg.cho_factor(ohm + rate * henry)

        def precondition(rest: np.ndarray) -> np.ndarray:
            # A value that many corners share is spread evenly over them, and their mean comes back.
            corners = np.append(rest[:self._corners] / self._sharing, 0.0).astype(np.float32)[self._group[filled]]
            spectra = self._space.forward(corners)
            smooth = np.stack([sum(inverse[..., one, other] * spectra[other] for other in range(count)) for one in range(count)])
            result = self._gathered(self._space.back(smooth), self._group[filled]) / self._sharing
            return np.append(result, linalg.cho_solve(factor, rest[self._corners:])) if self.loops else result
        return precondition
