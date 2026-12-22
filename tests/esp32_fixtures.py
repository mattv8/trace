"""Shared ESP32 observation fixtures for the Tier A and fault scenario tests."""

from tracecad import pintrace
from tracecad.esp32 import tap

MARKERS = ("setup", "initialized", "boot_inhibited", "ready", "unknown", "door", "busy",
           "light", "busy", "lock", "busy", "maintenance", "released", "done")
UART = "\n".join(["TRACE_TARGET native-rmt", *(f"TRACE_CHECK {name} 1" for name in MARKERS),
                  *(f"TRACE_WAIT {name} 0 123" for name in ("door", "light", "lock"))]) + "\n"
SPECS = ((25, 87, 1_000_000_000, 250_000_000),
         (27, 88, 3_400_000_000, 250_000_000),
         (32, 89, 5_800_000_000, 2_200_000_000))


def good_run(shift=0):
    from tracecad.esp32.scenarios import Run

    events = []
    for pin, signal, start, width in SPECS:
        # The guest's write starts the transmission (cpu-timed rising edge); the peripheral timer ends it.
        for time, drive, source, timing in ((start - 500_000_000 + shift, "low", "gpio", "cpu"),
                                            (start + shift, "high", f"sig{signal}", "cpu"),
                                            (start + width + shift, "low", f"sig{signal}", "peripheral")):
            events.append({"t_ns": time, "gpio": pin, "drive": drive, "pull": "none",
                           "source": source, "timed_by": timing})
    data = {"schema": "trace.pin-trace/1", "time_base": "virtual_ns",
            "producer": {"backend": "qemu", "method": "emulated-peripheral"},
            "duration_ns": 9_000_000_000, "pins": [25, 26, 27, 32],
            "initial": {str(pin): {"drive": "unknown", "pull": "none"} for pin in (25, 26, 27, 32)},
            "events": sorted(events, key=lambda e: e["t_ns"]),
            # Every boot starts the APP CPU once, before the guest configures the relay pads.
            "resets": [{"t_ns": 363_811_176, "cause": "SW_CPU", "scope": "app-cpu", "injected_by": "firmware"}],
            "audits": {str(pin): {"register_writes": 0} for pin in (25, 26, 27, 32)},
            "interventions": [], "circuit": None, "limitations": []}
    return Run(decoded=tap.Decoded(trace=pintrace.PinTrace.model_validate(data), unmodelled=[],
                                   truncated=False, dropped_tail=""), uart=UART, status="ended")


def initial_pads(**states):
    """The tap's block for all 40 pads at time zero; a state is given as g4="L N" and the others float."""
    return "".join(f"P 0 {gpio} {states.get(f'g{gpio}', 'Z N')} gpio p\n" for gpio in range(40))
