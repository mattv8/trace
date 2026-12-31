import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tracecad.circuits.garage import rmt as garage_rmt


def test_pinned_pulses():
    assert garage_rmt.pulses() == {"door": 250.0, "light": 250.0, "lock": 2200.0}


def test_invalid_capture_is_rejected(monkeypatch, tmp_path):
    capture = json.loads(Path(garage_rmt.__file__).with_name("rmt_capture.json").read_text())
    capture["outputs"]["door"]["pin"] = 26
    path = tmp_path / "capture.json"
    path.write_text(json.dumps(capture))
    monkeypatch.setattr(garage_rmt, "CAPTURE", path)
    with pytest.raises(ValueError):
        garage_rmt.pulses()


@pytest.mark.parametrize("ticks, rate", [(0, 320), (-1, 320), (320, 0), (True, 320)])
def test_invalid_durations_are_rejected(ticks, rate):
    capture = json.loads(garage_rmt.CAPTURE.read_text())
    capture["outputs"]["door"].update(high_ticks=ticks, ticks_per_ms=rate)
    with pytest.raises(ValueError):
        garage_rmt.validate(capture)


def test_capture_actual_firmware(tmp_path):
    firmware = Path(__file__).resolve().parents[2] / "garage-door-opener"
    if not firmware.exists():
        pytest.skip("adjacent firmware checkout unavailable")
    capture = garage_rmt.capture(firmware, tmp_path)
    assert garage_rmt.validate(capture) == garage_rmt.pulses()
    assert set(capture["source_sha256"]) == {"relay_controller.cpp", "relay_controller.h", "pulse_state.h"}
    pinned = json.loads(garage_rmt.CAPTURE.read_text())
    assert capture["source_sha256"] == pinned["source_sha256"]


@pytest.mark.parametrize(
    "mutation",
    [
        # Preserve total high ticks while inserting a low gap before the last high.
        (
            "waveform[0].level1 = 0; waveform[count].val = 0; "
            "waveform[count].level0 = 1; waveform[count].duration0 = 32767; "
            "waveform[count].duration1 = 1; ++count;"
        ),
        # A zero duration stops hardware before the remaining transmitted items.
        "waveform[0].duration1 = 0;",
        # A zero first half stops hardware before the second half.
        "waveform[0].duration0 = 0;",
    ],
    ids=["low-gap", "early-zero", "zero-first-half"],
)
def test_capture_rejects_invalid_waveform(tmp_path, mutation, capfd):
    firmware = Path(__file__).resolve().parents[2] / "garage-door-opener"
    if not firmware.exists():
        pytest.skip("adjacent firmware checkout unavailable")
    source = tmp_path / "firmware" / "src" / "control"
    source.mkdir(parents=True)
    for name in garage_rmt.SOURCES:
        shutil.copy(firmware / "src" / "control" / name, source / name)
    controller = source / "relay_controller.cpp"
    original = controller.read_text()
    marker = "  return rmt_write_items(output.channel, waveform, count, false) == ESP_OK;"
    assert original.count(marker) == 1
    controller.write_text(original.replace(marker, f"  {mutation}\n{marker}"))
    with pytest.raises(subprocess.CalledProcessError) as error:
        garage_rmt.capture(tmp_path / "firmware", tmp_path)
    assert error.value.cmd == [str(tmp_path / "relay_capture")]
    assert "invalid RMT waveform: expected contiguous high followed by terminator" in capfd.readouterr().err
