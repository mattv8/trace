"""Read-only projections of stored firmware evidence and pin traces."""

import json
import os
import re
import stat
import sys
from bisect import insort
from datetime import UTC, datetime
from pathlib import Path

from . import evidence, pintrace
from .engineering import measurement_only_ids
from .esp32.acceptance_profile import OUTPUT_PINS
from .firmware.inventory import esp32_with_pins, is_classic_esp32_target
from .store import Store

SCENARIO_TITLES = {
    "A1": "Idle outputs, GPIO26 never configured",
    "A2": "GPIO25 pulse from RMT channel 0",
    "A3": "GPIO27 pulse from RMT channel 1",
    "A4": "GPIO32 pulse from RMT channel 2",
    "A5": "Controller rules",
    "A6-pro": "CPU stall during a pulse: PRO CPU",
    "A6-app": "CPU stall during a pulse: APP CPU",
    "A6-both": "CPU stall during a pulse: both CPUs",
    "A7-dig": "Reset during a pulse: digital system reset",
    "A7-mwdt0-sys": "Reset during a pulse: MWDT0 system reset",
    "A7-mwdt1-sys": "Reset during a pulse: MWDT1 system reset",
    "A7-mwdt0-cpu": "Reset during a pulse: MWDT0 CPU reset",
    "A7-mwdt1-cpu": "Reset during a pulse: MWDT1 CPU reset",
    "A7-rtcwdt-sys": "Reset during a pulse: RTC watchdog system reset",
    "A7-rtcwdt-rtc": "Reset during a pulse: RTC watchdog RTC reset",
    "A7-poweron": "Reset during a pulse: power-on through EN",
    "A8": "Brownout during a pulse",
    "A9-gpio-out": "Register corruption: GPIO output level",
    "A9-gpio-enable": "Register corruption: GPIO output enable",
    "A9-gpio-out-sel": "Register corruption: GPIO output selection",
    "A9-idle-level": "Register corruption: RMT idle level",
    "A9-end-marker": "Register corruption: RMT end marker",
}

