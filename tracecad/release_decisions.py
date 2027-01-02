"""Revision-local exceptions. The server derives every target from the release checks."""

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, TypeAdapter

from .firmware.inventory import inventory
from .firmware.qualification import (
    _unresolved_failures,
    circuit_digest,
    digest,
    evaluate,
    release_firmware_summary,
)
from .firmware.service import ledger_for
from .identity.context import current
from .identity.db import connect
from .jobs import JOB_ID, _firmware_binding, _lock, _write_job
from .sim import qualification


class _Author(BaseModel, extra="forbid"):
    kind: Literal["person", "agent"]
    client: str | None = None
    name: str | None = None


class _Decision(BaseModel, extra="forbid"):
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    revision: str = Field(pattern=r"^[0-9a-f]{32}$")
    item_id: str
    scope: str = Field(pattern=r"^[0-9a-f]{64}$")
    title: str
    detail: str
    kind: Literal["bypass", "risk", "false_positive", "override"]
    reason: str = Field(min_length=1, max_length=2000)
    author: _Author
    created: str
    job_id: str | None = None
    withdrawn: bool = False
    withdrawn_at: str | None = None
    withdrawn_by: _Author | None = None


_HISTORY = TypeAdapter(list[_Decision])


def _author(agent: bool) -> dict:
    principal = current()
    if principal is None:
        return {"kind": "agent" if agent else "person"}
    with connect(principal.db) as conn:
        user = conn.execute("SELECT display_name FROM users WHERE id = %s AND status = 'active'",
                            (principal.user_id,)).fetchone()
    if not user:
        raise PermissionError("Active account required")
    kind = "agent" if agent or principal.source != "web" else "person"
    return {"kind": kind, "name": user["display_name"], **({"client": principal.client} if principal.client else {})}


def _path(root: Path, revision: str) -> Path:
    if not isinstance(revision, str) or not JOB_ID.fullmatch(revision):
        raise ValueError("invalid revision")
    return root / f".decisions-{revision}.json"


def _load(root: Path, revision: str) -> list[dict]:
    path = _path(root, revision)
    if path.is_symlink():
        raise ValueError("invalid release decisions")
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return []
    rows = _HISTORY.validate_json(data, strict=True)
    if any(row.revision != revision or not row.reason.strip() or (
        row.job_id is not None and (row.kind != "bypass" or not JOB_ID.fullmatch(row.job_id))
    ) for row in rows):
        raise ValueError("invalid release decision history")
    return [row.model_dump(exclude_none=True) for row in rows]


def _firmware_items(firmware: dict) -> list[dict]:
    evaluation = firmware["evaluation"]
    summary = release_firmware_summary(evaluation)
    if not summary["valid"]:
        raise ValueError("Invalid firmware evaluation")
    items = {}
    for row in summary["failed_rows"]:
        ref, scenario, image = (row.get(field) for field in ("ref", "scenario", "image"))
        if not all(isinstance(value, str) and value.strip() for value in (ref, scenario, image)):
            raise ValueError("Incomplete failed firmware test")
        key = "firmware:" + digest({"ref": ref, "scenario": scenario, "image": image,
                                    "fingerprint": evaluation["fingerprint"]})
        items[key] = {"id": key, "kind": "firmware", "title": f"{ref} firmware: {scenario}",
                      "ref": ref, "scenario": scenario, "image": image,
                      "detail": f"{row.get('detail', 'Failed test')}. Image {image}."}
    return list(items.values())


def firmware_overridden(firmware: dict, decisions: dict) -> bool:
    if decisions.get("revision") != firmware.get("revision"):
        return False
    required = {item["id"] for item in _firmware_items(firmware)}
    covered = set()
    for item in decisions.get("items", []):
        record = item.get("decision")
        if (item.get("kind") == "firmware" and isinstance(record, dict)
                and record.get("kind") == "override" and record.get("item_id") == item["id"]
                and record.get("revision") == firmware["revision"] and not record.get("withdrawn")):
            covered.add(item["id"])
    return bool(required) and required == covered


def _snapshot(design: dict, revision: str, firmware: dict, history: list[dict], job_id: str | None = None) -> dict:
    items = [*_firmware_items(firmware), *(dict(item) for item in qualification.release_warnings(design))]
    # An already consumed bypass is effective only for its own package, including on download.
    active = {d["item_id"]: d for d in history if not d["withdrawn"] and
              (d["kind"] != "bypass" or d.get("job_id") == job_id)}
    for item in items:
        scope = digest({"revision": revision, "design": firmware["design_sha256"], "item": item})
        decision = active.get(item["id"])
        item["scope"] = scope
        item["decision"] = decision if decision and decision["scope"] == scope else None
    data = {"revision": revision, "items": items, "history": history}
    return {**data, "fingerprint": digest({**data, "firmware": firmware["evaluation"]["fingerprint"]})}


