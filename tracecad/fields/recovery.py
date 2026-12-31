"""Scope, availability and recovery options of a copper fields calculation."""

from collections.abc import Sequence
from dataclasses import dataclass, is_dataclass, replace
from typing import TYPE_CHECKING

import numpy as np
import shapely

from . import memory
from .options import Options
from .run import Run

if TYPE_CHECKING:
    from tracecad.sim.record import Record

    from .board import Board

LEVELS = {"standard": ((0.4, 2), (0.2, 3), (0.1, 4)), "fine": ((0.4, 2), (0.2, 3), (0.1, 4), (0.05, 6))}
LARGE_MM2, LARGE_LEVELS = 3000.0, ((1.6, 1), (0.8, 2))  # Boards from this area on begin with coarser meshes.
_WINDOW_SHARE = 0.05  # Of the run, on either side of the peak time of the hotspot.
_TIME_SAFETY = 2.5  # A finer mesh takes more time than its share of the memory suggests.
_COARSER_LEVELS = (3.2, 1), (1.6, 1), (0.8, 2), (0.4, 2)
_FINE_MM = 0.1


@dataclass(frozen=True)
class ScopeInfo:
    """The whole run and board behind a calculation, kept so that recovery options can be offered."""

    design: dict
    full_board: "Board"
    full_record: "Record"
    full_placed: tuple
    first_mesh_s: float
    baseline_bytes: float


def refinements_for(board, options: Options) -> list[tuple[str | None, shapely.Geometry | None, float]]:
    found = [(None, None, options.mesh_mm)] if options.mesh_mm else []
    for item in options.refine:
        if item.net is not None:
            if item.net not in board.nets:
                raise ValueError(f"refine names {item.net}, which has no copper that can be calculated")
            found.append((item.net, None, item.mesh_mm))
        elif item.ref is not None:
            pads = [pad.shape for net in board.nets.values() for pin, pad in net.pads.items() if pin[0] == item.ref]
            if not pads:
                raise ValueError(f"refine names {item.ref}, which is not on the board")
            found.append((None, shapely.box(*shapely.union_all(pads).bounds).buffer(1.0), item.mesh_mm))
        else:
            found.append((None, shapely.box(*item.box_mm), item.mesh_mm))
    return found


def schedule_for(run: Run, options: Options, refine, room_bytes: float) -> tuple[list[tuple[float, int]], int]:
    levels = mesh_levels_for(run.board, options)
    first = levels[0][0]
    coarser = [level for level in _COARSER_LEVELS if level[0] > first]
    before = []
    if memory.needed_first(run, first, room_bytes) > room_bytes:
        fits = [number for number, (pitch, _) in enumerate(coarser) if memory.needed_first(run, pitch, room_bytes) <= room_bytes]
        before = coarser[fits[-1] if fits else 0:]
    if not before and min((size for *_, size in refine), default=float("inf")) < _FINE_MM:
        before = [(LARGE_LEVELS if is_large_board(run.board, options) else LEVELS["standard"])[0]]
    return before + levels, len(before) if refine else 0


def is_large_board(board: "Board", options: Options) -> bool:
    left, top, right, bottom = board.bounds
    return options.mesh_mm is None and (right - left) * (bottom - top) > LARGE_MM2


def mesh_levels_for(board: "Board", options: Options) -> list[tuple[float, int]]:
    """The meshes a calculation begins with, the coarsest first."""
    return [*(LARGE_LEVELS if is_large_board(board, options) else ()), *_levels(options)]


def _levels(options: Options) -> list[tuple[float, int]]:
    if options.mesh_mm is None:
        return list(LEVELS[options.detail])
    return [(2 * options.mesh_mm, 2), (options.mesh_mm, 4)]


def scoped_placed(placed: Sequence, board: "Board") -> tuple:
    """Placed parts with only the pads of the board's nets. A part without any pad left is dropped."""
    pins = {pin for net in board.nets.values() for pin in net.pads}
    kept = []
    for item in placed:
        pads = tuple(pin for pin in item.pads if tuple(pin) in pins)
        return_pads = tuple(pin for pin in item.return_pads if tuple(pin) in pins)
        if pads or return_pads:
            kept.append(replace(item, pads=pads, return_pads=return_pads))
    return tuple(kept)


def _with_record(record, **updates):
    if is_dataclass(record):
        return replace(record, **updates)
    return type(record)(**(vars(record) | updates))


