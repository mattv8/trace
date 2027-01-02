import struct

import pytest

from tracecad.firmware.arm_image import flatten_arm_flash, validate_arm_image

FLASH = 0x08000000
SRAM = 0x20000000


def raw(sp=SRAM + 0x100, reset=FLASH + 9, suffix=b"\x00\xbf"):
    return struct.pack("<II", sp, reset) + suffix


def elf(segments, machine=40, entry=0, extra=b""):
    header = struct.pack(
        "<16sHHIIIIIHHHHHH", b"\x7fELF\x01\x01\x01" + bytes(9),
        2, machine, 1, entry, 52, 0, 0, 52, 32, len(segments), 0, 0, 0,
    )
    offset = 52 + 32 * len(segments)
    headers, payload = [], bytearray()
    for typ, vaddr, paddr, content, memsz in segments:
        headers.append(struct.pack("<IIIIIIII", typ, offset + len(payload), vaddr, paddr,
                                   len(content), memsz, 0, 0))
        payload.extend(content)
    return header + b"".join(headers) + payload + extra


def test_elf_flash_data_bss_and_large_debug():
    image = elf([
        (1, FLASH, FLASH, raw(), 10),
        (1, SRAM, FLASH + 16, b"\x12\x34\x56", 3),
        (1, SRAM + 8, SRAM + 8, b"", 20),
        (4, 0, 0, b"debug", 5),
    ], extra=bytes(524_288))
    flat, meta = flatten_arm_flash(image)
    assert flat == raw() + b"\xff" * 6 + b"\x12\x34\x56\xff"
    assert (meta.format, meta.initial_sp, meta.reset_vector, meta.loaded_bytes) == ("elf", SRAM + 0x100, FLASH + 9, 13)
    assert validate_arm_image(image) == meta


@pytest.mark.parametrize("suffix", [b"\0\xbf", b"\0\xbf\x01"])
def test_raw_even_and_odd(suffix):
    data = raw(suffix=suffix)
    flat, meta = flatten_arm_flash(data)
    assert flat == data + (b"\xff" if len(data) % 2 else b"")
    assert meta.loaded_bytes == len(data)


def test_colon_in_initial_sp_is_not_hex():
    assert validate_arm_image(raw(sp=SRAM + 0x3A00)).format == "raw"


def test_odd_raw_reset_to_padded_final_halfword():
    data = raw(reset=FLASH + 11, suffix=b"\x00\xbf\x01")
    flat, meta = flatten_arm_flash(data)
    assert flat == data + b"\xff"
    assert meta.reset_vector == FLASH + len(flat) - 1


def test_rejects_noncurrent_elf_header_version():
    image = bytearray(elf([(1, FLASH, FLASH, raw(), 10)]))
    struct.pack_into("<I", image, 20, 2)
    with pytest.raises(ValueError):
        flatten_arm_flash(image)


@pytest.mark.parametrize("data", [
    b"", b":00000001FF\n", b"UF2\n\x57\x51\x5d\x9e",
    b"\xe9\x01" + bytes(22), bytes(4_194_305),
    raw(sp=SRAM + 3), raw(reset=FLASH + 11), raw(reset=FLASH + 8),
    raw() + bytes(524_288),
    elf([(1, FLASH, FLASH, raw(), 10)], machine=3),
    elf([(1, FLASH, FLASH, raw(), 10)], machine=243),
    elf([(1, FLASH, FLASH, raw(), 10), (1, SRAM, SRAM, b"x", 1)]),
    elf([(1, FLASH, FLASH, raw(), 10), (1, SRAM, FLASH + 9, b"x", 1)]),
    elf([(1, FLASH, FLASH, raw(), 10), (1, SRAM, FLASH + 524_288, b"x", 1)]),
])
def test_rejects_invalid_images(data):
    with pytest.raises(ValueError):
        flatten_arm_flash(data)
