import json
import os
import subprocess
import sys

import pytest

from tracecad import lab_firmware
from tracecad.circuits.garage.controller import controller_report


def test_backends_are_presence_only(monkeypatch):
    monkeypatch.setattr(lab_firmware.shutil, "which", lambda name: None)
    result = lab_firmware.backends()
    assert {item["name"] for item in result} == {
        "ngspice", "Trace QEMU", "Renode", "PICSimLab"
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


def test_issi_backing_keeps_firmware_bounded_to_four_mib(tmp_path):
    image = tmp_path / "image"
    image.write_bytes(b"x")
    flash = tmp_path / "flash"
    lab_firmware.make_flash(flash, image, image, image, flash_profile="esp32-issi-16m")
    assert flash.stat().st_size == 16 * 1024 * 1024
    image.write_bytes(b"x" * (lab_firmware.FLASH_SIZE - 0x10000 + 1))
    with pytest.raises(ValueError):
        lab_firmware.make_flash(flash, image, image, image, flash_profile="esp32-issi-16m")


def test_invalid_flash_profile_rejected(tmp_path):
    with pytest.raises(ValueError):
        lab_firmware.make_flash(tmp_path / "flash", tmp_path, tmp_path, tmp_path, flash_profile="other")


def test_controller_observations_require_unique_complete_events():
    checks = ["setup", "initialized", "boot_inhibited", "ready", "unknown", "door", "light",
              "lock", "maintenance", "released", "done"]
    events = ["TRACE_TARGET timed-fake-rmt"]
    events += [f"TRACE_CHECK {name} 1" for name in checks]
    events += [f"TRACE_CHECK {name} 1" for name in ("busy", "active", "idle") for _ in range(3)]
    events += [f"TRACE_WAIT {name} 0 1" for name in ("door", "light", "lock")]
    events += ["TRACE_PULSE 25 0 250 80000 1 250000 250001",
               "TRACE_PULSE 27 1 250 80000 1 250000 250001",
               "TRACE_PULSE 32 2 250 704000 0 2200000 2200001"]
    def report(lines, target="timed-fake-rmt"):
        return controller_report("\n".join(lines).encode(), target)

    assert report(events)["pass"]
    assert not report(events + [events[-1]])["pass"]
    assert not report(events + ["TRACE_PULSE bad"])["pass"]
    assert not report(events[1:])["pass"]
    assert not report(events + [events[0]])["pass"]
    assert not report(events + ["TRACE_TARGET native-rmt"])["pass"]
    mismatch = report(events, "native-rmt")
    assert not mismatch["pass"]
    assert mismatch["model"] == "mock-rmt/guest-clock"
    native = report(["TRACE_TARGET native-rmt"] + events[1:], "native-rmt")
    assert not native["pass"]
    assert native["model"] == "native-rmt/guest-driver"
    assert native["measurement"] == "unsupported"
    report = controller_report(b"TRACE_CHECK secret 1\n", "timed-fake-rmt")
    assert not report["pass"]
    assert "secret" not in str(report)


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
