"""The scenario file the launcher writes for the runner: `scenario.json`, schema trace.network-scenario/1."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

SCHEMA = "trace.network-scenario/1"
KEYS = {"schema", "id", "end_ns", "suite_sha256", "firmware_version", "manifest_target"}
MAX_END_NS = 900 * 1_000_000_000
SCENARIO_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# The name a manifest's first line carries: the subject's update target, written by the launcher from the build record.
MANIFEST_TARGET = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
SHA256 = re.compile(r"[0-9a-f]{64}")


class ScenarioError(ValueError):
    """The scenario file is not a valid trace.network-scenario/1 object."""


def _distinct_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("repeated key")
        result[key] = value
    return result


@dataclass(frozen=True)
class Scenario:
    id: str
    end_ns: int
    suite_sha256: str
    firmware_version: str | None
    manifest_target: str | None


def _optional_text(value: object, pattern: re.Pattern[str], message: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ScenarioError(message)
    return value


def load(path: Path) -> Scenario:
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_distinct_keys)
    except (OSError, ValueError, RecursionError):
        raise ScenarioError("scenario file cannot be read or parsed") from None
    if not isinstance(data, dict) or set(data) != KEYS:
        raise ScenarioError("scenario keys do not match the schema")
    if data["schema"] != SCHEMA:
        raise ScenarioError("scenario schema is not trace.network-scenario/1; the runner takes no other schema")
    if not isinstance(data["id"], str) or not SCENARIO_ID.fullmatch(data["id"]):
        raise ScenarioError("scenario id is malformed")
    end_ns = data["end_ns"]
    if not isinstance(end_ns, int) or isinstance(end_ns, bool) or not 0 < end_ns <= MAX_END_NS:
        raise ScenarioError("end_ns is out of range")
    if not isinstance(data["suite_sha256"], str) or not SHA256.fullmatch(data["suite_sha256"]):
        raise ScenarioError("suite_sha256 is malformed")
    version = _optional_text(data["firmware_version"], re.compile(r"[ -~]{1,64}"),
                             "firmware_version is not printable text of at most 64 characters")
    target = _optional_text(data["manifest_target"], MANIFEST_TARGET, "manifest_target has the wrong shape")
    return Scenario(data["id"], end_ns, data["suite_sha256"], version, target)
