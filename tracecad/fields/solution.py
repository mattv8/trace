"""One calculation at one mesh: all currents with their course, and the numbers by which two meshes are compared."""

import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from itertools import chain

import numpy as np
import shapely
from scipy import linalg, sparse
from scipy.ndimage import binary_erosion
from scipy.spatial import cKDTree

from .basis import Metric, Reduced, reduce
from .board import Board, Pin, disc
from .conduction import Copper, Drive, Flow, MeshFlow, twice_areas
from .crew import side_by_side
from .currents import Currents, NetCurrents, closing_parts, currents_of, linked_by
from .raster import coverage
from .response import respond_at

PATTERN_ERROR, MOST_PATTERNS = 0.01, 16
_LEAST_LOSS = 1e-3  # Share of the largest loss below which a net's own errors count no more.
_MOMENTS = 300  # At which peaks are searched.
SPOT_MM = 0.2  # Side of a square with the area over which a density counts. A sharp corner has no finite one.
_CANDIDATES = 400  # Triangles around which the highest density is looked for.
_EDGE_MM = 0.4  # Distance from the edge of a plane from which on its density counts.
_COARSE = 4  # Of the moments, where only the strongest point of a square is chosen.
_AT_ONCE = 20_000  # Places.
RETURN_WIDTH_MM = 1.0
FAST_HZ = 1e7
_MOST_RETURNS = 8  # Nets whose return path is calculated.
_LEAST_STRIP_MM = 1.0
_ROUNDING = 1e-9  # Share of a net's current below which what is left of a sum is no current.
_MEAN_OF_SQUARE = 0.5  # Of a sine, against the square of its amplitude.
_SPEED_MM_PER_S = 299_792_458_000.0
_WAVELENGTHS = 20


@dataclass(frozen=True)
class Peak:
    """The largest value of a quantity, where it is and at which sample."""

    value: float
    at_mm: tuple[float, float]
    sample: int
    layer: str | None = None


@dataclass(frozen=True)
class ReturnPath:
    """Share of a net's current that flows back within 1 mm of it, steady and at a high frequency.

    `worst` is the place with the lowest share at that frequency.
    """

    net: str
    layers: list[str]
    steady: float
    fast: float
    worst: Peak


