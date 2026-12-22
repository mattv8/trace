"""Read-only projections of stored firmware evidence and pin traces."""

import heapq
import json
import os
import re
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import evidence, lab, pintrace
from .store import Store

SCENARIO_TITLES = {
    "A1": "Idle outputs, GPIO26 never configured",
    "A2": "GPIO25 pulse from RMT channel 0",
    "A3": "GPIO27 pulse from RMT channel 1",
    "A4": "GPIO32 pulse from RMT channel 2",
    "A5": "Controller rules",
    "A6": "CPU stall during a pulse",
    "A7": "Reset during a pulse",
    "A8": "Brownout during a pulse",
    "A9": "Register corruption",
    "B1": "UART provisioning",
    "B2": "Admission guard",
    "B3": "Home Assistant discovery",
    "B4": "Commands and rejections",
    "B5": "Wi-Fi drop and backoff",
    "B6": "Broker restart",
    "B7": "No NTP",
    "B8": "Signed manual OTA",
    "B9": "GitHub-initiated update (not covered)",
}

RECORD_LIMIT = 1024 * 1024
RECORD_WRITE_LIMIT = 256 * 1024
TRACE_LIMIT = 8 * 1024 * 1024
RECORD_VIEW_LIMIT = 2 * 1024 * 1024
TOTAL_VIEW_LIMIT = 16 * 1024 * 1024
TRACE_VIEW_LIMIT = 16 * 1024 * 1024


class UnreadablePinTrace(ValueError):
    pass


def _directory(path: Path) -> int:
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def _snapshot(directory: int, name: str, limit: int) -> bytes:
    try:
        if not stat.S_ISREG(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
            raise ValueError("not a regular file")
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("not a regular file")
            data = stream.read(limit + 1)
    except FileNotFoundError:
        raise
    except OSError:
        raise ValueError("not a regular file") from None
    if len(data) > limit:
        raise ValueError("too large")
    return data


def _read_record(directory: int, name: str):
    data = _snapshot(directory, name, RECORD_LIMIT)
    try:
        record = evidence.parse(data.decode("utf-8"))
        sha = evidence.digest(record)
    except Exception:  # noqa: BLE001 - one bad record must not break the view
        raise ValueError("invalid record") from None
    if name != f"{sha}.json":
        raise ValueError("name does not match content")
    check_record_bounds(record)
    return _date_key(record.created_at), sha, data


def check_record_bounds(record: evidence.FirmwareEvidence) -> None:
    if (len(record.scenarios) > 32
            or any(len(item.id) > 16 or len(item.checks) > 64 or len(item.closures) > 256
                   for item in record.scenarios)
            or len(record.interventions) > 64
            or any(len(item.id) > 64 for item in record.interventions)
            or len(record.models) > 16
            or any(len(item.rules) > 64 for item in record.models)):
        raise ValueError("too large")


def _available(directory: Path, sha: str | None) -> bool:
    if not isinstance(sha, str) or re.fullmatch(r"[0-9a-f]{64}", sha) is None:
        return False
    try:
        fd = _directory(directory)
        try:
            return stat.S_ISREG(os.stat(f"{sha}.json", dir_fd=fd, follow_symlinks=False).st_mode)
        finally:
            os.close(fd)
    except OSError:
        return False


def _json_size(value, limit: int) -> int:
    size = 0
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    for chunk in encoder.iterencode(value):
        size += len(chunk.encode("utf-8"))
        if size > limit:
            raise ValueError("too large")
    return size


def _record_view(record, sha: str, traces: Path) -> dict:
    data = record.model_dump(mode="json", by_alias=True)
    scenarios = []
    faults = []
    fault_size = 2
    for item in data["scenarios"]:
        scenarios.append({
            **{key: item[key] for key in ("id", "passed", "checks", "runs", "reproducibility", "pin_trace_sha256")},
            "title": SCENARIO_TITLES.get(item["id"], item["id"]),
            "pin_trace_available": _available(traces, item["pin_trace_sha256"]),
        })
        for closure in item["closures"]:
            row = {"id": f'{item["id"]}:{closure["fault"]}:gpio{closure["gpio"]}',
                   "scenario": item["id"], **closure}
            fault_size += _json_size(row, RECORD_VIEW_LIMIT) + 1
            if fault_size > RECORD_VIEW_LIMIT:
                raise ValueError("too large")
            faults.append(row)
    gates = []
    ids = {item["id"] for item in data["scenarios"]}
    for gate_id in evidence.GATES:
        gate = evidence.GATES[gate_id]
        if gate_id.startswith("firmware-") and ids.intersection(gate.scenarios):
            result = evidence.evaluate(gate_id, record)
            gates.append({"gate": gate_id, "claim": gate.claim, "passed": result.passed,
                          "blockers": result.blockers, "steered": result.steered,
                          "reproducibility": gate.reproducibility})
    return {
        "sha256": sha, "method": data["method"],
        "subject": {key: data["subject"][key] for key in (
            "kind", "target", "firmware_sha256", "source_commit", "source_commit_verified",
            "controller_sources_sha256", "toolchain")},
        "emulator": {key: data["emulator"][key] for key in ("base_commit", "patch_series_sha256", "seed")},
        "models": data["models"], "scenarios": scenarios, "interventions": data["interventions"],
        "not_evidence_for": list(dict.fromkeys((*evidence.FIXED_NOT_EVIDENCE_FOR, *data["not_evidence_for"]))),
        "created_at": data["created_at"],
        "gates": gates, "faults": faults,
    }


def _project_snapshot(data: bytes, sha: str, traces: Path) -> tuple[dict, int]:
    record = evidence.parse(data.decode("utf-8"))
    projected = _record_view(record, sha, traces)
    return projected, _json_size(projected, RECORD_VIEW_LIMIT)


def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)[:80]