def view(root: Path, design: dict, revision: str, firmware: dict, *, job_id: str | None = None) -> dict:
    return _snapshot(design, revision, firmware, _load(root, revision), job_id)


def _firmware_rows(run):
    scenario = run.get("scenario") or {}
    if not isinstance(scenario, dict):
        return None
    end, observe = scenario.get("end_ns"), scenario.get("observe_from_ns", 0)
    expected, actual = scenario.get("checks") or [], run.get("checks") or []
    if (type(end) is not int or end <= 0 or type(observe) is not int or not 0 <= observe < end
            or not isinstance(expected, list) or not isinstance(actual, list) or not actual
            or len(expected) != len(actual)):
        return None
    rows = []
    for wanted, result in zip(expected, actual, strict=True):
        if not isinstance(wanted, dict) or not isinstance(result, dict):
            return None
        kind, status, detail = result.get("kind") or wanted.get("kind"), result.get("status"), result.get("detail")
        if kind not in ("pulse", "quiet", "level", "serial") or status not in ("pass", "fail", "unknown") \
                or not isinstance(detail, str):
            return None
        row = {"kind": kind, "status": status, "detail": detail, "observe_from_ns": observe,
               "gpio": None, "after_ns": None, "min_ns": None, "max_ns": None, "serial_match": None}
        if kind == "serial":
            row["observe_from_ns"] = 0
            mode, text = result.get("mode", wanted.get("mode")), result.get("text", wanted.get("text"))
            if mode is None:
                mode = next((key for key in ("contains", "excludes") if result.get(key) or wanted.get(key)), None)
                text = result.get(mode, wanted.get(mode)) if mode else None
            after = result.get("after_ns", wanted.get("after_ns"))
            if mode not in ("contains", "excludes") or not isinstance(text, str) or not text \
                    or (after is not None and (type(after) is not int or after < 0)):
                return None
            row.update(after_ns=after, serial_match={"mode": mode, "text": text})
        else:
            gpio = result.get("gpio", wanted.get("gpio"))
            minimum, maximum = wanted.get("min_ns"), wanted.get("max_ns")
            if type(gpio) is not int or any(value is not None and (type(value) is not int or value < 0)
                                            for value in (minimum, maximum)):
                return None
            row.update(gpio=gpio, min_ns=minimum, max_ns=maximum)
        rows.append(row)
    rows.sort(key=lambda row: {"fail": 0, "unknown": 1, "pass": 2}[row["status"]])
    return end, observe, rows


def _firmware_visuals(design: dict, firmware: dict, items: list[dict], ledger_snapshot: dict | None) -> dict[str, dict]:
    if (ledger_snapshot is not None
            and evaluate(design, firmware["revision"], ledger_snapshot)["fingerprint"]
            != (firmware.get("evaluation") or {}).get("fingerprint")):
        return {}
    source = ledger_snapshot if ledger_snapshot is not None else (firmware.get("snapshot") or {})
    assignments = source.get("assignments") or {}
    raw_history = source.get("history", source.get("runs", []))
    design_hash, circuit_hash = digest(design), circuit_digest(design)
    history = [run for run in raw_history if isinstance(run, dict) and run.get("kind") == "qualification"
               and (run.get("design_sha256") == design_hash or run.get("circuit_sha256") == circuit_hash)]
    failures = _unresolved_failures(history, assignments)
    targets = {mcu["ref"]: mcu["target"] for mcu in inventory(design)}
    visuals = {}
    for item in items:
        if item.get("kind") != "firmware":
            continue
        ref, image, scenario_id = item.get("ref"), item.get("image"), item.get("scenario")
        historical = [run for run in failures if run.get("ref") == ref and run.get("image") == image
                      and isinstance(run.get("scenario"), dict) and run["scenario"].get("id") == scenario_id]
        matches = historical
        if ref in targets and assignments.get(ref, {}).get("image", "") == image:
            matches = [run for run in historical if run.get("target") == targets[ref]] or historical
        if not matches:
            continue
        run = max(matches, key=lambda r: (r.get("finished_order") or r.get("started_order") or 0, r.get("seq", 0)))
        result = _firmware_rows(run)
        if result:
            end, observe, rows = result
            visual = {"type": "firmware_checks", "ref": item["ref"], "scenario": item["scenario"],
                      "end_ns": end, "observe_from_ns": observe, "checks": rows}
            target = run.get("target") or targets.get(ref, "")
            if isinstance(target, str) and target:
                visual["target"] = target
            visuals[item["id"]] = visual
    return visuals


