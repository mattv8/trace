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
import time
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote

from tracecad import lab_runs
from tracecad.esp32.flash import (
    ESP32C6_PROFILE,
    PARTITION_TABLE_LIMIT,
    PARTITIONS_OFFSET,
    assemble,
    bootloader_limit,
    bootloader_offset,
    validate_image,
)
from tracecad.firmware import human_io, presence, runs
from tracecad.firmware.arm_image import validate_arm_image
from tracecad.firmware.chips import chip_overview, with_statements
from tracecad.firmware.inventory import (
    EMULATOR_PARTS,
    SUPPORTED_TARGETS,
    chips_to_qualify,
    inventory,
    is_classic_esp32_target,
    is_microcontroller,
    non_programmable,
    target_emulator,
    target_max_image_bytes,
    target_module,
)
from tracecad.firmware.ledger import (
    BUILD_PARTS,
    FIRST_LEDGER_BYTES,
    MAX_JSON_BYTES,
    MAX_SCENARIOS,
    MAX_SERIAL_BYTES,
    Ledger,
    Reader,
    _validate_scenario_notes,
    accepts_commands,
    interactive,
    stage_image_transfer,
)
from tracecad.firmware.live import LiveStore
from tracecad.firmware.live_view import LiveView
from tracecad.firmware.models import (
    C6_LIMITATIONS,
    LONGEST_NS,
    QUALIFICATION_NS,
    STM32F4_LIMITATIONS,
    Scenario,
    check_evidence,
    validate_scenario,
)
from tracecad.firmware.pins import (
    RENODE_STM32F4,
    SCRIPTED_PROFILES,
    VARIABLE_SIZE_PROFILES,
    format_pin,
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

if TYPE_CHECKING:  # The worker imports this module, and uploads would load the web server and the database driver.
    from tracecad.firmware.uploads import (
        CachedPartSource,
        FirmwareUploadStore,
        InflightUploadGate,
        UploadPartSpec,
        UploadTicket,
    )

TARGETS = SUPPORTED_TARGETS
MAX_FLASH_BYTES = max(part["flash_bytes"] for part in EMULATOR_PARTS.values())
MAX_UNSUPPORTED_FLASH_BYTES = 4 * 1024 * 1024
UPLOAD_SLOTS = threading.BoundedSemaphore(2)
MAX_IMAGES = 64
MAX_PREPARING = 4
MAX_PREPARING_PER_USER = 1
MAX_DEDUP_PROJECTS = 32
DEDUP_SCAN_BUDGET_SECONDS = 1.0
DEDUP_READ_TIMEOUT_SECONDS = 0.5
ASSIGNMENT_BYTES = 16 * 1024  # What the rows of one assignment may add to a ledger.
LOCAL_BASE_URL = "http://127.0.0.1:8300"
RECLAIM_WARNING = ("Commit will reclaim disposable runs or unused images in this project to stay within the firmware "
                   "storage budget.")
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


@cache
def _prepare_gate() -> "InflightUploadGate":
    """The process-wide limit on uploads being prepared, made at first use because the worker must not import uploads."""
    from tracecad.firmware.uploads import InflightUploadGate

    return InflightUploadGate(max_total=MAX_PREPARING, max_per_user=MAX_PREPARING_PER_USER)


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


def _open_regular(path: Path):
    """Open a file for reading. Refuses symbolic links and anything else that is no regular file with an OSError."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError("not a regular file")
    return os.fdopen(fd, "rb")


def _verify_regular_image(path: Path, expected_size: int, expected_sha256: str, *,
                          profile: str | None = None) -> tuple[tuple[int, int], bool] | None:
    """The inode of a stored image and whether it is read-only, or None if it is not exactly this image."""
    try:
        with _open_regular(path) as source:
            info = os.fstat(source.fileno())
            if info.st_size != expected_size or hashlib.file_digest(source, "sha256").hexdigest() != expected_sha256:
                return None
            if profile:
                source.seek(0)
                image = source.read(expected_size)
                if profile == RENODE_STM32F4:
                    validate_arm_image(image)
                else:
                    validate_image(image, profile=profile)
    except (OSError, ValueError):
        return None
    return (info.st_dev, info.st_ino), not info.st_mode & 0o222


def _extract_and_verify_slice(root: Path, image: str, offset: int, size: int, expected_sha256: str) -> bytes | None:
    """A build part cut out of a stored image, or None if the image does not hold exactly this part there."""
    try:
        with _open_regular(root / "images" / image) as source:
            source.seek(offset)
            data = source.read(size)
    except OSError:
        return None
    return data if len(data) == size and hashlib.sha256(data).hexdigest() == expected_sha256 else None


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
    if part and target_emulator(mcu["target"]) in VARIABLE_SIZE_PROFILES:
        maximum = target_max_image_bytes(mcu["target"])
        if not 1 <= size <= maximum:
            message = ("invalid flash size" if reuse else
                       f"Firmware image must be at most {maximum // (1024 * 1024)} MiB for {mcu['target']}")
            raise Refusal("flash-size", message)
    elif part and size != part["flash_bytes"]:
        message = ("invalid flash size" if reuse else
                   f"Flash image must be exactly {part['flash_bytes'] // (1024 * 1024)} MiB for {mcu['target']}")
        raise Refusal("flash-size", message)
    if not part and size > MAX_UNSUPPORTED_FLASH_BYTES:
        raise Refusal("image-invalid", "invalid or oversized image")


def _require_supported(mcu: dict) -> None:
    if mcu["target"] not in TARGETS or mcu["issues"]:
        code = "mcu-unsupported" if mcu["target"] not in TARGETS else "mcu-issues"
        raise Refusal(code, "unsupported or invalid MCU")


def _check_image(target: str, image: bytes) -> None:
    if profile := target_emulator(target):
        try:
            if profile == RENODE_STM32F4:
                validate_arm_image(image, target=target)
            else:
                validate_image(image, profile=profile)
        except ValueError as error:
            if profile == RENODE_STM32F4:
                raise Refusal("image-invalid", f"Invalid firmware image for {target}: {error}") from error
            raise Refusal("image-invalid", f"Invalid flash image for {target}") from error


def _assemble_build(destination: Path, paths: dict[str, Path], digests: dict[str, str],
                    flash_bytes: int, profile: str) -> tuple[str, list[tuple[str, str, int, int]]]:
    """Write the flash image of a build. Returns its digest and the (part, sha256, offset, size) of its parts."""
    try:
        built = assemble(destination, *(paths[part] for part in BUILD_PARTS), size=flash_bytes, profile=profile,
                         **{f"{part}_sha256": digests[part] for part in BUILD_PARTS})
    except ValueError as error:
        code, message = _BUILD_ERRORS.get(
            str(error), ("build-failed", "The files could not be assembled into a flash image."),
        )
        raise Refusal(code, message) from error
    offsets = {"bootloader": bootloader_offset(profile), "partitions": PARTITIONS_OFFSET, "firmware": built.app_offset}
    return built.image_sha256, [(part, digests[part], offsets[part], paths[part].stat().st_size) for part in BUILD_PARTS]


def _is_archive_full(root: Path) -> bool:
    images = root / "images"
    return images.is_dir() and sum(1 for _ in images.iterdir()) >= MAX_IMAGES


def _will_reclaim_images(reader: Reader, expected: str, account, storage: dict | None) -> bool:
    """Whether the commit surely frees a place in the archive: it removes images only when removing runs is not enough."""
    if storage is None or storage["reclaim_needed_bytes"] <= 0:
        return False
    shared_inodes = account.other_project_inodes()
    try:
        db_upper, _, reclaimable_images = reader.reclaimable_breakdown(expected, shared_inodes=shared_inodes)
    except (sqlite3.Error, OSError) as error:
        raise Conflict("storage-unavailable", "firmware storage unavailable") from error
    return reclaimable_images > 0 and storage["reclaim_needed_bytes"] > db_upper


def _is_repairable(path: Path) -> bool:
    """Whether a plain file is stored here, which the commit replaces if it is damaged. That adds no name to the archive."""
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _assignment_bytes(root: Path) -> int:
    """What an assignment may add to a ledger, or to the new one that it needs."""
    return ASSIGNMENT_BYTES + (0 if (root / "ledger.sqlite3").is_file() else FIRST_LEDGER_BYTES)


def _announced_parts(flash, bootloader, partitions, firmware) -> 'tuple[Literal["raw", "build"], dict[str, UploadPartSpec]]':
    from tracecad.firmware.uploads import UploadPartSpec

    build = {"bootloader": bootloader, "partitions": partitions, "firmware": firmware}
    given = [part for part, spec in build.items() if spec is not None]
    if flash is not None and not given:
        return "raw", {"flash": UploadPartSpec.model_validate(flash)}
    if flash is None and len(given) == len(build):
        return "build", {part: UploadPartSpec.model_validate(spec) for part, spec in build.items()}
    raise Refusal("upload-invalid", "Pass either flash (raw image) or all three of bootloader, partitions, and firmware.")


def _check_part_sizes(parts: "dict[str, UploadPartSpec]", flash_bytes: int, profile: str) -> None:
    """Refuse parts that no partition table could make room for."""
    table_bytes = parts["partitions"].size
    if parts["bootloader"].size > bootloader_limit(profile):
        raise Refusal("build-too-large", "Bootloader exceeds space before partition table.")
    if table_bytes > min(PARTITION_TABLE_LIMIT, max(0, flash_bytes - PARTITIONS_OFFSET)):
        raise Refusal("build-partition-table", "The partition table is too large for this module's flash size.")
    if parts["firmware"].size > flash_bytes - PARTITIONS_OFFSET - table_bytes:
        raise Refusal("build-too-large", "The application file is larger than the available flash space.")


@dataclass(frozen=True)
class _StoredParts:
    """What an upload may leave out. `image` = (project, digest) if the whole image is stored."""

    sources: "dict[str, CachedPartSource]" = field(default_factory=dict)
    image: tuple[str, str] | None = None
    linkable_inode: tuple[int, int] | None = None


class _StoredPartSearch:
    """Looks for the parts of an upload in stored images, for a bounded time. It may miss some, but never fails."""

    def __init__(self, store, projects: list[str], profile: str | None):
        self._profile = profile
        self._store = store
        self._projects = projects[:MAX_DEDUP_PROJECTS]
        self._deadline = time.monotonic() + DEDUP_SCAN_BUDGET_SECONDS

    def raw(self, flash: "UploadPartSpec") -> _StoredParts:
        from tracecad.firmware.uploads import CachedPartSource

        def probe(project: str, root: Path) -> _StoredParts | None:
            verified = _verify_regular_image(root / "images" / flash.sha256, flash.size, flash.sha256,
                                             profile=self._profile)
            if verified is None:
                return None
            source = CachedPartSource(project, flash.sha256, 0, flash.size, flash.sha256)
            return self._whole_image(project, flash.sha256, verified, {"flash": source})

        return self._first(probe) or _StoredParts()

    def build(self, parts: "dict[str, UploadPartSpec]", flash_bytes: int) -> _StoredParts:
        def probe_image(project: str, root: Path) -> _StoredParts | None:
            digests = [parts[part].sha256 for part in BUILD_PARTS]
            for image in Reader(root).find_assembled_image(*digests, timeout=self._timeout(), profile=self._profile):
                verified = _verify_regular_image(root / "images" / image, flash_bytes, image, profile=self._profile)
                if verified is None:
                    continue
                sources = {part: self._part(project, root, part, spec, image) for part, spec in parts.items()}
                if all(sources.values()):
                    return self._whole_image(project, image, verified, sources)
            return None

        if whole := self._first(probe_image):
            return whole
        found = {part: self._first(lambda project, root, part=part, spec=spec: self._part(project, root, part, spec))
                 for part, spec in parts.items()}
        return _StoredParts({part: source for part, source in found.items() if source is not None})

    @staticmethod
    def _whole_image(project, image, verified, sources) -> _StoredParts:
        inode, is_read_only = verified
        return _StoredParts(sources, (project, image), inode if is_read_only else None)

    def _part(self, project: str, root: Path, part: str, spec: "UploadPartSpec",
              image: str | None = None) -> "CachedPartSource | None":
        from tracecad.firmware.uploads import CachedPartSource

        for row in Reader(root).find_build_part(part, spec.sha256, spec.size, timeout=self._timeout(), profile=self._profile):
            if image is not None and row["image"] != image:
                continue
            if _extract_and_verify_slice(root, row["image"], row["offset"], spec.size, spec.sha256) is not None:
                return CachedPartSource(project, row["image"], row["offset"], spec.size, spec.sha256)
        return None

    def _first(self, probe):
        for project in self._projects:
            if time.monotonic() >= self._deadline:
                return None
            try:
                found = probe(project, _ledger_root(self._store, project))
            except (sqlite3.Error, OSError, ValueError):  # A busy or damaged project only saves no transfer.
                continue
            if found is not None:
                return found
        return None

    def _timeout(self) -> float:
        return max(0.0, min(DEDUP_READ_TIMEOUT_SECONDS, self._deadline - time.monotonic()))


@dataclass(frozen=True)
class _StagedImage:
    """An image outside the archive. `build_parts` = (part, sha256, offset, size) of what it was assembled from."""

    path: Path
    digest: str
    size: int
    build_parts: list[tuple[str, str, int, int]] | None = None


def _is_replaceable(destination: Path) -> bool:
    """Whether a damaged image is stored here, which the right bytes may replace. Refuses anything that is no plain file."""
    try:
        info = destination.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("invalid image content")
    return True


def _install_image(source: Path, destination: Path, staged: _StagedImage) -> None:
    """Move the file into the archive, after a last check that it still holds the staged image."""
    verified = _verify_regular_image(source, staged.size, staged.digest)
    if verified is None:
        raise ValueError("invalid image content")
    _, is_read_only = verified
    if not is_read_only:
        source.chmod(0o444)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.replace(source, destination)


def _is_accounted(account) -> bool:
    return getattr(account, "conn", None) is not None


def _source_gone() -> Conflict:
    return Conflict("upload-source-gone", "Cached firmware source is no longer accessible; prepare a new upload.")


@contextmanager
def _reading_source():
    try:
        yield
    except (sqlite3.Error, OSError, ValueError) as error:
        raise _source_gone() from error


def _source_project(ticket: "UploadTicket", part: str) -> str:
    if source := ticket.reused_sources.get(part):
        return source.project
    if ticket.dedup_image_source is None:
        raise _source_gone()
    return ticket.dedup_image_source[0]


def _cached_part(store, ticket: "UploadTicket", part: str) -> "tuple[CachedPartSource, bytes]":
    """A part that was not sent, read again from the image it was found in."""
    with _reading_source():
        source = ticket.reused_sources.get(part) or _part_of_image(store, ticket, part)
        root = _ledger_root(store, source.project)
        data = _extract_and_verify_slice(root, source.image, source.offset, source.size, source.sha256)
    if data is None or source.sha256 != ticket.parts[part].sha256:
        raise _source_gone()
    return source, data


def _part_of_image(store, ticket: "UploadTicket", part: str) -> "CachedPartSource":
    from tracecad.firmware.uploads import CachedPartSource

    project, image = ticket.dedup_image_source
    spec = ticket.parts[part]
    for row in Reader(_ledger_root(store, project)).find_build_part(
            part, spec.sha256, spec.size, profile=target_emulator(ticket.target)):
        if row["image"] == image:
            return CachedPartSource(project, image, row["offset"], spec.size, spec.sha256)
    raise _source_gone()


def _stage_cached_image(store, project: str, digest: str, size: int, scratch_dir: Path) -> Path:
    with _reading_source():
        source = _ledger_root(store, project) / "images" / digest
        staged, _, _, _ = stage_image_transfer(scratch_dir, source, digest, size)
    return staged


def _authorize_sources(account, own_project: str, projects: set[str]) -> None:
    """Check again that the member may use these projects. Sorted, so that two commits lock them in the same order."""
    from tracecad.identity.accounting import verify_reuse_source

    if account.conn is None:
        return
    for project in sorted(projects - {own_project}):
        verify_reuse_source(account.conn, account.principal, account.owner_id, project)


def _link_owner_image(account, digest: str, size: int, scratch_dir: Path) -> tuple[Path, tuple[int, int]] | None:
    """Stage a hard link to the same image in another project of the owner, which adds no bytes. Returns it and its inode."""
    from tracecad.identity.accounting import owner_project_slugs

    for project in owner_project_slugs(account.conn, account.owner_id):
        if project == account.project_name:
            continue
        try:
            source = _ledger_root(account.store, project) / "images" / digest
            verified = _verify_regular_image(source, size, digest)
            if verified is None or not verified[1]:
                continue
            staged, is_linked, _, inode = stage_image_transfer(scratch_dir, source, digest, size)
        except (OSError, ValueError):  # Without a link the image is stored once more.
            continue
        if is_linked:
            return staged, inode
        staged.unlink()
    return None


def _check_ticket_holder(account, ticket: "UploadTicket") -> None:
    """Refuse a ticket whose user, grant or project owner changed while its bytes were on their way."""
    from tracecad.firmware.uploads import invalid_upload_token, verify_upload_actor

    if account.conn is None:
        return
    verify_upload_actor(account.conn, ticket.user_id, ticket.grant_id)
    if ticket.owner_id is not None and account.owner_id != ticket.owner_id:
        raise invalid_upload_token()


def _conceals_links(account, ticket: "UploadTicket") -> bool:
    """Whether a link would tell this member of a project they cannot see. Prepare already named an image they can reuse."""
    return account.conn is not None and account.principal.user_id != account.owner_id and ticket.dedup_image_source is None


def _legacy_assignment(committed: dict) -> dict:
    return {key: committed[key] for key in ("image", "target", "ref", "revision")}


def _iso(value: float | None) -> str | None:
    return None if value is None else datetime.fromtimestamp(value, UTC).isoformat().replace("+00:00", "Z")


def profile_presence_root(root: Path, profile: str) -> Path:
    return root / "firmware-workers" / profile


def c6_presence_root(root: Path) -> Path:
    """Keep C6 readiness separate, including when a classic-only worker owns this store."""
    return profile_presence_root(root, ESP32C6_PROFILE)


def _profile(target: str, available: bool, c6_available: bool, stm32_available: bool) -> dict:
    emulator = target_emulator(target)
    if emulator == RENODE_STM32F4:
        return {
            "emulator": emulator, "available": stm32_available,
            "bootloader_offset": None, "bootloader_limit": None,
            "live": False, "interactive": False, "uart_input": False, "analog": False, "feedback": False,
            "limitations": STM32F4_LIMITATIONS + " GPIO inputs must be scripted. No live mode, feedback, analog input, UART RX or networking.",
            "upload": {"mode": "single", "family": "STM32F4", "roles": ["elf", "raw"],
                       "accept": ".elf,.bin,application/octet-stream", "max_flash_bytes": 524_288,
                       "max_transfer_bytes": 4_194_304, "flash_base": 0x0800_0000,
                       "sram_base": 0x2000_0000, "sram_bytes": 131_072},
        }
    c6 = emulator == ESP32C6_PROFILE
    return {"emulator": emulator, "available": c6_available if c6 else available,
            "bootloader_offset": bootloader_offset(emulator), "bootloader_limit": bootloader_limit(emulator),
            "live": not c6, "interactive": is_classic_esp32_target(target),
            "uart_input": not c6, "analog": not c6, "feedback": not c6,
            "limitations": (C6_LIMITATIONS + " GPIO inputs must be scripted. No live mode, feedback, analog input,"
                            " UART RX or networking.") if c6 else ""}


def _injectable(root: Path, run: dict, pins: dict, state: dict | None = None) -> list[int]:
    scenario = run["scenario"]
    if not accepts_commands(run) or "network" in scenario or "coupled" in scenario:
        return []
    owned = {pins[str(item["gpio"])] for item in scenario.get("inputs", [])}
    owned.update(pins[str(item["gpio"])] for item in scenario.get("analog") or [])
    owned.update(pins[str(item["gpio"])] for item in scenario.get("checks", []) if "gpio" in item)
    for link in scenario.get("feedback", []):
        owned.update((pins[str(link["input"])], pins[str(link["output"])]))
    state = state if state is not None else Reader(root).input_state(run["id"])
    owned.update(pins[str(gpio)] for gpio in state["analog"] | state["outputs"] if str(gpio) in pins)
    return sorted(int(gpio) for gpio, net in pins.items() if net not in owned)


def _injectable_analog(root: Path, run: dict, pins: dict, state: dict | None = None) -> list[int]:
    if run["kind"] != "live" or not accepts_commands(run) or not is_classic_esp32_target(run["target"]):
        return []
    scenario = run["scenario"]
    if "network" in scenario or "coupled" in scenario:
        return []
    owned = {pins[str(item["gpio"])] for item in scenario.get("inputs", [])}
    owned.update(pins[str(gpio)] for gpio in scenario.get("pulls", {}) if str(gpio) in pins)
    owned.update(pins[str(item["gpio"])] for item in scenario.get("checks", []) if "gpio" in item)
    for link in scenario.get("feedback", []):
        owned.update((pins[str(link["input"])], pins[str(link["output"])]))
    state = state if state is not None else Reader(root).input_state(run["id"])
    owned.update(pins[str(gpio)] for gpio in state["digital"] | state["outputs"] if str(gpio) in pins)
    return sorted(int(gpio) for gpio, net in pins.items() if 32 <= int(gpio) <= 39 and net not in owned)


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
            return f"{format_pin(destination.get('target'), int(pin))}: source net {old!r}, destination net {new!r}"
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

    def _require_runtime(self, mcu: dict, kind: str) -> None:
        _require_supported(mcu)
        emulator = target_emulator(mcu["target"])
        if emulator in SCRIPTED_PROFILES:
            if kind == "live":
                label = "ESP32-C6" if emulator == ESP32C6_PROFILE else "STM32F4"
                raise Refusal("unsupported-mode", f"{label} does not support live mode")
            if self.origin != "local" and not presence.available(profile_presence_root(self.store.root, emulator), self.origin):
                raise FirmwareUnavailable()
        elif not self.available():
            raise FirmwareUnavailable()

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

    @contextmanager
    def _admit_run(self, name: str, expected: str, ref: str, kind: str):
        """Refuse an offline server before project lookup, and an offline target before ledger creation."""
        if not self.available() and not any(
            presence.available(profile_presence_root(self.store.root, profile), self.origin)
            for profile in SCRIPTED_PROFILES
        ):
            raise FirmwareUnavailable()
        with self._admit(name, expected, "run") as project:
            mcu = _mcu(project["design"], ref)
            self._require_runtime(mcu, kind)
            yield project, mcu, self._open_ledger(_ledger_root(self.store, name))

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
        io_parts = human_io.parts(project["design"], rows)
        available = self.available()
        c6_available = presence.available(c6_presence_root(self.store.root), self.origin)
        stm32_available = presence.available(profile_presence_root(self.store.root, RENODE_STM32F4), self.origin)
        return {"revision": project["revision"], "origin": self.origin, "available": available,
                "profiles": {target: _profile(target, available, c6_available, stm32_available) for target in TARGETS},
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
                "human_io": io_parts, "scenario_notes": ledger.scenario_notes(project["revision"]),
                "io_guide": {row["ref"]: {
                    "parts": [part for part in io_parts if part["traced"] and part["mcu"] == row["ref"]],
                    "observe_from_ns": "Set after boot for pin checks when startup transitions are not relevant.",
                } for row in rows}}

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
                from_revision: str | None = None, scenarios: list[dict] | None = None, notes: dict | None = None) -> dict:
        mcu = _mcu(project["design"], ref)
        (ledger.root / "images").mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ledger.root) as directory:
            path = Path(directory) / "flash"
            path.write_bytes(data)
            staged = _StagedImage(path, hashlib.sha256(data).hexdigest(), len(data))
            return _legacy_assignment(self._commit_staged_image(
                project, ledger.root, ref, mcu, staged, from_revision=from_revision, scenarios=scenarios,
                notes=notes, ledger=ledger))

    def _commit_staged_image(self, project: dict, dest_root: Path, ref: str, mcu: dict, staged: _StagedImage, *,
                             from_revision: str | None = None, scenarios: list[dict] | None = None, notes: dict | None = None,
                             ledger: Ledger | None = None, scratch_dir: Path | None = None,
                             conceals_links: bool = False) -> dict:
        """Store a staged image and assign it. Nothing is written to the project until the budget has admitted it.

        `conceals_links` reports an image that another project of the owner already holds as if it were new.
        """
        _validate_mcu_and_image(project["design"], ref, mcu, staged.size)
        with _open_regular(staged.path) as source:
            _check_image(mcu["target"], source.read(staged.size))
        account = project["account"]
        destination = dest_root / "images" / staged.digest
        metadata_bytes = _assignment_bytes(dest_root)
        is_stored = _verify_regular_image(destination, staged.size, staged.digest) is not None
        is_repairing = not is_stored and _is_replaceable(destination)
        image_bytes, is_deduplicated, is_created = 0, is_stored, False
        try:
            if not is_stored:
                source, image_bytes, is_deduplicated = self._admit_image(
                    account, dest_root, staged, metadata_bytes, ledger, scratch_dir or staged.path.parent, conceals_links)
                # Asked after admission, which may have removed images. A repair adds no name.
                if not is_repairing and _is_archive_full(dest_root):
                    raise Refusal("archive-full", "image archive capacity reached")
                _install_image(source, destination, staged)
                is_created = not is_repairing
            ledger = ledger or self._open_ledger(dest_root)
            if scenarios is None:
                ledger.assign(project["revision"], ref, mcu["target"], staged.digest, from_revision=from_revision,
                              parts=staged.build_parts)
            else:
                ledger.adopt(project["revision"], ref, mcu["target"], staged.digest, scenarios,
                             from_revision=from_revision, notes=notes)
        except BaseException:
            if is_created:
                destination.unlink(missing_ok=True)
            raise
        if _is_accounted(account):
            account.mark_committed(f"assign:{project['revision']}:{ref}:{staged.digest[:12]}")
        return {"image": staged.digest, "target": mcu["target"], "ref": ref, "revision": project["revision"],
                "deduplicated": is_deduplicated, "additional_bytes": _transfer_bytes(image_bytes, metadata_bytes)}

    def _admit_image(self, account, dest_root: Path, staged: _StagedImage, metadata_bytes: int, ledger: Ledger | None,
                     scratch_dir: Path, conceals_links: bool) -> tuple[Path, int, bool]:
        """Returns the file to install, and as the caller may know them: the image bytes charged and whether it is linked."""
        if not _is_accounted(account):
            account.admit_bytes(ledger, staged.size)
            return staged.path, staged.size, False
        link = _link_owner_image(account, staged.digest, staged.size, scratch_dir)
        source, inode = link or (staged.path, None)
        is_linked = link is not None
        is_concealed = is_linked and conceals_links
        if ledger is None and (dest_root / "ledger.sqlite3").is_file():
            ledger = self._open_ledger(dest_root)
        try:
            image_bytes = account.admit_bytes(ledger, metadata_bytes, image=(inode, staged.size, is_linked))
        except Conflict as error:
            if is_concealed and error.code == "storage-full":
                error.shortfall_bytes += staged.size - error.image_bytes
                error.image_bytes = staged.size
            raise
        return (source, staged.size, False) if is_concealed else (source, image_bytes, is_linked)

    def prepare_upload(self, upload_store: "FirmwareUploadStore", name: str, expected: str, ref: str, *,
                       flash=None, bootloader=None, partitions=None, firmware=None, base_url: str | None = None) -> dict:
        """Check an upload before its bytes are sent, and issue the single-use link that takes them."""
        gate, user_key = _prepare_gate(), self._uploader()
        if not gate.try_acquire(user_key):
            raise Conflict("too-many-uploads", "Too many uploads preparing; try again.")
        try:
            mode, parts = _announced_parts(flash, bootloader, partitions, firmware)
            return self._prepare_upload(upload_store, name, expected, ref, mode, parts, base_url or LOCAL_BASE_URL)
        finally:
            gate.release(user_key)

    def _uploader(self) -> str:
        """Whom uploads count for: the member, or everyone who shares this server without accounts."""
        principal = current()
        if principal is not None:
            return principal.user_id
        return "token" if self.origin == "hosted" else "local"

    def _prepare_upload(self, upload_store, name, expected, ref, mode, parts, base_url) -> dict:
        from tracecad.identity.accounting import firmware_prepare_context

        with firmware_prepare_context(self.store, name, expected) as (design, account, accessible_projects):
            mcu = _mcu(design, ref)
            profile = target_emulator(mcu["target"])
            search = _StoredPartSearch(_unwrapped(self.store), accessible_projects, profile)
            if mode == "raw":
                flash_bytes = parts["flash"].size
                _validate_mcu_and_image(design, ref, mcu, flash_bytes)
                stored = search.raw(parts["flash"])
            else:
                _require_supported(mcu)
                if profile == RENODE_STM32F4:
                    raise Refusal("upload-invalid", "STM32F4 uses a single .elf or raw .bin image, not three-part assembly.")
                flash_bytes = target_module(mcu["target"])["flash_bytes"]
                _check_part_sizes(parts, flash_bytes, profile)
                stored = search.build(parts, flash_bytes)
            storage = self._check_upload_room(account, name, expected, flash_bytes, stored, parts)
        principal = current()
        ticket, token = upload_store.create(
            user_id=self._uploader(),
            grant_id=principal.grant_id if principal else None, owner_id=account.owner_id,
            project=name, expected=expected, ref=ref, target=mcu["target"], flash_bytes=flash_bytes,
            mode=mode, parts=parts, reused_sources=stored.sources, dedup_image_source=stored.image,
        )
        return {**self._upload_request(ticket, token, base_url), **({"storage": storage} if storage is not None else {})}

    def _check_upload_room(self, account, name: str, expected: str, flash_bytes: int, stored: _StoredParts,
                           parts: "dict[str, UploadPartSpec]") -> dict | None:
        """Refuse an upload that the archive or the budget could not take, without removing anything yet."""
        root = _ledger_root(_unwrapped(self.store), name)
        reader = Reader(root)
        is_in_project = stored.image is not None and stored.image[0] == name
        storage = account.check_upload_budget(reader, _assignment_bytes(root), 0 if is_in_project else flash_bytes,
                                              image_inode=stored.linkable_inode, allow_over_budget=is_in_project)
        is_repairing = "flash" in parts and _is_repairable(root / "images" / parts["flash"].sha256)
        needs_place = not is_in_project and not is_repairing
        if needs_place and _is_archive_full(root) and not _will_reclaim_images(reader, expected, account, storage):
            raise Refusal("archive-full", "image archive capacity reached")
        if storage is not None and storage["reclaim_needed_bytes"] > 0:
            storage["warning"] = RECLAIM_WARNING
        return storage

    @staticmethod
    def _upload_request(ticket: "UploadTicket", token: str, base_url: str) -> dict:
        """What the client has to send, and where."""
        from tracecad.firmware.uploads import build_curl_command

        url = (f"{base_url.rstrip('/')}/api/projects/{quote(ticket.project, safe='')}"
               f"/firmware/uploads/{ticket.upload_id}")
        upload_parts = ticket.upload_parts
        method = "PUT" if upload_parts and ticket.mode == "raw" else "POST"
        content_type = None
        if upload_parts:
            content_type = "application/octet-stream" if method == "PUT" else "multipart/form-data"
        ttl_seconds = int(ticket.expires_at - ticket.created_at)
        what_to_send = ("Run curl from the directory of the files, with the path of each file after its @"
                        if upload_parts else "Every byte is already stored: run curl as it is, without a body, to assign it")
        return {
            "upload_id": ticket.upload_id, "url": url, "method": method, "content_type": content_type,
            "header": "X-Trace-Upload-Token", "token": token,
            "expires_at": _iso(ticket.expires_at), "ttl_seconds": ttl_seconds, "mode": ticket.mode,
            "project": ticket.project, "revision": ticket.expected, "ref": ticket.ref, "target": ticket.target,
            "flash_bytes": ticket.flash_bytes, "upload_parts": upload_parts,
            "reused_parts": [part for part in ticket.parts if part not in upload_parts],
            "curl": build_curl_command(url, token, method, upload_parts),
            "instructions": (f"{what_to_send}. The link works once and for {ttl_seconds} seconds; nothing is assigned until "
                             "it answers with the image. Keep the token out of files and logs. If it is refused or has "
                             "expired, call firmware_upload_prepare again."),
        }

    def commit_prepared_upload(self, ticket: "UploadTicket", staged_parts: dict[str, Path], scratch_dir: Path) -> dict:
        """Store and assign a received upload. Parts that were not sent are read again from where they were found."""
        with self._admit(ticket.project, ticket.expected, "write") as project:
            account = project["account"]
            _check_ticket_holder(account, ticket)
            mcu = _mcu(project["design"], ticket.ref)
            if mcu["issues"]:
                raise Refusal("mcu-issues", "MCU inventory has unresolved issues")
            if mcu["target"] != ticket.target:
                raise Refusal("target-changed", "module changed")
            stage = self._stage_raw if ticket.mode == "raw" else self._stage_build
            staged = stage(account, ticket, staged_parts, scratch_dir)
            root = _ledger_root(_unwrapped(self.store), ticket.project)
            try:
                committed = self._commit_staged_image(project, root, ticket.ref, mcu, staged, scratch_dir=scratch_dir,
                                                      conceals_links=_conceals_links(account, ticket))
            except Conflict as error:
                if error.code == "storage-full":
                    error.additional_bytes = _transfer_bytes(error.image_bytes, _assignment_bytes(root))
                raise
            return {**committed, "reused_parts": [part for part in ticket.parts if part not in staged_parts]}

    def _stage_raw(self, account, ticket: "UploadTicket", staged_parts: dict[str, Path],
                   scratch_dir: Path) -> _StagedImage:
        flash = ticket.parts["flash"]
        if "flash" in staged_parts:
            return _StagedImage(staged_parts["flash"], flash.sha256, flash.size)
        source_project = _source_project(ticket, "flash")
        _authorize_sources(account, ticket.project, {source_project})
        staged = _stage_cached_image(_unwrapped(self.store), source_project, flash.sha256, flash.size, scratch_dir)
        return _StagedImage(staged, flash.sha256, flash.size)

    def _stage_build(self, account, ticket: "UploadTicket", staged_parts: dict[str, Path],
                     scratch_dir: Path) -> _StagedImage:
        store = _unwrapped(self.store)
        omitted = [part for part in BUILD_PARTS if part not in staged_parts]
        whole_image = ticket.dedup_image_source if not staged_parts else None
        projects = {_source_project(ticket, part) for part in omitted} | ({whole_image[0]} if whole_image else set())
        _authorize_sources(account, ticket.project, projects)
        if whole_image is not None:
            sources = {part: _cached_part(store, ticket, part)[0] for part in BUILD_PARTS}
            staged = _stage_cached_image(store, *whole_image, ticket.flash_bytes, scratch_dir)
            return _StagedImage(staged, whole_image[1], ticket.flash_bytes,
                                [(part, source.sha256, source.offset, source.size) for part, source in sources.items()])
        paths = dict(staged_parts)
        for part in omitted:
            _, data = _cached_part(store, ticket, part)
            paths[part] = scratch_dir / f"{part}.reused"
            paths[part].write_bytes(data)
        staged = scratch_dir / "flash.assembled"
        digest, build_parts = _assemble_build(
            staged, paths, {part: ticket.parts[part].sha256 for part in BUILD_PARTS}, ticket.flash_bytes,
            target_emulator(ticket.target))
        return _StagedImage(staged, digest, ticket.flash_bytes, build_parts)

    def register(self, name: str, expected: str, ref: str, flash_b64: str) -> dict:
        with self._write(name, expected, "write") as (project, ledger):
            mcu = _mcu(project["design"], ref)
            maximum = (target_max_image_bytes(mcu["target"])
                       if target_emulator(mcu["target"]) in VARIABLE_SIZE_PROFILES else MAX_FLASH_BYTES)
            return self._assign(ledger, project, ref, _decode(flash_b64, maximum))

    def build(self, name: str, expected: str, ref: str, bootloader_b64: str,
              partitions_b64: str, firmware_b64: str) -> dict:
        with self._write(name, expected, "write") as (project, ledger):
            mcu = _mcu(project["design"], ref)
            _require_supported(mcu)
            flash_bytes = target_module(mcu["target"])["flash_bytes"]
            profile = target_emulator(mcu["target"])
            if profile == RENODE_STM32F4:
                raise Refusal("upload-invalid", "STM32F4 uses a single .elf or raw .bin image, not three-part assembly.")
            with tempfile.TemporaryDirectory(dir=ledger.root) as directory:
                root = Path(directory)
                paths, digests = {}, {}
                for part, value, limit in zip(
                    BUILD_PARTS, (bootloader_b64, partitions_b64, firmware_b64),
                    (bootloader_limit(profile), PARTITION_TABLE_LIMIT, MAX_FLASH_BYTES), strict=True,
                ):
                    data = _decode(value, limit)
                    paths[part] = root / part
                    paths[part].write_bytes(data)
                    digests[part] = hashlib.sha256(data).hexdigest()
                    del data
                image = root / "flash"
                digest, build_parts = _assemble_build(image, paths, digests, flash_bytes, profile)
                return _legacy_assignment(self._commit_staged_image(
                    project, ledger.root, ref, mcu, _StagedImage(image, digest, flash_bytes, build_parts), ledger=ledger))

    def scenario(self, name: str, expected: str, ref: str, scenario: dict, *,
                 title: str | None = None, summary: str | None = None) -> dict:
        scenario = dict(scenario)
        embedded_title, embedded_summary = scenario.pop("title", None), scenario.pop("summary", None)
        title = title if title is not None else embedded_title
        summary = summary if summary is not None else embedded_summary
        _validate_scenario_notes(title, summary)
        with self._write(name, expected, "write") as (project, ledger):
            mcu = _mcu(project["design"], ref)
            if mcu["issues"] or mcu["target"] not in TARGETS:
                raise ValueError("unsupported or invalid MCU")
            data = _validate_scenario(scenario, mcu)
            project["account"].admit_bytes(ledger, len(json.dumps(data, allow_nan=False).encode()) + 16 * 1024)
            value = ledger.save_scenario(expected, ref, data, title=title, summary=summary)
            warnings = []
            if data.get("observe_from_ns", 0) == 0 and any(
                check["kind"] in ("quiet", "pulse") for check in data.get("checks", [])
            ):
                warnings.append("Pin checks observe from power-on; consider setting observe_from_ns after boot.")
            buttons = {row["gpio"] for row in human_io.parts(project["design"], inventory(project["design"]))
                       if row["kind"] == "button" and row["traced"] and row["mcu"] == ref}
            pulls = data.get("pulls", {})
            if any(item["gpio"] in buttons and str(item["gpio"]) not in pulls for item in data.get("inputs", [])):
                warnings.append("A driven button pin has no release pull.")
            result = {"digest": value, "scenario": data}
            if warnings:
                result["warnings"] = warnings
            return result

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
                                  scenarios=[data for _, data in copied],
                                  notes=ledger.scenario_notes(from_revision).get(source_ref, {}))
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
            if not stat.S_ISREG(source_stat.st_mode):
                raise ValueError("invalid source image")
            source_image = read_image(source_root, digest)
            _validate_mcu_and_image(project["design"], ref, mcu, len(source_image), reuse=True)
            _check_image(mcu["target"], source_image)
            flash_bytes = len(source_image)
        except (OSError, ValueError, Refusal) as error:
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
                             from_revision=from_revision, provenance=provenance,
                             notes=Reader(source_root).scenario_notes(from_revision).get(source_ref, {}))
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
                             lambda _design, _mcu, _image: Scenario(id="power-on", end_ns=end_ns).model_dump(
                                 mode="json", exclude_none=True))

    def live(self, name: str, expected: str, ref: str) -> dict:
        def scenario_for(design, mcu, _image):
            rows = [row for row in human_io.parts(design, inventory(design)) if row["traced"] and row["mcu"] == ref]
            buttons = [row for row in rows if row["kind"] == "button"]
            pulls = {str(row["gpio"]): row["released"] for row in buttons}
            used_nets = {row["net"] for row in buttons}
            used_gpios = set()
            analog = []
            for row in sorted((row for row in rows if row["kind"] == "analog"
                               and row.get("default_mv") is not None), key=lambda row: int(row["gpio"])):
                gpio, net = int(row["gpio"]), row["net"]
                if gpio not in used_gpios and net not in used_nets:
                    analog.append({"at_ns": 0, "gpio": gpio, "mv": int(row["default_mv"])})
                    used_gpios.add(gpio)
                    used_nets.add(net)
            model = Scenario(id="live", end_ns=LONGEST_NS, pulls=pulls, analog=analog or None)
            validate_scenario(model, mcu)
            return model.model_dump(mode="json", exclude_none=True)

        return self._session(name, expected, ref, "live", scenario_for)

    def _session(self, name: str, expected: str, ref: str, kind: str,
                 scenario_for: Callable[[dict, dict, str], dict]) -> dict:
        with self._admit_run(name, expected, ref, kind) as (project, mcu, ledger):
            design = project["design"]
            assignment = ledger.snapshot(expected)["assignments"].get(ref)
            if not assignment or assignment["target"] != mcu["target"]:
                raise Refusal("no-firmware", "assignment missing")
            flash = read_image(ledger.root, assignment["image"])
            if (target_emulator(mcu["target"]) not in VARIABLE_SIZE_PROFILES
                    and len(flash) != target_module(mcu["target"])["flash_bytes"]):
                raise Refusal("flash-size", "invalid ESP32 flash")
            if target_emulator(mcu["target"]) in VARIABLE_SIZE_PROFILES:
                _validate_mcu_and_image(design, ref, mcu, len(flash), reuse=True)
            _check_image(mcu["target"], flash)
            if kind == "live" and ledger.active("live"):
                raise Conflict("already-on", "a device is already on")
            scenario = scenario_for(design, mcu, assignment["image"])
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
        with self._admit_run(name, expected, ref, kind) as (project, mcu, ledger):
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
            flash = read_image(ledger.root, image)
            if (target_emulator(mcu["target"]) not in VARIABLE_SIZE_PROFILES
                    and len(flash) != target_module(mcu["target"])["flash_bytes"]):
                raise Refusal("flash-size", "invalid ESP32 flash")
            if target_emulator(mcu["target"]) in VARIABLE_SIZE_PROFILES:
                _validate_mcu_and_image(project["design"], ref, mcu, len(flash), reuse=True)
            _check_image(mcu["target"], flash)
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

    def inject(self, name: str, expected: str, run_id: str, gpio: int, level: int | None = None, *,
               mv: int | None = None) -> dict:
        if (level is None) == (mv is None):
            raise ValueError("provide exactly one input value")
        with self._write(name, expected, "run") as (project, ledger):
            run = ledger.get(run_id)
            mcu = _mcu(project["design"], run["ref"])
            if (run["revision"] != expected or run["design_sha256"] != digest(project["design"])
                    or mcu["issues"] or mcu["target"] != run["target"]
                    or not interactive(run["kind"]) or type(gpio) is not int):
                raise ValueError("run or GPIO configuration mismatch")
            if mv is not None:
                if run["kind"] != "live":
                    raise Conflict("not-injectable", "GPIO cannot be driven as analog now")
                if gpio not in _injectable_analog(ledger.root, run, mcu["pins"]):
                    raise Refusal("not-injectable", "GPIO cannot be driven as analog now")
                ledger.inject(run_id, gpio, mv=mv, pins=mcu["pins"])
            else:
                if gpio not in _injectable(ledger.root, run, mcu["pins"]):
                    raise Refusal("not-injectable", "GPIO cannot be driven now")
                ledger.inject(run_id, gpio, level, pins=mcu["pins"])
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
