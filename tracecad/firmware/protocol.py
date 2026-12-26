"""The lines of trace.emulator/1, which the worker and the emulator service exchange over sockets. Standard library only."""

import json

SCHEMA = "trace.emulator/1"
MAX_LINE = 4096


class ProtocolError(ValueError):
    pass


def _no_repeated_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("repeated key")
        result[key] = value
    return result


def _refuse_constant(name):
    raise ValueError("invalid constant " + name)


def decode(line: bytes) -> dict:
    """One protocol line, strictly: a single LF-terminated ASCII JSON object of at most MAX_LINE bytes."""
    if (not isinstance(line, bytes) or len(line) > MAX_LINE or line.count(b"\n") != 1
            or not line.endswith(b"\n") or b"\r" in line):
        raise ProtocolError("invalid line")
    try:
        value = json.loads(line[:-1].decode("ascii"), object_pairs_hook=_no_repeated_keys,
                           parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        raise ProtocolError("invalid JSON") from None
    if type(value) is not dict:
        raise ProtocolError("not an object")
    return value


def encode(message: dict) -> bytes:
    return json.dumps(message, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"
