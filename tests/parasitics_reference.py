"""Independent field solvers for checking the board extractor. They share no code or formulas with it.

Lengths are in mm, inductance per length in H/m, capacitance per length in F/m.
"""

import math
from dataclasses import dataclass
from itertools import pairwise

import numpy as np
from shapely import contains_xy

MU0 = 4e-7 * math.pi
EPS0 = 8.8541878128e-12


# --- Two-dimensional electrostatics: boundary elements over a perfect ground at y = 0 ---

@dataclass(frozen=True)
class Slab:
    """Dielectric filling up to this height above the ground plane."""

    top: float
    permittivity: float


def _graded(start: float, stop: float, count: int) -> np.ndarray:
    """Panel ends that crowd towards both ends, where the charge density is singular."""
    angle = np.linspace(0, math.pi, count + 1)
    return start + (stop - start) * (1 - np.cos(angle)) / 2


def _panels(points: np.ndarray, fixed: float, horizontal: bool) -> np.ndarray:
    first, second = points[:-1], points[1:]
    other = np.full_like(first, fixed)
    return np.stack([first, other, second, other] if horizontal else [other, first, other, second], axis=1)


def _influence(points: np.ndarray, panels: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Integrals of -ln(r) over each panel and of its vertical field at each point."""
    along = panels[:, 2:] - panels[:, :2]
    length = np.hypot(along[:, 0], along[:, 1])
    tangent = along / length[:, None]
    dx = points[:, None, 0] - panels[None, :, 0]
    dy = points[:, None, 1] - panels[None, :, 1]
    near = dx * tangent[:, 0] + dy * tangent[:, 1]
    far = near - length
    offset = dy * tangent[:, 0] - dx * tangent[:, 1]
    safe = np.where(np.abs(offset) < 1e-12, 1e-300, offset)
    turn = np.arctan(near / safe) - np.arctan(far / safe)
    turn = np.where(np.abs(offset) < 1e-12, 0.0, turn)

    def primitive(value):
        squared = np.maximum(value**2 + offset**2, 1e-300)
        return value * (np.log(squared) / 2 - 1)

    potential = -(primitive(near) - primitive(far) + offset * turn)
    parallel = np.log(np.maximum(near**2 + offset**2, 1e-300) / np.maximum(far**2 + offset**2, 1e-300)) / 2
    vertical = parallel * tangent[:, 1] + turn * tangent[:, 0]
    return potential, vertical


def _with_ground(points: np.ndarray, panels: np.ndarray, lid: float | None) -> tuple[np.ndarray, np.ndarray]:
    mirrored = panels * np.array([1, -1, 1, -1])
    potential, vertical = _influence(points, panels)
    image_potential, image_vertical = _influence(points, mirrored)
    potential, vertical = potential - image_potential, vertical - image_vertical
    if lid is not None:
        potential = potential + _further_images(points, panels, lid)
    return potential, vertical


def _further_images(points: np.ndarray, panels: np.ndarray, lid: float) -> np.ndarray:
    """All images between two grounds beyond the first, from the closed form of their sum.

    They vary slowly, so each panel acts from its middle.
    """
    middle = (panels[:, :2] + panels[:, 2:]) / 2
    length = np.hypot(panels[:, 2] - panels[:, 0], panels[:, 3] - panels[:, 1])
    dx = np.abs(points[:, None, 0] - middle[None, :, 0])
    below, above = points[:, None, 1] - middle[None, :, 1], points[:, None, 1] + middle[None, :, 1]
    scale = math.pi / lid

    def smooth(dy):
        # ln((cosh(a) - cos(b)) / (a^2 + b^2)) with its limit where source and point coincide.
        squared = (scale * dx)**2 + (scale * dy)**2
        value = np.sinh(np.minimum(scale * dx, 300) / 2)**2 + np.sin(scale * dy / 2)**2
        return np.where(squared < 1e-16, math.log(0.5), np.log(2 * np.maximum(value, 1e-300) / np.maximum(squared, 1e-300)))

    return length * (smooth(above) - smooth(below)) / 2


def capacitance(width: float, thickness: float, height: float, slabs: list[Slab],
                panels: int = 60, lid: float | None = None) -> float:
    """Capacitance per length of one rectangular strip whose lower face is `height` above the ground.

    With a `lid` a second grounded plane closes the line at that height. One dielectric must then fill it.
    """
    if lid is not None and slabs:
        raise ValueError("a closed line needs a single dielectric")
    x0, x1, y0, y1 = -width / 2, width / 2, height, height + thickness

    def permittivity(level: float) -> float:
        return next((slab.permittivity for slab in slabs if level < slab.top), 1.0)

    below_strip, above_strip = permittivity(y0 - 1e-9 * height), permittivity(y1 + 1e-9 * height)
    conductor = [_panels(_graded(x0, x1, panels), y0, True)]
    if thickness:
        conductor.append(_panels(_graded(x0, x1, panels), y1, True))
        side = _graded(y0, y1, max(12, panels // 3))
        conductor += [_panels(side, x, False) for x in (x0, x1)]
        beside = [permittivity(y) for y in (side[:-1] + side[1:]) / 2]
        wetted = np.concatenate([np.full(panels, below_strip), np.full(panels, above_strip), beside, beside])
    boundary, contrast = [], []
    reach = 60 * height + 10 * width
    for slab in slabs:
        below, above = slab.permittivity, permittivity(slab.top)
        if below == above:
            continue
        cut = y0 - 1e-12 <= slab.top <= y1 + 1e-12
        inner = width / 2 if cut else 0.0
        steps = np.geomspace(height / 400, reach, 2 * panels)
        ends = inner + np.concatenate([[0.0], steps])
        for sign in (1, -1):
            piece = _panels(sign * ends, slab.top, True)
            boundary.append(piece if sign > 0 else piece[:, [2, 3, 0, 1]])
            contrast.append(np.full(len(piece), (below - above) / (below + above)))
    metal = np.concatenate(conductor)
    dielectric = np.concatenate(boundary) if boundary else np.empty((0, 4))
    everything = np.concatenate([metal, dielectric])
    middle = (everything[:, :2] + everything[:, 2:]) / 2
    potential, vertical = _with_ground(middle, everything, lid)
    count = len(metal)
    matrix = np.empty((len(everything), len(everything)))
    matrix[:count] = potential[:count] / (2 * math.pi)
    if len(dielectric):
        ratio = np.concatenate(contrast)[:, None]
        # Continuity of the normal displacement in terms of the total (free plus bound) charge.
        matrix[count:] = ratio * vertical[count:] / (2 * math.pi)
        matrix[count:, count:] -= np.eye(len(dielectric)) / 2
    known = np.concatenate([np.ones(count), np.zeros(len(dielectric))])
    charge = np.linalg.solve(matrix, known)
    if thickness:
        free = charge[:count] * wetted
    else:
        # A sheet carries the charge of both faces; its mean field tells them apart.
        field = vertical[:count] @ charge / (2 * math.pi)
        free = above_strip * (field + charge[:count] / 2) - below_strip * (field - charge[:count] / 2)
    lengths = np.hypot(metal[:, 2] - metal[:, 0], metal[:, 3] - metal[:, 1])
    return EPS0 * float(np.sum(free * lengths))


def external_inductance(width: float, thickness: float, height: float, panels: int = 60) -> float:
    """High-frequency inductance per length: all current on the surface of perfect conductors."""
    return MU0 * EPS0 / capacitance(width, thickness, height, [], panels)


# --- Three-dimensional electrostatics: a thin plate on a grounded slab ---

def _over_rectangle(u: np.ndarray, v: np.ndarray, height: float) -> np.ndarray:
    """Primitive of 1/r over a rectangle, seen from this height above it."""
    distance = np.sqrt(u * u + v * v + height * height)
    result = u * np.log(np.maximum(v + distance, 1e-300)) + v * np.log(np.maximum(u + distance, 1e-300))
    return result - (height * np.arctan2(u * v, height * distance) if height else 0.0)


def plate_capacitance(length: float, width: float, height: float, permittivity: float, panels: int = 14) -> float:
    """F of a rectangle without thickness on a dielectric slab over ground, from Silvester's series of images."""
    along, across = (_graded(-side / 2, side / 2, panels) for side in (length, width))
    left, near = (part.ravel() for part in np.meshgrid(along[:-1], across[:-1], indexing="ij"))
    right, far = (part.ravel() for part in np.meshgrid(along[1:], across[1:], indexing="ij"))
    x, y = ((left + right) / 2)[:, None], ((near + far) / 2)[:, None]

    def reciprocal(distance: float) -> np.ndarray:
        return (_over_rectangle(right - x, far - y, distance) - _over_rectangle(left - x, far - y, distance)
                - _over_rectangle(right - x, near - y, distance) + _over_rectangle(left - x, near - y, distance))

    reflected = (permittivity - 1) / (permittivity + 1)
    total, weight, previous = 0.0, 1.0, reciprocal(0.0)
    for image in range(1, 400):
        after = reciprocal(2 * image * height)
        term = weight * (previous - after)
        total = total + term
        if np.max(np.abs(term)) < 1e-9 * np.max(np.abs(total)):
            break
        previous, weight = after, -weight * reflected
    potential = total / (2 * math.pi * EPS0 * (1 + permittivity)) * 1e3 / ((right - left) * (far - near))
    return float(np.linalg.solve(potential, np.ones(len(x))).sum())


# --- Two-dimensional resistive strips: current free to redistribute across every cross-section ---

@dataclass(frozen=True)
class Strip:
    """Rectangle spanning x0..x1 and y0..y1 with uniform resistivity."""

    x0: float
    x1: float
    y0: float
    y1: float


def _corner_integral(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Fourfold primitive of ln(r) between rectangles."""
    xx, yy = x * x, y * y
    total = np.maximum(xx + yy, 1e-300)
    with np.errstate(divide="ignore", invalid="ignore"):
        first = np.where(x == 0, 0.0, np.arctan(np.divide(y, np.where(x == 0, 1, x))))
        second = np.where(y == 0, 0.0, np.arctan(np.divide(x, np.where(y == 0, 1, y))))
    return ((xx * yy / 4 - xx * xx / 24 - yy * yy / 24) * np.log(total)
            + x * yy * y / 3 * second + y * xx * x / 3 * first) / 2


def _mean_log_distance(bars: np.ndarray) -> np.ndarray:
    """Logarithm of the geometric mean distance between every pair of bars (x0, x1, y0, y1)."""
    middle = np.stack([(bars[:, 0] + bars[:, 1]) / 2, (bars[:, 2] + bars[:, 3]) / 2], axis=1)
    size = np.stack([bars[:, 1] - bars[:, 0], bars[:, 3] - bars[:, 2]], axis=1)
    dx = middle[:, None, 0] - middle[None, :, 0]
    dy = middle[:, None, 1] - middle[None, :, 1]
    distance = np.hypot(dx, dy)
    # Far pairs: second-order expansion. The exact expression loses digits there.
    second = ((size[:, None, 0]**2 + size[None, :, 0]**2) - (size[:, None, 1]**2 + size[None, :, 1]**2)) / 24
    with np.errstate(divide="ignore", invalid="ignore"):
        result = np.log(distance) + second * (dy**2 - dx**2) / distance**4
    reach = np.maximum(size.max(axis=1)[:, None], size.max(axis=1)[None, :])
    rows, columns = np.nonzero(distance < 12 * reach)
    total = np.zeros(len(rows))
    a, b = bars[rows], bars[columns]
    for i, sign_i in ((0, -1), (1, 1)):
        for j, sign_j in ((0, -1), (1, 1)):
            for k, sign_k in ((2, -1), (3, 1)):
                for m, sign_m in ((2, -1), (3, 1)):
                    total += sign_i * sign_j * sign_k * sign_m * _corner_integral(a[:, i] - b[:, j], a[:, k] - b[:, m])
    area = np.prod(size, axis=1)
    result[rows, columns] = total / (area[rows] * area[columns]) - 25 / 12
    return result


def _split(strip: Strip, across: int, through: int, graded: bool = True) -> np.ndarray:
    xs = _graded(strip.x0, strip.x1, across) if graded else np.linspace(strip.x0, strip.x1, across + 1)
    ys = np.linspace(strip.y0, strip.y1, through + 1)
    return np.array([(a, b, c, d) for a, b in pairwise(xs) for c, d in pairwise(ys)])


def line_impedance(signal: list[np.ndarray], back: list[np.ndarray], resistivity: float,
                   frequencies: list[float]) -> list[tuple[float, float]]:
    """Resistance (ohm/m) and inductance (H/m) of a go-and-return line of subdivided strips."""
    bars = np.concatenate([*signal, *back])
    forward = sum(len(part) for part in signal)
    partial = -MU0 / (2 * math.pi) * _mean_log_distance(bars)
    area = (bars[:, 1] - bars[:, 0]) * (bars[:, 3] - bars[:, 2]) * 1e-6
    group = np.zeros((len(bars), 2))
    group[:forward, 0] = 1
    group[forward:, 1] = 1
    results = []
    for frequency in frequencies:
        omega = 2 * math.pi * frequency
        impedance = np.diag(resistivity / area) + 1j * omega * partial
        response = np.linalg.solve(impedance, group)
        # Unknown drops of both conductors, with +1 A forward and -1 A back.
        drops = np.linalg.solve(group.T @ response, np.array([1.0, -1.0]))
        total = drops[0] - drops[1]
        results.append((float(total.real), float(total.imag / omega)))
    return results


def closed_neighbours(strips: list[Strip], own: int, resistivity: float,
                      frequency: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Lines over a perfect ground at y = 0 between other strips that are closed turns, as matrices of the first `own` strips.

    H/m for even current without the others, then ohm/m and H/m with them, for current that finds its own place everywhere.
    """
    groups = [_split(strip, min(44, max(16, round(14 + 33 * (strip.x1 - strip.x0)))), 3) for strip in strips]
    bars = np.concatenate(groups)
    mirrored = np.stack([bars[:, 0], bars[:, 1], -bars[:, 3], -bars[:, 2]], axis=1)
    count, omega = len(bars), 2 * math.pi * frequency
    distance = _mean_log_distance(np.concatenate([bars, mirrored]))
    partial = MU0 / (2 * math.pi) * (distance[:count, count:] - distance[:count, :count])
    member = np.repeat(np.eye(len(groups)), [len(group) for group in groups], axis=0)
    area = (bars[:, 1] - bars[:, 0]) * (bars[:, 3] - bars[:, 2]) * 1e-6
    even = member * area[:, None] / (member.T @ area)
    # Closed turns have no voltage along them, so only the rows and columns of the lines count in the admittance.
    admittance = member.T @ np.linalg.solve(np.diag(resistivity / area) + 1j * omega * partial, member)
    closed = np.linalg.inv(admittance[:own, :own])
    return (even.T @ partial @ even)[:own, :own], closed.real, closed.imag / omega


def extreme_ratios(form: np.ndarray, basis: np.ndarray) -> tuple[float, float]:
    """Least and largest ratio of two quadratic forms over all currents."""
    lower = np.linalg.inv(np.linalg.cholesky(basis))
    values = np.linalg.eigvalsh(lower @ form @ lower.T)
    return values[0], values[-1]


def sheet_squares(copper, source, sink, pitch: float) -> float:
    """Resistance between two ideal areas of a copper shape, in units of its sheet resistance, on a square raster."""
    return float(raster_loops(copper, [sink, source], pitch)[0, 0])


def raster_loops(copper, areas: list, pitch: float) -> np.ndarray:
    """The same for the loops from every later area to the first one, as a matrix. The areas are shapely polygons."""
    x0, y0, x1, y1 = copper.bounds
    xs, ys = (np.arange(low + pitch / 2, high, pitch) for low, high in ((x0, x1), (y0, y1)))
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    solid, *held = (contains_xy(area, gx, gy) for area in (copper, *areas))
    flows = [_raster_flow(solid, held, raised) for raised in held[1:]]
    return np.linalg.inv([[float(np.sum(flow[area])) for area in held[1:]] for flow in flows])


def _raster_flow(solid: np.ndarray, held: list[np.ndarray], raised: np.ndarray) -> np.ndarray:
    """Current out of every cell while one area is at 1 and the others at 0. A conjugate gradient solves the potential."""
    free = solid & ~np.logical_or.reduce(held)
    links = [(solid[1:] & solid[:-1], (slice(1, None), slice(None)), (slice(None, -1), slice(None))),
             (solid[:, 1:] & solid[:, :-1], (slice(None), slice(1, None)), (slice(None), slice(None, -1)))]

    def outflow(potential: np.ndarray) -> np.ndarray:
        total = np.zeros(potential.shape)
        for link, one, other in links:
            current = np.where(link, potential[one] - potential[other], 0.0)
            total[one] += current
            total[other] -= current
        return total

    potential = np.where(raised, 1.0, 0.0)
    residual = np.where(free, -outflow(potential), 0.0)
    direction, size = residual.copy(), float(np.sum(residual**2))
    start = size
    while size > 1e-20 * start:
        change = np.where(free, outflow(direction), 0.0)
        step = size / float(np.sum(direction * change))
        potential += step * direction
        residual -= step * change
        previous, size = size, float(np.sum(residual**2))
        direction = residual + size / previous * direction
    return outflow(potential)


# --- Three-dimensional loops: straight filaments and a meshed sheet whose current finds its own path ---

def _parallel_filaments(length: np.ndarray, other: np.ndarray, start: np.ndarray, distance: np.ndarray) -> np.ndarray:
    """Neumann integral between parallel filaments; `start` is the axial position of the second one's start."""
    distance = np.maximum(distance, 1e-9)

    def primitive(u):
        return u * np.arcsinh(u / distance) - np.hypot(u, distance)

    ends = primitive(start + other) - primitive(start) - primitive(start + other - length) + primitive(start - length)
    return MU0 / (4 * math.pi) * ends * 1e-3


def neumann(first: tuple, second: tuple, offset: float = 0.0, points: int = 400) -> float:
    """Mutual inductance of two straight segments by brute-force quadrature of 1/r, in henry.

    Points lie closer together than `offset`, the distance that keeps a segment from meeting itself.
    """
    a, b, c, d = (np.array(point, float) for point in (*first, *second))
    if np.dot(b - a, d - c) == 0:
        return 0.0
    nodes, weights = np.polynomial.legendre.leggauss(16)
    longest = max(math.dist(a, b), math.dist(c, d))
    panels = max(1, points // 16, math.ceil(longest / offset / 4) if offset else 0)
    # Panels shrink towards both ends, where touching segments make the integrand steep.
    edges = _graded(0.0, 1.0, panels)
    s = np.concatenate([(low + high) / 2 + (high - low) / 2 * nodes for low, high in pairwise(edges)])
    w = np.concatenate([(high - low) / 2 * weights for low, high in pairwise(edges)])
    p, q = a + s[:, None] * (b - a), c + s[:, None] * (d - c)
    distance = np.sqrt(np.sum((p[:, None] - q[None])**2, axis=2) + offset**2)
    return MU0 / (4 * math.pi) * float(np.dot(b - a, d - c) * (w @ (1 / distance) @ w)) * 1e-3


def pads_and_track(size: float, gap: float, width: float, contact: float, thickness: float, pitch: float,
                   height: float | None = None, apart: float | None = None, aside: float = 0.0) -> tuple[float, float]:
    """Inductance in H of two square pads with a track between them, if its current takes the way of least energy, and if it
    runs straight between the middles of the pads within the track's width.

    The return is the mirror image: in a plane `height` below, or as the same copper beside it, `apart` between the tracks.
    Current enters and leaves evenly over a square of the size `contact` in the middle of the pads. The track can lie
    `aside` of these middles.
    """
    across, between, narrow, shift = (round(value / pitch) for value in (size, gap, width, aside))
    solid = np.zeros((2 * across + between, across), bool)
    solid[:across] = solid[across + between:] = True
    solid[:, (across - narrow) // 2 + shift:(across + narrow) // 2 + shift] = True
    index = -np.ones(solid.shape, int)
    index[solid] = np.arange(solid.sum())
    along, aside = np.argwhere(solid[:-1] & solid[1:]), np.argwhere(solid[:, :-1] & solid[:, 1:])
    split, count, nodes = len(along), len(along) + len(aside), int(solid.sum())
    itself = math.exp(-1.5) * (pitch + thickness)  # The mean distance within a bar.

    def linked(cells: np.ndarray, axis: int) -> np.ndarray:
        """Between bars along one axis, each with its image."""
        bar = np.full((len(cells),) * 2, pitch)
        one, other = (cells[None, :, k] * pitch for k in (axis, 1 - axis))
        start, lateral = one - one.T, np.abs(other - other.T)
        direct = _parallel_filaments(bar, bar, start, np.where(lateral < 1e-9, itself, lateral))
        if height:
            return direct - _parallel_filaments(bar, bar, start, np.hypot(lateral, 2 * height))
        total = (across - 1) * pitch + apart
        if axis == 0:
            return direct - _parallel_filaments(bar, bar, start, total - other - other.T)
        return direct + _parallel_filaments(bar, bar, total - pitch - one - one.T, np.where(lateral < 1e-9, itself, lateral))

    partial, incidence = np.zeros((count, count)), np.zeros((nodes, count))
    partial[:split, :split], partial[split:, split:] = linked(along, 0), linked(aside, 1)
    for first, cells, step in ((0, along, (1, 0)), (split, aside, (0, 1))):
        for column, (i, j) in enumerate(cells, first):
            incidence[index[i, j], column], incidence[index[i + step[0], j + step[1]], column] = 1, -1
    injected = np.zeros(nodes)
    places = (np.argwhere(solid) + 0.5) * pitch
    for middle, sign in ((size / 2, 1.0), (1.5 * size + gap, -1.0)):
        touched = np.max(np.abs(places - (middle, size / 2)), axis=1) < contact / 2
        injected[touched] = sign / touched.sum()
    system = np.block([[partial * 1e9, -incidence.T], [incidence, 1e-9 * np.eye(nodes)]])
    current = np.linalg.solve(system, np.concatenate([np.zeros(count), injected]))[:count]
    length, inner = size + gap, math.exp(-1.5) * (width + thickness)
    straight = _parallel_filaments(length, length, 0.0, inner) - _parallel_filaments(length, length, 0.0, 2 * height if height else apart)
    return float(current @ partial @ current), float(straight)


@dataclass(frozen=True)
class Sheet:
    """Rectangular return plane at z = 0 with its square cells; `holes` tells which cell centres are void."""

    x: tuple[float, float]
    y: tuple[float, float]
    pitch: float
    sheet_ohm: float = 0.0

    def cells(self) -> tuple[np.ndarray, np.ndarray]:
        return tuple(low + self.pitch * (np.arange(round((high - low) / self.pitch)) + 0.5)
                     for low, high in (self.x, self.y))


def _tape_table(columns: int, rows: int, pitch: float) -> np.ndarray:
    """Exact partial inductance of square zero-thickness tapes against their offset, across by along."""
    x = pitch * np.arange(-1, columns + 1, dtype=float)[:, None]
    z = pitch * np.arange(-1, rows + 1, dtype=float)[None, :]
    r = np.hypot(x, z)
    with np.errstate(divide="ignore", invalid="ignore"):
        first = np.where(x == 0, 0.0, x**2 / 2 * z * np.arcsinh(z / np.where(x == 0, 1, np.abs(x))))
        second = np.where(z == 0, 0.0, z**2 / 2 * x * np.arcsinh(x / np.where(z == 0, 1, np.abs(z))))
    value = first + second - r**3 / 6
    value = value[2:] - 2 * value[1:-1] + value[:-2]
    value = value[:, 2:] - 2 * value[:, 1:-1] + value[:, :-2]
    return MU0 / (4 * math.pi) * value / pitch**2 * 1e-3


@dataclass(frozen=True)
class Wire:
    """Axis-parallel conductor from `start` to `end` with its current; z = 0 is the sheet, positive z above it."""

    start: tuple[float, float, float]
    end: tuple[float, float, float]
    radius: float
    width: float = 0.0
    current: float = 1.0


def polyline(points: list[tuple[float, float, float]], radius: float, width: float = 0.0,
             current: float = 1.0) -> list[Wire]:
    return [Wire(a, b, radius, 0.0 if a[2] != b[2] else width, current) for a, b in pairwise(points)]


def _solid(sheet: Sheet, void) -> np.ndarray:
    xs, ys = sheet.cells()
    if void is None:
        return np.ones((len(xs), len(ys)), bool)
    return ~np.array([[bool(void(x, y)) for y in ys] for x in xs])


def sheet_loop(wires: list[Wire], sheet: Sheet, void=None, frequency: float | None = None) -> complex:
    """The same for a single loop."""
    return sheet_loops([wires], sheet, void, frequency)[0, 0]


def sheet_loops(loops: list[list[Wire]], sheet: Sheet, void=None, frequency: float | None = None) -> np.ndarray:
    """Impedances between loops of wires over a sheet that carries their return, per unit current.

    A wire that touches the sheet passes its current into it; a wire through a hole does not. Without a frequency the
    sheet is a perfect conductor and the result is in H; with one it is R + jwL of sheet and field.
    """
    xs, ys = sheet.cells()
    solid = _solid(sheet, void)
    index = -np.ones(solid.shape, int)
    index[solid] = np.arange(solid.sum())
    pitch = sheet.pitch
    along_x, along_y = np.argwhere(solid[:-1] & solid[1:]), np.argwhere(solid[:, :-1] & solid[:, 1:])
    count, split, bars = int(solid.sum()), len(along_x), len(along_x) + len(along_y)
    table = _tape_table(max(solid.shape) + 1, max(solid.shape) + 1, pitch)
    partial = np.zeros((bars, bars))
    for block, cells, across, along in ((slice(0, split), along_x, 1, 0), (slice(split, bars), along_y, 0, 1)):
        lateral = np.abs(cells[:, None, across] - cells[None, :, across])
        axial = np.abs(cells[:, None, along] - cells[None, :, along])
        partial[block, block] = table[lateral, axial]
    incidence = np.zeros((count, bars))
    for column, (i, j) in enumerate(along_x):
        incidence[index[i, j], column], incidence[index[i + 1, j], column] = 1, -1
    for column, (i, j) in enumerate(along_y, split):
        incidence[index[i, j], column], incidence[index[i, j + 1], column] = 1, -1
    cells = (along_x, along_y)
    drive, injected = np.zeros((bars, len(loops))), np.zeros((count, len(loops)))
    for number, wires in enumerate(loops):
        for wire in wires:
            for (x, y, z), sign in ((wire.start, -1.0), (wire.end, 1.0)):
                i, j = round((x - xs[0]) / pitch), round((y - ys[0]) / pitch)
                if abs(z) < 1e-9 and solid[i, j]:
                    injected[index[i, j], number] += sign * wire.current
            if wire.start[2] == wire.end[2]:
                axis = 0 if wire.start[1] == wire.end[1] else 1
                block = slice(0, split) if axis == 0 else slice(split, bars)
                drive[block, number] += _flux_from(wire, axis, cells[axis], (xs, ys), pitch)
    factor = 1.0 if frequency is None else 2j * math.pi * frequency
    impedance = partial * factor
    if frequency is not None:
        impedance = impedance + sheet.sheet_ohm * np.eye(bars)
    system = np.zeros((bars + count, bars + count), impedance.dtype)
    system[:bars, :bars] = impedance
    system[:bars, bars:] = -incidence.T
    system[bars:, :bars] = incidence
    # One potential is free; pin it.
    system[bars, bars:] += 1e-9
    current = np.linalg.solve(system, np.concatenate([-factor * drive, injected]))[:bars]
    own = np.array([[_wire_inductance(one, two) for two in loops] for one in loops])
    across = factor * drive.T @ current
    return factor * own + across + across.T + current.T @ impedance @ current


def _flux_from(wire: Wire, axis: int, cells: np.ndarray, centers: tuple, pitch: float) -> np.ndarray:
    """Mutual inductance of a horizontal wire with every sheet bar along the same axis, times its current."""
    origin, end, line, level = wire.start[axis], wire.end[axis], wire.start[1 - axis], wire.start[2]
    start, lateral = centers[axis][cells[:, axis]], centers[1 - axis][cells[:, 1 - axis]]
    length, bar = np.full(len(cells), abs(end - origin)), np.full(len(cells), pitch)
    # Wide tracks are several filaments sharing the current equally; so are the sheet's bars.
    spread = (np.arange(8) + 0.5) / 8 * wire.width - wire.width / 2 if wire.width else np.zeros(1)
    strips = (np.arange(4) + 0.5) / 4 * pitch - pitch / 2
    total = sum(_parallel_filaments(length, bar, start - min(origin, end), np.hypot(lateral + strip - line - shift, level))
                for shift in spread for strip in strips)
    return math.copysign(wire.current, end - origin) * total / (len(spread) * len(strips))


def wire_inductance(loop: list[Wire]) -> float:
    """Inductance in H of a closed loop of wires in open space."""
    return _wire_inductance(loop, loop)


def _wire_inductance(loop: list[Wire], other: list[Wire]) -> float:
    return sum(one.current * two.current * neumann((one.start, one.end), (two.start, two.end),
                                                   (one.radius + two.radius) / 2 if _may_touch(one, two) else 0.0)
               for one in loop for two in other)


def _may_touch(one: Wire, two: Wire) -> bool:
    """Wires at one level, or upright ones in one place, act at the distance of their cross-sections."""
    upright = one.start[2] != one.end[2], two.start[2] != two.end[2]
    if all(upright):
        return one.start[:2] == two.start[:2]
    return not any(upright) and one.start[2] == two.start[2]
