"""Copper gaps between a part's pads against PCBWay's solder mask limits."""

import copy
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import sexpdata
from shapely import affinity
from shapely.errors import GEOSException
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .assembly_checks import _inherited, _layers, _on_side, _reference, _value
from .engineering import PAD_SPACING_CODE, PAD_SPACING_PREFIX
from .pcbway_mask import (
    PROCESS_LABELS,
    SOURCE_URL,
    VERIFIED_ON,
    Choices,
    compatible_colors,
    judge,
    published_limits,
    reach_mm,
)
from .project_footprints import children
from .sim.parasitics.kicad import (
    CURVE_ERROR_MM,
    corners,
    pad_size,
    placement,
    varies_by_layer,
)
from .sim.parasitics.outlines import drill, pad_area

UNNUMBERED = "(unnumbered)"


@dataclass
class Land:
    pad: list
    core: BaseGeometry
    radius: float
    exact: bool


def _local_pad(footprint, pad):
    # KiCad stores pad angles in board coordinates but offsets in footprint coordinates.
    result = copy.deepcopy(pad)
    at = children(result, "at")[0]
    angle = placement(pad)[2] - placement(footprint)[2]
    at[:] = [*at[:3], angle]
    return result


def _rounded_land(pad, local, center):
    x, y = center
    angle = placement(local)[2]
    width, height = pad_size(local)
    kind = str(local[3])
    ratio = 0 if kind == "rect" else 0.5
    if kind == "roundrect" and children(local, "roundrect_rratio"):
        ratio = float(children(local, "roundrect_rratio")[0][1])
    if not 0 <= ratio <= 0.5:
        raise ValueError("invalid corner radius")
    radius = min(width, height) * ratio
    dx, dy = width / 2 - radius, height / 2 - radius
    # Distance between cores minus radii avoids polygonal approximation of curves.
    if dx == 0 and dy == 0:
        core = Point(x, y)
    elif dx == 0 or dy == 0:
        core = LineString([(x - dx, y - dy), (x + dx, y + dy)])
    else:
        core = box(x - dx, y - dy, x + dx, y + dy)
    return Land(pad, affinity.rotate(core, -angle, origin=(x, y)), radius, True)


def _custom_land(pad, local, center):
    options = children(local, "options")
    anchor = children(options[0], "anchor") if options else []
    primitives = children(local, "primitives")
    items = [item for item in (primitives[0][1:] if primitives else [])
             if str(item[0]) not in {"gr_bbox", "gr_vector"}]
    if anchor and str(anchor[0][1]) == "rect" and all(
        str(item[0]) == "gr_poly" and all(float(width[1]) == 0 for width in children(item, "width"))
        for item in items
    ):
        width, height = pad_size(local)
        shapes = [box(-width / 2, -height / 2, width / 2, height / 2)]
        shapes.extend(Polygon(corners(item)) for item in items)
        if not all(shape.is_valid for shape in shapes):
            raise ValueError("invalid custom pad polygon")
        shape = affinity.translate(affinity.rotate(unary_union(shapes), -placement(local)[2], origin=(0, 0)), *center)
        return Land(pad, shape, 0, True)
    return _fallback_land(pad, local)


def _fallback_land(pad, local):
    kind = str(local[3])
    # pad_area handles drill offsets; its approximated curves need an error allowance.
    shape = pad_area(local, placement(local)[:2])
    if shape.is_empty:
        raise ValueError("empty pad outline")
    exact = (kind == "roundrect" and bool(children(local, "chamfer"))
             and children(local, "roundrect_rratio") and float(children(local, "roundrect_rratio")[0][1]) == 0)
    return Land(pad, shape, 0 if exact else 2 * CURVE_ERROR_MM, bool(exact))


def _land(footprint, pad):
    local = _local_pad(footprint, pad)
    x, y, angle = placement(local)
    for hole in children(local, "drill"):
        for offset in children(hole, "offset"):
            shifted = affinity.rotate(Point(float(offset[1]), float(offset[2])), -angle, origin=(0, 0))
            x, y = x + shifted.x, y + shifted.y
    if varies_by_layer(local):
        raise ValueError("pad outline varies by layer")
    kind = str(local[3])
    if kind in {"circle", "oval", "rect", "roundrect"} and not children(local, "chamfer"):
        return _rounded_land(pad, local, (x, y))
    if kind == "custom":
        return _custom_land(pad, local, (x, y))
    if kind not in {"circle", "oval", "rect", "roundrect", "trapezoid"}:
        raise ValueError("unknown pad shape")
    return _fallback_land(pad, local)


def _pad_name(pad):
    return str(pad[1]) or UNNUMBERED


def _natural(number):
    return tuple((1, int(part)) if part.isdecimal() else (0, part.casefold())
                 for part in re.split(r"(\d+)", number))


