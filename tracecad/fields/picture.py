"""What the page and agents see of a solution: voltages, copper, fields and places as one data set."""

import json
import math
import timeit
from collections.abc import Callable, Sequence
from copy import copy
from dataclasses import dataclass
from itertools import batched, pairwise

import numpy as np

from tracecad.sim.parasitics.stack import Stackup

from .basis import Metric, Reduced, between, reduce, strength_of, thinned
from .currents import NetCurrents
from .dataset import Arrays, FieldSet
from .drawing import GOOD, Drawing, Piece, rounding
from .electric import Plates, bytes_per_cell
from .impedance import impedances
from .kernels import Space
from .magnetic import STEP_SHARE
from .mesh import MOST_CELLS
from .options import Options
from .places import Voltages, copper_of, ranked
from .raster import Grid
from .recovery import (
    ScopeInfo,
    build_availability,
    build_scope,
    suggest_recovery_options,
)
from .run import Run
from .solution import (
    FAST_HZ,
    Solution,
    blocks,
    can_have_eddies,
    cell_densities,
    highest_hz,
)
from .voltage import NetVoltage, even_voltage, net_voltage
from .volumes import electric_levels, electric_surface, magnetic_levels, pairs

Progress = Callable[[str, float], None]

MOST_BYTES = 8 * 2**20
_VOLT_ERROR, _DROP_ERROR, _LEAST_DROP_V = 1e-3, 1e-2, 1e-3  # Of the largest voltage, of a net's own drop, and the least drop.
_VOLT_SAMPLES = 200
_NETS_AT_ONCE = 64  # Whose errors in voltage are weighed together.
_MOST_VOLT_PATTERNS = 16
_VOLT_NOTE_V = 0.02
_MOST_MOMENTS, _LINE_ERROR = 1500, 0.005
_FINEST_CHARGE_MM, _COARSEST_CHARGE_MM, _MOST_CHARGES = 0.1, 0.2, 80_000
_ELECTRIC_TRANSFORMS = 200  # Of all layers there and back, whose time the field of one voltage pattern takes.
_MAGNETIC_TRANSFORMS = 250  # The same for one pattern of current, on as many points as there are cells of charge.
_TIMED, _MOST_TIMED = 3, 1024  # How often, and cells along a side: a very large board would take much memory for it.
_WORST_CHARGE_MM = 1.0  # Coarser ones would no longer show the tracks.
_TRACK_SHARE = 0.5  # Of all bytes, from which on tracks are stored with fewer triangles than the calculation has.
_MOST_TRACK_SHARE = 0.6  # Of all bytes, from which on even the fewest triangles need fewer patterns.
_FEWEST_PATTERNS = 4
_EVEN_MOMENTS = 75  # Of the whole run, at which voltages are checked and densities keep to their range.
_LEAST_SHARE = 0.1  # Of all bytes for planes and fields.
_QUIET = 1e-3  # Share of the highest density up to which the density of a net on a layer may be drawn as it comes.
_PLANE_SHARE, _MAGNETIC_SHARE, _ELECTRIC_SHARE, _SURFACE_SHARE = 0.29, 0.29, 0.15, 0.2  # Of the bytes that tracks leave.
_ENTRY_BYTES, _REST_BYTES = 1_500, 50_000  # In the header: of one plane; of places, notes and the fields.
_NOTHING = 1e-6  # Share of the highest density below which rounding speaks.
_FACE_MM, _MODEL_COPPER_MM = 1.545, 0.035  # KiCad's 3D model of a board without a stack, 1.6 mm thick.
_ENDS = {"time": "The time limit ended the refinement", "memory": "The memory ended the refinement", "finest": "Refinement stopped"}
_LACKS = {"time": "no time", "memory": "not enough memory"}
_KINDS = {"density": "current density", "loss": "heat", "detour": "return path", "drop": "voltage drop"}
_NOTES = ("Calculated from the simulated currents, not measured.",
          ("Parts count as flat connections between their pads. Coils, leads and part bodies add fields that are not shown, so the real field "
          "beside parts can be higher."),
          "Tracks and small pours keep their resistive current pattern at every frequency; planes do not.")


@dataclass(frozen=True)
class _Volts:
    """Voltages of all nets as a few common patterns."""

    nets: list[tuple[NetVoltage, NetCurrents, slice]]
    reduced: Reduced
    error_v: float

    def patterns(self, columns: slice) -> np.ndarray:
        return self.reduced.mixing[columns]


