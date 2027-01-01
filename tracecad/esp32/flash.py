"""Assemble ESP32 flash and synthetic eFuse images."""

import hashlib
import struct
from pathlib import Path
from typing import Literal

from tracecad.engine import Record
from tracecad.esp32 import record

FLASH_BYTES = 4 * 1024 * 1024
BOOTLOADER_OFFSET = 0x1000
PARTITIONS_OFFSET = 0x8000
PARTITION_TABLE_LIMIT = 0xC00
ESP32_PROFILE = "qemu-esp32"
ESP32C6_PROFILE = "qemu-esp32c6"
_LAYOUTS = {ESP32_PROFILE: (0, BOOTLOADER_OFFSET), ESP32C6_PROFILE: (13, 0)}
_FLASH_SIZES = {mib * 1024 * 1024 for mib in (2, 4, 8, 16)}
_PARTITION_SECTOR_BYTES = 0x1000
_APP_ALIGNMENT = 0x10000
_ENTRY_BYTES = 32
_IMAGE_MAGIC = 0xE9
_IMAGE_HEADER_BYTES = 24
_SEGMENT_HEADER = struct.Struct("<II")
_IMAGE_ALIGNMENT = 16


class BuildOutputChanged(ValueError):
    pass


class Partition(Record):
    name: str
    type: int
    subtype: int
    offset: int
    size: int


class FlashInputs(Record):
    bootloader_sha256: str
    partitions_sha256: str
    firmware_sha256: str
    image_sha256: str
    app_offset: int
    app_slot_bytes: int


def _parse_partitions(table: bytes, size: int) -> list[Partition]:
    if len(table) > PARTITION_TABLE_LIMIT:
        raise ValueError("partition table is too large")
    result: list[Partition] = []
    for start in range(0, len(table), _ENTRY_BYTES):
        entry = table[start:start + _ENTRY_BYTES]
        if len(entry) != _ENTRY_BYTES:
            raise ValueError("Incomplete partition entry")
        if entry == b"\xff" * _ENTRY_BYTES or entry[:2] == b"\xeb\xeb":
            break
        if entry[:2] != b"\xaa\x50":
            raise ValueError("Invalid partition magic")
        _, kind, subtype, offset, length, name, _ = struct.unpack("<2sBBII16sI", entry)
        if not length or offset + length > size:
            raise ValueError("Partition outside flash")
        if any(offset < p.offset + p.size and p.offset < offset + length for p in result):
            raise ValueError("Overlapping partitions")
        try:
            label = name.split(b"\0", 1)[0].decode("ascii")
        except UnicodeDecodeError as error:
            raise ValueError("Invalid partition name") from error
        result.append(Partition(name=label, type=kind, subtype=subtype, offset=offset, size=length))
    return result


def parse_partitions(table: bytes) -> list[Partition]:
    return _parse_partitions(table, FLASH_BYTES)


def bootloader_offset(profile: str) -> int:
    try:
        return _LAYOUTS[profile][1]
    except KeyError:
        raise ValueError("Unsupported flash profile") from None


def bootloader_limit(profile: str = ESP32_PROFILE) -> int:
    """Maximum split bootloader size; preserve the classic upload limit."""
    space = PARTITIONS_OFFSET - bootloader_offset(profile)
    return space - 1 if profile == ESP32_PROFILE else space


def _check_flash_size(size: int, profile: str) -> None:
    if size not in _FLASH_SIZES or (profile == ESP32C6_PROFILE and size != FLASH_BYTES):
        raise ValueError("Unsupported flash size")


def _image_chip(image: memoryview) -> int | None:
    if (len(image) >= _IMAGE_HEADER_BYTES and image[0] == _IMAGE_MAGIC
            and 1 <= image[1] <= 16 and image[23] in (0, 1)):
        return struct.unpack_from("<H", image, 12)[0]
    return None


def _check_binary(image: memoryview, profile: str, part: str) -> None:
    chip = _image_chip(image)
    if chip is None:
        raise ValueError(f"Invalid {part} header")
    if chip != _LAYOUTS[profile][0]:
        raise ValueError(f"Wrong {part} chip ID for {profile}")

    end = _IMAGE_HEADER_BYTES
    checksum = 0xEF
    for _ in range(image[1]):
        if end + _SEGMENT_HEADER.size > len(image):
            raise ValueError(f"Truncated {part} segment header")
        _, length = _SEGMENT_HEADER.unpack_from(image, end)
        start = end + _SEGMENT_HEADER.size
        end = start + length
        if end > len(image):
            raise ValueError(f"{part} segment exceeds available space")
        for byte in image[start:end]:
            checksum ^= byte

    checksum_end = (end | (_IMAGE_ALIGNMENT - 1)) + 1
    if checksum_end > len(image) or image[checksum_end - 1] != checksum:
        raise ValueError(f"Invalid {part} checksum")
    if image[23]:
        digest = hashlib.sha256(image[:checksum_end]).digest()
        if image[checksum_end:checksum_end + len(digest)] != digest:
            raise ValueError(f"Invalid {part} appended digest")


def _check_partition_layout(entries: list[Partition], table_bytes: int, profile: str) -> None:
    if profile == ESP32C6_PROFILE:
        table_bytes = max(table_bytes, _PARTITION_SECTOR_BYTES)
        if any(p.type == 0 and p.offset % _APP_ALIGNMENT for p in entries):
            raise ValueError("Unaligned application partition")
    if any(p.offset < PARTITIONS_OFFSET + table_bytes for p in entries):
        raise ValueError("Partition overlaps partition table")


def _application_slots(entries: list[Partition]) -> list[Partition]:
    return [p for p in entries if p.type == 0]


