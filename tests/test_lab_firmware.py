import json
import os
import subprocess
import sys

import pytest

from tracecad import lab_firmware


def test_backends_are_presence_only(monkeypatch):
    monkeypatch.setattr(lab_firmware.shutil, "which", lambda name: None)
    result = lab_firmware.backends()
    assert {item["name"] for item in result} == {
        "ngspice", "Espressif QEMU", "Renode", "PICSimLab"
    }
    assert all(not item["available"] for item in result)


def test_flash_layout_and_inputs_remain_unchanged(tmp_path):
    images = []
    for name in ("bootloader", "partitions", "firmware"):
        path = tmp_path / name
        path.write_bytes(name.encode())
        images.append(path)
    flash = tmp_path / "flash"
    lab_firmware.make_flash(flash, *images)
    data = flash.read_bytes()
    assert len(data) == 4 * 1024 * 1024
    for offset, image in zip((0x1000, 0x8000, 0x10000), images, strict=True):
        assert data[offset : offset + len(image.read_bytes())] == image.read_bytes()
    assert data[0] == 0xFF


def test_flash_rejects_overlapping_images(tmp_path):
    image = tmp_path / "image"
    image.write_bytes(b"x" * 0x7001)
    with pytest.raises(ValueError):
        lab_firmware.make_flash(tmp_path / "flash", image, image, image)


def test_bounded_runner_discards_serial_and_credentials(tmp_path):
    emulator = tmp_path / "emulator"
    emulator.write_text(
        "#!/bin/sh\n"
        "if [ -n \"$TEST_LAB_SECRET\" ]; then echo app_main; fi\n"
        "echo secret\nexec sleep 10\n"
    )
    emulator.chmod(0o755)
    env = os.environ | {"TEST_LAB_SECRET": "do-not-leak"}
    result = subprocess.run(
        [sys.executable, "-m", "tracecad.lab_firmware", "--qemu", str(emulator),
         "--bootloader", str(emulator), "--partitions", str(emulator),
         "--firmware", str(emulator), "--seconds", "1"],
        capture_output=True, text=True, env=env, timeout=5, check=True,
    )
    report = json.loads(result.stdout)
    assert report["termination"] == "timeout"
    assert report["output_bytes"] > 0
    assert not report["application_marker"]
    assert "secret" not in result.stdout
    assert "do-not-leak" not in result.stderr


def test_output_limit_stops_noisy_emulator(tmp_path):
    emulator = tmp_path / "emulator"
    emulator.write_text("#!/bin/sh\nexec yes private\n")
    emulator.chmod(0o755)
    flash = tmp_path / "flash"
    flash.write_bytes(b"")
    result = lab_firmware.run_emulator(emulator, flash, 5)
    assert result["termination"] == "output_limit"
    assert result["output_bytes"] == lab_firmware.OUTPUT_LIMIT


@pytest.mark.parametrize(("announced_entry", "expected"), [("400805f0", True), ("40080500", False)])
def test_bootloader_handoff_requires_passive_input_pipe_and_matching_entry(
    tmp_path, announced_entry, expected
):
    emulator = tmp_path / "emulator"
    emulator.write_text(
        '#!/bin/sh\n'
        f"if test -p /dev/stdin; then printf 'entry 0x{announced_entry}\\r\\n'; fi\n"
    )
    emulator.chmod(0o755)
    flash = tmp_path / "flash"
    flash.write_bytes(b"\xff" * 0x1000 + b"\xe9\x03\x02\x2f\xf0\x05\x08\x40")

    result = lab_firmware.run_emulator(emulator, flash, 1)

    assert result["output_bytes"] > 0
    assert result["bootloader_marker"] is expected
    assert result["application_marker"] is False