@dataclass(frozen=True)
class _Missed:
    """The most that lines between shown samples are off: a share of the currents, volts at pads, and whether a reader has to know."""

    currents: float
    volts: float
    is_notable: bool


class Picture:
    """Everything that the page and agents see of one solution."""

    def __init__(self, run: Run, solution: Solution, mesh: dict, unsure: Sequence[tuple[str, str]], options: Options, assumed: bool,
                 memory: tuple[float, float], progress: Progress, *, scope_info: ScopeInfo | None = None, room_bytes: float = 0.0):
        """`unsure` names kinds and nets of values that only one mesh has. `memory` is what may be held beside the solution, and
        what the parts that work side by side may hold together. `scope_info` is the whole run, and `room_bytes` the memory of the room."""
        self._run, self._solution, self._mesh, self._options, self._assumed = run, solution, mesh, options, assumed
        self._board, self._stack, self._progress = run.board, run.board.stack, progress
        self._record, self._arrays, self._unsure = run.record, Arrays(), unsure
        self._spare_bytes, self._parts_bytes = memory
        self._electric_note, self._is_magnetic_coarse = "", False
        self._drawing_error, self._is_coarser, self._rounding_v = 0.0, False, 0.0
        self._scope, self._room_bytes = scope_info, room_bytes

    def field_set(self, most_bytes: int) -> FieldSet:
        self._progress("Voltage along the nets", 0.0)
        volts, drawing = self._fitting(most_bytes * _MOST_TRACK_SHARE)
        solution, reduced = self._solution, self._solution.reduced
        kept = self._kept
        coefficients = {"current": reduced.course[:, kept], "voltage": volts.reduced.course[:, kept]}
        copper, vias = self._tracks(drawing, max(most_bytes * _TRACK_SHARE, drawing.least_bytes())), self._vias()
        lines, nets, stack = list(impedances(solution.copper)), self._net_states(volts), {**_plain(self._stack), "assumed": self._assumed}
        facts = {
            "version": 1, "result": "", "revision": "", "board_sha256": self._board.sha256, "analysis": self._record.analysis,
            "stack": stack, "layers": self._layers(), "impedance": lines, "nets": nets, "pads": self._pads(),
            "connections": [_plain_placed(item) for item in self._run.placed]}
        planes = sum(len(net.flow.planes) for _, net, _ in volts.nets)
        header_bytes = len(json.dumps([facts, copper, vias])) + _ENTRY_BYTES * planes + _REST_BYTES
        left = most_bytes - self._arrays.size - sum(4 * _with_parts(values).size for values in coefficients.values()) - 8 * len(kept) - header_bytes
        left = max(left, most_bytes * _LEAST_SHARE)
        copper += self._planes(volts, left * _PLANE_SHARE)
        self._progress("Magnetic field", 0.1)
        depth, bottom = self._stack.layers[self._stack.names[-1]]
        magnetic, peak, self._is_magnetic_coarse = magnetic_levels(solution, self._board.bounds, depth + bottom, self._heights, left * _MAGNETIC_SHARE, self._spare_bytes)
        magnetic = [self._stored(level) for level in magnetic]
        self._progress("Electric field", 0.4)
        electric, surface = self._electric(volts, left * _ELECTRIC_SHARE, left * _SURFACE_SHARE)
        self._progress("Places", 0.95)
        places = ranked(solution, self._circuit_volts(volts), lines, peak, self._record.axis)
        full_board, full_record = (self._scope.full_board, self._scope.full_record) if self._scope else (self._board, self._record)
        omitted = sorted(set(full_board.nets) - set(self._board.nets))
        full_span = (float(full_record.x[0]), float(full_record.x[-1])) if full_record.analysis == "tran" and len(full_record.x) else None
        missing_history = (self._options.time_window_s is not None and len(full_record.x) > 0
                           and self._options.time_window_s[0] > float(full_record.x[0]))
        effective_window = (float(self._record.x[0]), float(self._record.x[-1])) if self._options.time_window_s is not None else None
        scope = build_scope(self._options, omitted_nets=omitted, full_span_s=full_span, missing_prefix_history=missing_history,
                            effective_window_s=effective_window)
        nets.update({name: {"state": "omitted", "reason": "Excluded by selected net scope.", "reference": None, "drop_range": None} for name in omitted})
        limits = {
            "highest_hz": highest_hz(self._board), "reproduction_error_pct": round(float(100 * self._reproduction_error()), 2),
            "voltage_error_v": volts.error_v + self._rounding_v + self._missed.volts, "mesh": self._mesh, "notes": self._notes(volts)}
        solution = self._solution
        full_return_planes = set()
        if self._options.nets is not None and any(full_board.nets[name].fills for name in omitted):
            full_copper = copy(solution.copper)
            full_copper.board, full_copper.planes, full_copper._small = full_board, {}, {}
            for net in full_board.nets.values():
                for layer, fill in net.fills.items():
                    full_copper._place(net, layer, fill)
            areas = {}
            for (net, _), area in full_copper.planes.items():
                areas[net] = areas.get(net, 0.0) + area.area
            if areas:
                full_return_planes.add(max(areas, key=areas.get))
            del full_copper
        limits["availability"] = build_availability(self._mesh, is_magnetic_coarse=self._is_magnetic_coarse,
                                                    electric_present=bool(electric or surface), electric_note=self._electric_note, is_scoped=scope is not None,
                                                    has_returns=bool(solution.returns), has_without_return=bool(solution.without_return),
                                                    magnetic_present=bool(magnetic),
                                                    excluded_return_plane=bool(full_return_planes - set(self._board.nets)))
        if missing_history and can_have_eddies(self._record.analysis, self._record.x) and any(n.fills for n in self._board.nets.values()):
            note = "Time window omits earlier transient history; decaying plane eddy currents from prior edges are not carried over."
            for quantity in ("current_density", "return_path", "magnetic_field"):
                if limits["availability"][quantity]["state"] != "omitted" and limits["availability"][quantity].get("reason") != "partial_return":
                    limits["availability"][quantity] = {"state": "reduced", "reason": "window_history", "note": note}
            limits["notes"].append(note)
        limits["recovery_options"] = self._recovery_options(places)
        if scope is not None:
            limits["scope"] = scope
            limits["notes"].append(f"Scoped calculation: time window {scope['time_window_s']}; omitted nets: {', '.join(omitted) or 'none'}.")
        header = {
            **facts, "limits": limits, "places": places,
            "axis": {"unit": self._record.axis, "values": self._arrays.add(self._record.x[kept], "f8")},
            "bases": {name: {"coefficients": self._arrays.add(_with_parts(values), "f4")} for name, values in coefficients.items()},
            "copper": copper, "vias": vias, "magnetic": magnetic or None, "electric": electric or None, "electric_surface": surface}
        summary = {"analysis": self._record.analysis, "stack": stack, "limits": limits, "nets": nets, "places": places,
                   "connections": facts["connections"], "impedance": lines, "bytes": self._arrays.size}
        return FieldSet(header, self._arrays.chunks, summary)

    def _recovery_options(self, places: list[dict]) -> list[dict]:
        """Narrower calculations that fit this room, when memory alone ended the refinement before a second mesh."""
        if self._scope is None:
            return []
        scope = self._scope
        return suggest_recovery_options(scope.design, scope.full_board, scope.full_record, scope.full_placed, self._solution, places,
                                        self._mesh, self._options, self._room_bytes, scope.first_mesh_s, scope.baseline_bytes)

    def _fitting(self, most_bytes: float) -> tuple[_Volts, Drawing]:
        """Voltages, and all copper on triangles. A board whose copper needs more room than that gets fewer patterns."""
        volts = self._voltages(_MOST_VOLT_PATTERNS)
        drawing = self._drawing(volts)
        if drawing.least_bytes() > most_bytes:
            present = max(len(self._solution.reduced.course), len(volts.reduced.course))
            count = next((count for count in range(present - 1, _FEWEST_PATTERNS - 1, -1) if drawing.least_bytes(count) <= most_bytes), None)
            if count is None:
                raise ValueError("the board has more copper than one field picture can hold")
            self._solution = self._solution.with_patterns(count)
            volts = self._voltages(count)
            drawing = self._drawing(volts)
        return volts, drawing

    # Voltages

    def _voltages(self, most_patterns: int) -> _Volts:
        solution, found, first = self._solution, [], 0
        currents = {net.net: net for net in solution.currents.nets}
        for name in self._board.nets:
            state = "missing" if name in self._run.states or name in solution.currents.refused else "ok"
            if name in currents:
                reference = self._run.reference(name)
                voltage = net_voltage(solution.copper, currents[name], solution.course, self._run.known(name, reference), reference)
                net = currents[name]
            else:
                voltage, net = even_voltage(solution.copper, name, self._run.volts(name), state)
            found.append((voltage, net, slice(first, first + len(voltage.course))))
            first += len(voltage.course)
        course = np.concatenate([voltage.course for voltage, _, _ in found])
        reduced = reduce(course, self._volt_metric(found, course), 1.0, most_patterns, np.full(course.shape[1], math.sqrt(len(found))))
        missed = course - reduced.mixing @ reduced.course
        error = max((float(np.abs(np.stack(list(voltage.pads.values())) @ missed[columns]).max(initial=0.0)) for voltage, _, columns in found if voltage.pads), default=0.0)
        return _Volts(found, reduced, error)

    @staticmethod
    def _volt_metric(found: list, course: np.ndarray) -> Metric:
        """Errors in units of what they may be: a share of the largest voltage, and one of each net's own drop. Nets share no
        pattern, so a few at a time are enough. Rows over the patterns of all nets take hundreds of megabytes on a large board."""
        most = max((float(np.abs(course[columns.start]).max(initial=0.0)) for _, _, columns in found), default=0.0) or 1.0
        form = np.zeros((len(course), len(course)))
        for some in batched(found, _NETS_AT_ONCE):
            block = slice(some[0][2].start, some[-1][2].stop)
            rows = []
            for voltage, _, columns in some:
                shapes = np.concatenate([*voltage.meshes, *voltage.planes, *([np.stack(list(voltage.pads.values()))] if voltage.pads else [])])
                picked = shapes[np.linspace(0, len(shapes) - 1, min(len(shapes), _VOLT_SAMPLES)).astype(int)]
                row, first = np.zeros((1 + len(picked), block.stop - block.start)), columns.start - block.start
                row[0, first] = 1 / (_VOLT_ERROR * most)
                drops = picked[:, 1:]
                if drops.shape[1]:
                    largest = float(np.abs(drops @ course[columns][1:]).max(initial=0.0))
                    row[1:, first + 1:first + 1 + drops.shape[1]] = drops / (_DROP_ERROR * max(largest, _LEAST_DROP_V) * math.sqrt(len(picked)))
                rows.append(row)
            stacked = np.concatenate(rows)
            form[block, block] = stacked.T @ stacked
        return Metric.of(form)

    def _circuit_volts(self, volts: _Volts) -> Voltages:
        solution, run = self._solution, self._run
        references, pads, resistive = {}, {}, {}
        for voltage, net, _ in volts.nets:
            if voltage.reference is None:
                continue
            references[voltage.net] = voltage.reference
            pads[voltage.net] = {pin: voltage.at_pad(pin) for pin in net.drive.pins}
            resistive[voltage.net] = {pin: net.flow.pad_volts[pin] @ solution.course[net.columns] for pin in net.drive.pins}
        known = {name: self._run.volts(name) for name in self._board.nets if name in run.record.nets}
        return Voltages(references, known, pads, resistive)

    # Pictures

    def _moments(self, volts: _Volts) -> np.ndarray:
        """The samples that the data set keeps."""
        axis, count = self._record.x, len(self._record.x)
        if self._record.analysis != "tran":
            return np.linspace(0, count - 1, min(count, 2 * _MOST_MOMENTS)).round().astype(int)
        course = self._solution.reduced.course
        kept = [thinned(axis, course, strength_of(course), _LINE_ERROR, _MOST_MOMENTS)] if len(course) else []
        if len(volts.reduced.course):
            allowed = np.full(count, math.sqrt(len(volts.nets)))
            kept.append(thinned(axis, volts.reduced.course, allowed, 1.0, _MOST_MOMENTS))
        return np.unique(np.concatenate([np.array([0, count - 1]), *kept]))

    def _missed_between(self, volts: _Volts) -> "_Missed":
        """What straight lines between the kept samples miss. A long run that repeats itself has more bends than there are samples to keep."""
        axis, course, kept = self._record.x, self._solution.reduced.course, self._kept
        usual = _LINE_ERROR if self._record.analysis == "tran" else 0.0
        if len(kept) == len(axis):
            return _Missed(usual, 0.0, False)
        currents = float((np.linalg.norm(between(axis, course, kept), axis=0) / strength_of(course)).max()) if len(course) else 0.0
        missed = between(axis, volts.reduced.course, kept)
        at_pads = (shape @ volts.patterns(columns) @ missed for voltage, _, columns in volts.nets for shape in voltage.pads.values())
        is_notable = currents > _LINE_ERROR or (np.linalg.norm(missed, axis=0) > math.sqrt(len(volts.nets))).any()
        return _Missed(max(currents, usual), max((float(np.abs(course).max()) for course in at_pads), default=0.0), bool(is_notable))

    def _drawing(self, volts: _Volts) -> Drawing:
        solution, pieces = self._solution, []
        self._kept = self._moments(volts)
        self._missed = self._missed_between(volts)
        # Between them a page mixes evenly, so nothing it shows can exceed what holds at all of them.
        reduced = solution.reduced
        most = max((peak.value for peak in solution.highest.values()), default=0.0)
        even = np.linspace(0, len(solution.axis) - 1, min(len(solution.axis), _EVEN_MOMENTS)).round().astype(int)
        strongest = np.abs(reduced.course).argmax(axis=1) if len(reduced.course) else []
        course, counted = (reduced.course[:, moments] for moments in (np.union1d(even, strongest).astype(int), np.intersect1d(self._kept, solution.covered)))
        volt_course = volts.reduced.course[:, even]
        for voltage, net, columns in volts.nets:
            densities = solution.currents.off_planes(net, reduced.mixing)[0] if net.columns.stop else [None] * len(net.flow.meshes)
            drop = max(*np.abs(_drop_range(voltage, solution.covered)), _LEAST_DROP_V)
            for flow, shape, density in zip(net.flow.meshes, voltage.meshes, densities):
                if not len(flow.mesh.triangles):
                    continue
                peak = solution.highest.get((voltage.net, flow.layer, "mesh"))
                matters = peak is not None and peak.value > _QUIET * most
                highest = peak.value * self._stack.layers[flow.layer][1] if peak else math.inf
                pieces.append(Piece(voltage.net, flow.layer, flow.mesh, density, shape @ volts.patterns(columns), course, counted, highest,
                                    reduced.course[:, peak.sample] if matters else None, volt_course, drop))
        return Drawing(pieces, solution.copper.drawn, solution.copper.divisions + 1)

    def _tracks(self, drawing: Drawing, most_bytes: float) -> list[dict]:
        found = []
        drawn, self._is_coarser = drawing.within(most_bytes)
        self._drawing_error = max((picture.error for picture in drawn), default=0.0)
        for piece, picture in zip(drawing.pieces, drawn):
            found.append({
                "id": f"{piece.net}:{piece.layer}:tracks", "net": piece.net, "layer": piece.layer, "form": "mesh",
                "highest": self._highest(piece.net, piece.layer, "mesh"),
                "positions": self._arrays.places(picture.mesh.points), "triangles": self._arrays.indices(picture.mesh.triangles),
                "density": None if picture.density is None
                else self._arrays.patterns(np.moveaxis(picture.density, -1, 0) / self._stack.layers[piece.layer][1]),
                "potential": self._volts_stored(picture.volts.T, np.abs(piece.volt_course).max(axis=1), piece.is_precise)})
        return found

    def _volts_stored(self, values: np.ndarray, course: np.ndarray, is_precise: bool = False) -> dict:
        """`course` [pattern] is the largest strength of every pattern."""
        if is_precise:
            return self._arrays.add(values, "f4")
        self._rounding_v = max(self._rounding_v, float(rounding(values.reshape(len(values), math.prod(values.shape[1:])).T, course[:, None]).max(initial=0.0)))
        return self._arrays.patterns(values)

    def _planes(self, volts: _Volts, most_bytes: float) -> list[dict]:
        solution, grid = self._solution, self._solution.copper.grid
        flows = [(voltage, columns, index, flow) for voltage, net, columns in volts.nets for index, flow in enumerate(net.flow.planes)]
        if not flows:
            return []
        each = 4 * len(solution.reduced.course) + 2 * len(volts.reduced.course) + 1
        windows = [(slice(flow.cells[0].min(), flow.cells[0].max() + 1), slice(flow.cells[1].min(), flow.cells[1].max() + 1)) for *_, flow in flows]
        area = sum((x.stop - x.start) * (y.stop - y.start) for x, y in windows)
        parts = max(1, math.ceil(math.sqrt(area * each / max(most_bytes, 1))))
        found = []
        for (voltage, columns, index, flow), window in zip(flows, windows):
            nx, ny = (axis.stop - axis.start for axis in window)
            own = np.zeros((nx, ny), np.float32)
            place = flow.cells[0] - window[0].start, flow.cells[1] - window[1].start
            own[place] = 1
            share = blocks(own, parts)
            potential = np.zeros((len(volts.reduced.course), nx, ny), np.float32)
            potential[:, place[0], place[1]] = (voltage.planes[index] @ volts.patterns(columns)).T
            potential = np.divide(blocks(potential, parts), share, out=np.zeros((len(potential), *share.shape), np.float32), where=share > 0)
            faces = solution.faces[:, :, solution.currents.layers.index(flow.layer)] if solution.currents.planes else None
            density = None
            if faces is not None and len(faces):
                cells = cell_densities(faces, grid.pitch)[:, :, window[0], window[1]] * own
                density = self._arrays.patterns(np.moveaxis(blocks(cells, parts), 1, -1) / self._stack.layers[flow.layer][1])
            found.append({
                "id": f"{voltage.net}:{flow.layer}:plane", "net": voltage.net, "layer": flow.layer, "form": "raster",
                "highest": self._highest(voltage.net, flow.layer, "raster"),
                "origin_mm": [grid.origin[0] + window[0].start * grid.pitch, grid.origin[1] + window[1].start * grid.pitch],
                "pitch_mm": parts * grid.pitch, "size": list(share.shape), "mask": self._arrays.add(share > 0, "u1"),
                "density": density, "potential": self._volts_stored(potential, np.abs(volts.reduced.course).max(axis=1))})
        return found

    def _electric(self, volts: _Volts, levels_bytes: float, surface_bytes: float) -> tuple[list[dict], dict | None]:
        course = volts.reduced.course
        if not len(course):
            return [], None
        pitch = self._charge_pitch_that_fits(len(course))
        if pitch is None:
            return [], None
        copper = {layer: [(net.name, shape) for net in self._board.nets.values() if (shape := copper_of(net, layer)) is not None]
                  for layer in self._stack.names}
        plates = Plates(Grid.around(self._board.bounds, pitch), self._stack, copper)
        grid = plates.grid
        patterns = {voltage.net: volts.patterns(columns)[0] for voltage, _, columns in volts.nets}
        solved = plates.solved(patterns, lambda share: self._progress("Electric field", 0.4 + 0.4 * share))
        surface = electric_surface(self._solution, solved, course, grid.origin, pitch, surface_bytes)
        levels = electric_levels(self._solution, solved, course, grid.origin, pitch, self._board.bounds, self._heights, levels_bytes)
        return [self._stored(level) for level in levels], self._stored(surface)

    def _charge_pitch_that_fits(self, patterns: int) -> float | None:
        """The usual one, or on a board that is too large or has too many layers for the memory, a coarser one. None if there is none."""
        usual, (left, top, right, bottom) = _charge_pitch(self._board.bounds), self._board.bounds
        held, each = bytes_per_cell(len(self._stack.names), patterns)
        cells = min(self._spare_bytes / held, self._parts_bytes / each)
        fitting = math.sqrt((right - left) * (bottom - top) / cells) if cells > 0 else math.inf
        if fitting <= usual:
            return usual
        if fitting > _WORST_CHARGE_MM:
            self._electric_note = "The electric field is left out: this board is too large for it with the memory here."
            return None
        self._electric_note = f"The electric field is calculated on squares of {fitting:.2g} mm, coarser than usual, because of the memory."
        return fitting

    @property
    def _heights(self) -> list[float]:
        return [height for height in self._options.heights_mm if height]

    def _stored(self, entry: dict) -> dict:
        return {**entry, "values": self._arrays.patterns(entry["values"])}

    def _highest(self, net: str, layer: str, form: str) -> float | None:
        peak = self._solution.highest.get((net, layer, form))
        if peak is None:
            return None
        return peak.value if peak.value > _NOTHING * max(other.value for other in self._solution.highest.values()) else 0.0

    def _vias(self) -> list[dict]:
        found, solution = [], self._solution
        for net in solution.currents.nets:
            if not net.flow.holes:
                continue
            amperes = solution.currents.off_planes(net, solution.reduced.mixing)[1]
            for hole, current in zip(net.flow.holes, amperes):
                found.append({"net": net.net, "at_mm": list(hole.at), "drill_mm": hole.drill, "from": hole.upper, "to": hole.lower,
                              "current": self._arrays.add(current, "f4")})
        return found

    # Text and small facts

    def _net_states(self, volts: _Volts) -> dict[str, dict]:
        returns, refused, nets = self._solution.returns, self._solution.currents.refused, {}
        for voltage, _, _ in volts.nets:
            name = voltage.net
            if name in self._run.states:
                state, reason = self._run.states[name]
            elif name in refused:
                state, reason = "missing", refused[name]
            elif voltage.state == "approximate":
                state, reason = "approximate", (
                    "The simulated circuit has one voltage for all pads of this net. The drop along its copper is therefore "
                    "calculated from resistance alone, and parallel parts share its current as if their pads were joined directly.")
            else:
                state, reason = "ok", None
            pin = voltage.reference or (self._run.reference(name) if voltage.pads else None)
            if state != "missing" and (doubt := getattr(self._record, "approximate", {}).get(name)):
                state, reason = "approximate", " ".join(filter(None, (doubt, reason)))
            nets[name] = {"state": state, "reason": reason, "reference": list(pin) if pin else None,
                          "drop_range": _drop_range(voltage, self._solution.covered)}
            if path := returns.get(name):
                nets[name]["return"] = {"net": path.net, "layers": path.layers, "share_dc": round(path.steady, 4),
                                        "share_fast": round(path.fast, 4), "fast_hz": FAST_HZ}
        for name, (state, reason) in self._run.states.items():
            nets.setdefault(name, {"state": state, "reason": reason, "reference": None, "drop_range": None})
        return nets

    def _reproduction_error(self) -> float:
        response = self._solution.currents.response
        return self._solution.reduced.error + self._drawing_error + (response.error + self._solution.currents.undriven if response else 0.0) + self._missed.currents

    def _notes(self, volts: _Volts) -> list[str]:
        notes = list(_NOTES)
        if volts.error_v > _VOLT_NOTE_V:
            notes.append(f"The stored patterns miss up to {volts.error_v:.2g} V: more nets change on their own than a data set can hold.")
        if self._missed.is_notable:
            notes.append(f"This run changes more often than the {len(self._kept)} samples shown can follow. Between them, currents can differ by up to "
                         f"{math.ceil(100 * self._missed.currents)} % of their strength and voltages by up to {self._missed.volts:.2g} V. "
                         "Places and highest values cover all samples used.")
        if wider := [flow.mesh.widest_mm for net in self._solution.currents.nets for flow in net.flow.meshes if flow.mesh.widest_mm]:
            notes.append(f"A piece of copper has at most {MOST_CELLS} cells, so some are up to {max(wider):.2g} mm wide, more than was asked for.")
        if self._assumed:
            notes.append(f"The layer stack is assumed: {_gaps(self._stack)} mm between the copper layers and 1 oz of copper outside.")
        if self._mesh["limited_by"] in ("time", "memory", "finest"):
            notes.append(f"{_ENDS[self._mesh['limited_by']]} before two meshes agreed. Values may be wrong by up to {self._mesh['error_pct']} %." if self._mesh["error_pct"] is not None
                         else f"There was {_LACKS[self._mesh['limited_by']]} for a second, finer mesh, so the error of this one is unknown.")
        if self._is_coarser or self._drawing_error > GOOD:
            reason = "To fit the file, tracks are drawn with fewer triangles than calculated." if self._is_coarser else \
                "Colours on tracks change evenly from corner to corner of a triangle and end at the highest value."
            notes.append(f"{reason} For a net on a layer, they are off by up to {math.ceil(100 * self._drawing_error)} %, as the "
                         "root mean square over its area when its density is highest. Places and highest values are not affected. "
                         f"Positions are rounded to {1e3 * max(map(abs, self._board.bounds)) / 65535:.1g} \u00b5m, and copper thinner than that is not drawn.")
        if self._is_magnetic_coarse:
            notes.append("The magnetic field is calculated on fewer points than usual because of the memory, so its highest value may be too low.")
        if self._electric_note:
            notes.append(self._electric_note)
        for kind, net in self._unsure:
            notes.append(f"Only one of the last two meshes gives the {_KINDS[kind]} of {net}, so its error is unknown.")
        if lost := self._solution.without_return:
            notes.append(f"The return path of {' and '.join(lost)} could not be calculated.")
        if pours := self._solution.currents.resistive_pours:
            notes.append(f"The pours on {' and '.join(pours)} are cut into strips by tracks. They keep their resistive current at every frequency.")
        hidden = highest_hz(self._board)
        if self._record.analysis == "ac" and self._record.x.max() > hidden:
            notes.append(f"Above {hidden / 1e6:.0f} MHz the board is too large for these fields.")
            notes.append(f"Places and highest values cover the sweep up to {hidden / 1e6:.0f} MHz." if self._solution.is_covered
                         else "Nothing in this sweep is covered. Places and highest values are those of the whole sweep.")
        if self._solution.reduced.error > 0.03:
            notes.append(f"The stored patterns miss up to {100 * self._solution.reduced.error:.0f} % at the worst moment.")
        return notes

    def _layers(self) -> list[dict]:
        names, count = self._stack.names, len(self._stack.names)
        step = _FACE_MM / max(count - 1, 1)
        bottoms = [0.0 if index == count - 1 else step * (count - 1 - index) - _MODEL_COPPER_MM for index in range(count)]
        return [{"name": name, "depth_mm": self._stack.layers[name][0], "thickness_mm": self._stack.layers[name][1],
                 "model_z_mm": round(bottom + _MODEL_COPPER_MM / 2, 4)} for name, bottom in zip(names, bottoms)]

    def _pads(self) -> list[dict]:
        missing = {*self._run.states} & {*self._record.missing}
        return [{"ref": pin[0], "pad": pin[1], "net": net.name, "at_mm": list(pad.at), "layers": list(pad.layers), "voltage": f"v:{pin[0]}.{pin[1]}",
                 "current": f"i:{pin[0]}.{pin[1]}" if net.name not in missing and pin in self._record.pads else None}
                for net in self._board.nets.values() for pin, pad in net.pads.items()]


