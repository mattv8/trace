"""Validate and canonically store network observation envelopes."""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from tracecad.evidence import _json_loads

MAX_BYTES = 8 * 1024 * 1024
MAX_LINES = 20_000
MAX_LINE_BYTES = 4096
MAX_T_NS = 7_200_000_000_000
KEY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
KIND = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
STEP = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
SHA = re.compile(r"^[a-f0-9]{64}$")


@dataclass(frozen=True)
class Parsed:
    rows: tuple[Mapping, ...]
    complete: bool
    suite_sha256: str
    driver_sha256: str
    canonical: bytes
    digest: str


def _value(value, depth=0):
    if value is None or type(value) is bool:
        return value
    if type(value) is int and -(2**63) <= value < 2**63:
        return value
    if type(value) is str and len(value) <= 128 and all(32 <= ord(c) <= 126 for c in value):
        return value
    if depth < 3 and type(value) is list:
        return tuple(_value(item, depth + 1) for item in value)
    if depth < 3 and type(value) is dict and all(KEY.fullmatch(key) for key in value):
        return MappingProxyType({key: _value(item, depth + 1) for key, item in value.items()})
    raise ValueError


def parse(data: bytes, *, scenario: str) -> Parsed:
    number = 1
    try:
        if type(data) is not bytes or len(data) > MAX_BYTES or not data.endswith(b"\n"):
            raise ValueError
        lines = data.split(b"\n")[:-1]
        if not lines or len(lines) > MAX_LINES:
            raise ValueError
        rows = []
        encoded = []
        last = 0
        complete = False
        suite_sha256 = driver_sha256 = ""
        for number, line in enumerate(lines, 1):
            if not line or b"\r" in line or len(line) > MAX_LINE_BYTES or complete:
                raise ValueError
            row = _json_loads(line.decode("utf-8"))
            if type(row) is not dict:
                raise ValueError
            kind = row.get("kind")
            timestamp = row.get("t_ns")
            if (type(kind) is not str or not KIND.fullmatch(kind) or type(timestamp) is not int or
                    not last <= timestamp <= MAX_T_NS):
                raise ValueError
            last = timestamp
            if number == 1:
                if (set(row) != {"t_ns", "kind", "schema", "scenario", "suite_sha256", "driver_sha256"} or
                        timestamp != 0 or kind != "start" or row["schema"] != "trace.network-observations/1" or
                        row["scenario"] != scenario or
                        any(type(row[key]) is not str or not SHA.fullmatch(row[key])
                            for key in ("suite_sha256", "driver_sha256"))):
                    raise ValueError
                suite_sha256, driver_sha256 = row["suite_sha256"], row["driver_sha256"]
            elif kind == "start":
                raise ValueError
            elif kind == "end":
                if set(row) != {"t_ns", "kind", "status"} or row["status"] != "complete":
                    raise ValueError
                complete = True
            elif kind == "step":
                if (set(row) != {"t_ns", "kind", "name"} or type(row["name"]) is not str or
                        not STEP.fullmatch(row["name"])):
                    raise ValueError
            elif kind == "control" and (
                set(row) != {"t_ns", "kind", "action", "phase", "n"} or
                row["action"] not in ("stop-broker", "start-broker") or
                row["phase"] not in ("requested", "done") or type(row["n"]) is not int or row["n"] < 0
            ):
                raise ValueError
            if not all(KEY.fullmatch(key) for key in row):
                raise ValueError
            rows.append(MappingProxyType({key: _value(value) for key, value in row.items()}))
            encoded.append(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                      allow_nan=False).encode("utf-8") + b"\n")
        canonical = b"".join(encoded)
        return Parsed(tuple(rows), complete, suite_sha256, driver_sha256, canonical,
                      hashlib.sha256(canonical).hexdigest())
    except Exception:  # noqa: BLE001 - malformed bytes must always become a fixed ValueError
        raise ValueError(f"Invalid observation at line {number}") from None