RECORD_LIMIT = 1024 * 1024
NOT_EVIDENCE_FOR_LIMIT = 64
TOOLCHAIN_LIMIT = 16
CONTROLLER_SOURCES_LIMIT = 16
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
    limitations_limit = NOT_EVIDENCE_FOR_LIMIT + (
        len(record.network_suite.scenarios) if record.network_suite else 0)
    if (len(record.not_evidence_for) > limitations_limit
            or len(record.subject.toolchain) > TOOLCHAIN_LIMIT
            or len(record.subject.controller_sources_sha256 or {}) > CONTROLLER_SOURCES_LIMIT
            or len(record.scenarios) > (evidence.NETWORK_SCENARIOS_LIMIT if record.network_suite else 32)
            or any(len(item.id) > evidence.SCENARIO_ID_LIMIT or len(item.checks) > evidence.SCENARIO_CHECKS_LIMIT
                   or len(item.closures) > evidence.CLOSURE_ROWS_LIMIT
                   or len(item.observations_sha256 or ()) > 16 for item in record.scenarios)
            or len(record.interventions) > evidence.INTERVENTIONS_LIMIT
            or any(len(item.id) > evidence.INTERVENTION_ID_LIMIT for item in record.interventions)
            or len(record.models) > 16
            or any(len(item.rules) > 64 for item in record.models)):
        raise ValueError("too large")
    if len(evidence.merged_exclusions(record.not_evidence_for)) > limitations_limit:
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
    custom = evidence.has_profile_markers(record)
    profile = record.acceptance_profile
    profile_gate = None
    profile_titles = {}
    if custom:
        if (profile is None or record.acceptance_kind not in ("pulses", "faults") or record.network_suite
                or evidence.profile_binding_blockers(record, f"firmware-profile-{record.acceptance_kind}")):
            raise ValueError("invalid acceptance profile binding")
        profile_gate = evidence.profile_gate(profile, record.acceptance_kind)
        if record.acceptance_kind == "pulses":
            profile_titles = {
                "profile-idle": "Idle outputs",
                "profile-sequence": "Pulse sequence",
                **{f"profile-pulse-{pulse.name}": f"GPIO{pulse.gpio} pulse from RMT channel {pulse.channel}"
                   for pulse in profile.pulses},
            }
        else:
            profile_titles = {fault.id: f"Fault: {fault.action}" for fault in profile.faults}
    scenarios = []
    faults = []
    fault_size = 2
    suite_titles = {item.id: item.title for item in record.network_suite.scenarios} if record.network_suite else {}
    for item in data["scenarios"]:
        scenarios.append({
            **{key: item[key] for key in ("id", "passed", "checks", "runs", "reproducibility", "pin_trace_sha256")},
            # Absent from the serialized record of a method other than emulated-system; the view always states it.
            "observations_sha256": item.get("observations_sha256"),
            "title": profile_titles.get(item["id"], "Unrecognized scenario") if custom
                     else suite_titles.get(item["id"], item["id"]) if record.network_suite
                     else SCENARIO_TITLES.get(item["id"], item["id"]),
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
    candidates = [(profile_gate.id, profile_gate)] if profile_gate else evidence.GATES.items()
    for gate_id, gate in candidates:
        selected = (True if custom else gate_id == "firmware-network" if record.network_suite
                    else gate_id != "firmware-network" and bool(ids.intersection(gate.scenarios)))
        if gate_id.startswith("firmware-") and selected:
            result = evidence.evaluate(gate_id, record)
            # The smallest run count among the record's scenarios the gate requires: named only when the gate passed.
            required_ids = ({item.id for item in record.network_suite.scenarios}
                            if gate_id == "firmware-network" and record.network_suite else set(gate.scenarios))
            required_runs = [item["runs"] for item in data["scenarios"] if item["id"] in required_ids]
            gates.append({"gate": gate_id, "claim": gate.claim, "passed": result.passed,
                          "blockers": result.blockers, "steered": result.steered,
                          **({"diagnostic_cases": result.diagnostic_cases} if result.diagnostic_cases else {}),
                          "reproducibility": gate.reproducibility,
                          "runs": min(required_runs) if result.passed and required_runs else None})
    result = {
        "sha256": sha, "method": data["method"],
        "subject": {key: data["subject"][key] for key in (
            "kind", "target", "firmware_sha256", "source_commit", "source_commit_verified",
            "controller_sources_sha256", "toolchain")},
        "emulator": {key: data["emulator"][key] for key in ("base_commit", "patch_series_sha256", "seed")},
        "models": data["models"], "scenarios": scenarios, "interventions": data["interventions"],
        "not_evidence_for": evidence.merged_exclusions(data["not_evidence_for"]),
        "created_at": data["created_at"],
        "gates": gates, "faults": faults,
    }
    if record.network_suite:
        result["network_suite"] = data["network_suite"]
    if custom:
        result["acceptance_profile"] = {"version": profile.version, "sha256": profile.sha256}
    return result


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
                records, others = [], []
                for entry in entries:
                    canonical = re.fullmatch(r"[0-9a-f]{64}\.json", entry.name) is not None
                    selected, limit = (records, 65) if canonical else (others, 9)
                    insort(selected, entry.name)
                    if len(selected) > limit:
                        selected.pop()
        except OSError:
            return [], [{"file": "firmware-evidence", "reason": "not a regular file"}]
        candidates = []
        for filename in records[:64] + others[:8]:
            try:
                key, sha, snapshot = _read_record(fd, filename)
                candidates.append((key, sha, snapshot, filename))
            except Exception as error:  # noqa: BLE001 - isolate untrusted files
                reason = str(error) if type(error) is ValueError and str(error) in (
                    "not a regular file", "too large", "invalid record", "name does not match content"
                ) else "invalid record"
                unreadable.append({"file": _safe_name(filename), "reason": reason})
        for names, limit in ((records, 64), (others, 8)):
            if len(names) > limit:
                unreadable.append({"file": _safe_name(names[limit]), "reason": "too many records"})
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
    candidates, unreadable = _scan_records(store, name)
    esp32 = esp32_with_pins(design, ())
    if not candidates and not unreadable and esp32 is None:
        return None
    physical = []
    seen_physical = set()
    measured = measurement_only_ids(design)
    items = design.get("evidence", [])
    for item in items if isinstance(items, list) else []:
        if (isinstance(item, dict) and isinstance(item.get("id"), str)
                and item["id"] in measured
                and item["id"] not in seen_physical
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
            seen_physical.add(item["id"])
            if len(seen_physical) == len(measured):
                break
    accepts = (esp32 is not None and is_classic_esp32_target(esp32["target"])
               and any(str(pin) in esp32["pins"] for pin in OUTPUT_PINS))
    view = {"revision": project["revision"], "current_firmware": None,
            "record_command": f'tracecad esp32 accept --project {project["name"]}' if accepts else None,
            "physical_items": physical, "records": [], "unreadable": []}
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
    store.inspect(name, revision)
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