def _part_reference(footprint):
    """The reference, also from the fp_text that footprints in KiCad's older format still use."""
    return _reference(footprint) or next((str(item[2]) for item in children(footprint, "fp_text")
                                          if len(item) > 2 and str(item[1]) == "reference"), "")


def _is_exposed(footprint, pad, side, default_margin):
    """Whether the board gets both copper and a mask opening here, not only their layer names."""
    layers = _layers(pad)
    if not (_on_side(layers, side, "Cu") or "F&B.Cu" in layers) or not _on_side(layers, side, "Mask"):
        return False
    width, height = pad_size(pad)
    if str(pad[2]) == "np_thru_hole" and str(pad[3]) in {"circle", "oval"}:
        drill_width, drill_height = drill(pad)
        if width <= drill_width and height <= drill_height:
            return False
    margin = _value(pad, "solder_mask_margin", _value(footprint, "solder_mask_margin", default_margin))
    return str(pad[3]) == "custom" or min(width, height) + 2 * margin > 0


def _shared(a, b, groups):
    first, second = str(a[1]), str(b[1])
    return bool(first) and first == second or any(first in group and second in group for group in groups)


def _is_one_land_where_touching(a, b):
    if not str(a[1]) and not str(b[1]):
        return True
    net, other = children(a, "net"), children(b, "net")
    return bool(net and other and net[0][1] not in (0, "") and net[0][1] == other[0][1])


def _pairs(footprint, choices, default_margin):
    groups = [set(str(item).split(",")) for group in children(footprint, "net_tie_pad_groups") for item in group[1:]]
    groups = [{number.strip() for number in group} for group in groups]
    pairs, unreadable, reach = [], set(), reach_mm(choices)
    for side, label in (("F", "top"), ("B", "bottom")):
        lands, eligible, failed = [], [], []
        for pad in children(footprint, "pad"):
            try:
                if not _is_exposed(footprint, pad, side, default_margin):
                    continue
                eligible.append(pad)
                lands.append(_land(footprint, pad))
            except (ValueError, IndexError, TypeError, KeyError, GEOSException):
                if len(pad) > 1:
                    failed.append(pad)
        unreadable.update(_pad_name(pad) for pad in failed if any(
            other is not pad and not _shared(pad, other, groups) for other in eligible
        ))
        tree = STRtree([land.core.buffer(land.radius).envelope for land in lands])
        for index, land in enumerate(lands):
            for other_index in tree.query(land.core.buffer(land.radius + reach).envelope):
                if other_index <= index:
                    continue
                other = lands[other_index]
                if _shared(land.pad, other.pad, groups):
                    continue
                gap = round(max(0, land.core.distance(other.core) - land.radius - other.radius), 6)
                exact = land.exact and other.exact
                if gap == 0 and exact and _is_one_land_where_touching(land.pad, other.pad):
                    continue  # One land drawn as two pads.
                status = judge(choices, gap)
                if status:
                    pairs.append({"pads": sorted([_pad_name(land.pad), _pad_name(other.pad)], key=_natural), "side": label,
                                  "gap_mm": gap, "exact": exact, "status": status if exact else "unverified"})
    return pairs, unreadable


def _display_gap(value):
    text = f"{math.floor(value * 10000 + 1e-9) / 10000:.4f}"
    whole, fraction = text.split(".")
    return whole + "." + fraction.rstrip("0").ljust(2, "0")


def _choice_description(choices):
    process = PROCESS_LABELS.get(choices.process, "process not decided")
    copper = f"{choices.outer_copper_oz} oz copper" if choices.outer_copper_oz else "copper weight not decided"
    color = f"{choices.solder_mask_color.replace('_', ' ')} mask" if choices.solder_mask_color else "mask color not decided"
    return f"{process}, {copper} and {color}"


def _listed(names, conjunction):
    return f" {conjunction} ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


def _status_message(pair, choices, limits, colors):
    minimums = [limit.minimum_mm for limit in limits]
    span = f"{_display_gap(min(minimums))} to {_display_gap(max(minimums))} mm" if minimums else ""
    if not pair["exact"]:
        return ("Trace can only measure an outline around one of these pads, so the gap is not verified. "
                "Ask PCBWay to review the part.")
    if pair["status"] == "unverified":
        return (f"PCBWay publishes no limit for {_choice_description(choices)}, so this is not verified. "
                "Ask PCBWay to review the part.")
    if pair["status"] == "depends":
        missing = [name for name, value in (("process", choices.process), ("outer copper weight", choices.outer_copper_oz),
                                            ("solder mask color", choices.solder_mask_color)) if value is None]
        return (f"PCBWay needs {span} for a solder mask bridge, depending on what you order. "
                f"Decide the {_listed(missing, 'and')} in the manufacturing target.")
    if all(asdict(choices).values()) and len(minimums) == 1:
        text = (f"PCBWay needs at least {_display_gap(minimums[0])} mm for a solder mask bridge with "
                f"{_choice_description(choices)}. ")
        if colors:
            text += f"{_listed([color.replace("_", " ") for color in colors], "or").capitalize()} mask would fit. Otherwise ask PCBWay to review the part."
        else:
            text += "Ask PCBWay to review the part."
        return text
    return f"This is under every limit PCBWay publishes for the choices still open ({span}). Ask PCBWay to review the part."