def expected_seconds(solution: Solution, options: Options, threads: int) -> float:
    """About how long the pictures of any mesh will take, by the time of one transform on this machine. As a rule it is less."""
    bounds, layers = solution.copper.board.bounds, len(solution.copper.board.stack.names)
    charges = Grid.around(bounds, _charge_pitch(bounds))
    sample = tuple(min(count, _MOST_TIMED) for count in charges.size)
    space, empty = Space(sample, charges.pitch), np.zeros(sample, np.float32)
    transform = min(timeit.repeat(lambda: space.back(space.forward(empty)), number=1, repeat=_TIMED)) * layers * charges.cells / math.prod(sample)
    electric = _ELECTRIC_TRANSFORMS * math.ceil(min(len(solution.copper.board.nets), _MOST_VOLT_PATTERNS) / threads)
    nodes = sum(Grid.around(bounds, 2 * STEP_SHARE * abs(height)).cells for height, *_ in pairs(options.heights_mm))
    magnetic = _MAGNETIC_TRANSFORMS * math.ceil(len(solution.reduced.course) / threads) * nodes / charges.cells
    return transform * (electric + magnetic)


def _charge_pitch(bounds: tuple[float, float, float, float]) -> float:
    left, top, right, bottom = bounds
    return min(max(_FINEST_CHARGE_MM, math.sqrt((right - left) * (bottom - top) / _MOST_CHARGES)), _COARSEST_CHARGE_MM)


