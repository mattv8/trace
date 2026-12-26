"""Which firmware run gets which emulator, and which one works now. No threads, files or clocks; the time is handed in."""

from collections.abc import Sequence
from enum import StrEnum

SHORT_NS = 10_000_000_000
# `web` and `worker` may use two processors each, and a qualification needs one.
CORES_OF_A_QUALIFICATION = 5
PLACES_FOR_ONE_EACH = 6


class WaitsFor(StrEnum):
    """Why a run does not work yet, or not now."""

    EMULATOR = "emulator"
    MEMBER = "member"
    LIVE = "live"
    QUALIFICATION = "qualification"
    IMPEDANCE = "impedance"
    TURN = "turn"


def beside_a_qualification(cores: int) -> int:
    """How many other emulators may work while a qualification does."""
    return max(0, cores - CORES_OF_A_QUALIFICATION)


def takes_turns_with_impedance(places: Sequence, cores: int) -> bool:
    """Whether a qualification and an impedance calculation never work at the same time (`exclusive` of Interlock)."""
    long_places = sum("long" in place.serves for place in places)
    return len(places) < PLACES_FOR_ONE_EACH or cores < long_places + 2 + CORES_OF_A_QUALIFICATION
