"""Pin the firmware profile and its existing consumer bindings."""

import importlib

from tracecad import evidence
from tracecad.circuits.garage import rmt
from tracecad.esp32 import accept_faults, scenarios, tap

CHANNEL_PIN = {"door": 25, "light": 27, "lock": 32}
PULSES = ((25, 87, 250_000_000), (27, 88, 250_000_000), (32, 89, 2_200_000_000))
MARKERS = ("setup", "initialized", "boot_inhibited", "ready", "unknown",
           "door", "busy", "light", "busy", "lock", "busy", "maintenance", "released", "done")
CHECKS = ("setup", "initialized", "boot_inhibited", "ready", "unknown", "door", "light", "lock",
          "maintenance", "released", "done")
CONTROLLER_PULSES = {25: (0, 80000, 1, 250000), 27: (1, 80000, 1, 250000),
                     32: (2, 704000, 0, 2200000)}
CASES = (
    ("A6-pro", "stall=pro"),
    ("A6-app", "stall=app"),
    ("A6-both", "stall=both"),
    ("A7-dig", "reset=dig"),
    ("A7-mwdt0-sys", "reset=mwdt0-sys"),
    ("A7-mwdt1-sys", "reset=mwdt1-sys"),
    ("A7-mwdt0-cpu", "reset=mwdt0-cpu"),
    ("A7-mwdt1-cpu", "reset=mwdt1-cpu"),
    ("A7-rtcwdt-sys", "reset=rtcwdt-sys"),
    ("A7-rtcwdt-rtc", "reset=rtcwdt-rtc"),
    ("A7-poweron", "reset=poweron"),
    ("A8", "brownout"),
    ("A9-gpio-out", "poke=gpio.out.25=0"),
    ("A9-gpio-enable", "poke=gpio.enable.25=0"),
    ("A9-gpio-out-sel", "poke=gpio.out_sel.25=256"),
    ("A9-idle-level", "poke=rmt.idle_level.0=1"),
    ("A9-end-marker", "poke=rmt.end_marker.0=0"),
)


def test_profile_constants():
    profile = importlib.import_module("tracecad.circuits.garage.firmware")
    assert profile.CHANNEL_PIN == CHANNEL_PIN
    assert list(profile.CHANNEL_PIN) == ["door", "light", "lock"]
    assert profile.CHANNELS == ("door", "light", "lock")
    assert profile.RELAY_PINS == (25, 27, 32)
    assert profile.TRIGGER_PIN == 25
    assert profile.UNUSED_PIN == 26
    assert profile.TAPPED_PINS == (25, 26, 27, 32)
    assert profile.PULSES == PULSES
    assert profile.MARKERS == MARKERS
    assert profile.CONTROLLER_CHECKS == CHECKS
    assert profile.CONTROLLER_PULSES == CONTROLLER_PULSES
    assert profile.FAULT_TRIGGER == "gpio25=H+125000000"
    assert profile.FAULT_CASES == CASES


def test_existing_consumer_values():
    assert evidence.FAULT_RELAY_PINS == (25, 27, 32)
    assert evidence.FAULT_TRIGGER_PIN == 25
    assert scenarios.PINS == (25, 26, 27, 32)
    assert scenarios._RELAY_PINS == (25, 27, 32)
    assert scenarios._PULSES == PULSES
    assert scenarios._MARKERS == MARKERS
    assert tap._SEQUENCE_PADS == (25, 27, 32)
    assert accept_faults.TRIGGER == "gpio25=H+125000000"
    assert [tuple(case) for case in accept_faults.CASES] == list(CASES)
    assert rmt.PINS == CHANNEL_PIN
    assert list(rmt.PINS) == ["door", "light", "lock"]