def scoped_inputs(board, record, options: Options):
    """Return scoped copies of the board and recording without changing the originals."""
    if options.nets is not None:
        for name in options.nets:
            if name not in board.nets:
                raise ValueError(f"nets names {name}, which has no copper that can be calculated")
        board = replace(board, nets={name: net for name, net in board.nets.items() if name in options.nets})
        pins = {pin for net in board.nets.values() for pin in net.pads}
        updates = {
            "nets": {key: value for key, value in record.nets.items() if key in board.nets},
            "pads": {key: value for key, value in record.pads.items() if key in pins},
            "pad_volts": {key: value for key, value in record.pad_volts.items() if key in pins},
            "missing": {key: value for key, value in record.missing.items() if key in board.nets},
            "approximate": {key: value for key, value in record.approximate.items() if key in board.nets},
        }
        placed = scoped_placed(getattr(record, "placed", ()), board)
        if hasattr(record, "placed"):
            updates["placed"] = placed
        if hasattr(record, "connections"):
            ids = {item.id for item in placed}
            updates["connections"] = {key: value for key, value in record.connections.items() if key in ids}
        record = _with_record(record, **updates)
    if options.time_window_s is not None:
        if record.analysis != "tran":
            raise ValueError("time_window_s requires a transient result")
        start, stop = options.time_window_s
        axis = record.x
        if len(axis) < 2 or stop < axis[0] or start > axis[-1]:
            raise ValueError("time_window_s lies outside the recorded transient")
        low, high = max(start, float(axis[0])), min(stop, float(axis[-1]))
        if low >= high:
            raise ValueError("time_window_s lies outside the recorded transient")
        x = np.concatenate(([low], axis[(axis > low) & (axis < high)], [high]))
        record = _with_record(record, x=x, **{
            name: {key: np.interp(x, axis, values) for key, values in getattr(record, name).items()}
            for name in ("nets", "pads", "pad_volts", "connections")
            if hasattr(record, name)
        })
    return board, record


def build_availability(mesh: dict, *, is_magnetic_coarse: bool, electric_present: bool, electric_note: str, is_scoped: bool,
                       has_returns: bool = True, has_without_return: bool = False, magnetic_present: bool = True,
                       excluded_return_plane: bool = False) -> dict:
    base = "scoped" if is_scoped else "full"
    magnetic = {"state": "reduced", "reason": "memory",
                "note": "Calculated on fewer sample points because of memory; peak may be underestimated."} if is_magnetic_coarse else {"state": base}
    electric = ({"state": "reduced" if electric_present else "omitted", "reason": "memory", "note": electric_note}
                if electric_note else {"state": base})
    if not magnetic_present:
        magnetic = {"state": "omitted", "reason": "no_current", "note": "No magnetic field volume produced."}
    if not has_returns:
        return_path = ({"state": "omitted", "reason": "scope", "note": "Return plane net excluded by selected net scope."}
                       if excluded_return_plane else
                       {"state": "omitted", "reason": "no_return", "note": "No return path could be calculated."})
    elif has_without_return:
        return_path = {"state": "reduced", "reason": "partial_return", "note": "Return path could not be calculated for every net."}
    else:
        return_path = {"state": base}
    error = mesh["error_pct"]
    convergence = "unknown" if error is None else ("converged" if mesh["limited_by"] == "agreement" else "bounded")
    return {"voltage_drop": {"state": base}, "current_density": {"state": base}, "return_path": return_path,
            "magnetic_field": magnetic, "electric_field": electric,
            "mesh_convergence": {"state": convergence, "error_pct": error, "limited_by": mesh["limited_by"]}}


def build_scope(options: Options, *, omitted_nets: list[str], full_span_s: tuple[float, float] | None,
                missing_prefix_history: bool = False, effective_window_s: tuple[float, float] | None = None) -> dict | None:
    if options.nets is None and options.time_window_s is None:
        return None
    window = effective_window_s if effective_window_s is not None else options.time_window_s
    scope = {"nets": list(options.nets) if options.nets else None, "omitted_nets": omitted_nets,
             "time_window_s": list(window) if window else None,
             "full_span_s": list(full_span_s) if full_span_s else None, "missing_prefix_history": missing_prefix_history}
    if options.time_window_s is not None and window != options.time_window_s:
        scope["requested_time_window_s"] = list(options.time_window_s)
    return scope


def suggest_recovery_options(scope: ScopeInfo, *, solution, places: list[dict],
                             mesh: dict, options: Options, room_bytes: float) -> list[dict]:
    """Narrower calculations whose second mesh fits the memory of this room, for a run that memory ended before any second mesh."""
    design, full_board, full_record, placed = scope.design, scope.full_board, scope.full_record, scope.full_placed
    first_mesh_s, baseline_bytes = scope.first_mesh_s, scope.baseline_bytes
    if mesh.get("error_pct") is not None or mesh.get("limited_by") != "memory" or full_board is None or full_record is None:
        return []
    if options.nets is not None and options.time_window_s is not None:
        return []
    place = places[0] if places else None
    target = _hotspot_nets(place, solution, full_board)
    window = _peak_window(place, full_record, target, full_board)
    found = []
    for slug, label, candidate in _candidates(options, target, tuple(full_board.nets), window):
        try:
            board_c, record_c = scoped_inputs(full_board, full_record, candidate)
            if candidate.nets is not None:
                refs = {pin[0] for net in board_c.nets.values() for pin in net.pads}
                candidate = replace(candidate, refine=tuple(r for r in candidate.refine
                                    if (r.net is None or r.net in candidate.nets) and (r.ref is None or r.ref in refs)))
            refine_c = refinements_for(board_c, candidate)
        except ValueError:
            continue
        placed_c = scoped_placed(placed, board_c) if candidate.nets is not None else tuple(placed)
        run_c = replace(Run.of(design, board_c, record_c, placed_c), retained=full_record if full_record is not record_c else None)
        levels, plain = schedule_for(run_c, candidate, refine_c, room_bytes)
        if len(levels) <= plain + 1:
            continue
        first = memory.needed_first(run_c, levels[0][0], room_bytes)
        transitions = (memory.estimate_scoped_second_mesh(run_c, solution, *level, () if idx < plain else refine_c, room_bytes)
                       for idx, level in enumerate(levels[1:plain + 2], start=1))
        estimate = max(first, *transitions)
        found.append({
            "id": slug, "label": label, "target_place": place.get("id") if place else None, "options": _options_json(candidate),
            "estimated_mib": round(estimate / 2**20, 1), "budget_mib": round(room_bytes / 2**20, 1),
            "estimated_s": round(max(0.1, first_mesh_s * (estimate / baseline_bytes) * _TIME_SAFETY), 1),
            "fits_memory": bool(estimate <= room_bytes), "omits": _omits(board_c, full_board, candidate),
        })
    return found


