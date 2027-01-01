import hashlib
import struct

import pytest

from tracecad.esp32 import flash


def entry(name, kind, subtype, offset, size):
    return struct.pack("<2sBBII16sI", b"\xaa\x50", kind, subtype, offset, size,
                       name.encode(), 0)


LAYOUT = [
    ("nvs", 1, 2, 0x9000, 0x5000),
    ("otadata", 1, 0, 0xE000, 0x2000),
    ("app0", 0, 0x10, 0x10000, 0x1E0000),
    ("app1", 0, 0x11, 0x1F0000, 0x1E0000),
    ("spiffs", 1, 0x82, 0x3D0000, 0x20000),
    ("coredump", 1, 3, 0x3F0000, 0x10000),
]


def table(entries=LAYOUT, terminator=b"\xff" * 32):
    return b"".join(entry(*item) for item in entries) + terminator


@pytest.mark.parametrize("terminator", [b"\xff" * 32, b"\xeb\xeb" + bytes(30)])
def test_parse_layout(terminator):
    partitions = flash.parse_partitions(table(terminator=terminator))
    assert [(p.name, p.type, p.subtype, p.offset, p.size) for p in partitions] == LAYOUT


@pytest.mark.parametrize("data", [
    b"bad" + bytes(29),
    entry("outside", 1, 0, 0x3F0000, 0x10001),
    entry("one", 1, 0, 0x9000, 0x2000) + entry("two", 1, 0, 0xA000, 0x1000),
    b"\xaa\x50",
])
def test_parse_rejects_invalid_entries(data):
    with pytest.raises(ValueError):
        flash.parse_partitions(data)


def inputs(tmp_path, boot=b"boot", partitions=None, firmware=b"\xe9app"):
    paths = [tmp_path / name for name in ("boot", "partitions", "firmware")]
    contents = [boot, table() if partitions is None else partitions, firmware]
    for path, content in zip(paths, contents, strict=True):
        path.write_bytes(content)
    return paths, contents


def assemble(destination, *paths, **kwargs):
    hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in paths]
    return flash.assemble(destination, *paths, bootloader_sha256=hashes[0], partitions_sha256=hashes[1],
                          firmware_sha256=hashes[2], **kwargs)


def test_assemble_contents_hashes_and_immutable_inputs(tmp_path):
    paths, contents = inputs(tmp_path)
    output = tmp_path / "flash"
    result = assemble(output, *paths)
    expected = bytearray(b"\xff" * flash.FLASH_BYTES)
    for offset, content in zip((0x1000, 0x8000, 0x10000), contents, strict=True):
        expected[offset:offset + len(content)] = content
    assert output.read_bytes() == expected
    assert [p.read_bytes() for p in paths] == contents
    hashes = [hashlib.sha256(data).hexdigest() for data in [*contents, expected]]
    assert [result.bootloader_sha256, result.partitions_sha256, result.firmware_sha256,
            result.image_sha256] == hashes
    assert (result.app_offset, result.app_slot_bytes) == (0x10000, 0x1E0000)


def test_assemble_prefers_ota_then_factory(tmp_path):
    entries = [("factory", 0, 0, 0x10000, 0x1000),
               ("ota", 0, 0x10, 0x20000, 0x1000)]
    paths, _ = inputs(tmp_path, partitions=table(entries))
    assert assemble(tmp_path / "out", *paths).app_offset == 0x20000
    paths[1].write_bytes(table(entries[:1]))
    assert assemble(tmp_path / "out", *paths).app_offset == 0x10000


@pytest.mark.parametrize(("boot", "partitions", "firmware", "size"), [
    (b"", None, b"\xe9", flash.FLASH_BYTES),
    (b"x", b"", b"\xe9", flash.FLASH_BYTES),
    (b"x", None, b"", flash.FLASH_BYTES),
    (b"x" * 0x7000, None, b"\xe9", flash.FLASH_BYTES),
    (b"x", None, b"x", flash.FLASH_BYTES),
    (b"x", None, b"\xe9" * (0x1E0000 + 1), flash.FLASH_BYTES),
    (b"x", None, b"\xe9", 0x20000),
    (b"x", table([]), b"\xe9", flash.FLASH_BYTES),
    (b"x", b"x" * 0x8001, b"\xe9", flash.FLASH_BYTES),
])
def test_assemble_rejects_invalid_inputs(tmp_path, boot, partitions, firmware, size):
    paths, _ = inputs(tmp_path, boot, partitions, firmware)
    with pytest.raises(ValueError):
        assemble(tmp_path / "out", *paths, size=size)


