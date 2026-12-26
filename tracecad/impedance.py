"""Impedance along every trace, differential pairs and crosstalk of a board, calculated by kisi.

kisi is a separate program (GPL-3.0, https://github.com/riehlies/kisi). Trace writes two copies of the board for it and
reads its JSON. In the first copy every trace is cut into short pieces with a net each, so that one start of kisi gives
the impedance of all of them with their places. The second copy keeps the nets, for vias, pairs and neighbours.
In the stack kisi runs in the emulator service, otherwise as a child process of this one.
"""

import json
import math
import os
import re
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, fields, replace
from pathlib import Path

from tracecad.firmware import kisi

METHOD = f"kisi {kisi.VERSION}, places 2"

PATIENCE_S = 300.0  # How long firmware runs may keep kisi waiting.
# kisi samples a trace every 0.5 mm. Longer pieces keep very large boards within its limits.
PIECE_MM, MAX_PIECES = 0.5, 8000
SAME_IMPEDANCE = 0.005
EDGE_PS = 35  # The rise time that kisi takes when none is given.

# Typical deviations in percent from field solvers, by kisi's own validation (data/accuracy.json of the release).
SOLVED_PCT, OUTER_PCT, INNER_PCT, NO_PLANE_PCT, CUT_OUT_PCT = 1.0, 2.0, 11.0, 15.0, 25.0
VIA_PCT = {"ladder": 5.1, "ladder (pair)": 5.7, "coax": 25.5, "mixed": 25.5}
PIECE_CLASS, PAIR_CLASS = "c{}_50Z", "pair_100Diff"

_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[()]')
_SPLIT_WARNING = "net splits into"

Point = tuple[float, float]


class UnusableBoard(ValueError):
    """Why kisi cannot get this board, in one sentence."""


@dataclass(frozen=True)
class Piece:
    """A straight stretch of a trace, or a whole arc. `track` counts the traces of the file."""

    track: int
    net: str
    layer: str
    start: Point
    end: Point
    middle: Point
    width: float
    over_plane: bool = False

    @property
    def length(self) -> float:
        return math.dist(self.start, self.end)


@dataclass(frozen=True)
class Board:
    """What kisi needs of a board file: its text, where its traces are in it, and their pieces."""

    text: str
    layers: tuple[str, ...]
    nets: dict[int, str]  # The numbered table of boards before KiCad 10; empty when nets have names only.
    tracks: tuple[tuple[int, int], ...]
    routed: frozenset[str]
    pieces: tuple[Piece, ...]
    has_stack: bool


def calculate(board: Path, stack: dict | None, nets: list[str], *, precise: bool = False) -> dict:
    """Ask kisi about these nets: `{"nets": {name: answer}}`. Precise solves the fields of one net.

    Raises ValueError with one readable sentence when kisi cannot run or refuses the board.
    """
    started = time.monotonic()
    if precise and len(nets) != 1:
        raise ValueError("Precise impedance is calculated for one net at a time")
    parsed = read_board(board, frozenset(nets))
    pairs = find_pairs(parsed.routed)
    asked = [net for net in dict.fromkeys(nets) if any(piece.net == net for piece in parsed.pieces) and kisi.allowed_name(net)]
    results: list[dict] = []
    ended = "complete"
    if asked:
        inputs = _inputs(parsed, pairs, _stack(stack, parsed), [_kisi_name(net, pairs) for net in asked[:kisi.MAX_NETS]])
        ended, data = _run(kisi.PRECISE if precise else kisi.QUICK, inputs)
        results = kisi.read_results(data)
        _check_run(ended, results)
    segments = _segments(parsed.pieces, results)
    elapsed = round(time.monotonic() - started, 3)
    details = {entry["net"]: entry for entry in results if entry["name"] == "net"}
    return {"nets": {net: {**_answer(net, parsed, segments.get(net, []), details.get(_kisi_name(net, pairs)), pairs),
                           "net": net, "precise": precise, "elapsed_s": elapsed} for net in nets}}


# --- the board -----------------------------------------------------------------------------------