def _with_visuals(snapshot: dict, design: dict, firmware: dict, ledger_snapshot: dict | None = None) -> dict:
    sim_visuals = qualification.release_warning_visuals(design)
    fw_visuals = _firmware_visuals(design, firmware, snapshot["items"], ledger_snapshot)
    active_ids = {item["id"] for item in snapshot["items"]}
    visuals = {key: value for key, value in {**sim_visuals, **fw_visuals}.items() if key in active_ids}
    return {**snapshot, "visuals": visuals}


def read(jobs, name: str, revision: str | None = None) -> dict:
    project = jobs.store.inspect(name, revision)
    revision = project["revision"]
    ledger_snapshot = ledger_for(jobs.store, name).snapshot(revision)
    firmware = _firmware_binding(project["design"], revision, ledger_snapshot)
    base = view(jobs._project_jobs(name), project["design"], revision, firmware)
    return _with_visuals(base, project["design"], firmware, ledger_snapshot)


def _change(jobs, name, expected, fingerprint, agent, edit):
    root = jobs._project_jobs(name)
    ledger = ledger_for(jobs.store, name)
    author = _author(agent)
    with (_lock(root / ".queue.lock"), jobs.store.firmware_write(name, expected, "write") as design,
          ledger.frozen(expected) as frozen):
        firmware = _firmware_binding(design, expected, frozen)
        state = view(root, design, expected, firmware)
        if fingerprint != state["fingerprint"]:
            raise RuntimeError("Release decisions changed. Refresh before deciding.")
        edit(state, author, datetime.now(UTC).isoformat())
        history = state["history"]
        _write_job(_path(root, expected), history)
        snapshot = _snapshot(design, expected, firmware, history)
        return _with_visuals(snapshot, design, firmware, ledger_snapshot=frozen)


def decide(jobs, name: str, expected: str, fingerprint: str, item_id: str, kind: str, reason: str, *, agent: bool) -> dict:
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000 or "\0" in reason:
        raise ValueError("Provide a reason of 1 to 2000 characters")

    def record(state, author, now):
        item = next((item for item in state["items"] if item["id"] == item_id), None)
        if not item or item["decision"]:
            raise ValueError("Choose an unresolved release exception")
        choices = ("override",) if item["kind"] == "firmware" else ("bypass", "risk", "false_positive")
        if kind not in choices:
            raise ValueError("This decision is not available for the selected check")
        decision = _Decision(id=uuid.uuid4().hex, revision=expected, item_id=item_id, scope=item["scope"],
                             title=item["title"], detail=item["detail"], kind=kind,
                             reason=reason.strip(), author=author, created=now)
        state["history"].append(decision.model_dump(exclude_none=True))

    return _change(jobs, name, expected, fingerprint, agent, record)


def withdraw(jobs, name: str, expected: str, fingerprint: str, withdraw: str, *, agent: bool) -> dict:
    def remove(state, author, now):
        record = next((row for row in state["history"] if row["id"] == withdraw), None)
        if not record or record["withdrawn"]:
            raise ValueError("No such active decision")
        record.update(withdrawn=True, withdrawn_at=now, withdrawn_by=author)

    return _change(jobs, name, expected, fingerprint, agent, remove)


def reserve(root: Path, design: dict, revision: str, firmware: dict, job_id: str) -> dict:
    """Claim outstanding one-build waivers under the same queue lock as job publication."""
    state = view(root, design, revision, firmware)
    pending = [item["decision"] for item in state["items"] if (item["decision"] or {}).get("kind") == "bypass"]
    if pending:
        for record in pending:
            record["job_id"] = job_id
        _write_job(_path(root, revision), state["history"])
        return _snapshot(design, revision, firmware, state["history"], job_id)
    return state


def pending_bypass(root: Path, revision: str) -> bool:
    return any(row["kind"] == "bypass" and not row.get("job_id") and not row["withdrawn"]
               for row in _load(root, revision))


def cancel_reservation(root: Path, revision: str, job_id: str) -> None:
    """Undo only a failed queue publication, never an actual failed build."""
    history = _load(root, revision)
    reserved = [record for record in history if record.get("job_id") == job_id]
    if reserved:
        for record in reserved:
            del record["job_id"]
        _write_job(_path(root, revision), history)
