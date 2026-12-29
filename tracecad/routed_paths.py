"""Evaluate routed-path rules against the copper saved in a board, and report them as findings."""

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import shapely
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from tracecad.routed_path_graph import (
    AccessOutcome,
    AllAccessResult,
    BoardCopper,
    NetGraph,
    PathOutcome,
    build_net_graph,
    find_access_to_polygons,
    find_all_polygon_accesses,
    find_supply_path,
    read_board_copper,
    with_polygon_contacts,
)

Json = dict[str, Any]
PadKey = tuple[str, str]
Xy = tuple[float, float]

_UNLIMITED_LENGTH_MM = 1e9
_UNLIMITED_VIAS = 1000
_SEARCH_BUDGET = 50_000
_BLOCKED_REASONS = frozenset({"unsupported_geometry", "analysis_budget_exceeded"})
_SEVERITY = {"fail": "error", "unknown": "warning"}
_REASON_TEXT = {
    "missing_pad": "a pad is not on the board",
    "net_mismatch": "the pads are not on the same net",
    "unrouted": "no saved copper connects them",
    "missing_plane_fill": "the plane zone has no saved fill",
    "no_plane_copper": "the plane has no saved copper on that layer",
    "split_plane": "the pads reach separate islands of the plane",
    "unsupported_geometry": "the net has geometry that cannot be measured",
    "analysis_budget_exceeded": "the search limit was reached",
}


@dataclass(frozen=True)
class _PlaneLink:
    net: str
    layer: str
    from_leg: AccessOutcome
    to_leg: AccessOutcome


@dataclass(frozen=True)
class _PlaneScan:
    link: _PlaneLink | None = None
    split: bool = False
    blocked: str | None = None


@dataclass(frozen=True)
class _Plane:
    """One layer's connected fill islands, with that layer already attached to the net's graph."""

    components: list[BaseGeometry]
    graph: NetGraph


class _Board:
    """One board's copper. Each net graph and each (net, layer) plane is built once and shared."""

    def __init__(self, copper: BoardCopper) -> None:
        self.copper = copper
        self._graphs: dict[str, NetGraph] = {}
        self._planes: dict[tuple[str, str], _Plane | None] = {}

    def graph(self, net: str) -> NetGraph:
        if net not in self._graphs:
            self._graphs[net] = build_net_graph(self.copper, net)
        return self._graphs[net]

    def plane(self, net: str, layer: str) -> _Plane | None:
        key = (net, layer)
        if key not in self._planes:
            components = _plane_components(self.copper, net, layer)
            self._planes[key] = (
                _Plane(
                    components,
                    with_polygon_contacts(
                        self.copper, net, layer, components, graph=self.graph(net)
                    ),
                )
                if components
                else None
            )
        return self._planes[key]


def evaluate_board(
    board_text: str, design: Json, *, revision: str | None = None
) -> Json:
    """Evaluate every routed-path rule of a design against one board's saved copper."""
    return _evaluate_board(
        board_text,
        design,
        revision=revision,
        board_sha256=_sha256(board_text.encode("utf-8")),
    )


def _evaluate_board(
    board_text: str, design: Json, *, revision: str | None, board_sha256: str
) -> Json:
    rules = (design.get("rules") or {}).get("routed_paths") or []
    if not rules:
        return {"revision": revision, "board_sha256": board_sha256, "rules": []}
    board = _Board(read_board_copper(board_text))
    return {
        "revision": revision,
        "board_sha256": board_sha256,
        "rules": [_evaluate_rule(board, rule, revision) for rule in rules],
    }


def evaluate_file(
    board_path: Path, design: Json, *, revision: str | None = None
) -> Json:
    """Evaluate a board file. The hash covers the raw bytes, not decoded text."""
    raw = board_path.read_bytes()
    return _evaluate_board(
        raw.decode("utf-8"),
        design,
        revision=revision,
        board_sha256=_sha256(raw),
    )


def finding_for_result(item: Json) -> Json | None:
    """A finding for a failed or unknown rule. Passing rules produce no finding."""
    severity = _SEVERITY.get(item["status"])
    if severity is None:
        return None
    return {
        "severity": severity,
        "code": "routed_path",
        "rule_id": item["rule_id"],
        "ref": item["from_pad"].split(".", 1)[0],
        "message": _finding_message(item),
        "routed_path": item,
    }


def findings_for_evaluation(evaluation: Json) -> list[Json]:
    findings = (finding_for_result(item) for item in evaluation["rules"])
    return [finding for finding in findings if finding is not None]


def _finding_message(item: Json) -> str:
    route = f"{item['from_pad']} to {item['to_pad']}"
    if item["status"] == "fail":
        limits = item["limits"]
        measured, allowed = _mm_pair(item["length_mm"], limits["max_length_mm"])
        return (
            f"Routed path {route} measures {measured} mm and "
            f"{item['via_count']} vias; the rule allows {allowed} mm "
            f"and {limits['max_vias']} vias."
        )
    reason = _REASON_TEXT.get(item["reason"], item["reason"])
    return f"Routed path {route} cannot be measured: {reason}."