def read_board(path: Path, nets: frozenset[str]) -> Board:
    """Read the layers, the traces and the filled planes. Only these nets are cut into pieces."""
    data = Path(path).read_bytes()
    if len(data) > kisi.MAX_BOARD_BYTES:
        raise UnusableBoard(f"The board file is larger than {kisi.MAX_BOARD_BYTES // 2**20} MiB, the most that kisi gets")
    try:
        text = data.decode("utf-8")
        return _parsed(text, nets)
    except UnusableBoard:
        raise
    except (RecursionError, ValueError, LookupError, TypeError, AttributeError, AssertionError, StopIteration) as error:
        raise ValueError("The board file cannot be read") from error


def _parsed(text: str, nets: frozenset[str]) -> Board:
    import sexpdata

    table: dict[int, str] = {}
    layers: list[str] = []
    traces, spans, zones = [], [], []
    has_stack = False
    for start, end in _forms(text):
        kind = text[start + 1:end].split(None, 1)[0].rstrip("(")
        if kind not in {"net", "layers", "segment", "arc", "zone", "setup"}:
            continue
        form = text[start:end]
        if kind == "setup":
            has_stack = any(str(item[0]) == "stackup" for item in sexpdata.loads(form)[1:] if isinstance(item, list) and item)
            continue
        node = sexpdata.loads(form)
        if kind == "net":
            table[node[1]] = node[2]
        elif kind == "layers":
            layers = [row[1] for row in node[1:] if str(row[1]).endswith(".Cu")]
        elif kind == "zone":
            zones.append(node)
        else:
            traces.append((kind, node))
            spans.append((start, end))
    if not layers:
        raise UnusableBoard("The board file has no copper layers")
    layers.sort(key=_depth)
    named = [(_net(node, table), kind, node) for kind, node in traces]
    pieces = _over_planes(_cut(named, nets), _fills(zones, table))
    return Board(text, tuple(layers), table, tuple(spans), frozenset(net for net, _, _ in named if net), tuple(pieces), has_stack)


def _forms(text: str) -> Iterator[tuple[int, int]]:
    """Start and end of every entry directly inside the board."""
    depth = start = 0
    for token in _TOKEN.finditer(text):
        if token.group() == "(":
            depth += 1
            if depth == 2:
                start = token.start()
        elif token.group() == ")":
            if depth == 2:
                yield start, token.end()
            depth -= 1
            if depth < 0:
                break
    if depth:
        raise UnusableBoard("The board file is not complete")


def _depth(layer: str) -> int:
    ends = {"F.Cu": 0, "B.Cu": 1000}
    return ends[layer] if layer in ends else int(layer.removeprefix("In").removesuffix(".Cu"))


def _values(node: list, name: str) -> list:
    return next(item[1:] for item in node if isinstance(item, list) and item and str(item[0]) == name)


def _net(node: list, table: dict[int, str]) -> str:
    try:
        value = _values(node, "net")[-1]
    except StopIteration:
        return ""
    return table.get(value, "") if isinstance(value, int) else str(value)


def _point(node: list, name: str) -> Point:
    x, y = _values(node, name)[:2]
    return float(x), float(y)


def _cut(traces: list[tuple[str, str, list]], nets: frozenset[str]) -> list[Piece]:
    chosen = [(index, *trace) for index, trace in enumerate(traces) if trace[0] in nets]
    total = sum(math.dist(_point(node, "start"), _point(node, "end")) for _, _, _, node in chosen)
    step = max(PIECE_MM, total / MAX_PIECES)
    pieces = []
    for index, net, kind, node in chosen:
        start, end = _point(node, "start"), _point(node, "end")
        width, layer = float(_values(node, "width")[0]), _values(node, "layer")[0]
        length = math.dist(start, end)
        if not (math.isfinite(length) and width > 0) or length < 1e-6:
            continue
        if kind == "arc":
            pieces.append(Piece(index, net, layer, start, end, _point(node, "mid"), width))
            continue
        count = math.ceil(length / step - 1e-9)
        cuts = [_between(start, end, number / count) for number in range(count + 1)]
        pieces += [Piece(index, net, layer, cuts[number], cuts[number + 1], _between(start, end, (number + 0.5) / count), width)
                   for number in range(count)]
    return pieces


