"""Build the STM32F411CEU6 guest fixture into a flash image for the Renode lab."""

import argparse
import struct
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "blink_mirror.c"
LINKER_SCRIPT = HERE / "link.ld"
ELF_NAME = "firmware.elf"
BIN_NAME = "firmware.bin"

FLASH_BASE = 0x0800_0000
FLASH_END = 0x0808_0000
ERASED_BYTE = b"\xff"

ELF_MAGIC = b"\x7fELF"
ELF_HEADER = struct.Struct("<16sHHIIIIIHHHHHH")
PROGRAM_HEADER = struct.Struct("<IIIIIIII")
PT_LOAD = 1


def build(out_dir: Path) -> tuple[Path, Path]:
    """Compile the fixture into out_dir and return the ELF and flash image paths."""
    out_dir.mkdir(parents=True, exist_ok=True)
    elf_path = out_dir / ELF_NAME
    subprocess.run(
        [
            "clang",
            "--target=arm-none-eabi",
            "-mcpu=cortex-m4",
            "-mthumb",
            "-Oz",
            "-nostdlib",
            "-fuse-ld=lld",
            f"-Wl,-T,{LINKER_SCRIPT}",
            "-o",
            str(elf_path),
            str(SOURCE),
        ],
        check=True,
    )
    bin_path = out_dir / BIN_NAME
    bin_path.write_bytes(flash_image(elf_path.read_bytes()))
    return elf_path, bin_path


def flash_image(elf: bytes) -> bytes:
    """Return the flash contents from the ELF's loadable flash segments."""
    if elf[:4] != ELF_MAGIC:
        raise ValueError("not an ELF file")
    (_, _, _, _, _, phoff, _, _, _, phentsize, phnum, _, _, _) = ELF_HEADER.unpack_from(elf)

    segments = []
    for index in range(phnum):
        offset = phoff + index * phentsize
        p_type, p_offset, _, p_paddr, p_filesz, _, _, _ = PROGRAM_HEADER.unpack_from(elf, offset)
        if p_type != PT_LOAD or p_filesz == 0:
            continue
        if not (FLASH_BASE <= p_paddr and p_paddr + p_filesz <= FLASH_END):
            raise ValueError(f"PT_LOAD at {p_paddr:#010x} is outside flash")
        data = elf[p_offset : p_offset + p_filesz]
        if len(data) != p_filesz:
            raise ValueError("PT_LOAD data runs past the end of the ELF file")
        segments.append((p_paddr, data))

    span = max((paddr - FLASH_BASE + len(data) for paddr, data in segments), default=0)
    image = bytearray(ERASED_BYTE * span)
    for paddr, data in segments:
        start = paddr - FLASH_BASE
        image[start : start + len(data)] = data
    return bytes(image)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out_dir", type=Path, help="directory for firmware.elf and firmware.bin")
    args = parser.parse_args(argv)
    elf_path, bin_path = build(args.out_dir)
    print(elf_path)
    print(bin_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