def _message(ref, pairs, unreadable, choices, limits, colors):
    if not pairs:
        return (f"{ref}: Trace could not measure the outline of pads {', '.join(sorted(unreadable, key=_natural))}. "
                "Ask PCBWay to review the part.")
    pair = pairs[0]
    text = (f"{ref}: pads {pair['pads'][0]} and {pair['pads'][1]} on the {pair['side']} side are "
            f"{'at least ' if not pair['exact'] else ''}{_display_gap(pair['gap_mm'])} mm apart. ")
    text += _status_message(pair, choices, limits, colors)
    if len(pairs) > 1:
        count = len(pairs) - 1
        text += f" {count} other pad {'pair is' if count == 1 else 'pairs are'} affected."
    if unreadable:
        text += f" Trace could not measure pads {', '.join(sorted(unreadable, key=_natural))}."
    return text


def _parts(board, choices):
    try:
        default_margin = _inherited([], [], next(iter(children(board, "setup")), []), "solder_mask_margin")
    except (ValueError, IndexError, TypeError):
        default_margin = 0.0
    by_ref = {}
    for footprint in children(board, "footprint"):
        try:
            ref = _part_reference(footprint)
            if not ref:
                continue
            pairs, unreadable = _pairs(footprint, choices, default_margin)
            entry = by_ref.setdefault(ref.lower(), [ref, [], set()])
            entry[1].extend(pairs)
            entry[2].update(unreadable)
        except (ValueError, IndexError, TypeError, KeyError):
            continue
    return by_ref.values()


def _ordered(pairs):
    """The tightest gap of each numbered pair, worst first. Split pads repeat a number.

    A gap that is only a lower bound stays beside an exact one: neither settles the other.
    """
    pairs = sorted(pairs, key=lambda pair: (("below", "depends", "unverified").index(pair["status"]),
                                            pair["gap_mm"], tuple(map(_natural, pair["pads"])), pair["side"]))
    distinct = {}
    for pair in pairs:
        gap = pair["gap_mm"] if UNNUMBERED in pair["pads"] else None  # No number tells these pads apart.
        distinct.setdefault((*pair["pads"], pair["side"], pair["exact"], gap), pair)
    return list(distinct.values())


def _finding(ref, pairs, unreadable, choices):
    limits, pairs = published_limits(choices), _ordered(pairs)
    colors = list(compatible_colors(choices, min(pair["gap_mm"] for pair in pairs))) if pairs else []
    minimum = limits[0].minimum_mm if all(asdict(choices).values()) and len(limits) == 1 else None
    return {"severity": "warning", "code": PAD_SPACING_CODE, "ref": ref,
            "evidence": f"{PAD_SPACING_PREFIX}{ref.lower()}",
            "message": _message(ref, pairs, unreadable, choices, limits, colors),
            "pad_spacing": {"status": pairs[0]["status"] if pairs else "unverified",
                            "pairs": pairs, "unmeasured_pads": sorted(unreadable, key=_natural),
                            "choices": asdict(choices), "minimum_mm": minimum,
                            "limits": [asdict(limit) | {"colors": list(limit.colors)} for limit in limits],
                            "compatible_colors": colors, "source": SOURCE_URL, "verified_on": VERIFIED_ON}}


def pad_spacing_findings(design: dict, board_path: Path) -> list[dict]:
    """Report each part whose pads may be too close for a solder mask bridge at PCBWay."""
    fabrication = design.get("fabrication") or {}
    if fabrication.get("profile") != "pcbway":
        return []
    choices = Choices(**{key: (fabrication.get("pcbway") or {}).get(key) for key in
                         ("process", "outer_copper_oz", "solder_mask_color")})
    try:
        board = sexpdata.loads(board_path.read_text())
    except (OSError, ValueError, IndexError, TypeError, AttributeError, UnicodeDecodeError,
            sexpdata.ExpectClosingBracket, sexpdata.ExpectNothing, sexpdata.ExpectSExp):
        return []
    return [_finding(ref, pairs, unreadable, choices)
            for ref, pairs, unreadable in _parts(board, choices) if pairs or unreadable]