@dataclass
class Solution:
    copper: Copper
    currents: Currents
    axis: np.ndarray
    analysis: str
    course: np.ndarray
    most_patterns: int = MOST_PATTERNS

    @classmethod
    def of(cls, copper: Copper, analysis: str, axis: np.ndarray, amperes: Mapping[str, Mapping[Pin, np.ndarray]],
           joined: Sequence[tuple[Pin, ...]], progress: Callable[[str, float], None]) -> "Solution":
        currents = currents_of(copper, amperes, joined, _rates(analysis, axis, amperes), progress)
        parts = [currents.coefficients if len(currents.coefficients) else np.zeros((0, len(axis)))]
        if currents.response:
            answer = currents.response.at_frequencies if analysis == "ac" else currents.response.over_time
            parts.append(answer(axis, currents.eddy_course))
        return cls(copper, currents, axis, analysis, np.concatenate(parts))

    @cached_property
    def covered(self) -> np.ndarray:
        """The samples that everything ranked covers: all of them, but of a sweep over frequency only those at which the fields hold."""
        if self.analysis != "ac" or not self.is_covered:
            return np.arange(len(self.axis))
        return np.flatnonzero(self.axis <= highest_hz(self.copper.board))

    @property
    def is_covered(self) -> bool:
        """Whether the fields hold at any sample."""
        return self.analysis != "ac" or bool((self.axis <= highest_hz(self.copper.board)).any())

    @cached_property
    def samples(self) -> np.ndarray:
        """Moments at which to look for peaks: evenly over the samples, and where any pattern is strongest."""
        return self._chosen(self.reduced.course, _MOMENTS)

    def _chosen(self, course: np.ndarray, most: int) -> np.ndarray:
        count = len(self.covered)
        even = self.covered[np.linspace(0, count - 1, min(count, most)).round().astype(int)]
        return np.union1d(even, self.covered[np.abs(course[:, self.covered]).argmax(axis=1)]) if len(course) else even

    def _forms(self) -> dict[str, np.ndarray]:
        """Loss of each net as a form of its patterns, in watts."""
        forms = {}
        for net in self.currents.nets:
            volts = np.stack([net.flow.pad_volts[pin] for pin in net.drive.pins])
            form = net.drive.amperes.T @ volts
            forms[net.net] = (form + form.T) / 2
        return forms

    @cached_property
    def losses(self) -> dict[str, np.ndarray]:
        """Watts in each net at every sample, for sines the mean over a period. The loss of eddies counts for the net with the
        largest plane."""
        share, result = _MEAN_OF_SQUARE if self.analysis == "ac" else 1.0, {}
        forms = self._forms()
        for net in self.currents.nets:
            course = self.course[net.columns]
            result[net.net] = share * np.einsum("im,ij,jm->m", course.conj(), forms[net.net], course).real
        eddies = self.course[self.currents.resistive:]
        if len(eddies) and (plane := self.main_plane):
            result[plane] = result.get(plane, 0.0) + share * (np.abs(eddies) ** 2).sum(axis=0)
        return result

    @property
    def main_plane(self) -> str | None:
        areas: dict[str, float] = {}
        for (net, _), area in self.copper.planes.items():
            areas[net] = areas.get(net, 0.0) + area.area
        return max(areas, key=areas.get) if areas else None

    @property
    def metric(self) -> Metric:
        """Size as loss, with every net measured against its own largest one."""
        largest = {net: float(loss.max(initial=0.0)) for net, loss in self.losses.items()}
        most = max(largest.values(), default=0.0) or 1.0

        def weight(net: str | None) -> float:
            return 1 / max(largest.get(net, most), _LEAST_LOSS * most)

        forms = [form * weight(net) for net, form in self._forms().items()]
        eddies = len(self.course) - self.currents.resistive
        return Metric.of(linalg.block_diag(*forms, np.eye(eddies) * weight(self.main_plane)))

    @cached_property
    def reduced(self) -> Reduced:
        """The few patterns that the data set holds. Every number shown comes from them."""
        return reduce(self.course, self.metric, PATTERN_ERROR, self.most_patterns)

    def with_patterns(self, most: int) -> "Solution":
        """The same solution with no more than so many patterns in the data set. Return paths do not depend on them."""
        fewer = replace(self, most_patterns=most)
        fewer.__dict__["_returns"] = self._returns
        return fewer

    @cached_property
    def faces(self) -> np.ndarray:
        """Amperes through the faces of the planes for each of those patterns."""
        return self.currents.on_planes(self.reduced.mixing)

    def peaks(self, patterns: np.ndarray, coarse: bool = False) -> tuple[np.ndarray, np.ndarray]:
        """The largest length over time of vectors [place, component, pattern], and the sample of each. `coarse` looks at fewer."""
        samples = self.samples[::_COARSE] if coarse else self.samples
        best, at = _largest(patterns, self.reduced.course[:, samples])
        return best, samples[at]

    def lengths(self, patterns: np.ndarray, course: np.ndarray) -> np.ndarray:
        """The largest length over the run for another course of patterns."""
        return _largest(patterns, course[:, self._chosen(course, _MOMENTS // _COARSE)])[0]

    @cached_property
    def highest(self) -> dict[tuple[str, str, str], Peak]:
        """The highest current density in A / mm2 of every net on every layer, in its mesh and in its plane.

        On triangles it is the mean over discs as large as squares of 0.2 mm, because a sharp corner has no finite one. On planes it is that of
        single cells, the finest of 0.2 mm, away from every edge, pad and hole: at a rim it would follow the mesh.
        """
        mixing, samples, faces = self.reduced.mixing, self.samples, self.faces if self.currents.planes else None
        del samples, faces  # Every net needs them, so they have to be there before the nets part.

        def of(net: NetCurrents) -> Iterator[tuple[tuple[str, str, str], Peak]]:
            for flow, density in zip(net.flow.meshes, self.currents.off_planes(net, mixing)[0]):
                if peak := self._mesh_peak(flow, density):
                    yield (net.net, flow.layer, "mesh"), peak
            for flow in net.flow.planes if self.currents.planes else ():
                if peak := self._plane_peak(net, flow.layer):
                    yield (net.net, flow.layer, "raster"), peak

        return dict(chain.from_iterable(side_by_side(lambda net: list(of(net)), self.currents.nets)))

    @property
    def densities(self) -> dict[str, Peak]:
        """The highest density of each net."""
        result: dict[str, Peak] = {}
        for (net, _, _), peak in self.highest.items():
            if net not in result or peak.value > result[net].value:
                result[net] = peak
        return result

    def _mesh_peak(self, flow: MeshFlow, density: np.ndarray) -> Peak | None:
        corners = flow.mesh.points[flow.mesh.triangles]
        flowing = np.abs(density).max(axis=(1, 2), initial=0.0) > 0
        if not flowing.any():
            return None
        area, middles, own = twice_areas(corners)[flowing] / 2, corners.mean(axis=1)[flowing], density[flowing]
        strongest = np.argsort(-self.peaks(own, coarse=True)[0])[:_CANDIDATES]
        near = cKDTree(middles).query_ball_point(middles[strongest], SPOT_MM / math.sqrt(math.pi))
        place, count = np.concatenate(near).astype(int), [len(places) for places in near]
        spot = sparse.csr_array((area[place], (np.repeat(np.arange(len(near)), count), place)), shape=(len(near), len(area)))
        spots = (spot @ own.reshape(len(own), -1)).reshape(len(near), 2, -1) / spot.sum(axis=1)[:, None, None]
        size, at = self.peaks(spots)
        best = int(size.argmax())
        return Peak(float(size[best]) / self._thickness(flow.layer), tuple(middles[strongest[best]]), int(at[best]), flow.layer)

    def _plane_peak(self, net: NetCurrents, layer: str) -> Peak | None:
        grid, copper = self.copper.grid, self.copper.sheets[layer]
        own = copper.label == copper.nets.index(net.net) + 1
        parts = max(1, round(SPOT_MM / grid.pitch))
        inside = binary_erosion(own, iterations=math.ceil(_EDGE_MM / grid.pitch))
        free = inside & ~self._near_contacts(net.net, layer)
        whole = np.nonzero(blocks((free if free.any() else inside)[None].astype(np.float32), parts)[0] >= 1)
        if not len(whole[0]):
            return None
        cells = cell_densities(self.faces[:, :, self.currents.layers.index(layer)], grid.pitch)
        size, at = self.peaks(np.moveaxis(blocks(cells, parts)[:, :, whole[0], whole[1]], 0, -1).transpose(1, 0, 2))
        best = int(size.argmax())
        place = [origin + (index[best] + 0.5) * parts * grid.pitch for origin, index in zip(grid.origin, whole)]
        return Peak(float(size[best]) / self._thickness(layer), tuple(place), int(at[best]), layer)

    def _near_contacts(self, net: str, layer: str) -> np.ndarray:
        """Cells beside the pads and holes of a net, which are ideal contacts."""
        own = self.copper.board.nets[net]
        shapes = [pad.shape for pad in own.pads.values() if layer in pad.layers]
        shapes += [disc(barrel.at, barrel.drill / 2) for barrel in own.barrels if layer in barrel.layers]
        near = [(net, shapely.buffer(shape, _EDGE_MM)) for shape in shapes]
        return coverage(self.copper.grid, near)[1] > 0 if near else np.zeros(self.copper.grid.size, bool)

    def _thickness(self, layer: str) -> float:
        return self.copper.board.stack.layers[layer][1]

    @property
    def returns(self) -> dict[str, ReturnPath]:
        """The return path of the nets with the most current, each as if it flowed alone and came back over the main plane."""
        return self._returns[0]

    @property
    def without_return(self) -> list[str]:
        """Nets among those whose return path could not be calculated."""
        return self._returns[1]

    @cached_property
    def _returns(self) -> tuple[dict[str, ReturnPath], list[str]]:
        plane, currents = self.main_plane, self.currents
        if not currents.response or plane is None or not self.copper.board.nets[plane].pads:
            return {}, []
        strongest = {net.net: np.abs(net.drive.amperes @ self.course[net.columns]).max() for net in currents.nets if net.net != plane and self._strips(net)}
        top = set(sorted(strongest, key=strongest.get, reverse=True)[:_MOST_RETURNS])
        chosen = [net for net in currents.nets if net.net in top]
        alone, back = [], {}
        for number, net in enumerate(chosen):
            amperes = net.drive.amperes @ self.course[net.columns]
            sample = int(self.covered[np.abs(amperes[:, self.covered]).max(axis=0).argmax()])
            mixing = self.course[net.columns][:, [sample]]
            mixing = mixing.real if np.abs(mixing.real).max() >= np.abs(mixing.imag).max() else mixing.imag
            present = net.drive.amperes @ mixing
            alone.append((net, Drive(net.drive.pins, present), net.flow.mixed(mixing), sample))
            for pin, ampere in zip(net.drive.pins, present[:, 0]):
                ground = back.setdefault(self._ground_beside(plane, net.net, pin), np.zeros(len(chosen)))
                ground[number] -= ampere
        if not alone:
            return {}, []
        amperes = np.stack(list(back.values()))
        # All current of a net can return at one pad. What rounding leaves there is no current, and no solver settles on it.
        amperes[:, np.abs(amperes).max(axis=0) <= _ROUNDING * np.array([np.abs(own.amperes).max() for _, own, _, _ in alone])] = 0
        drive, ground, failed = self._ground_flow(plane, tuple(back), amperes)
        nets = [NetCurrents(net.net, own, flow, slice(number, number + 1)) for number, (net, own, flow, _) in enumerate(alone)]
        nets.append(NetCurrents(plane, drive, ground, slice(0, len(alone))))
        parts, leads = closing_parts(self.copper, nets, self.copper.grid.pitch / 2, len(alone))
        single = replace(currents, nets=nets, parts=parts, leads=leads, eddies=None, response=None)
        even = np.eye(len(alone))
        fast = 2 * math.pi * FAST_HZ
        response = respond_at(currents.eddies, linked_by(single, currents.eddies, even), (fast, fast / 10), currents.response)
        steady = single.on_planes(even)
        result = {}
        for number, (net, _, flow, sample) in enumerate(alone):
            if number in failed:
                continue
            answer = response.at_frequencies(np.array([FAST_HZ]), even[:, [number]] + 0j).real[:, 0]
            eddies = currents.eddies.currents(response.shapes @ answer)
            if path := self._path(self._strips(net), flow, steady[number], steady[number] + eddies, sample):
                result[net.net] = path
        return result, [alone[number][0].net for number in failed]

    def _ground_flow(self, plane: str, pins: tuple[Pin, ...], amperes: np.ndarray) -> tuple[Drive, Flow, list[int]]:
        """The flow in the plane for every column of currents, and the columns that have none and count as zero."""
        try:
            drive = Drive(pins, amperes)
            return drive, self.copper.conduct(plane, drive), []
        except ValueError:
            failed = [number for number in range(amperes.shape[1]) if not self._conducts(plane, Drive(pins, amperes[:, [number]]))]
        rest = amperes.copy()
        rest[:, failed or slice(None)] = 0
        drive = Drive(pins, rest)
        return drive, self.copper.conduct(plane, drive), failed or list(range(amperes.shape[1]))

    def _conducts(self, net: str, drive: Drive) -> bool:
        try:
            self.copper.conduct(net, drive)
        except ValueError:
            return False
        return True

    def _ground_beside(self, plane: str, net: str, pin: Pin) -> Pin:
        """The pad of the plane's net where the current of a pad returns: on the same part, or else the nearest."""
        at, pads = self.copper.board.nets[net].pads[pin].at, self.copper.board.nets[plane].pads
        return min(pads, key=lambda other: (other[0] != pin[0], math.dist(pads[other].at, at)))

    def _strips(self, net: NetCurrents) -> list[tuple]:
        return [(number, index, strip) for number, flow in enumerate(net.flow.meshes) for index, strip in enumerate(flow.mesh.strips) if strip.length >= _LEAST_STRIP_MM]

    def _path(self, strips: list[tuple], own: Flow, steady: np.ndarray, fast: np.ndarray, sample: int) -> ReturnPath | None:
        grid = self.copper.grid
        rows, places = [], []
        for number, index, strip in strips:
            flow = own.meshes[number]
            triangle = flow.mesh.first_strip_triangle + index
            way = (strip.end - strip.start) / strip.length
            ampere = float(way @ flow.density[triangle, :, 0]) * strip.width
            if not ampere:
                continue
            count = max(1, round(strip.length))
            beside = np.arange(-RETURN_WIDTH_MM, RETURN_WIDTH_MM, grid.pitch / 2) + grid.pitch / 4
            for part in (np.arange(count) + 0.5) / count:
                middle = strip.start + part * (strip.end - strip.start)
                points = middle + beside[:, None] * np.array([-way[1], way[0]])
                inside = ((points >= grid.origin) & (points < np.array(grid.origin) + np.array(grid.size) * grid.pitch)).all(axis=1)
                i, j = grid.locate(points[inside]).T
                shares = [-np.einsum("a,alp->l", way, cell_densities(faces, grid.pitch, (i, j))) * grid.pitch / 2 / ampere for faces in (steady, fast)]
                rows.append((*shares, strip.length / count, abs(ampere)))
                places.append((middle, flow.layer))
        if not rows:
            return None
        main = max(row[3] for row in rows)
        kept = [index for index, row in enumerate(rows) if row[3] >= main / 2]
        lengths = np.array([rows[index][2] for index in kept])
        by_layer = [np.average(np.stack([rows[index][which] for index in kept]), axis=0, weights=lengths) for which in (0, 1)]
        total = np.array([rows[index][1].sum() for index in kept])
        worst = kept[int(total.argmin())]
        layers = [name for name, share in zip(self.currents.layers, by_layer[1]) if share > 0.1]
        if not layers:
            return None
        return ReturnPath(self.main_plane, layers, *(float(np.clip(share.sum(), 0, 1)) for share in by_layer),
                          Peak(float(np.clip(total.min(), 0, 1)), tuple(places[worst][0]), sample, places[worst][1]))


def can_have_eddies(analysis: str, axis: np.ndarray) -> bool:
    """Whether anything changes over the axis, as far as its kind tells."""
    return analysis == "ac" or analysis == "tran" and len(axis) > 1


def highest_hz(board: Board) -> float:
    """Where the diagonal of the board is a twentieth of a wavelength in it."""
    left, top, right, bottom = board.bounds
    return _SPEED_MM_PER_S / math.sqrt(max(board.stack.permittivity)) / (_WAVELENGTHS * math.hypot(right - left, bottom - top))


def _largest(patterns: np.ndarray, course: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    best, at = np.zeros(len(patterns)), np.zeros(len(patterns), int)
    for first in range(0, len(patterns), _AT_ONCE):
        size = (np.abs(patterns[first:first + _AT_ONCE] @ course) ** 2).sum(axis=1)
        at[first:first + _AT_ONCE] = size.argmax(axis=1)
        best[first:first + _AT_ONCE] = size.max(axis=1, initial=0.0)
    return np.sqrt(best), at


def cell_densities(faces: np.ndarray, pitch: float, cells: tuple[np.ndarray, np.ndarray] | None = None) -> np.ndarray:
    """A / mm in the middle of cells from amperes through faces [..., x or y, (plane,) i, j]. The axis keeps its place."""
    axis = faces.ndim - 3 if cells is None else 0
    along_x, along_y = np.take(faces, 0, axis), np.take(faces, 1, axis)
    if cells is None:
        mean_x = (along_x[..., :-1, :-1] + along_x[..., 1:, :-1]) / 2
        mean_y = (along_y[..., :-1, :-1] + along_y[..., :-1, 1:]) / 2
    else:
        i, j = cells
        mean_x = (along_x[..., i, j] + along_x[..., i + 1, j]) / 2
        mean_y = (along_y[..., i, j] + along_y[..., i, j + 1]) / 2
    return np.stack([mean_x, mean_y], axis=axis) / pitch


def blocks(values: np.ndarray, parts: int) -> np.ndarray:
    """Means over squares of cells in the last two axes. Squares beyond the border count as empty there."""
    if parts == 1:
        return values
    nx, ny = values.shape[-2:]
    padded = np.zeros((*values.shape[:-2], -(-nx // parts) * parts, -(-ny // parts) * parts), values.dtype)
    padded[..., :nx, :ny] = values
    return padded.reshape(*values.shape[:-2], padded.shape[-2] // parts, parts, padded.shape[-1] // parts, parts).mean(axis=(-3, -1))


def _rates(analysis: str, axis: np.ndarray, amperes: Mapping[str, Mapping[Pin, np.ndarray]]) -> tuple[float, float] | None:
    """The lowest and highest rate in 1 / s at which the currents change, or None for steady ones."""
    if analysis == "ac":
        return 2 * math.pi * float(max(axis.min(), 1.0)), 2 * math.pi * float(axis.max())
    if analysis != "tran" or len(axis) < 2:
        return None
    steps = np.maximum(np.diff(axis), 1e-15)
    highest = 0.0
    for currents in amperes.values():
        for current in currents.values():
            if (range_ := np.ptp(current)) > 0:
                highest = max(highest, float((np.abs(np.diff(current)) / steps).max()) / range_)
    return (1 / float(axis[-1] - axis[0]), 3 * highest) if highest else None