def _date_key(created_at: str):
    try:
        date = datetime.fromisoformat(created_at)
        if date.tzinfo is None:
            date = date.replace(tzinfo=UTC)
        return True, date.astimezone(UTC)
    except (ValueError, OverflowError):
        return False, datetime.min.replace(tzinfo=UTC)


def is_digest(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _scan_records(store: Store, name: str) -> tuple[list, list]:
    """The record files the view reads, and the entries it lists as unreadable."""
    try:
        fd = _directory(store.evidence_dir(name))
    except FileNotFoundError:
        return [], []
    except OSError:
        return [], [{"file": "firmware-evidence", "reason": "not a regular file"}]
    unreadable = []
    try:
        try:
            with os.scandir(fd) as entries:
                names = heapq.nsmallest(65, (entry.name for entry in entries))
        except OSError:
            return [], [{"file": "firmware-evidence", "reason": "not a regular file"}]
        candidates = []
        for filename in names[:64]:
            try:
                key, sha, snapshot = _read_record(fd, filename)
                candidates.append((key, sha, snapshot, filename))
            except Exception as error:  # noqa: BLE001 - isolate untrusted files
                reason = str(error) if type(error) is ValueError and str(error) in (
                    "not a regular file", "too large", "invalid record", "name does not match content"
                ) else "invalid record"
                unreadable.append({"file": _safe_name(filename), "reason": reason})
        if len(names) > 64:
            unreadable.append({"file": _safe_name(names[64]), "reason": "too many records"})
    finally:
        os.close(fd)
    return candidates, unreadable


def stored_records(store: Store, name: str) -> list[evidence.FirmwareEvidence]:
    """The records the Lab view reads without error, as the view reads them."""
    candidates, _ = _scan_records(store, name)
    return [evidence.parse(snapshot.decode("utf-8")) for _, _, snapshot, _ in candidates]


def firmware_view(store: Store, name: str, revision: str | None = None) -> dict | None:
    project = store.inspect(name, revision)
    design = project["design"]
    if lab._profile(design)[0] != "garage":
        return None
    physical = []
    items = design.get("evidence", [])
    for item in items if isinstance(items, list) else []:
        if (isinstance(item, dict) and isinstance(item.get("id"), str)
                and item["id"] in evidence.PHYSICAL_ONLY
                and all(isinstance(item.get(key), str) for key in ("text", "status", "category"))):
            end = re.search(r"[.!?](?=\s|$)", item["text"])
            summary = item["text"][:end.end() if end else 240][:240]
            row = {"id": item["id"], "summary": summary,
                   "status": item["status"], "category": item["category"]}
            try:
                _json_size(row, sys.maxsize)
            except (ValueError, UnicodeError):
                continue
            physical.append(row)
    view = {"revision": project["revision"], "current_firmware": None,
            "record_command": f'tracecad esp32 accept --project {project["name"]}',
            "physical_items": physical, "records": [], "unreadable": []}
    candidates, unreadable = _scan_records(store, name)
    view["unreadable"].extend(unreadable)
    candidates.sort(key=lambda item: item[1])
    candidates.sort(key=lambda item: item[0], reverse=True)
    total = 0
    exhausted = False
    traces = store.pin_trace_dir(name)
    for _, sha, snapshot, filename in candidates:
        try:
            projected, size = _project_snapshot(snapshot, sha, traces)
            if exhausted or total + size > TOTAL_VIEW_LIMIT:
                exhausted = True
                raise ValueError("too large")
            view["records"].append(projected)
            total += size
        except Exception as error:  # noqa: BLE001 - isolate untrusted projections
            reason = ("too large" if exhausted or type(error) is ValueError and str(error) == "too large"
                      else "invalid record")
            view["unreadable"].append({"file": _safe_name(filename), "reason": reason})
        finally:
            projected = None
    return view


def read_pin_trace(store: Store, name: str, sha256: str) -> pintrace.PinTrace:
    """The stored pin trace with this digest, read as the view reads it: no links, and its content must match."""
    if not is_digest(sha256):
        raise ValueError("invalid sha256")
    try:
        fd = _directory(store.pin_trace_dir(name))
    except FileNotFoundError:
        raise FileNotFoundError from None
    except OSError:
        raise UnreadablePinTrace("not a regular file") from None
    try:
        return _trace_at(fd, sha256)
    finally:
        os.close(fd)


def _trace_at(fd: int, sha256: str) -> pintrace.PinTrace:
    try:
        trace = pintrace.parse(_snapshot(fd, f"{sha256}.json", TRACE_LIMIT).decode("utf-8"))
        if pintrace.digest(trace) != sha256:
            raise UnreadablePinTrace("name does not match content")
        return trace
    except FileNotFoundError:
        raise
    except UnreadablePinTrace:
        raise
    except ValueError as error:
        reason = str(error) if str(error) in ("not a regular file", "too large") else "invalid record"
        raise UnreadablePinTrace(reason) from None
    except Exception:  # noqa: BLE001 - untrusted trace must not escape
        raise UnreadablePinTrace("invalid record") from None


def pin_trace_view(store: Store, name: str, sha256: str, revision: str | None = None) -> dict:
    if not is_digest(sha256):
        raise ValueError("invalid sha256")
    if lab._profile(store.inspect(name, revision)["design"])[0] != "garage":
        raise FileNotFoundError
    trace = read_pin_trace(store, name, sha256)
    value = trace.model_dump(mode="json", by_alias=True)
    result = {"sha256": sha256, **{key: value[key] for key in (
        "schema", "time_base", "duration_ns", "pins", "initial", "events", "resets", "audits",
        "limitations")}}
    try:
        _json_size(result, TRACE_VIEW_LIMIT)
    except ValueError:
        raise UnreadablePinTrace("too large") from None
    return result