def _mm(value: float) -> str:
    """Twelve significant digits, so 1.5004 stays 1.5004."""
    return f"{value:.12g}"


def _mm_pair(length: float, limit: float) -> tuple[str, str]:
    """Format a measured length beside its limit. Digits widen when a failure would look equal."""
    measured, allowed = _mm(length), _mm(limit)
    if length > limit and measured == allowed:
        return f"{length:.17g}", f"{limit:.17g}"
    return measured, allowed


def _evaluate_rule(board: _Board, rule: Json, revision: str | None) -> Json:
    copper = board.copper
    from_pad = _pad_key(rule["from_pad"])
    to_pad = _pad_key(rule["to_pad"])
    supply = find_supply_path(
        copper,
        from_pad,
        to_pad,
        max_length_mm=rule["max_length_mm"],
        max_vias=rule["max_vias"],
        graph=_graph_for(board, from_pad),
    )
    return {
        "rule_id": rule["id"],
        "from_pad": rule["from_pad"],
        "to_pad": rule["to_pad"],
        "net": _net_of(copper, from_pad),
        "status": supply.status,
        "reason": supply.reason,
        "length_mm": supply.length_mm,
        "via_count": supply.via_count,
        "layer_changes": supply.layer_changes,
        "layers": list(supply.layers),
        "limits": {
            "max_length_mm": rule["max_length_mm"],
            "max_vias": rule["max_vias"],
        },
        "geometry": supply.geometry,
        "return_path": _evaluate_return_path(board, rule.get("return_path")),
        "revision": revision,
    }


def _evaluate_return_path(board: _Board, spec: Json | None) -> Json:
    if spec is None:
        return {"status": "not_requested"}
    if spec.get("to_plane") is not None:
        return _evaluate_plane_return(board, spec["from_pad"], spec["to_plane"])
    return _evaluate_pad_return(board, spec["from_pad"], spec["to_pad"])


def _evaluate_plane_return(board: _Board, from_text: str, plane: Json) -> Json:
    copper = board.copper
    net, layer = plane["net"], plane["layer"]
    target = {"plane": {"net": net, "layer": layer}}
    route = f"{from_text} to {net} plane on {layer}"
    source = _pad_key(from_text)
    if _unreadable(copper, source):
        return _unknown(target, "unsupported_geometry", route)
    contacts = copper.pads.get(source)
    if not contacts:
        return _unknown(target, "missing_pad", route)
    if any(contact.net != net for contact in contacts):
        return _unknown(target, "net_mismatch", route)
    fill = board.plane(net, layer)
    if fill is None:
        reason = (
            "missing_plane_fill"
            if (net, layer) in copper.unfilled_zone_layers
            else "no_plane_copper"
        )
        return _unknown(target, reason, route)
    access = find_access_to_polygons(
        copper,
        net,
        source,
        layer,
        fill.components,
        graph=fill.graph,
        max_expansions=_SEARCH_BUDGET,
    )
    if access.status != "found":
        return _unknown(target, access.reason or "unrouted", route)
    return {
        "status": "reported",
        "target": target,
        "access_length_mm": access.length_mm,
        "via_count": access.via_count,
        "layer_changes": access.layer_changes,
        "layers": list(access.layers),
        "geometry": access.geometry,
    }


def _evaluate_pad_return(board: _Board, from_text: str, to_text: str) -> Json:
    copper = board.copper
    source, target = _pad_key(from_text), _pad_key(to_text)
    target_info = {"pad": to_text}
    route = f"{from_text} to {to_text}"
    if _unreadable(copper, source, target):
        return _unknown(target_info, "unsupported_geometry", route)
    if not copper.pads.get(source) or not copper.pads.get(target):
        return _unknown(target_info, "missing_pad", route)
    net = _net_of(copper, source)
    if not net or not _net_of(copper, target):
        return _unknown(target_info, "unrouted", route)
    if net != _net_of(copper, target):
        return _unknown(target_info, "net_mismatch", route)
    direct = find_supply_path(
        copper,
        source,
        target,
        max_length_mm=_UNLIMITED_LENGTH_MM,
        max_vias=_UNLIMITED_VIAS,
        graph=board.graph(net),
    )
    if direct.status != "unknown":
        return _direct_report(direct, to_text)
    scan = _scan_shared_plane(board, net, source, target)
    if scan.link is not None:
        return _plane_report(scan.link, to_text)
    return _unknown(target_info, _open_return_reason(copper, net, direct, scan), route)


def _direct_report(direct: PathOutcome, to_text: str) -> Json:
    return {
        "status": "reported",
        "target": {"pad": to_text},
        "routed_length_mm": direct.length_mm,
        "via_count": direct.via_count,
        "layer_changes": direct.layer_changes,
        "layers": list(direct.layers),
        "geometry": direct.geometry,
    }


