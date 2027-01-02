"""Validate Cortex-M images and prepare their flash contents."""

import re
import struct
from dataclasses import dataclass
from typing import Literal

from .pins import STM32F411_TARGET

FLASH_BASE = 0x08000000
FLASH_BYTES = 524_288
SRAM_BASE = 0x20000000
SRAM_BYTES = 131_072
MAX_TRANSFER_BYTES = 4_194_304


@dataclass(frozen=True)
class ArmImageMeta:
    format: Literal["elf", "raw"]
    reset_vector: int
    initial_sp: int
    loaded_bytes: int


def _vectors(flat: bytes | bytearray) -> tuple[int, int]:
    sp, reset = struct.unpack_from("<II", flat)
    if not SRAM_BASE + 4 <= sp <= SRAM_BASE + SRAM_BYTES or sp % 4:
        raise ValueError("Invalid initial stack pointer")
    if not (reset & 1 and FLASH_BASE + 9 <= reset <= FLASH_BASE + len(flat) - 1
            and (reset & ~1) - FLASH_BASE + 2 <= len(flat)):
        raise ValueError("Invalid reset vector")
    return sp, reset


def _in_range(start: int, size: int, base: int, length: int) -> bool:
    return base <= start and start + size <= base + length


def _elf(data: bytes) -> tuple[bytes, ArmImageMeta]:
    if len(data) < 52 or data[4:7] != b"\x01\x01\x01":
        raise ValueError("Invalid ELF32 header")
    header = struct.unpack_from("<16sHHIIIIIHHHHHH", data)
    _, kind, machine, version, _, phoff, _, _, _, phentsize, phnum, _, _, _ = header
    if (kind != 2 or machine != 40 or version != 1 or phentsize != 32
            or not 1 <= phnum <= 64 or phoff + phnum * 32 > len(data)):
        raise ValueError("Unsupported ARM ELF header")
    segments = []
    for index in range(phnum):
        typ, offset, vaddr, paddr, filesz, memsz, _, _ = struct.unpack_from(
            "<IIIIIIII", data, phoff + index * 32
        )
        if typ != 1 or not memsz:
            continue
        if filesz > memsz or offset + filesz > len(data):
            raise ValueError("Invalid ELF segment size")
        if not (_in_range(vaddr, memsz, FLASH_BASE, FLASH_BYTES)
                or _in_range(vaddr, memsz, SRAM_BASE, SRAM_BYTES)):
            raise ValueError("Invalid ELF runtime address")
        if not filesz:
            continue
        if not _in_range(paddr, filesz, FLASH_BASE, FLASH_BYTES):
            raise ValueError("Invalid ELF flash address")
        end = paddr + filesz
        if any(paddr < previous_end and start < end for start, previous_end, _ in segments):
            raise ValueError("Overlapping ELF flash segments")
        segments.append((paddr, end, offset))
    segments.sort()
    covered = FLASH_BASE
    for start, end, _ in segments:
        if start > covered:
            break
        covered = max(covered, end)
    if covered < FLASH_BASE + 8:
        raise ValueError("ELF vector table is not covered")
    span = max(end for _, end, _ in segments) - FLASH_BASE
    flat = bytearray(b"\xff" * (span + span % 2))
    for start, end, offset in segments:
        flat[start - FLASH_BASE:end - FLASH_BASE] = data[offset:offset + end - start]
    sp, reset = _vectors(flat)
    return bytes(flat), ArmImageMeta("elf", reset, sp, sum(end - start for start, end, _ in segments))


def flatten_arm_flash(data: bytes, *, target: str = STM32F411_TARGET) -> tuple[bytes, ArmImageMeta]:
    if target != STM32F411_TARGET:
        raise ValueError("Unsupported ARM target")
    if not data or len(data) > MAX_TRANSFER_BYTES:
        raise ValueError("Invalid ARM image size")
    if re.match(rb"\A\s*:[0-9A-Fa-f]{8,}\r?\n", data[:128]):
        raise ValueError("Intel HEX files are not supported; upload the .elf or raw .bin file")
    if data[:8] == b"UF2\n\x57\x51\x5d\x9e":
        raise ValueError("UF2 files are not supported for STM32F4; upload the .elf or raw .bin file")
    if len(data) >= 24 and data[0] == 0xE9 and 1 <= data[1] <= 16 and data[23] in (0, 1):
        raise ValueError("Espressif image is for a different chip family")
    if data[:4] == b"\x7fELF":
        return _elf(data)
    if not 8 <= len(data) <= FLASH_BYTES:
        raise ValueError("Invalid raw flash size")
    flat = data + (b"\xff" if len(data) % 2 else b"")
    sp, reset = _vectors(flat)
    return flat, ArmImageMeta("raw", reset, sp, len(data))


def validate_arm_image(data: bytes, *, target: str = STM32F411_TARGET) -> ArmImageMeta:
    return flatten_arm_flash(data, target=target)[1]