def test_assemble_does_not_read_past_application_slot(tmp_path, monkeypatch):
    paths, contents = inputs(tmp_path)
    hashes = [hashlib.sha256(content).hexdigest() for content in contents]
    with paths[2].open("r+b") as stream:
        stream.truncate(0x1E0001)
    read_limits = []
    original = flash.record._read_file

    def read(path, *, limit):
        read_limits.append((path, limit))
        return original(path, limit=limit)

    monkeypatch.setattr(flash.record, "_read_file", read)
    with pytest.raises(ValueError, match="input is too large"):
        flash.assemble(tmp_path / "out", *paths, bootloader_sha256=hashes[0], partitions_sha256=hashes[1],
                       firmware_sha256=hashes[2])
    assert read_limits[-1] == (paths[2], 0x1E0000)


def test_partition_table_format_size_bound_is_checked_before_entries():
    oversized = b"invalid!" + bytes(0xC00 + 32 - 8)
    with pytest.raises(ValueError, match="partition table.*large"):
        flash.parse_partitions(oversized)
    assert flash.parse_partitions(table().ljust(0xC00, b"\xff"))


def test_assembly_bounds_partition_table_before_parsing(tmp_path):
    oversized = b"invalid!" + bytes(0xC00 + 32 - 8)
    paths, _ = inputs(tmp_path, partitions=oversized)
    with pytest.raises(ValueError, match="input is too large"):
        assemble(tmp_path / "out", *paths)


def test_assembly_hashes_each_input_once(tmp_path, monkeypatch):
    paths, contents = inputs(tmp_path)
    hashes = [hashlib.sha256(content).hexdigest() for content in contents]
    original = hashlib.sha256
    seen = []

    def hashed(data=b""):
        seen.append(data)
        return original(data)

    monkeypatch.setattr(flash.hashlib, "sha256", hashed)
    flash.assemble(tmp_path / "out", *paths, bootloader_sha256=hashes[0], partitions_sha256=hashes[1],
                   firmware_sha256=hashes[2])
    assert [seen.count(content) for content in contents] == [1, 1, 1]
    assert len(seen) == 4


@pytest.mark.parametrize(("package", "digest"), [
    ("pico-d4", "19ffc9107026f85c7141e4d646df06878a07833e7a85064a1c033247d37318cb"),
    ("u4wdh", "f47286011a4fde4f606b70e0da1ef6bb63566c0341a7685b9482e4115de8c068"),
])
def test_efuse_vector(package, digest):
    data = flash.efuse(bytes.fromhex("020000000025"), package)
    assert len(data) == 124
    assert hashlib.sha256(data).hexdigest() == digest


def test_efuse_d0wd_v3_words():
    words = struct.unpack("<31I", flash.efuse(bytes.fromhex("020000000025"), "d0wd-v3"))
    assert words[3] == 0x8200
    assert words[5] == 0x100000


@pytest.mark.parametrize("mib", [8, 16])
def test_assemble_larger_flash_with_application_above_four_mib(tmp_path, mib):
    paths, _ = inputs(tmp_path, partitions=table([("app", 0, 0, 0x500000, 0x10000)]))
    output = tmp_path / "out"
    result = assemble(output, *paths, size=mib * 1024 * 1024)
    assert output.stat().st_size == mib * 1024 * 1024
    assert result.app_offset == 0x500000
    with output.open("rb") as stream:
        stream.seek(result.app_offset)
        assert stream.read(4) == b"\xe9app"
    with pytest.raises(ValueError, match="outside flash"):
        flash.parse_partitions(paths[1].read_bytes())


@pytest.mark.parametrize("mib", [2, 4, 8, 16])
def test_assemble_rejects_partition_past_flash(tmp_path, mib):
    size = mib * 1024 * 1024
    paths, _ = inputs(tmp_path, partitions=table([("app", 0, 0, size - 0x1000, 0x1001)]))
    with pytest.raises(ValueError, match="outside flash"):
        assemble(tmp_path / "out", *paths, size=size)


def test_assemble_rejects_unknown_flash_size(tmp_path):
    paths, _ = inputs(tmp_path)
    with pytest.raises(ValueError, match="size"):
        assemble(tmp_path / "out", *paths, size=5 * 1024 * 1024)


def esp_image(chip_id, contents=b"\x01\x02\x03\x04"):
    header = bytearray(24)
    header[:2] = b"\xe9\x01"
    struct.pack_into("<H", header, 12, chip_id)
    segment = struct.pack("<II", 0x40800000, len(contents)) + contents
    checksum = 0xEF
    for byte in contents:
        checksum ^= byte
    return bytes(header + segment).ljust(47, b"\0") + bytes([checksum])