def _scan_shared_plane(
    board: _Board, net: str, source: PadKey, target: PadKey
) -> _PlaneScan:
    """The first plane layer where both pads reach one common connected island.

    A pad may reach several islands. Only an island both pads reach can carry the
    return, and the cheapest such island is chosen. Islands that no common island
    links are split and are never bridged. A search that ran out of budget is
    reported as such, never as an unreachable island.
    """
    split = False
    blocked: str | None = None
    for layer in board.copper.stack_layers:
        fill = board.plane(net, layer)
        if fill is None:
            continue
        from_result = _layer_accesses(board.copper, net, source, layer, fill)
        to_result = _layer_accesses(board.copper, net, target, layer, fill)
        shared = set(from_result.accesses) & set(to_result.accesses)
        if shared:
            best = min(
                shared,
                key=lambda index: _shared_cost(
                    index, from_result.accesses[index], to_result.accesses[index]
                ),
            )
            link = _PlaneLink(
                net, layer, from_result.accesses[best], to_result.accesses[best]
            )
            return _PlaneScan(link=link, split=split, blocked=blocked)
        blocked = blocked or _blocked_reason(from_result) or _blocked_reason(to_result)
        split = split or (bool(from_result.accesses) and bool(to_result.accesses))
    return _PlaneScan(split=split, blocked=blocked)


def _layer_accesses(
    copper: BoardCopper, net: str, pad: PadKey, layer: str, fill: _Plane
) -> AllAccessResult:
    return find_all_polygon_accesses(
        copper,
        net,
        pad,
        layer,
        fill.components,
        graph=fill.graph,
        max_expansions=_SEARCH_BUDGET,
    )


def _blocked_reason(result: AllAccessResult) -> str | None:
    if result.exhausted:
        return "analysis_budget_exceeded"
    return result.reason if result.reason in _BLOCKED_REASONS else None


def _shared_cost(
    index: int, from_leg: AccessOutcome, to_leg: AccessOutcome
) -> tuple[float, int, int]:
    """Total access length, then total vias, then the island index as a stable tie-break."""
    return (
        from_leg.length_mm + to_leg.length_mm,
        from_leg.via_count + to_leg.via_count,
        index,
    )


def _open_return_reason(
    copper: BoardCopper, net: str, direct: PathOutcome, scan: _PlaneScan
) -> str:
    if direct.reason in _BLOCKED_REASONS:
        return direct.reason
    if scan.blocked is not None:
        return scan.blocked
    if scan.split:
        return "split_plane"
    if any(
        (net, layer) in copper.unfilled_zone_layers for layer in copper.stack_layers
    ):
        return "missing_plane_fill"
    return "unrouted"


def _plane_components(copper: BoardCopper, net: str, layer: str) -> list[BaseGeometry]:
    """Connected parts of one layer's saved fill. Overlapping fills from separate zones merge."""
    fills = copper.fills.get((net, layer))
    if not fills:
        return []
    merged = shapely.unary_union(fills)
    return [
        part
        for part in shapely.get_parts(merged)
        if isinstance(part, Polygon) and not part.is_empty
    ]


def _plane_report(link: _PlaneLink, to_text: str) -> Json:
    from_leg, to_leg = link.from_leg, link.to_leg
    return {
        "status": "reported",
        "target": {"pad": to_text},
        "via_plane": {"net": link.net, "layer": link.layer},
        "from_access_length_mm": from_leg.length_mm,
        "to_access_length_mm": to_leg.length_mm,
        "plane_span_mm": math.dist(_landing(from_leg), _landing(to_leg)),
        "via_count": from_leg.via_count + to_leg.via_count,
        "layer_changes": from_leg.layer_changes + to_leg.layer_changes,
        "layers": sorted(set(from_leg.layers) | set(to_leg.layers)),
        "geometry": _join_geometry(from_leg.geometry, to_leg.geometry),
    }


def _landing(leg: AccessOutcome) -> Xy:
    """Exact point where a found leg lands on the plane layer."""
    if leg.contact_point is None:
        raise ValueError("a found plane access has no contact point")
    return leg.contact_point


def _join_geometry(first: Json, second: Json) -> Json:
    return {key: [*first[key], *second[key]] for key in ("segments", "vias", "pads")}


def _unknown(target: Json, reason: str, route: str) -> Json:
    text = _REASON_TEXT.get(reason, reason)
    return {
        "status": "unknown",
        "target": target,
        "reason": reason,
        "message": f"Return path {route} is unknown: {text}.",
    }


def _pad_key(text: str) -> PadKey:
    ref, pin = text.split(".", 1)
    return ref, pin


def _net_of(copper: BoardCopper, pad: PadKey) -> str | None:
    contacts = copper.pads.get(pad)
    if not contacts:
        return None
    return contacts[0].net or None


def _graph_for(board: _Board, pad: PadKey) -> NetGraph | None:
    net = _net_of(board.copper, pad)
    return board.graph(net) if net else None


def _unreadable(copper: BoardCopper, *pads: PadKey) -> bool:
    return any(pad in copper.unsupported_pads for pad in pads)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
