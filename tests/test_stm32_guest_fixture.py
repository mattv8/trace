"""The STM32F411CEU6 guest fixture builds into an ELF and flash image the lab can load."""

import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "firmware" / "stm32_guest" / "lab_stm32f4"
BUILD_SCRIPT = FIXTURE_DIR / "build.py"

FLASH_BASE = 0x0800_0000
FLASH_BYTES = 512 * 1024
SRAM_TOP = 0x2002_0000
EM_ARM = 40
ET_EXEC = 2
PT_LOAD = 1
ELF_HEADER = struct.Struct("<16sHHIIIIIHHHHHH")
PROGRAM_HEADER = struct.Struct("<IIIIIIII")
UART_LINES = (
    b"STM32F4 APP READY\n",
    b"STM32F4 PA5 HIGH\n",
    b"STM32F4 PA5 LOW\n",
    b"STM32F4 PA5 RELEASED\n",
    b"STM32F4 SOFTWARE RESET\n",
)


def _arm_toolchain_available() -> bool:
    if shutil.which("clang") is None or shutil.which("ld.lld") is None:
        return False
    probe = subprocess.run(
        ["clang", "--target=arm-none-eabi", "-mcpu=cortex-m4", "-mthumb",
         "-c", "-x", "c", "-", "-o", os.devnull],
        input=b"void probe(void) {}\n",
        capture_output=True,
        check=False,
    )
    return probe.returncode == 0


requires_arm_toolchain = pytest.mark.skipif(
    not _arm_toolchain_available(),
    reason="clang with the arm-none-eabi target and ld.lld are required",
)


@pytest.fixture(scope="module")
def built_fixture(tmp_path_factory) -> Path:
    if not _arm_toolchain_available():
        pytest.skip("clang with the arm-none-eabi target and ld.lld are required")
    out_dir = tmp_path_factory.mktemp("stm32f4-fixture")
    subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), str(out_dir)],
        check=True,
        capture_output=True,
        text=True,
    )
    return out_dir


def _flash_load_segments(elf: bytes) -> list[tuple[int, int]]:
    """Return (physical address, file size) for each loadable segment with file data."""
    (_, _, _, _, _, phoff, _, _, _, phentsize, phnum, _, _, _) = ELF_HEADER.unpack_from(elf)
    segments = []
    for index in range(phnum):
        p_type, _, _, p_paddr, p_filesz, _, _, _ = PROGRAM_HEADER.unpack_from(
            elf, phoff + index * phentsize
        )
        if p_type == PT_LOAD and p_filesz > 0:
            segments.append((p_paddr, p_filesz))
    return segments


@requires_arm_toolchain
def test_build_writes_elf_and_bin(built_fixture):
    assert (built_fixture / "firmware.elf").is_file()
    assert (built_fixture / "firmware.bin").is_file()


@requires_arm_toolchain
def test_elf_is_arm_executable_with_flash_segments_within_512_kib(built_fixture):
    elf = (built_fixture / "firmware.elf").read_bytes()
    assert elf[:4] == b"\x7fELF"
    assert elf[4] == 1  # ELFCLASS32
    (_, e_type, e_machine, *_) = ELF_HEADER.unpack_from(elf)
    assert e_type == ET_EXEC
    assert e_machine == EM_ARM

    segments = _flash_load_segments(elf)
    assert any(paddr == FLASH_BASE for paddr, _ in segments)
    for paddr, filesz in segments:
        assert FLASH_BASE <= paddr
        assert paddr + filesz <= FLASH_BASE + FLASH_BYTES


@requires_arm_toolchain
def test_bin_has_vector_table_with_thumb_reset_vector(built_fixture):
    image = (built_fixture / "firmware.bin").read_bytes()
    assert 8 <= len(image) <= FLASH_BYTES

    initial_sp, reset_vector = struct.unpack_from("<II", image, 0)
    assert initial_sp == SRAM_TOP
    assert reset_vector & 1 == 1
    assert FLASH_BASE + 9 <= reset_vector <= FLASH_BASE + FLASH_BYTES - 1
    assert (reset_vector & ~1) - FLASH_BASE < len(image)


@requires_arm_toolchain
def test_bin_carries_every_uart_line(built_fixture):
    image = (built_fixture / "firmware.bin").read_bytes()
    for line in UART_LINES:
        assert line in image
