"""What a finished run shows: the checks, the digest and the display of its wave, however long it is.

The wave of a run with an allowance is read from the file of its solver into compact columns, with 8 bytes per number.
"""

import hashlib
import json
from array import array
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from . import device_loading
from .backends import digital, ngspice
from .backends.plot import Plot
from .bench import evaluate

DISPLAY_POINTS = 2000
_PIECE = 16_384  # Rows or numbers that are handled at once. No thread is held up for longer than that takes.
_NUMBER_BYTES = 8
# A check copies the axis, its trace and a reference as far as its window reaches.
_COPIED_COLUMNS = 3
# Of a process that has read no wave yet, with its libraries.
BASE_BYTES = 128 * 1024 * 1024


class Dropped(Exception):
    """Nobody waits for this evaluation any more."""


@dataclass(frozen=True)
class Verdict:
    """What the report of a run takes from its wave."""

    wave: dict  # As far as it is shown.
    samples: int  # Of the whole wave.
    waveform_sha256: str
    checks: list[dict]
    record_sha256: str | None = None
    device_loading: list[dict] = field(default_factory=list)


def most_rows(columns: int, is_complex: bool, memory_bytes: int) -> int:
    """How many rows of a plot can be evaluated within this memory."""
    # The size or phase of a complex number is kept beside it.
    per_column = _NUMBER_BYTES * (3 if is_complex else 1)
    return max(0, memory_bytes - BASE_BYTES) // (columns * per_column + _COPIED_COLUMNS * _NUMBER_BYTES)


def judge(bench: dict, compiled: dict, wave: dict, *, loading_plan: tuple[dict, ...] | list[dict] = (),
          sensed: dict | None = None, corner: dict | None = None) -> Verdict:
    advisories = device_loading.evaluate_loading(loading_plan, wave["x"], sensed or {}, bench, corner or {})
    return Verdict(display(wave), len(wave["x"]), waveform_digest(wave), checks(bench, compiled, wave),
                   device_loading=advisories)


def judge_plot(order: dict, is_dropped: Callable[[], bool]) -> Verdict:
    parsed, wave = _plot_data(order, is_dropped)
    names = parsed["variables"]
    vectors = device_loading.sensed_vectors(order.get("loading_plan", []))
    sensed = {v.lower(): ngspice._column(parsed, names.index(v.lower())) for v in vectors if v.lower() in names}
    verdict = judge(order["bench"], order["compiled"], wave, loading_plan=order.get("loading_plan", []),
                    sensed=sensed, corner=order.get("corner"))
    return replace(verdict, record_sha256=file_digest(order["record"]) if order["record"] else None)


def judge_digital(order: dict, reach: Callable[[float], None]) -> Verdict:
    return judge(order["bench"], order["compiled"], digital_wave(order["design"], order["bench"], order["corner"], reach))


def plot_order(plot: Plot, compiled: dict, bench: dict, version: str, guards: list[dict], record: str | None) -> dict:
    """All that an evaluation needs, as JSON. `record` is the path of the record, whose digest comes with the verdict."""
    return {"plot": asdict(plot), "compiled": {"vectors": compiled["vectors"], "models": judged_models(compiled)}, "bench": bench, "version": version, "guards": guards, "record": record}


def judged_models(compiled: dict) -> dict:
    """What the checks and the units need to know about the parts."""
    return {ref: {key: model[key] for key in ("kind", "effects", "states") if key in model} for ref, model in compiled["models"].items()}


def plot_wave(order: dict, is_dropped: Callable[[], bool]) -> dict:
    return _plot_data(order, is_dropped)[1]


def _plot_data(order: dict, is_dropped: Callable[[], bool]) -> tuple[dict, dict]:
    parsed = _read(Plot(**order["plot"]), is_dropped)
    try:
        ngspice._check_guards(parsed, order["guards"])
        return parsed, ngspice._wave(parsed, order["compiled"], order["bench"], order["version"])
    except (KeyError, TypeError, OverflowError):
        raise ValueError("Invalid simulation request or output") from None


def read_plot(plot: Plot) -> dict:
    return _read(plot, lambda: False)


def digital_wave(design: dict, bench: dict, corner: dict, reach: Callable[[float], None] | None = None) -> dict:
    wave = digital.run(design, bench, corner, reach)
    wave["events"] = [{**event, "time_ms": event["time_s"] * 1000, "message": f"{event['net']} = {event['level']}"}
                      for event in wave["events"]]
    return wave


def checks(bench: dict, compiled: dict, wave: dict) -> list[dict]:
    scopes = [set(model["effects"]) for model in compiled["models"].values() if model["kind"] != "port"]
    effects = set.intersection(*scopes) if scopes else set()
    return evaluate(bench, wave, sorted(effects & {bench["analysis"]}))


def display(wave: dict) -> dict:
    count = len(wave["x"])
    if count > DISPLAY_POINTS:
        shown = [index * (count - 1) // (DISPLAY_POINTS - 1) for index in range(DISPLAY_POINTS)]
    else:
        shown = range(count)
    return {**wave, "x": [wave["x"][index] for index in shown],
            "traces": [{**trace, "values": [trace["values"][index] for index in shown]} for trace in wave["traces"]]}


def waveform_digest(wave: dict) -> str:
    """The digest of the wave as one JSON text, which is never in the memory as a whole."""
    digest = hashlib.sha256()
    for piece in _json_pieces(wave):
        digest.update(piece.encode())
    return digest.hexdigest()


def _json_pieces(value: object) -> Iterator[str]:
    if isinstance(value, dict):
        for index, key in enumerate(sorted(value)):
            yield ("," if index else "{") + json.dumps(key) + ":"
            yield from _json_pieces(value[key])
        yield "}" if value else "{}"
    elif isinstance(value, list) and any(isinstance(item, dict) for item in value[:1]) and len(value) <= _PIECE:
        for index, item in enumerate(value):
            yield "," if index else "["
            yield from _json_pieces(item)
        yield "]"
    elif isinstance(value, (list, array)):
        yield "["
        for start in range(0, len(value), _PIECE):
            yield ("," if start else "") + _compact(list(value[start:start + _PIECE]))[1:-1]
        yield "]"
    else:
        yield _compact(value)


def _compact(value: object) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _read(plot: Plot, is_dropped: Callable[[], bool]) -> dict:
    """Every column with the digits of a plot in text, as `ngspice._wave` takes it."""
    import numpy as np  # Only here, because each worker of a study loads this module and reads no such plot.

    from .backends import recording

    kind = np.dtype("<c16" if plot.is_complex else "<f8")
    columns = [np.empty(plot.rows, kind) if plot.is_complex else array("d", bytes(_NUMBER_BYTES * plot.rows)) for _ in plot.names]
    with Path(plot.path).open("rb") as file:
        for start in range(0, plot.rows, _PIECE):
            count = min(_PIECE, plot.rows - start)
            piece = np.fromfile(file, kind, count * len(columns)).reshape(count, len(columns))
            if plot.is_complex:
                piece[:, 0].imag = 0  # Some builds never set this part of the frequency.
            if not np.isfinite(piece).all():
                raise ValueError("Invalid or incomplete simulation output")
            for index, column in enumerate(columns):
                if is_dropped():
                    raise Dropped
                numbers = recording.as_text(piece[:, index])
                column[start:start + count] = numbers if plot.is_complex else array("d", numbers)
    return {"variables": plot.names, "columns": columns, "complex": plot.is_complex}


def file_digest(path: str) -> str:
    with Path(path).open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()