def _between(start: Point, end: Point, part: float) -> Point:
    return start[0] + (end[0] - start[0]) * part, start[1] + (end[1] - start[1]) * part


def _fills(zones: list[list], table: dict[int, str]) -> list[tuple[str, str, object]]:
    from shapely.geometry import Polygon

    fills = []
    for zone in zones:
        for item in zone:
            if isinstance(item, list) and item and str(item[0]) == "filled_polygon":
                corners = [(float(xy[1]), float(xy[2])) for xy in _values(item, "pts") if str(xy[0]) == "xy"]
                if len(corners) >= 3:
                    fills.append((_net(zone, table), _values(item, "layer")[0], Polygon(corners)))
    return fills


def _over_planes(pieces: list[Piece], fills: list[tuple[str, str, object]]) -> list[Piece]:
    """Mark the pieces with a plane above or below. Pieces along poured copper of their own net are left out:
    the pour carries their current and would be their own return."""
    import shapely

    if not pieces:
        return []
    x, y = zip(*(piece.middle for piece in pieces), strict=True)
    own, plane = [False] * len(pieces), [False] * len(pieces)
    for net, layer, area in fills:
        shapely.prepare(area)
        for index, inside in enumerate(shapely.intersects_xy(area, x, y)):
            if inside and pieces[index].net == net:
                own[index] = True
            elif inside and pieces[index].layer != layer:
                plane[index] = True
    return [replace(piece, over_plane=over) for piece, over, skip in zip(pieces, plane, own, strict=True) if not skip]


# --- what kisi reads -----------------------------------------------------------------------------

def find_pairs(nets: frozenset[str]) -> dict[str, tuple[str, str]]:
    """Each net of a differential pair with its partner and the name kisi gets for it.

    kisi knows pairs that end in + and -, or P and N. USB's DP and DM need another name.
    """
    pairs = {}
    for name in sorted(nets):
        for plus, minus, given in (("+", "-", "-"), ("P", "N", "N"), ("p", "n", "n"), ("DP", "DM", "DN"), ("dp", "dm", "dn")):
            base = name.removesuffix(plus)
            other, alias = base + minus, base + given
            if name.endswith(plus) and base and other in nets and name not in pairs and (alias == other or alias not in nets):
                pairs[name], pairs[other] = (other, name), (name, alias)
    return pairs


def _kisi_name(net: str, pairs: dict[str, tuple[str, str]]) -> str:
    return pairs[net][1] if net in pairs else net


def _inputs(board: Board, pairs: dict, stack: dict, names: list[str]) -> dict[str, bytes]:
    pieces_board = _pieces_board(board)
    classes = {f"x{index}": PIECE_CLASS.format(index) for index in range(len(board.pieces))}
    members = {_kisi_name(net, pairs): PAIR_CLASS for net in pairs}
    inputs = {kisi.PIECES: pieces_board, kisi.CLASSES[0]: _project(classes), kisi.NETS: _named_board(board, pairs),
              kisi.CLASSES[1]: _project(members), kisi.STACK: json.dumps(stack), kisi.NAMES: json.dumps(names)}
    return {name: text.encode() for name, text in inputs.items()}


def _pieces_board(board: Board) -> str:
    """The board with every piece as a trace of a net of its own, in place of the traces it came from."""
    cut = {piece.track for piece in board.pieces}
    kept, last = [], 0
    for track in sorted(cut):
        start, end = board.tracks[track]
        kept.append(board.text[last:start])
        last = end
    body = "".join([*kept, board.text[last:]]).rstrip().removesuffix(")")
    first = max(board.nets, default=0) + 1
    added = []
    for index, piece in enumerate(board.pieces):
        net = str(first + index) if board.nets else f'"x{index}"'
        if board.nets:
            added.append(f'(net {net} "x{index}")')
        straight = math.dist(piece.middle, _between(piece.start, piece.end, 0.5)) < 1e-6
        middle = "" if straight else f"(mid {_xy(piece.middle)})"
        added.append(f"({'segment' if straight else 'arc'} (start {_xy(piece.start)}) {middle} (end {_xy(piece.end)}) "
                     f'(width {piece.width:.6f}) (layer "{piece.layer}") (net {net}))')
    return "\n".join([body, *added, ")"])


