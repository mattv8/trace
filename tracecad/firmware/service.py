"""Firmware Lab service helpers."""

import base64
import binascii
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
import threading
from collections.abc import Iterable
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from tracecad import lab_runs
from tracecad.esp32.flash import (
    BOOTLOADER_OFFSET,
    PARTITION_TABLE_LIMIT,
    PARTITIONS_OFFSET,
    assemble,
)
from tracecad.firmware import human_io, presence, runs
from tracecad.firmware.chips import chip_overview, with_statements
from tracecad.firmware.inventory import (
    EMULATOR_PARTS,
    SUPPORTED_TARGETS,
    chips_to_qualify,
    inventory,
    is_microcontroller,
    non_programmable,
    target_module,
)
from tracecad.firmware.ledger import (
    FIRST_LEDGER_BYTES,
    MAX_JSON_BYTES,
    MAX_SCENARIOS,
    MAX_SERIAL_BYTES,
    Ledger,
    Reader,
    interactive,
    stage_image_transfer,
)
from tracecad.firmware.live import LiveStore
from tracecad.firmware.live_view import LiveView
from tracecad.firmware.models import (
    LONGEST_NS,
    QUALIFICATION_NS,
    Scenario,
    check_evidence,
    validate_scenario,
)
from tracecad.firmware.qualification import (
    circuit_digest,
    digest,
    evaluate,
    record_exception,
)
from tracecad.firmware.refusals import Conflict, Refusal
from tracecad.identity.context import current
from tracecad.store import RevisionConflict

if TYPE_CHECKING:
    from tracecad.identity.upload_tickets import UploadPlan

TARGETS = SUPPORTED_TARGETS
MAX_FLASH_BYTES = max(part["flash_bytes"] for part in EMULATOR_PARTS.values())
MAX_UNSUPPORTED_FLASH_BYTES = 4 * 1024 * 1024
UPLOAD_SLOTS = threading.BoundedSemaphore(2)
MAX_IMAGES = 64
ASSIGNMENT_BYTES = 16 * 1024  # Room in the ledger for what one assignment adds.
START_NS = 10_000_000_000
UNAVAILABLE_MESSAGE = "Firmware runs are not available on this server."
_BUILD_ERRORS = {
    "No application partition": ("build-no-app-partition", "The partition table has no application partition."),
    "Invalid firmware magic": ("build-firmware-magic", "The application file is not an ESP32 application image."),
    **dict.fromkeys(
        ("partition table is too large", "Incomplete partition entry", "Invalid partition magic",
         "Partition outside flash", "Overlapping partitions", "Invalid partition name",
         "Partition overlaps partition table"),
        ("build-partition-table", "The partition table is not valid for this module's flash size."),
    ),
    **dict.fromkeys(
        ("Invalid image size", "input is too large"),
        ("build-too-large", "A file is larger than the space the partition table gives it."),
    ),
}


class FirmwareUnavailable(Exception):
    """No firmware worker is alive for this origin, so a new run would wait for ever."""

    def __init__(self):
        super().__init__(UNAVAILABLE_MESSAGE)


def ledger_for(store, name: str) -> Ledger:
    return Ledger(_ledger_root(store, name))


def _transfer_bytes(image_bytes: int, metadata_bytes: int) -> dict:
    return {"image_bytes": image_bytes, "metadata_bytes": metadata_bytes, "total_bytes": image_bytes + metadata_bytes}


def _unwrapped(store):
    """The store under a ScopedStore. Its reads take project locks, so a caller already holding one must use this."""
    from tracecad.identity.scoped_store import ScopedStore

    return store._store if isinstance(store, ScopedStore) else store


def recorded_qualification(store, name: str, design: dict, revision: str) -> dict:
    """The firmware qualification of a revision; a project that never used firmware gets no ledger."""
    is_recorded = (_ledger_root(store, name) / "ledger.sqlite3").exists()
    return evaluate(design, revision, ledger_for(store, name).snapshot(revision) if is_recorded else {})


def _ledger_root(store, name: str) -> Path:
    return store.evidence_dir(name).parent / "firmware-lab"


def assignment_digests(store, name: str, revision: str) -> dict[str, str]:
    return Ledger.read_assignments(_ledger_root(store, name), revision)


def read_image(root: Path, image: str) -> bytes:
    if not isinstance(image, str) or not re.fullmatch(r"[0-9a-f]{64}", image):
        raise ValueError("invalid image digest")
    path = root / "images" / image
    try:
        with path.open("rb") as source:
            data = source.read(MAX_FLASH_BYTES + 1)
    except OSError as error:
        raise ValueError("image unavailable") from error
    if len(data) > MAX_FLASH_BYTES or hashlib.sha256(data).hexdigest() != image:
        raise ValueError("invalid image content")
    return data


