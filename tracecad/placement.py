"""Conservative, deterministic footprint placement proposals."""

import math
from copy import deepcopy
from itertools import islice

import sexpdata
from shapely import affinity
from shapely.geometry import box
from shapely.ops import unary_union

from .pcb import _courtyard, _prepare

GRID_MM = 1.0
MAX_CANDIDATES = 10000


def _envelope(component, project_footprints=None):
    node, _, pads = _prepare(component, project_footprints)
    courtyard = _courtyard(node, component)
    if courtyard is None or courtyard.is_empty or courtyard.area <= 0:
        raise ValueError("Footprint has no usable courtyard")
    shape = unary_union([courtyard, *(pad[0] for pad in pads)]).convex_hull
    if shape.is_empty or not all(math.isfinite(value) for value in shape.bounds):
        raise ValueError("Invalid footprint envelope")
    return shape


def _candidates(shape, width, height):
    left, top, right, bottom = shape.bounds
    columns = max(0, math.floor((width - (right - left)) / GRID_MM) + 1)
    rows = max(0, math.floor((height - (bottom - top)) / GRID_MM) + 1)
    positions = ((column * GRID_MM - left, row * GRID_MM - top)
                 for row in range(rows) for column in range(columns))
    return islice(positions, MAX_CANDIDATES)


def propose(design: dict, locked: list[str]) -> dict:
    """Suggest positions, reporting anything that cannot be verified or placed."""
    result = deepcopy(design)
    components = result["components"]
    refs = [component["ref"] for component in components]
    try:
        width, height = float(result["width"]), float(result["height"])
        if not math.isfinite(width) or not math.isfinite(height) or width <= 0 or height <= 0:
            raise ValueError("Invalid board dimensions")
        keepouts = []
        for keepout in result.get("constraints", {}).get("keepouts", []):
            x, y, w, h = (float(keepout[key]) for key in ("x", "y", "width", "height"))
            if not all(math.isfinite(value) for value in (x, y, w, h)) or w <= 0 or h <= 0:
                raise ValueError("Invalid keepout")
            keepouts.append(box(x, y, x + w, y + h))
        shapes = {component["ref"]: _envelope(component, result.get("project_footprints")) for component in components}
    except (OSError, ValueError, TypeError, IndexError, KeyError, sexpdata.ExpectClosingBracket):
        return {"design": result, "unplaced": refs, "moved": []}

    board = box(0, 0, width, height)
    fixed = set(locked) | set(result.get("constraints", {}).get("fixed", []))
    fixed.update(component["ref"] for component in components if component.get("fixed"))
    obstacles = [(ref, shape) for ref, shape in shapes.items() if ref in fixed]
    unplaced = set()

    def legal(shape, ref):
        return (board.covers(shape)
                and not any(shape.intersects(area) for area in keepouts)
                and not any(other != ref and shape.intersects(area) for other, area in obstacles))

    for component in components:
        ref = component["ref"]
        if ref in fixed and not legal(shapes[ref], ref):
            unplaced.add(ref)

    moved = set()
    for component in components:
        ref = component["ref"]
        if ref in fixed:
            continue
        shape = shapes[ref]
        if not legal(shape, ref):
            for dx, dy in _candidates(shape, width, height):
                candidate = affinity.translate(shape, dx, dy)
                if legal(candidate, ref):
                    component["x"] += dx
                    component["y"] += dy
                    shape = candidate
                    moved.add(ref)
                    break
            else:
                unplaced.add(ref)
        obstacles.append((ref, shape))
        shapes[ref] = shape

    # Failed components remain in the returned design and must not be ignored.
    for ref, shape in shapes.items():
        if any(ref != other and shape.intersects(other_shape)
               for other, other_shape in shapes.items()):
            unplaced.add(ref)
    return {"design": result, "unplaced": [ref for ref in refs if ref in unplaced],
            "moved": [ref for ref in refs if ref in moved]}
