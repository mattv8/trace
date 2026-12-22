"""Local, immutable measurement imports; no hardware access or persistence."""

import csv
import hashlib
import io
import itertools
import json
import math
from dataclasses import asdict, dataclass

MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 100_000
MAX_CHANNELS = 32


def _text(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be nonempty text")


def _pairs(value: tuple[tuple[str, str], ...], name: str) -> None:
    if not isinstance(value, tuple) or not value:
        raise ValueError(f"{name} must be a nonempty tuple")
    keys = []
    for pair in value:
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise ValueError(f"invalid {name} entry")
        _text(pair[0], name)
        _text(pair[1], name)
        keys.append(pair[0])
    if len(set(keys)) != len(keys):
        raise ValueError(f"duplicate {name} key")


def _number(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise ValueError(f"{name} must be finite")


def _digest(value: str, name: str) -> None:
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


def _record_digest(record: object) -> str:
    canonical = json.dumps(asdict(record), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Channel:
    column: str
    net: str
    unit: str
    uncertainty: float

    def __post_init__(self) -> None:
        _text(self.column, "column")
        _text(self.net, "net")
        if self.column == "time_s" or self.unit not in ("V", "A", "logic"):
            raise ValueError("invalid channel column or unit")
        _number(self.uncertainty, "uncertainty")
        if self.uncertainty < 0:
            raise ValueError("uncertainty must be nonnegative")


@dataclass(frozen=True)
class Metadata:
    capture_id: str
    board_digest: str
    model_digest: str
    instrument: str
    instrument_id: str
    sampling: str
    assembly_id: str
    unit_id: str
    probe: str
    calibration: str
    measured_at: str
    reviewer: str
    synthetic: bool
    conditions: tuple[tuple[str, str], ...]
    channels: tuple[Channel, ...]
    time_offset_s: float = 0.0
    source: str = "scope"

    def __post_init__(self) -> None:
        for name in (
            "capture_id", "instrument", "instrument_id", "sampling", "assembly_id",
            "unit_id", "probe", "calibration", "measured_at", "reviewer",
        ):
            _text(getattr(self, name), name)
        _digest(self.board_digest, "board digest")
        _digest(self.model_digest, "model digest")
        _pairs(self.conditions, "conditions")
        if not isinstance(self.channels, tuple) or not 1 <= len(self.channels) <= MAX_CHANNELS:
            raise ValueError("channels must be a bounded nonempty tuple")
        if not all(isinstance(channel, Channel) for channel in self.channels):
            raise ValueError("invalid channel")
        if len({c.column for c in self.channels}) != len(self.channels) or len({c.net for c in self.channels}) != len(self.channels):
            raise ValueError("channel columns and nets must be unique")
        _number(self.time_offset_s, "time offset")
        if not isinstance(self.synthetic, bool) or self.source not in ("scope", "logic", "psu", "manual"):
            raise ValueError("invalid source or synthetic marker")


@dataclass(frozen=True)
class Limit:
    net: str
    unit: str
    absolute: float

    def __post_init__(self) -> None:
        _text(self.net, "net")
        if self.unit not in ("V", "A", "logic"):
            raise ValueError("invalid limit unit")
        _number(self.absolute, "absolute limit")
        if self.absolute <= 0:
            raise ValueError("absolute limit must be positive")


@dataclass(frozen=True)
class Plan:
    model_digest: str
    board_digest: str
    calibration_ids: tuple[str, ...]
    holdout_ids: tuple[str, ...]
    conditions: tuple[tuple[str, str], ...]
    limits: tuple[Limit, ...]

    @property
    def digest(self) -> str:
        return _record_digest(self)

    def __post_init__(self) -> None:
        _digest(self.model_digest, "model digest")
        _digest(self.board_digest, "board digest")
        _pairs(self.conditions, "conditions")
        if not isinstance(self.calibration_ids, tuple) or not isinstance(self.holdout_ids, tuple) or not self.holdout_ids:
            raise ValueError("capture IDs must be tuples with at least one holdout")
        ids = self.calibration_ids + self.holdout_ids
        for capture_id in ids:
            _text(capture_id, "capture ID")
        if len(set(ids)) != len(ids):
            raise ValueError("capture IDs must be unique")
        if not isinstance(self.limits, tuple) or not self.limits or not all(isinstance(x, Limit) for x in self.limits):
            raise ValueError("limits must be a nonempty tuple")
        if len({limit.net for limit in self.limits}) != len(self.limits):
            raise ValueError("duplicate limit net")


@dataclass(frozen=True)
class Prediction:
    model_digest: str
    board_digest: str
    time_s: tuple[float, ...]
    signals: tuple[tuple[str, tuple[float, ...]], ...]
    units: tuple[tuple[str, str], ...]
    conditions: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        _digest(self.model_digest, "model digest")
        _digest(self.board_digest, "board digest")
        _pairs(self.conditions, "prediction conditions")
        if not isinstance(self.time_s, tuple) or not 1 <= len(self.time_s) <= MAX_ROWS:
            raise ValueError("prediction time must be a bounded nonempty tuple")
        for time in self.time_s:
            _number(time, "prediction time")
        if any(right <= left for left, right in itertools.pairwise(self.time_s)):
            raise ValueError("prediction time must be strictly increasing")
        if not isinstance(self.signals, tuple) or len(self.signals) > MAX_CHANNELS:
            raise ValueError("prediction signals must be a bounded tuple")
        nets = set()
        for signal in self.signals:
            if not isinstance(signal, tuple) or len(signal) != 2:
                raise ValueError("invalid prediction signal")
            net, values = signal
            _text(net, "prediction net")
            if net in nets or not isinstance(values, tuple) or len(values) != len(self.time_s):
                raise ValueError("duplicate prediction net or invalid values")
            nets.add(net)
            for value in values:
                _number(value, "prediction value")
        if self.units:
            _pairs(self.units, "prediction units")
        elif not isinstance(self.units, tuple):
            raise ValueError("prediction units must be a tuple")
        if {net for net, _ in self.units} != nets or any(unit not in ("V", "A", "logic") for _, unit in self.units):
            raise ValueError("prediction units must match the signal nets")

    @property
    def digest(self) -> str:
        return _record_digest(self)


@dataclass(frozen=True)
class Capture:
    metadata: Metadata
    raw: bytes
    raw_digest: str
    digest: str
    time_s: tuple[float, ...]
    values: tuple[tuple[float, ...], ...]


def import_csv(raw: bytes, metadata: Metadata) -> Capture:
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES or not isinstance(metadata, Metadata):
        raise ValueError("invalid or oversized capture")
    try:
        text = raw.decode("utf-8")
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        header = next(reader)
        expected = ["time_s", *(channel.column for channel in metadata.channels)]
        if len(header) != len(set(header)) or set(header) != set(expected):
            raise ValueError("header must contain exactly time_s and mapped columns")
        indices = [header.index(name) for name in expected]
        times: list[float] = []
        values: list[list[float]] = [[] for _ in metadata.channels]
        for row in reader:
            if len(row) != len(header) or len(times) >= MAX_ROWS:
                raise ValueError("invalid row or too many rows")
            numbers = [float(row[index]) for index in indices]
            if not all(math.isfinite(number) for number in numbers):
                raise ValueError("samples must be finite")
            time = numbers[0]
            if time < 0 or (times and time <= times[-1]):
                raise ValueError("time must be nonnegative and strictly increasing")
            times.append(time)
            for channel, samples, number in zip(metadata.channels, values, numbers[1:], strict=True):
                if channel.unit == "logic" and number not in (0, 1):
                    raise ValueError("logic samples must be binary")
                samples.append(number)
        if not times:
            raise ValueError("capture has no samples")
        aligned = tuple(time + metadata.time_offset_s for time in times)
        if not all(math.isfinite(time) for time in aligned) or any(
            right <= left for left, right in itertools.pairwise(aligned)
        ):
            raise ValueError("aligned time must be finite and strictly increasing")
    except (UnicodeDecodeError, csv.Error, StopIteration, OverflowError) as exc:
        raise ValueError("invalid CSV capture") from exc
    raw_digest = hashlib.sha256(raw).hexdigest()
    canonical = json.dumps(asdict(metadata), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    digest = hashlib.sha256(len(canonical).to_bytes(8, "big") + canonical + raw).hexdigest()
    return Capture(metadata, raw, raw_digest, digest, aligned, tuple(tuple(v) for v in values))


def import_points(points: tuple[tuple[float, ...], ...], metadata: Metadata) -> Capture:
    if not isinstance(points, tuple) or len(points) > MAX_ROWS:
        raise ValueError("points must be a bounded tuple")
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(("time_s", *(channel.column for channel in metadata.channels)))
    for point in points:
        if not isinstance(point, tuple):
            raise TypeError("each point must be a tuple")
        if len(point) != len(metadata.channels) + 1:
            raise ValueError("point width must match mapped channels")
        for value in point:
            _number(value, "point value")
        writer.writerow(point)
        if output.tell() > MAX_BYTES:
            raise ValueError("capture exceeds byte limit")
    return import_csv(output.getvalue().encode("utf-8"), metadata)