def _decode(value: str, maximum: int = MAX_FLASH_BYTES) -> bytes:
    if not isinstance(value, str) or len(value) > 4 * ((maximum + 2) // 3):
        raise Refusal("image-invalid", "invalid or oversized image")
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as error:
        raise Refusal("image-invalid", "invalid base64 image") from error
    if not data or len(data) > maximum:
        raise Refusal("image-invalid", "invalid or oversized image")
    return data


def _mcu(design: dict, ref: str) -> dict:
    rows = [row for row in inventory(design) if row["ref"] == ref]
    if len(rows) != 1:
        raise Refusal("no-mcu", "MCU not found or ambiguous")
    return rows[0]


def _validate_mcu_and_image(design: dict, ref: str, mcu: dict, size: int, *, reuse: bool = False) -> None:
    if mcu["issues"]:
        raise Refusal("mcu-issues", "MCU inventory has unresolved issues")
    if mcu["target"] not in TARGETS:
        component = next(item for item in design["components"] if item["ref"] == ref)
        if not isinstance(component.get("mcu"), dict) or component["mcu"].get("target") != mcu["target"]:
            raise Refusal("mcu-unsupported", "unsupported MCU must be explicitly declared")
    part = target_module(mcu["target"])
    if part and size != part["flash_bytes"]:
        message = ("invalid flash size" if reuse else
                   f"Flash image must be exactly {part['flash_bytes'] // (1024 * 1024)} MiB for {mcu['target']}")
        raise Refusal("flash-size", message)
    if not part and size > MAX_UNSUPPORTED_FLASH_BYTES:
        raise Refusal("image-invalid", "invalid or oversized image")


def _require_supported(mcu: dict) -> None:
    if mcu["target"] not in TARGETS or mcu["issues"]:
        code = "mcu-unsupported" if mcu["target"] not in TARGETS else "mcu-issues"
        raise Refusal(code, "unsupported or invalid MCU")


def _has_image(root: Path, digest: str, size: int) -> bool:
    try:
        stored = (root / "images" / digest).lstat()
        return stat.S_ISREG(stored.st_mode) and stored.st_size == size and len(read_image(root, digest)) == size
    except (OSError, ValueError):
        return False


def _find_reusable_owner_image(store, name: str, account, digest: str, size: int) -> Path | None:
    """An intact copy of this image in the project, or in another of its owner that the caller may run."""
    raw_store = _unwrapped(store)
    for project in (name, *account.runnable_projects()):
        with suppress(FileNotFoundError):
            root = _ledger_root(raw_store, project)
            if _has_image(root, digest, size):
                return root / "images" / digest
    return None


def _assembled_flash(parts: Iterable[bytes], size: int, scratch: Path) -> bytes:
    """The flash image of a bootloader, a partition table and a firmware file, in this order."""
    with tempfile.TemporaryDirectory(dir=scratch, prefix=".firmware-build-") as directory:
        root = Path(directory)
        paths = [root / str(index) for index in range(3)]
        hashes = []
        for path, data in zip(paths, parts, strict=True):
            path.write_bytes(data)
            hashes.append(hashlib.sha256(data).hexdigest())
        image = root / "flash"
        bootloader, partitions, firmware = hashes
        try:
            assemble(image, *paths, bootloader_sha256=bootloader, partitions_sha256=partitions,
                     firmware_sha256=firmware, size=size)
        except ValueError as error:
            code, message = _BUILD_ERRORS.get(
                str(error), ("build-failed", "The files could not be assembled into a flash image."),
            )
            raise Refusal(code, message) from error
        return image.read_bytes()


def _iso(value: float | None) -> str | None:
    return None if value is None else datetime.fromtimestamp(value, UTC).isoformat().replace("+00:00", "Z")


def _injectable(root: Path, run: dict, pins: dict) -> list[int]:
    scenario = run["scenario"]
    if "network" in scenario or "coupled" in scenario:
        return []
    owned = {pins[str(item["gpio"])] for item in scenario.get("inputs", [])}
    owned.update(pins[str(item["gpio"])] for item in scenario.get("analog") or [])
    owned.update(pins[str(item["gpio"])] for item in scenario.get("checks", []) if "gpio" in item)
    for link in scenario.get("feedback", []):
        owned.update((pins[str(link["input"])], pins[str(link["output"])]))
    latest = Reader(root).levels(run["id"])
    owned.update(pins[str(gpio)] for gpio, level in latest.items() if str(gpio) in pins and level != "Z")
    return sorted(int(gpio) for gpio, net in pins.items() if net not in owned)


def _validate_scenario(scenario: dict, mcu: dict) -> dict:
    if not isinstance(scenario, dict) or len(json.dumps(scenario, allow_nan=False).encode()) > MAX_JSON_BYTES:
        raise ValueError("invalid or oversized scenario")
    model = Scenario.model_validate(scenario)
    validate_scenario(model, mcu)
    return model.model_dump(mode="json", exclude_none=True)


def _signal_mismatch(scenario: dict, source: dict, destination: dict) -> str | None:
    pins = set(scenario.get("pulls", {}))
    for group in ("inputs", "analog", "checks"):
        pins.update(str(item["gpio"]) for item in scenario.get(group) or [] if "gpio" in item)
    for item in scenario.get("feedback", []):
        pins.update((str(item["input"]), str(item["output"])))
    for pin in sorted(pins):
        old = source["pins"].get(pin, "")
        new = destination["pins"].get(pin, "")
        if old != new:
            return f"GPIO{pin}: source net {old!r}, destination net {new!r}"
    return None


def _visible_upload(upload: dict, readable: dict | None) -> dict:
    """Hide the source of an upload the reader cannot see. `readable` maps the source IDs it can read to their slugs."""
    source_id = upload.pop("source_project_id", None)
    if source_id is None or readable is None:
        return upload
    if source_id in readable:
        upload["source_project"] = readable[source_id]
        return upload
    for key in ("source_project", "source_revision", "source_ref", "from_revision"):
        upload.pop(key, None)
    upload["source_redacted"] = True
    return upload


class Lab:
    """The firmware runs of a store. `source` says whose hands these are: the page, an agent or the command line."""

    def __init__(self, store, origin: str, source: str = "page"):
        if origin not in ("hosted", "local"):
            raise ValueError("invalid origin")
        self.store = store
        self.origin = origin
        self.source = source
        self._watch_pins = {}
        self._watch_lock = threading.Lock()

    def available(self) -> bool:
        return self.origin == "local" or presence.available(self.store.root, self.origin)

    def _open_ledger(self, root: Path) -> Ledger:
        try:
            return Ledger(root)
        except (sqlite3.Error, OSError) as error:
            if self.origin == "hosted" and current() is not None:
                raise Conflict("storage-unavailable", "firmware storage unavailable") from error
            raise

    @contextmanager
    def _admit(self, name: str, expected: str, capability: str):
        """Hold the project head and the owner's budget for one write, without opening its ledger."""
        from tracecad.identity.accounting import _FirmwareAccount, firmware_admission

        if self.origin == "local":
            with self.store.firmware_write(name, expected, capability) as design:
                yield {"revision": expected, "design": design, "account": _FirmwareAccount()}
            return
        with firmware_admission(self.store, name, expected, capability) as (design, account):
            yield {"revision": expected, "design": design, "account": account}

    @contextmanager
    def _write(self, name: str, expected: str, capability: str):
        with self._admit(name, expected, capability) as project:
            yield project, self._open_ledger(_ledger_root(self.store, name))

    def capabilities(self, name: str, revision: str | None = None) -> dict:
        from tracecad.identity.scoped_store import ScopedStore

        project = self.store.inspect(name, revision)
        ledger = ledger_for(self.store, name)
        snapshot = ledger.snapshot(project["revision"])
        rows = chips_to_qualify(project["design"])
        components = {component["ref"]: component for component in project["design"].get("components", [])}
        runs = ledger.recent(project["revision"])
        uploads = ledger.uploads_of(project["revision"])
        readable = None
        principal = current()
        source_ids = {upload["source_project_id"] for upload in uploads.values() if upload.get("source_project_id")}
        if source_ids and principal is not None and isinstance(self.store, ScopedStore):
            from tracecad.identity.db import connect
            from tracecad.identity.policy import effective_role

            with connect(principal.db) as conn:
                sources = conn.execute(
                    """SELECT p.id, p.slug, p.owner_id, p.general_access, owner.status AS owner_status,
                              m.role AS direct_role FROM projects p JOIN users owner ON owner.id = p.owner_id
                       LEFT JOIN project_members m ON m.project_id = p.id AND m.user_id = %s
                       WHERE p.id = ANY(%s) AND p.state = 'active'""",
                    (principal.user_id, list(source_ids)),
                ).fetchall()
            readable = {row["id"]: row["slug"] for row in sources if effective_role(
                row["owner_id"], principal.user_id, row["direct_role"], row["general_access"],
                owner_active=row["owner_status"] == "active")}
        times = ledger.run_times([run["id"] for run in runs])
        return {"revision": project["revision"], "origin": self.origin, "available": self.available(),
                "mcus": rows, "targets": list(TARGETS),
                "flash": {target: target_module(target)["flash_bytes"] for target in TARGETS},
                "non_programmable": non_programmable(project["design"]),
                "runs": runs, "assignments": snapshot["assignments"], "scenarios": snapshot["scenarios"],
                "devices": [row["ref"] for row in rows if is_microcontroller(components[row["ref"]])],
                "uploads": {ref: _visible_upload({**upload, "uploaded": _iso(upload["uploaded"])}, readable)
                            for ref, upload in uploads.items()
                            if snapshot["assignments"].get(ref, {}).get("image") == upload["image"]},
                "times": {run_id: {key: _iso(value) for key, value in values.items()}
                          for run_id, values in times.items()},
                "endings": ledger.endings([run["id"] for run in runs]),
                "limits": {"start_ns": START_NS, "longest_ns": LONGEST_NS, "qualification_ns": QUALIFICATION_NS,
                           "live_seconds": lab_runs.limit(self.store, name), "serial_bytes": MAX_SERIAL_BYTES},
                "human_io": human_io.parts(project["design"], rows)}

    def chips(self, name: str, revision: str | None = None) -> dict:
        project = self.store.inspect(name, revision)
        return {"revision": project["revision"], **chip_overview(project["design"])}

    def declare(self, name: str, expected: str, statements: dict) -> dict:
        project = self.store.inspect(name)
        if project["revision"] != expected:
            raise RevisionConflict("revision conflict")
        saved = self.store.save(with_statements(project["design"], statements), expected)
        return {"revision": saved["revision"], "findings": saved["findings"]}

    def _assign(self, ledger: Ledger, project: dict, ref: str, data: bytes, *,
                from_revision: str | None = None, scenarios: list[dict] | None = None) -> dict:
        mcu = _mcu(project["design"], ref)
        _validate_mcu_and_image(project["design"], ref, mcu, len(data))
        image = hashlib.sha256(data).hexdigest()
        directory = ledger.root / "images"
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / image
        if destination.exists():
            read_image(ledger.root, image)
        else:
            project["account"].admit_bytes(ledger, len(data))
            if sum(1 for _ in directory.iterdir()) >= MAX_IMAGES:
                raise Refusal("archive-full", "image archive capacity reached")
            with tempfile.NamedTemporaryFile(dir=directory) as temp:
                temp.write(data)
                temp.flush()
                Path(temp.name).chmod(0o444)
                Path(temp.name).replace(destination)
        if scenarios is None:
            ledger.assign(project["revision"], ref, mcu["target"], image, from_revision=from_revision)
        else:
            ledger.adopt(project["revision"], ref, mcu["target"], image, scenarios, from_revision=from_revision)
        return {"image": image, "target": mcu["target"], "ref": ref, "revision": project["revision"]}

    def register(self, name: str, expected: str, ref: str, flash_b64: str) -> dict:
        with self._write(name, expected, "write") as (project, ledger):
            return self._assign(ledger, project, ref, _decode(flash_b64))

    def build(self, name: str, expected: str, ref: str, bootloader_b64: str,
              partitions_b64: str, firmware_b64: str) -> dict:
        with self._write(name, expected, "write") as (project, ledger):
            mcu = _mcu(project["design"], ref)
            _require_supported(mcu)
            parts = (_decode(value, limit) for value, limit in (
                (bootloader_b64, PARTITIONS_OFFSET - BOOTLOADER_OFFSET),
                (partitions_b64, PARTITION_TABLE_LIMIT),
                (firmware_b64, MAX_FLASH_BYTES),
            ))
            flash = _assembled_flash(parts, target_module(mcu["target"])["flash_bytes"], ledger.root)
            return self._assign(ledger, project, ref, flash)

    def upload_prepare(self, name: str, expected: str, ref: str, *,
                       flash_bytes: int | None = None, flash_sha256: str | None = None,
                       bootloader_bytes: int | None = None, bootloader_sha256: str | None = None,
                       partitions_bytes: int | None = None, partitions_sha256: str | None = None,
                       firmware_bytes: int | None = None, firmware_sha256: str | None = None,
                       base_url: str = "") -> dict:
        """Check an upload before any byte is sent and issue the ticket for it. Nothing is stored or reserved."""
        from tracecad.firmware import uploads
        from tracecad.identity import upload_tickets
        from tracecad.identity.accounting import firmware_estimate

        mode, parts = uploads.planned_parts({
            "flash": (flash_bytes, flash_sha256), "bootloader": (bootloader_bytes, bootloader_sha256),
            "partitions": (partitions_bytes, partitions_sha256), "firmware": (firmware_bytes, firmware_sha256),
        }, MAX_FLASH_BYTES)
        with firmware_estimate(self.store, name, expected) as (design, account):
            mcu = _mcu(design, ref)
            if mode == uploads.BUILD:
                _require_supported(mcu)
                size, is_stored = target_module(mcu["target"])["flash_bytes"], False
            else:
                _validate_mcu_and_image(design, ref, mcu, flash_bytes)
                size = flash_bytes
                is_stored = _find_reusable_owner_image(self.store, name, account, flash_sha256, size) is not None
            root = _ledger_root(_unwrapped(self.store), name)
            images = root / "images"
            is_kept_here = mode == uploads.RAW and (images / flash_sha256).is_file()
            if (mode == uploads.RAW and not is_kept_here and images.is_dir()
                    and sum(1 for _ in images.iterdir()) >= MAX_IMAGES):
                raise Refusal("archive-full", "image archive capacity reached")
            metadata_bytes = ASSIGNMENT_BYTES
            if not (root / "ledger.sqlite3").is_file():
                metadata_bytes += FIRST_LEDGER_BYTES
            try:
                account.estimate_bytes(metadata_bytes, 0 if is_stored else size)
            except Conflict as error:
                if error.code == "storage-full":
                    error.additional_bytes = _transfer_bytes(error.image_bytes, metadata_bytes)
                raise
        member = current()
        prepared, ticket = upload_tickets.issue(upload_tickets.UploadPlan(
            project=name, user_id=member.user_id if member else upload_tickets.LOCAL_USER,
            expected=expected, ref=ref, mode=mode, flash_bytes=size, parts=parts,
        ))
        return {**uploads.instructions(prepared, ticket, base_url), "target": mcu["target"], "deduplicated": is_stored}

    def upload_complete(self, plan: "UploadPlan", body: bytes | bytearray) -> dict:
        """Assign the uploaded firmware. Its bytes are checked and assembled before any lock is taken."""
        from tracecad.firmware import uploads

        files = uploads.checked_parts(plan, body)
        flash = _assembled_flash(files, plan.flash_bytes, self.store.root) if plan.mode == uploads.BUILD else files[0]
        with self._write(plan.project, plan.expected, "write") as (project, ledger):
            self._link_owner_image(ledger, project, plan.project, flash)
            return self._assign(ledger, project, plan.ref, flash)

    def _link_owner_image(self, ledger: Ledger, project: dict, name: str, data: bytes) -> None:
        """Share an image the owner already stores in another project. Without one, `_assign` stores the data."""
        digest = hashlib.sha256(data).hexdigest()
        destination = ledger.root / "images" / digest
        if destination.exists():
            return
        source = _find_reusable_owner_image(self.store, name, project["account"], digest, len(data))
        if source is None:
            return
        try:
            staged, linked, _, inode = stage_image_transfer(ledger.root, source, digest, len(data))
        except (OSError, ValueError):  # The source has just gone or changed.
            return
        try:
            project["account"].admit_bytes(ledger, 0, image=(inode if linked else None, len(data), linked))
            destination.parent.mkdir(parents=True, exist_ok=True)
            if sum(1 for _ in destination.parent.iterdir()) >= MAX_IMAGES:
                raise Refusal("archive-full", "image archive capacity reached")
            os.replace(staged, destination)
        finally:
            staged.unlink(missing_ok=True)

    def scenario(self, name: str, expected: str, ref: str, scenario: dict) -> dict:
        with self._write(name, expected, "write") as (project, ledger):
            mcu = _mcu(project["design"], ref)
            if mcu["issues"] or mcu["target"] not in TARGETS:
                raise ValueError("unsupported or invalid MCU")
            data = _validate_scenario(scenario, mcu)
            project["account"].admit_bytes(ledger, len(json.dumps(data, allow_nan=False).encode()) + 16 * 1024)
            value = ledger.save_scenario(expected, ref, data)
            return {"digest": value, "scenario": data}

    def history(self, name: str, revision: str | None = None) -> dict:
        project = self.store.inspect(name, revision)
        revision = project["revision"]
        ledger = ledger_for(self.store, name)
        older = ledger.older(revision)
        times = ledger.run_times([run["id"] for run in older])
        reusable = {}
        if revision == project["history"][0]:
            assignments = ledger.assignments()
            by_revision = {}
            metadata = {}
            for assignment in assignments:
                by_revision.setdefault(assignment["revision"], {})[assignment["ref"]] = assignment
            for row in inventory(project["design"]):
                ref = row["ref"]
                if row["target"] not in TARGETS or row["issues"] or ref in by_revision.get(revision, {}):
                    continue
                for previous in project["history"][1:]:
                    assignment = by_revision.get(previous, {}).get(ref)
                    if assignment is None:
                        continue
                    if (assignment["target"] == row["target"]
                            and (ledger.root / "images" / assignment["image"]).is_file()):
                        if previous not in metadata:
                            metadata[previous] = (ledger.uploads_of(previous), ledger.scenario_ids(previous))
                        uploads, scenario_ids = metadata[previous]
                        upload = uploads.get(ref)
                        reusable[ref] = {"revision": previous, "image": assignment["image"],
                                         "uploaded": _iso(upload["uploaded"]) if upload else None,
                                         "scenarios": scenario_ids.get(ref, [])}
                    break
        return {"revision": revision, "older": older,
                "times": {run_id: {key: _iso(value) for key, value in values.items()}
                          for run_id, values in times.items()},
                "endings": ledger.endings([run["id"] for run in older]), "reusable": reusable}

    def reuse(self, name: str, expected: str, ref: str, from_revision: str, *,
              from_project: str | None = None, from_ref: str | None = None, image: str | None = None) -> dict:
        source_ref = from_ref or ref
        if from_project and from_project != name:
            with self._admit(name, expected, "write") as project:
                return self._reuse_project(project, name, ref, from_project, source_ref, from_revision, image)
        with self._write(name, expected, "write") as (project, ledger):
            mcu = _mcu(project["design"], ref)
            current = ledger.snapshot(expected)
            if ref in current["assignments"]:
                raise Refusal("already-assigned", "firmware is already assigned")
            previous = ledger.snapshot(from_revision)
            assignment = previous["assignments"].get(source_ref)
            if assignment is None:
                raise Refusal("nothing-to-reuse", "no firmware to reuse")
            if image is not None and (not re.fullmatch(r"[0-9a-f]{64}", image) or image != assignment["image"]):
                raise Refusal("image-mismatch", "firmware image does not match")
            if assignment["target"] != mcu["target"]:
                raise Refusal("target-changed", "module changed")
            try:
                image_data = read_image(ledger.root, assignment["image"])
            except ValueError as error:
                raise Refusal("image-gone", "firmware image is no longer stored") from error
            _validate_mcu_and_image(project["design"], ref, mcu, len(image_data), reuse=True)
            existing = current["scenarios"].get(ref, {})
            source_mcu = _mcu(_unwrapped(self.store).inspect(name, from_revision)["design"], source_ref) if source_ref != ref else None
            copied, skipped = [], []
            for scenario_id, entry in sorted(previous["scenarios"].get(source_ref, {}).items()):
                data = entry["scenario"]
                if scenario_id in existing:
                    skipped.append({"id": scenario_id, "code": "exists"})
                    continue
                try:
                    data = _validate_scenario(data, mcu)
                except (ValueError, TypeError):
                    skipped.append({"id": scenario_id, "code": "invalid"})
                    continue
                mismatch = _signal_mismatch(data, source_mcu, mcu) if source_mcu else None
                if mismatch:
                    skipped.append({"id": scenario_id, "code": "signal_mismatch", "detail": mismatch})
                    continue
                if len(existing) + len(copied) >= MAX_SCENARIOS:
                    skipped.append({"id": scenario_id, "code": "full"})
                    continue
                copied.append((scenario_id, data))
            if copied:
                size = sum(len(json.dumps(data, allow_nan=False).encode()) + 16 * 1024 for _, data in copied)
                project["account"].admit_bytes(ledger, size)
            result = self._assign(ledger, project, ref, image_data, from_revision=from_revision,
                                  scenarios=[data for _, data in copied])
            return {**result, "scenarios": [scenario_id for scenario_id, _ in copied], "skipped": skipped}

    def _reuse_project(self, project, name, ref, source_project, source_ref, from_revision, asserted_image):
        """Copy firmware from another project. The destination is only read until every source check has passed."""
        from tracecad.identity.policy import project_access

        account = project["account"]
        mcu = _mcu(project["design"], ref)
        destination_root = _ledger_root(self.store, name)
        destination_snapshot = Reader(destination_root).snapshot(project["revision"])
        if ref in destination_snapshot["assignments"]:
            raise Refusal("already-assigned", "firmware is already assigned")
        raw_store = _unwrapped(self.store)
        source_id = source_project
        try:
            if account.conn is not None:
                row = account.conn.execute(
                    "SELECT id, archived_at FROM projects WHERE slug = %s AND owner_id = %s FOR UPDATE",
                    (source_project, account.owner_id),
                ).fetchone()
                if not row or row["archived_at"] is not None:
                    raise FileNotFoundError
                source_id, _ = project_access(account.conn, source_project, account.principal.user_id, "run")
                if source_id != row["id"]:
                    raise FileNotFoundError
            source_design = raw_store.inspect(source_project, from_revision)["design"]
            source_root = raw_store.evidence_dir(source_project).parent / "firmware-lab"
            previous = Reader(source_root).snapshot(from_revision)
        except (FileNotFoundError, PermissionError) as error:
            raise Refusal("source-unavailable", "source project not found or inaccessible") from error

        if mcu["issues"] or mcu["target"] not in TARGETS:
            raise Refusal("mcu-unsupported" if mcu["target"] not in TARGETS else "mcu-issues",
                          "unsupported or invalid MCU")
        assignment = previous["assignments"].get(source_ref)
        if assignment is None:
            raise Refusal("nothing-to-reuse", "no firmware to reuse")
        digest = assignment["image"]
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise Refusal("image-gone", "firmware image is no longer stored or invalid")
        if asserted_image is not None and (
            not re.fullmatch(r"[0-9a-f]{64}", asserted_image) or asserted_image != digest
        ):
            raise Refusal("image-mismatch", "firmware image does not match")
        if assignment["target"] != mcu["target"]:
            raise Refusal("target-changed", "module changed")
        flash_bytes = target_module(mcu["target"])["flash_bytes"]
        source_path = source_root / "images" / digest
        try:
            source_stat = source_path.lstat()
            if not stat.S_ISREG(source_stat.st_mode) or len(read_image(source_root, digest)) != flash_bytes:
                raise ValueError("invalid source image")
        except (OSError, ValueError) as error:
            raise Refusal("image-gone", "firmware image is no longer stored or invalid") from error
        images = destination_root / "images"
        destination = images / digest
        exists = destination.exists() or destination.is_symlink()
        if exists:
            try:
                if not stat.S_ISREG(destination.lstat().st_mode) or len(read_image(destination_root, digest)) != flash_bytes:
                    raise ValueError("invalid destination image")
            except (OSError, ValueError) as error:
                raise Refusal("image-gone", "firmware image is no longer stored or invalid") from error
        elif images.exists() and sum(1 for _ in images.iterdir()) >= MAX_IMAGES:
            raise Refusal("archive-full", "image archive capacity reached")
        source_mcu = _mcu(source_design, source_ref)
        existing = destination_snapshot["scenarios"].get(ref, {})
        copied, skipped = [], []
        for scenario_id, entry in sorted(previous["scenarios"].get(source_ref, {}).items()):
            if scenario_id in existing:
                skipped.append({"id": scenario_id, "code": "exists"})
                continue
            try:
                data = _validate_scenario(entry["scenario"], mcu)
            except (ValueError, TypeError):
                skipped.append({"id": scenario_id, "code": "invalid"})
                continue
            if len(existing) + len(copied) >= MAX_SCENARIOS:
                skipped.append({"id": scenario_id, "code": "full"})
                continue
            mismatch = _signal_mismatch(data, source_mcu, mcu)
            if mismatch:
                skipped.append({"id": scenario_id, "code": "signal_mismatch", "detail": mismatch})
                continue
            copied.append(data)
        metadata_bytes = 16 * 1024 + sum(len(json.dumps(data, allow_nan=False).encode()) + 16 * 1024
                                          for data in copied)
        if not (destination_root / "ledger.sqlite3").is_file():
            metadata_bytes += FIRST_LEDGER_BYTES  # The ledger this transfer creates is not written until it is admitted.
        # Nothing is written under the destination's firmware-lab until the budget has admitted the copy.
        with tempfile.TemporaryDirectory(prefix=".firmware-stage-", dir=destination_root.parent) as scratch:
            created = False
            staged_root = destination_root if exists else Path(scratch)
            staged, linked, already_present, source_key = stage_image_transfer(staged_root, source_path, digest, flash_bytes)
            # Only a hard link shares bytes the owner may already retain; a copy is new storage.
            image = None if already_present else (source_key if linked else None, flash_bytes, linked)
            try:
                image_bytes = account.admit_bytes(None, metadata_bytes, preserve_source=True, image=image)
            except Conflict as error:
                if error.code == "storage-full":
                    error.additional_bytes = _transfer_bytes(error.image_bytes, metadata_bytes)
                raise
            additional = _transfer_bytes(image_bytes, metadata_bytes)
            try:
                if staged is not None:
                    images.mkdir(mode=0o700, parents=True, exist_ok=True)
                    os.replace(staged, destination)
                    created = True
                ledger = self._open_ledger(destination_root)
                provenance = {"source_project_id": source_id, "source_project": source_project,
                              "source_revision": from_revision, "source_ref": source_ref}
                ledger.adopt(project["revision"], ref, mcu["target"], digest, copied,
                             from_revision=from_revision, provenance=provenance)
                account.mark_committed(f"reuse:{account.project_name}:{project['revision']}:{ref}:{digest[:12]}")
            except BaseException:
                if created:
                    destination.unlink(missing_ok=True)
                raise
        return {"revision": project["revision"], "ref": ref, "target": mcu["target"], "image": digest,
                "from_project": source_project, "from_revision": from_revision, "from_ref": source_ref,
                "copied": [scenario["id"] for scenario in copied], "skipped": skipped,
                "additional_bytes": additional}

    def _work(self, name: str) -> dict:
        """What the ledger keeps beside a run of a user: whose it is, and how long it may work."""
        member = current()
        return {"member": member and member.user_id, "source": self.source, "max_seconds": lab_runs.limit(self.store, name)}

    def _give_newest_limit(self, name: str, ledger: Ledger, run_id: str) -> None:
        """A limit that was raised between the look at it and the start of the run counts for this run too."""
        ledger.raise_open(lab_runs.limit(self.store, name), run_id)

    def start(self, name: str, expected: str, ref: str, end_ns: int = START_NS) -> dict:
        return self._session(name, expected, ref, "start",
                             lambda _design, _mcu: Scenario(id="power-on", end_ns=end_ns).model_dump(
                                 mode="json", exclude_none=True))

    def live(self, name: str, expected: str, ref: str) -> dict:
        def scenario_for(design, _mcu):
            pulls = {str(row["gpio"]): row["released"] for row in human_io.parts(design, inventory(design))
                     if row["kind"] == "button" and row["traced"] and row["mcu"] == ref}
            return Scenario(id="live", end_ns=LONGEST_NS, pulls=pulls).model_dump(mode="json", exclude_none=True)

        return self._session(name, expected, ref, "live", scenario_for)

    def _session(self, name: str, expected: str, ref: str, kind: str, scenario_for) -> dict:
        if not self.available():
            raise FirmwareUnavailable()
        with self._write(name, expected, "run") as (project, ledger):
            design = project["design"]
            mcu = _mcu(design, ref)
            if mcu["issues"] or mcu["target"] not in TARGETS:
                code = "mcu-unsupported" if mcu["target"] not in TARGETS else "mcu-issues"
                raise Refusal(code, "unsupported or invalid MCU")
            assignment = ledger.snapshot(expected)["assignments"].get(ref)
            if not assignment or assignment["target"] != mcu["target"]:
                raise Refusal("no-firmware", "assignment missing")
            if len(read_image(ledger.root, assignment["image"])) != target_module(mcu["target"])["flash_bytes"]:
                raise Refusal("flash-size", "invalid ESP32 flash")
            if kind == "live" and ledger.active("live"):
                raise Conflict("already-on", "a device is already on")
            scenario = (scenario_for(design, mcu, assignment["image"]) if kind == "experiment"
                        else scenario_for(design, mcu))
            account = project["account"]
            account.admit_run(ledger)
            with account.publishing(ledger):
                run_id = account.prepare_run(kind)
                live_store = LiveStore(ledger.root) if kind == "live" else None
                try:
                    if live_store is not None:
                        live_store.create(run_id)
                    run = ledger.enqueue_session(expected, digest(design), ref, scenario, kind, self.origin,
                                                 circuit_sha256=circuit_digest(design), run_id=run_id,
                                                 work=self._work(name))
                except BaseException:
                    if live_store is not None:
                        with suppress(BaseException):
                            live_store.discard(run_id)
                    raise
                account.enqueued()
                self._give_newest_limit(name, ledger, run["id"])
                if live_store is not None:
                    live_store.prune_best_effort()
            return run

    def stop(self, name: str, run_id: str) -> dict:
        from tracecad.identity.policy import authorize

        if (member := current()) is not None:
            authorize(name, "run")
        by = member.user_id if member else lab_runs.NOBODY
        return {"stopping": ledger_for(self.store, name).ask_to_stop(run_id, by)}

    def watch(self, name: str, run_id: str) -> LiveView:
        from tracecad.identity.policy import authorize

        root = self.store.evidence_dir(name).parent / "firmware-lab"
        may_run = True
        if current() is not None:
            try:
                authorize(name, "run")
            except PermissionError:
                may_run = False
        run = Reader(root).run(run_id)
        if run["kind"] != "live":
            raise Refusal("not-live", "run is not a live session")
        live_store = LiveStore.existing(root)
        if may_run and run["status"] in ("queued", "running") and live_store:
            live_store.seen(run_id)
        key = (run["revision"], run["ref"])
        with self._watch_lock:
            if key not in self._watch_pins:
                design = self.store.inspect(name, run["revision"])["design"]
                if len(self._watch_pins) >= 128:
                    self._watch_pins.pop(next(iter(self._watch_pins)))
                self._watch_pins[key] = _mcu(design, run["ref"])["pins"]
            pins = self._watch_pins[key]
        return LiveView(root, run_id, may_run, pins)

    def run(self, name: str, expected: str, ref: str, scenario_id: str,
            kind: str = "qualification", source_run: str | None = None) -> dict:
        if not self.available():
            raise FirmwareUnavailable()
        with self._write(name, expected, "run") as (project, ledger):
            mcu = _mcu(project["design"], ref)
            if mcu["issues"] or mcu["target"] not in TARGETS:
                code = "mcu-unsupported" if mcu["target"] not in TARGETS else "mcu-issues"
                raise Refusal(code, "unsupported or invalid MCU")
            if kind not in ("qualification", "experiment") or (source_run is not None and kind != "experiment"):
                raise ValueError("a source run requires an experiment")
            design_hash = digest(project["design"])
            if source_run is not None:
                source = ledger.get(source_run)
                if (source["revision"], source["design_sha256"], source["ref"], source["target"],
                    source["scenario"]["id"]) != (expected, design_hash, ref, mcu["target"], scenario_id):
                    raise ValueError("source run configuration mismatch")
                scenario = source["scenario"]
                image = source["image"]
            else:
                snapshot = ledger.snapshot(expected)
                assignment = snapshot["assignments"].get(ref)
                entry = snapshot["scenarios"].get(ref, {}).get(scenario_id)
                if not assignment or assignment["target"] != mcu["target"] or not entry:
                    code = "no-firmware" if not assignment or assignment["target"] != mcu["target"] else "no-scenario"
                    raise Refusal(code, "assignment or scenario missing")
                image, scenario = assignment["image"], entry["scenario"]
            model = Scenario.model_validate(scenario)
            validate_scenario(model, mcu)
            if kind == "qualification":
                check_evidence(model)
            if len(read_image(ledger.root, image)) != target_module(mcu["target"])["flash_bytes"]:
                raise Refusal("flash-size", "invalid ESP32 flash")
            project["account"].admit_run(ledger, source_run)
            with project["account"].publishing(ledger):
                run_id = project["account"].prepare_run(kind)
                run = ledger.enqueue(expected, design_hash, ref, scenario_id, kind, self.origin,
                                     source_run=source_run, circuit_sha256=circuit_digest(project["design"]),
                                     run_id=run_id,
                                     work={**self._work(name), **({"max_seconds": None} if kind == "qualification" else {})})
                project["account"].enqueued()
                self._give_newest_limit(name, ledger, run["id"])
            if interactive(kind):
                run["injectable"] = _injectable(ledger.root, run, mcu["pins"])
            return run

    def status(self, name: str, run_id: str) -> dict:
        from tracecad.lab_runs import answers

        ledger = ledger_for(self.store, name)
        run = ledger.get(run_id)
        if interactive(run["kind"]):
            project = self.store.inspect(name, run["revision"])
            mcu = _mcu(project["design"], run["ref"])
            if (digest(project["design"]) != run["design_sha256"]
                    or mcu["issues"] or mcu["target"] != run["target"]):
                raise ValueError("run configuration mismatch")
            run["injectable"] = _injectable(ledger.root, run, mcu["pins"])
        row = runs.found(self.store, name, runs.PREFIX + run_id)
        return {**run, "work": answers.described(row) if row["firmware"]["work"] else None}

    def is_open(self, name: str, run_id: str) -> bool:
        return ledger_for(self.store, name).get(run_id)["status"] in runs.PENDING

    def trace(self, name: str, run_id: str, after: int = 0, limit: int = 512, from_ns: int | None = None) -> dict:
        ledger = ledger_for(self.store, name)
        return ledger.trace(run_id, after, limit) if from_ns is None else ledger.seek(run_id, from_ns, limit)

    def marks(self, name: str, run_id: str, from_ns: int = 0, to_ns: int = LONGEST_NS) -> dict:
        return ledger_for(self.store, name).marks(run_id, from_ns, to_ns)

    def serial(self, name: str, run_id: str, after: int | None = None, limit: int = MAX_SERIAL_BYTES) -> dict:
        from tracecad.identity.policy import authorize

        if current() is not None:
            authorize(name, "run")
        return ledger_for(self.store, name).serial(run_id, after, limit)

    def results(self, name: str, run_id: str) -> dict:
        return self.status(name, run_id)

    def inject(self, name: str, expected: str, run_id: str, gpio: int, level: int) -> dict:
        with self._write(name, expected, "run") as (project, ledger):
            run = ledger.get(run_id)
            mcu = _mcu(project["design"], run["ref"])
            if (run["revision"] != expected or run["design_sha256"] != digest(project["design"])
                    or mcu["issues"] or mcu["target"] != run["target"]
                    or not interactive(run["kind"]) or type(gpio) is not int):
                raise ValueError("run or GPIO configuration mismatch")
            if gpio not in _injectable(ledger.root, run, mcu["pins"]):
                raise Refusal("not-injectable", "GPIO cannot be driven now")
            ledger.inject(run_id, gpio, level)
            return {"queued": True}

    def qualification(self, name: str, revision: str | None = None) -> dict:
        project = self.store.inspect(name, revision)
        return evaluate(project["design"], project["revision"],
                        ledger_for(self.store, name).snapshot(project["revision"]))

    def exception(self, name: str, expected: str, ref: str, scenario: str, kind: str,
                  reason: str, fingerprint: str, actor: str) -> dict:
        with self._write(name, expected, "share") as (project, ledger):
            if (not isinstance(reason, str) or len(reason) > 4096
                    or not isinstance(actor, str) or len(actor) > 256):
                raise ValueError("invalid exception identity or reason")
            return record_exception(ledger, project["design"], expected,
                                    ref, scenario, kind, reason, actor, fingerprint)