def _hotspot_nets(place: dict | None, solution, board: "Board") -> tuple[str, ...]:
    """The net that ranks first, and the net it returns through where the solution knows one."""
    net = place.get("net") if place else None
    if net is None and solution.densities:
        net = max(solution.densities, key=lambda name: solution.densities[name].value)
    if net is None:
        return ()
    other = (place or {}).get("other_net") or (solution.returns[net].net if net in solution.returns else None)
    return tuple(dict.fromkeys(name for name in (net, other) if name in board.nets))


def _peak_window(place: dict | None, record: "Record", target: tuple[str, ...], board: "Board") -> tuple[float, float] | None:
    """A window around the peak time of the hotspot, if the run is transient and the window is narrower than the run."""
    if record.analysis != "tran" or len(record.x) < 4:
        return None
    start, stop = float(record.x[0]), float(record.x[-1])
    half = max((stop - start) * _WINDOW_SHARE, 2 * float(np.diff(record.x).max()))
    peak = _peak_time(place, record, target, board)
    low, high = max(start, peak - half), min(stop, peak + half)
    return (low, high) if high > low and high - low < stop - start else None


def _peak_time(place: dict | None, record: "Record", target: tuple[str, ...], board: "Board") -> float:
    for value in ((place or {}).get("time_s"), (place or {}).get("at")):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    activity = np.zeros(len(record.x))
    for name in target:
        for pin in board.nets[name].pads:
            if pin in record.pads:
                activity += np.abs(record.pads[pin])
    if activity.any():
        return float(record.x[int(activity.argmax())])
    return float((record.x[0] + record.x[-1]) / 2)


def _candidates(options: Options, target: tuple[str, ...], all_nets: tuple[str, ...],
                window: tuple[float, float] | None) -> list[tuple[str, str, Options]]:
    """Options narrower than the current ones: the hotspot nets, a peak window, or both where each is still open."""
    narrower_nets = bool(target) and options.nets is None and set(target) != set(all_nets)
    time_open = options.time_window_s is None
    found = []
    if narrower_nets and window and time_open:
        found.append(("hotspot-window", "Hotspot nets + peak time window", replace(options, nets=target, time_window_s=window)))
    if narrower_nets:
        label = "Hotspot nets across full run" if time_open else "Hotspot nets in selected time window"
        found.append(("hotspot", label, replace(options, nets=target)))
    if window and time_open:
        label = "All nets in peak time window" if options.nets is None else "Selected nets in peak time window"
        found.append(("window", label, replace(options, time_window_s=window)))
    return found


def _omits(board: "Board", full_board: "Board", options: Options) -> list[str]:
    omits = [f"net {name}" for name in full_board.nets if name not in board.nets]
    if options.time_window_s is not None:
        start, stop = options.time_window_s
        omits.append(f"time outside the window {start:.4g} to {stop:.4g} s")
    return omits


def _options_json(options: Options) -> dict:
    """Options in the form that Options.from_json reads back."""
    values: dict = {"detail": options.detail, "heights_mm": list(options.heights_mm)}
    if options.mesh_mm is not None:
        values["mesh_mm"] = options.mesh_mm
    if options.max_seconds is not None:
        values["max_seconds"] = options.max_seconds
    if options.stack is not None:
        values["stack"] = dict(options.stack)
    if options.placement:
        values["placement"] = {name: list(pin) for name, pin in options.placement.items()}
    if options.refine:
        values["refine"] = [_refinement_json(item) for item in options.refine]
    if options.nets is not None:
        values["nets"] = list(options.nets)
    if options.time_window_s is not None:
        values["time_window_s"] = list(options.time_window_s)
    return values


def _refinement_json(item) -> dict:
    targets = {"net": item.net, "ref": item.ref, "box_mm": list(item.box_mm) if item.box_mm else None}
    return {"mesh_mm": item.mesh_mm, **{name: value for name, value in targets.items() if value is not None}}
