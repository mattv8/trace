"""Timing values of the general waits, each with what it is for and why it has its value.

A suite keeps its own durations in its driver; the runner never sends a duration.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Constant:
    name: str
    value: float
    unit: str
    reason: str


CONSTANTS = (
    Constant("ratio_min", 0.6, "virtual s per wall s",
             "the slowest whole-run ratio the waits are sized for: a virtual interval is covered by its wall length at "
             "this ratio, so a slower host still covers the virtual time"),
    Constant("poll", 0.2, "s (wall)",
             "how often the driver looks at the UART and the MQTT receipts while it waits"),
    Constant("run_margin", 60, "s (wall)",
             "slack beyond the run's wall bound, before the driver gives up on the emulator"),
    Constant("uart_connect_timeout", 120, "s (wall)",
             "how long the driver waits for the emulator to create its serial socket at launch"),
    Constant("uart_banner_wait", 10, "s (wall)",
             "how long the driver waits for the first reset banner: the emulator prints it about 1.7 s after launch in "
             "the real runs, and 10 s is several times that"),
    Constant("control_wait", 300, "s (wall)",
             "how long a script waits for the runner's reply to a control request. Chosen; not measured"),
)

BY_NAME = {constant.name: constant for constant in CONSTANTS}


def value(name: str) -> float:
    return BY_NAME[name].value


def wall_seconds(virtual_seconds: float) -> float:
    """Wall seconds that cover a virtual interval at the slowest measured ratio."""
    return virtual_seconds / value("ratio_min")