def _drop_range(voltage: NetVoltage, covered: np.ndarray) -> list[float]:
    """Lowest and highest voltage below the reference pad over all pads and the samples that count."""
    if voltage.reference is None:
        return [0.0, 0.0]
    drops = voltage.at_pad(voltage.reference) - np.stack([voltage.at_pad(pin) for pin in voltage.pads])
    drops = drops[:, covered]
    if np.iscomplexobj(drops):
        most = float(np.abs(drops).max())
        return [-most, most]
    return [float(drops.min()), float(drops.max())]


def _with_parts(values: np.ndarray) -> np.ndarray:
    return np.stack([values.real, values.imag], axis=-1) if np.iscomplexobj(values) else values


def _gaps(stack: Stackup) -> str:
    """The insulation between the copper layers from the top down, as in '0.2, 1.09 and 0.2'."""
    gaps = [f"{lower[0] - upper[0] - upper[1]:.3g}" for upper, lower in pairwise(sorted(stack.layers.values()))]
    return " and ".join(filter(None, (", ".join(gaps[:-1]), *gaps[-1:])))


def _plain(stack: Stackup) -> dict:
    """The stack in the form of stack.json."""
    values = {name: getattr(stack, name) for name in ("resistivity_ohm_m", "temperature_c", "via_plating_mm", "relative_uncertainty")}
    result = {"layers": {name: list(layer) for name, layer in stack.layers.items()}, **values, "permittivity": list(stack.permittivity)}
    return {**result, "solder_mask": list(stack.solder_mask)} if stack.solder_mask else result


def _plain_placed(item) -> dict:
    return {"id": item.id, "kind": item.kind, "net": item.net, "pads": [list(pin) for pin in item.pads],
            "return_pads": [list(pin) for pin in item.return_pads], "chosen": item.chosen, "candidates": [list(pin) for pin in item.candidates]}