def _xy(point: Point) -> str:
    return f"{point[0]:.6f} {point[1]:.6f}"


def _named_board(board: Board, pairs: dict[str, tuple[str, str]]) -> str:
    text = board.text
    for net, (_, alias) in pairs.items():
        if alias != net:
            quoted, new = json.dumps(net, ensure_ascii=False), json.dumps(alias, ensure_ascii=False)
            text = re.sub(r"(\((?:net|net_name)\s+(?:\d+\s+)?)" + re.escape(quoted), lambda found, new=new: found[1] + new, text)
    return text


def _project(classes: dict[str, str]) -> str:
    """A KiCad project that gives nets their classes. A class name such as `50Z` makes kisi report the class."""
    names = ["Default", *dict.fromkeys(classes.values())]
    return json.dumps({"net_settings": {"classes": [{"name": name} for name in names],
                                        "netclass_assignments": {net: [name] for net, name in classes.items()}}})


def _stack(stack: dict | None, board: Board) -> dict:
    """The stack as changes to kisi's own. Without a declared solder mask the traces are bare."""
    if stack is None:
        if not board.has_stack:
            raise ValueError("The board file has no layer stack, and none was given")
        return {}
    from tracecad.sim.parasitics.stack import Stackup, checked, refuse_impossible

    known = {field.name for field in fields(Stackup)}
    try:
        declared = checked(Stackup(**{name: value for name, value in stack.items() if name in known}))
    except TypeError:
        raise ValueError("The layer stack is not complete") from None
    refuse_impossible(declared)
    if declared.permittivity is None:
        raise ValueError("The layer stack needs a permittivity between its copper layers")
    if tuple(declared.names) != board.layers:
        raise ValueError(f"The layer stack has {', '.join(declared.names)}, the board {', '.join(board.layers)}")
    faces = [declared.layers[name] for name in declared.names]
    mask = declared.solder_mask
    return {
        "copper": [{"index": index, "thickness": thickness} for index, (_, thickness) in enumerate(faces)],
        "dielectrics": [{"index": index, "epsilon_r": permittivity,
                         "thickness": round(faces[index + 1][0] - faces[index][0] - faces[index][1], 6)}
                        for index, permittivity in enumerate(declared.permittivity)],
        **({"mask_thickness": mask[0], "mask_epsilon_r": mask[1]} if mask else {"mask_epsilon_r": 1.0}),
    }


# --- running it ----------------------------------------------------------------------------------

def _run(mode: str, inputs: dict[str, bytes]) -> tuple[str, bytes]:
    if os.environ.get("TRACE_EMULATOR_DIR"):
        from tracecad.firmware.execution import KisiClient

        store_root = Path(os.environ.get("TRACE_HOME", ".trace")).resolve()
        return KisiClient.from_environment(store_root).run(mode, inputs, PATIENCE_S)
    with tempfile.TemporaryDirectory(prefix="trace-kisi-") as temporary:
        folder = Path(temporary)
        for name, data in inputs.items():
            (folder / name).write_bytes(data)
        ended = kisi.run_here(folder, mode, kisi.read_names(inputs[kisi.NAMES]))
        return ended, (folder / kisi.RESULTS).read_bytes()


_LIMITS = {
    "timeout": f"kisi did not finish within {kisi.Limits().seconds:.0f} s",
    "memory-limit": f"kisi needed more than {kisi.Limits().memory_bytes // 2**20} MiB for this board",
    "output-limit": "kisi's answer is longer than allowed",
    "unavailable": "The emulator could not keep kisi apart from other programs, so kisi did not start",
}


def _check_run(ended: str, results: list[dict]) -> None:
    """The pieces are what everything else needs. Nets that were not reached say so in their answers."""
    pieces = next((entry for entry in results if entry["name"] == "pieces"), None)
    if pieces is not None and pieces["ended"] == "complete":
        return
    if pieces is not None and pieces["ended"] == "exited":
        raise ValueError(f"kisi refused the board: {_complaint(pieces)}")
    raise ValueError(_LIMITS.get(pieces["ended"] if pieces else ended, "kisi stopped without a result"))


