"""What the firmware lab takes for granted about the garage firmware: its pads, channels, pulses and fault cases."""

from functools import lru_cache

CHANNEL_PIN = {"door": 25, "light": 27, "lock": 32}
CHANNELS = tuple(CHANNEL_PIN)
RELAY_PINS = tuple(CHANNEL_PIN.values())
TRIGGER_PIN = 25
UNUSED_PIN = 26
TAPPED_PINS = (25, 26, 27, 32)
# Pad, GPIO matrix signal and width in nanoseconds of each command pulse.
PULSES = ((25, 87, 250_000_000), (27, 88, 250_000_000), (32, 89, 2_200_000_000))
MARKERS = ("setup", "initialized", "boot_inhibited", "ready", "unknown",
           "door", "busy", "light", "busy", "lock", "busy", "maintenance", "released", "done")
CONTROLLER_CHECKS = ("setup", "initialized", "boot_inhibited", "ready", "unknown", "door", "light", "lock",
                     "maintenance", "released", "done")
# Pad -> RMT channel, high ticks, low ticks and planned microseconds of the controller fixture's pulse lines.
CONTROLLER_PULSES = {25: (0, 80000, 1, 250000), 27: (1, 80000, 1, 250000), 32: (2, 704000, 0, 2200000)}
# The trigger of every fault case: 125 ms after GPIO25 is first driven high.
FAULT_TRIGGER = "gpio25=H+125000000"
FAULT_CASES = (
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


@lru_cache(maxsize=1)
def acceptance_profile():
    """Construct the legacy contract lazily, after evidence imports have completed."""
    from tracecad.esp32.acceptance_profile import AcceptanceProfile, FaultCase, Pulse

    return AcceptanceProfile(
        version=1, target="native-rmt", sources=("src/main.cpp",),
        pulses=tuple(Pulse(name=name, gpio=gpio, channel=signal - 87, width_ns=width)
                     for name, (gpio, signal, width) in zip(CHANNELS, PULSES, strict=True)),
        unused_pins=(UNUSED_PIN,), markers=MARKERS, min_gap_ns=2_050_000_000, divider=250,
        trigger_gpio=TRIGGER_PIN, trigger_offset_ns=125_000_000,
        faults=tuple(FaultCase(id=name, action=action) for name, action in FAULT_CASES),
    )