@pytest.mark.parametrize(("profile", "chip_id", "boot_offset"), [
    ("qemu-esp32c6", 13, 0),
    ("qemu-esp32", 0, 0x1000),
])
def test_flash_assembly_and_raw_validation_for_each_profile(tmp_path, profile, chip_id, boot_offset):
    paths, contents = inputs(tmp_path, esp_image(chip_id),
                             table([("app", 0, 0, 0x30000, 0x10000)]),
                             esp_image(chip_id, b"\x01\x02\x03\x05"))
    output = tmp_path / "out"
    assert assemble(output, *paths, profile=profile).app_offset == 0x30000
    raw = output.read_bytes()
    flash.validate_image(raw, profile=profile)
    assert len(raw) == 4 * 1024 * 1024
    assert raw[boot_offset:boot_offset + len(contents[0])] == contents[0]
    assert raw[0x30000:0x30000 + len(contents[2])] == contents[2]


def test_c6_split_places_app_in_factory_before_ota_with_fresh_otadata(tmp_path):
    partitions = table([*LAYOUT[:3], ("factory", 0, 0, 0x200000, 0x10000)])
    paths, _ = inputs(tmp_path, esp_image(13), partitions, esp_image(13))
    assert assemble(tmp_path / "out", *paths, profile="qemu-esp32c6").app_offset == 0x200000


def test_c6_bootloader_may_end_at_partition_table(tmp_path):
    boot = esp_image(13).ljust(0x8000, b"\xff")
    paths, _ = inputs(tmp_path, boot=boot, firmware=esp_image(13))
    output = tmp_path / "out"
    assemble(output, *paths, profile="qemu-esp32c6")
    assert output.read_bytes()[:0x8000] == boot


@pytest.mark.parametrize(("profile", "boot_chip", "app_chip"), [
    ("qemu-esp32c6", 0, 13),
    ("qemu-esp32c6", 13, 0),
    ("qemu-esp32", 13, 0),
    ("qemu-esp32", 0, 13),
])
def test_split_and_raw_reject_mixed_chips(tmp_path, profile, boot_chip, app_chip):
    paths, contents = inputs(tmp_path, boot=esp_image(boot_chip), firmware=esp_image(app_chip))
    output = tmp_path / "out"
    with pytest.raises(ValueError, match="chip"):
        assemble(output, *paths, profile=profile)
    assert not output.exists()
    raw = bytearray(b"\xff" * (4 * 1024 * 1024))
    boot_offset = 0 if profile == "qemu-esp32c6" else 0x1000
    for offset, content in zip((boot_offset, 0x8000, 0x10000), contents, strict=True):
        raw[offset:offset + len(content)] = content
    with pytest.raises(ValueError, match="chip"):
        flash.validate_image(bytes(raw), profile=profile)


def test_raw_c6_is_not_classic_at_equal_flash_size():
    raw = bytearray(b"\xff" * (4 * 1024 * 1024))
    for offset, content in ((0, esp_image(13)), (0x8000, table()), (0x10000, esp_image(13))):
        raw[offset:offset + len(content)] = content
    with pytest.raises(ValueError, match="chip"):
        flash.validate_image(bytes(raw))


@pytest.mark.parametrize("app", [b"\xe9", bytes(24), esp_image(13)[:-1], esp_image(13)[:-1] + b"\xff"])
def test_c6_requires_an_intact_application_image(tmp_path, app):
    paths, _ = inputs(tmp_path, boot=esp_image(13), firmware=app)
    with pytest.raises(ValueError, match="firmware"):
        assemble(tmp_path / "out", *paths, profile="qemu-esp32c6")


def test_raw_requires_c6_app_segments_to_fit_the_partition():
    raw = bytearray(b"\xff" * (4 * 1024 * 1024))
    partitions = table([("factory", 0, 0, 0x10000, 0x10000)])
    app = bytearray(esp_image(13))
    struct.pack_into("<I", app, 28, 0x10000)
    for offset, content in ((0, esp_image(13)), (0x8000, partitions), (0x10000, app)):
        raw[offset:offset + len(content)] = content
    with pytest.raises(ValueError, match="firmware"):
        flash.validate_image(bytes(raw), profile="qemu-esp32c6")


def test_crc_reference():
    assert flash._crc8(bytes.fromhex("100100c40a24")) == 0xFE


@pytest.mark.parametrize("mac", [b"", bytes(6), b"\x03" + bytes(5), bytes(7)])
def test_efuse_rejects_invalid_mac(mac):
    with pytest.raises(ValueError):
        flash.efuse(mac, "pico-d4")


def test_efuse_rejects_unknown_package():
    with pytest.raises(ValueError):
        flash.efuse(bytes.fromhex("020000000025"), "unknown")