def _complaint(entry: dict) -> str:
    try:
        text = _object(entry["output"])["error"]
    except (ValueError, KeyError):
        text = None
    return " ".join(text.split())[:200] if isinstance(text, str) and text.strip() else "it gave no reason"


def _object(text: str) -> dict:
    """One JSON object without NaN or infinity."""
    try:
        value = json.loads(text, parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        raise ValueError("kisi's answer is not valid JSON") from None
    if type(value) is not dict:
        raise ValueError("kisi's answer is not valid JSON")
    return value


def _refuse_constant(name: str):
    raise ValueError(name)


def _number(value: object, lowest: float, highest: float) -> float:
    if type(value) not in (int, float) or not lowest <= value <= highest:
        raise ValueError("kisi's answer holds a value that cannot be right")
    return float(value)


# --- reading the answers -------------------------------------------------------------------------

def _segments(pieces: tuple[Piece, ...], results: list[dict]) -> dict[str, list[dict]]:
    """The impedance entries of every net. Pieces of one trace with the same impedance become one entry."""
    quick, solved = ({}, {})
    for entry in results:
        if entry["name"] == "pieces":
            quick = _piece_values(entry)
        elif entry["name"] == "solved" and entry["ended"] == "complete":
            solved = _piece_values(entry)
    runs: dict[str, list[tuple[Piece, list[tuple[float, float]], float]]] = {}
    before = None
    for index, piece in enumerate(pieces):
        if index not in quick:
            before = None
            continue
        ohm, rough = quick[index]
        uncertainty = _formula_uncertainty(piece, rough)
        if index in solved and solved[index][0] != ohm:
            ohm, uncertainty = solved[index][0], SOLVED_PCT
        same = (before is not None and before[0].track == piece.track and before[2] == uncertainty
                and abs(ohm - before[1][0][1]) <= SAME_IMPEDANCE * ohm)
        if same:
            before[1].append((piece.length, ohm))
            before = (_joined(before[0], piece), *before[1:])
            runs[piece.net][-1] = before
        else:
            before = (piece, [(piece.length, ohm)], uncertainty)
            runs.setdefault(piece.net, []).append(before)
    return {net: [_entry(*run) for run in found] for net, found in runs.items()}


def _joined(first: Piece, last: Piece) -> Piece:
    return replace(first, end=last.end)


def _entry(piece: Piece, values: list[tuple[float, float]], uncertainty: float) -> dict:
    length = sum(part for part, _ in values)
    return {"net": piece.net, "layer": piece.layer, "from_mm": [round(value, 4) for value in piece.start],
            "to_mm": [round(value, 4) for value in piece.end], "width_mm": piece.width,
            "ohm": round(sum(part * ohm for part, ohm in values) / length, 2), "source": "kisi", "uncertainty_pct": uncertainty}


def _formula_uncertainty(piece: Piece, rough: bool) -> float:
    if rough:
        return CUT_OUT_PCT
    if not piece.over_plane:
        return NO_PLANE_PCT
    return OUTER_PCT if piece.layer in ("F.Cu", "B.Cu") else INNER_PCT


def _piece_values(entry: dict) -> dict[int, tuple[float, bool]]:
    """Piece number to its impedance and whether it lies over a cut-out. Pieces without a return are missing."""
    values = {}
    try:
        for row in _object(entry["output"])["classes"]:
            for net in row["worst"]:
                index = int(net["net"].removeprefix("x"))
                values[index] = _number(net["z_mean"], 0.1, 2000), _number(row["rough_formula_mm"], 0, 1e6) > 0
    except (KeyError, TypeError, AttributeError):
        raise ValueError("kisi's answer has another form than expected") from None
    return values


def _answer(net: str, board: Board, segments: list[dict], entry: dict | None, pairs: dict) -> dict:
    answer = {"state": "ready", "reason": None, "segments": segments, "pairs": [], "crosstalk": [], "vias": []}
    missing = _why_nothing(net, board, segments)
    if entry is None:
        # Without a trace there was nothing to ask.
        return {**answer, "state": "ready" if segments else "unavailable",
                "reason": missing or f"kisi did not get to the vias and neighbours of {net} in its time"}
    if entry["ended"] != "complete":
        why = _complaint(entry) if entry["ended"] == "exited" else _LIMITS.get(entry["ended"], "it stopped")
        return {**answer, "reason": f"No vias and neighbours for {net}: {why}"}
    try:
        return {**answer, "reason": missing, **_details(net, _object(entry["output"]), entry["net"], pairs)}
    except ValueError as error:
        return {**answer, "reason": f"No vias and neighbours for {net}: {error}"}


def _details(net: str, found: dict, asked: str, pairs: dict) -> dict:
    real = {alias: name for name, (_, alias) in pairs.items()}
    try:
        if found["net"] != asked:
            raise ValueError("kisi answered for another net")
        return {"pairs": _pair(net, found, pairs), "vias": _vias(found),
                "crosstalk": [_neighbour(row, real) for row in found["crosstalk"]["aggressors"]]}
    except (KeyError, TypeError, AttributeError):
        raise ValueError("kisi's answer has another form than expected") from None


def _why_nothing(net: str, board: Board, segments: list[dict]) -> str | None:
    if segments:
        return None
    if net not in board.routed:
        return f"{net} has no traces on this board"
    if not kisi.allowed_name(net):
        return f"kisi cannot take the net name {net[:40]}"
    if not any(piece.net == net for piece in board.pieces):
        return f"{net} is poured copper here, which has no line impedance"
    return f"No plane lies above or below the traces of {net}"


def _pair(net: str, found: dict, pairs: dict) -> list[dict]:
    mixed = found["mixed_mode"]
    if net not in pairs or not found["differential"] or mixed is None or "error" in mixed:
        return []
    tdr, mean = mixed["tdr"], found["impedance"]["mean"]
    if mean is None:
        return []
    differential = [_number(tdr[name], 0.1, 4000) for name in ("zdiff_min", "zdiff_max")]
    common = [_number(tdr[name], 0.1, 4000) for name in ("zcommon_min", "zcommon_max")]
    # Where a net falls into parts, kisi follows the longest of each side, and their lengths do not compare.
    whole = not any(_SPLIT_WARNING in str(warning) for warning in mixed["warnings"])
    return [{"with": pairs[net][0], "differential_ohm": round(_number(mean, 0.1, 4000), 2),
             "common_ohm": round(sum(common) / 2, 2),
             "uncertainty_pct": _number(found["accuracy"]["impedance"]["uncertainty_pct"], 0, 100),
             "differential_range_ohm": [round(value, 2) for value in differential],
             "common_range_ohm": [round(value, 2) for value in common],
             "coupled_mm": round(_number(mixed["coupled_mm"], 0, 1e6), 3),
             "skew_ps": round(_number(mixed["skew_ps"], -1e6, 1e6), 2) if whole else None}]


def _neighbour(row: dict, real: dict[str, str]) -> dict:
    """Noise in percent of the neighbour's swing, for kisi's standard edge."""
    name = str(row["net"])
    return {"net": real.get(name, name), "near_pct": round(100 * _number(row["next"], 0, 10), 3),
            "far_pct": round(100 * _number(row["fext"], 0, 10), 3),
            "parallel_mm": round(_number(row["parallel_mm"], 0, 1e6), 3), "gap_mm": round(_number(row["gap_min_mm"], 0, 1e3), 3),
            "edge_ps": EDGE_PS}


def _vias(found: dict) -> list[dict]:
    return [{"from": str(via["from"]), "to": str(via["to"]), "drill_mm": _number(via["drill_mm"], 0, 100),
             "ohm": round(_number(via["z_ohm"], 0.1, 4000), 2), "differential": found["differential"] is True,
             "stub_mm": round(_number(via["stub_mm"], 0, 100), 3), "return_path": str(via["return_path"]),
             "uncertainty_pct": VIA_PCT.get(via["model"], VIA_PCT["mixed"])} for via in found["via_details"]]
