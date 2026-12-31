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
_ENTRY_BYTES = 32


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
) -> FlashInputs:
    if size not in {mib * 1024 * 1024 for mib in (2, 4, 8, 16)}:
        raise ValueError("Unsupported flash size")
    paths = (bootloader, partitions, firmware)
    if any(destination.resolve() == path.resolve() or (
        destination.exists() and destination.samefile(path)
    ) for path in paths):
        raise ValueError("Destination must not overwrite an input")
    boot = record._read_file(bootloader, limit=PARTITIONS_OFFSET - BOOTLOADER_OFFSET - 1)
    table = record._read_file(partitions, limit=min(PARTITION_TABLE_LIMIT, max(0, size - PARTITIONS_OFFSET)))
    boot_hash = hashlib.sha256(boot).hexdigest()
    table_hash = hashlib.sha256(table).hexdigest()
    if boot_hash != bootloader_sha256 or table_hash != partitions_sha256:
        raise BuildOutputChanged("build output changed after its record was checked")
    entries = _parse_partitions(table, size)
    slot = next((p for p in entries if p.type == 0 and p.subtype == 0x10), None)
    if slot is None:
        slot = next((p for p in entries if p.type == 0 and p.subtype == 0), None)
    if slot is None:
        raise ValueError("No application partition")
    if any(p.offset < PARTITIONS_OFFSET + len(table) for p in entries):
        raise ValueError("Partition overlaps partition table")
    app = record._read_file(firmware, limit=slot.size)
    app_hash = hashlib.sha256(app).hexdigest()
    if app_hash != firmware_sha256:
        raise BuildOutputChanged("build output changed after its record was checked")
    if app[0] != 0xE9:
        raise ValueError("Invalid firmware magic")
    image = _write_image(destination, [
        (BOOTLOADER_OFFSET, PARTITIONS_OFFSET, boot),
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