def validate_image(image: bytes, *, profile: str = ESP32_PROFILE) -> None:
    """Check the architecture and boot layout of a complete flash image."""
    offset = bootloader_offset(profile)
    _check_flash_size(len(image), profile)
    raw = memoryview(image)
    boot = raw[offset:PARTITIONS_OFFSET]
    # Older classic uploads also accept opaque flash dumps. Never treat a C6 bootloader as opaque.
    if profile == ESP32_PROFILE and _image_chip(raw[:BOOTLOADER_OFFSET]) == _LAYOUTS[ESP32C6_PROFILE][0]:
        raise ValueError("Wrong bootloader chip ID for qemu-esp32")
    has_boot_header = profile == ESP32C6_PROFILE or _image_chip(boot) is not None
    if has_boot_header:
        _check_binary(boot, profile, "bootloader")
    table = image[PARTITIONS_OFFSET:PARTITIONS_OFFSET + PARTITION_TABLE_LIMIT]
    try:
        entries = _parse_partitions(table, len(image))
    except ValueError:
        if has_boot_header:
            raise
        return
    _check_partition_layout(entries, len(table), profile)
    found_app = False
    for slot in _application_slots(entries):
        app = raw[slot.offset:slot.offset + slot.size]
        if app[:4] == b"\xff" * 4:
            continue
        if has_boot_header or _image_chip(app) is not None:
            _check_binary(app, profile, "firmware")
            found_app = True
    if has_boot_header and not found_app:
        raise ValueError("No application image")


def _write_image(destination: Path, regions: list[tuple[int, int, bytes]], size: int) -> bytes:
    image = bytearray(b"\xff" * size)
    for start, end, content in regions:
        if not content or start < 0 or end > size or len(content) > end - start:
            raise ValueError("Invalid image size")
        image[start:start + len(content)] = content
    destination.write_bytes(image)
    return bytes(image)


def write_image(destination: Path, regions: list[tuple[int, int, bytes]], size: int) -> bytes:
    return _write_image(destination, regions, size)


def assemble(
    destination: Path, bootloader: Path, partitions: Path, firmware: Path,
    *, bootloader_sha256: str, partitions_sha256: str, firmware_sha256: str, size: int = FLASH_BYTES,
    profile: str = ESP32_PROFILE,
) -> FlashInputs:
    offset = bootloader_offset(profile)
    _check_flash_size(size, profile)
    paths = (bootloader, partitions, firmware)
    if any(destination.resolve() == path.resolve() or (
        destination.exists() and destination.samefile(path)
    ) for path in paths):
        raise ValueError("Destination must not overwrite an input")
    boot = record._read_file(bootloader, limit=bootloader_limit(profile))
    table = record._read_file(partitions, limit=min(PARTITION_TABLE_LIMIT, max(0, size - PARTITIONS_OFFSET)))
    boot_hash = hashlib.sha256(boot).hexdigest()
    table_hash = hashlib.sha256(table).hexdigest()
    if boot_hash != bootloader_sha256 or table_hash != partitions_sha256:
        raise BuildOutputChanged("build output changed after its record was checked")
    boot_header = memoryview(boot)
    has_boot_header = profile == ESP32C6_PROFILE or _image_chip(boot_header) is not None
    if has_boot_header:
        _check_binary(boot_header, profile, "bootloader")
    entries = _parse_partitions(table, size)
    apps = _application_slots(entries)
    slots = {p.subtype: p for p in reversed(apps)}
    # Blank otadata starts C6 from factory if present, otherwise from ota_0.
    preferred = (0, 0x10) if profile == ESP32C6_PROFILE else (0x10, 0)
    slot = next((slots[subtype] for subtype in preferred if subtype in slots), None)
    if slot is None:
        raise ValueError("No application partition")
    _check_partition_layout(entries, len(table), profile)
    app = record._read_file(firmware, limit=slot.size)
    app_hash = hashlib.sha256(app).hexdigest()
    if app_hash != firmware_sha256:
        raise BuildOutputChanged("build output changed after its record was checked")
    if app[0] != _IMAGE_MAGIC:
        raise ValueError("Invalid firmware magic")
    app_header = memoryview(app)
    if has_boot_header or _image_chip(app_header) is not None:
        _check_binary(app_header, profile, "firmware")
    image = _write_image(destination, [
        (offset, PARTITIONS_OFFSET, boot),
        (PARTITIONS_OFFSET, min(p.offset for p in entries), table),
        (slot.offset, slot.offset + slot.size, app),
    ], size)
    return FlashInputs(bootloader_sha256=boot_hash, partitions_sha256=table_hash,
                       firmware_sha256=app_hash, image_sha256=hashlib.sha256(image).hexdigest(),
                       app_offset=slot.offset, app_slot_bytes=slot.size)


def _crc8(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x8C if crc & 1 else 0)
    return crc


def efuse(mac: bytes, package: Literal["pico-d4", "u4wdh", "d0wd-v3"]) -> bytes:
    """Return synthetic, source-derived values, not a dump of any board.

    Package bits do not change emulated flash, PSRAM or pins.
    """
    if len(mac) != 6 or mac[0] & 3 != 2:
        raise ValueError("MAC must be a locally administered unicast address")
    package_codes = {"pico-d4": 5, "u4wdh": 4, "d0wd-v3": 1}
    if package not in package_codes:
        raise ValueError("Unknown package")
    words = [0] * 31
    words[1] = int.from_bytes(mac[2:], "big")
    words[2] = (_crc8(mac) << 16) | int.from_bytes(mac[:2], "big")
    words[3] = (package_codes[package] << 9) | (1 << 15)
    words[5] = (1 << 20) if package != "pico-d4" else 0
    return struct.pack("<31I", *words)
