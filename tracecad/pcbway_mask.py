"""PCBWay's published pad spacing for a solder mask bridge."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, get_args

SOURCE_URL = "https://www.pcbway.com/pcb_prototype/PCB_Solder_mask.html"
VERIFIED_ON = "2026-12-31"

Process = Literal["standard", "advanced", "advanced_prototype"]
CopperWeight = Literal[1, 2, 3]
MaskColor = Literal["green", "blue", "red", "purple", "black", "white", "yellow", "matte_black", "matte_green", "other"]
Status = Literal["below", "depends", "unverified"]

PROCESS_LABELS: dict[Process, str] = {
    "standard": "Standard PCB", "advanced": "Advanced PCB", "advanced_prototype": "Advanced PCB (prototype)",
}


@dataclass(frozen=True)
class Choices:
    """What the project has decided to order. None means not decided."""

    process: Process | None = None
    outer_copper_oz: CopperWeight | None = None
    solder_mask_color: MaskColor | None = None


@dataclass(frozen=True)
class Limit:
    """One published minimum and the colors it covers."""

    process: Process
    outer_copper_oz: CopperWeight
    colors: tuple[MaskColor, ...]
    minimum_mm: float


_COLORS = get_args(MaskColor)
_STANDARD_COLORS = ("green", "blue", "red", "purple")
_OTHER_COLORS = tuple(color for color in _COLORS if color not in _STANDARD_COLORS)
_MM_PER_MIL = Decimal("0.0254")


def _mil(value: int) -> float:
    return float(value * _MM_PER_MIL)


_LIMITS = tuple(sorted((
    Limit("standard", 1, _STANDARD_COLORS, 0.19),
    Limit("standard", 1, _OTHER_COLORS, 0.22),
    Limit("standard", 2, _STANDARD_COLORS, 0.20),
    Limit("standard", 2, _OTHER_COLORS, 0.22),
    Limit("standard", 3, _STANDARD_COLORS, 0.25),
    Limit("standard", 3, ("black", "white"), 0.30),
    Limit("standard", 3, ("matte_black",), 0.35),
    Limit("advanced", 1, ("green",), _mil(7)),
    Limit("advanced", 1, ("black",), _mil(9)),
    Limit("advanced", 2, ("green",), _mil(8)),
    Limit("advanced", 2, ("black",), _mil(10)),
    Limit("advanced_prototype", 1, ("green",), _mil(6)),
    Limit("advanced_prototype", 1, ("black",), _mil(8)),
), key=lambda limit: (limit.process, limit.outer_copper_oz, limit.minimum_mm)))


def published_limits(choices: Choices) -> tuple[Limit, ...]:
    """The published limits that the choices leave possible, with only the chosen color when there is one."""
    return tuple(
        Limit(limit.process, limit.outer_copper_oz,
              (choices.solder_mask_color,) if choices.solder_mask_color else limit.colors, limit.minimum_mm)
        for limit in _LIMITS
        if (choices.process is None or choices.process == limit.process)
        and (choices.outer_copper_oz is None or choices.outer_copper_oz == limit.outer_copper_oz)
        and (choices.solder_mask_color is None or choices.solder_mask_color in limit.colors)
    )


def judge(choices: Choices, gap_mm: float) -> Status | None:
    """Compare a copper gap with the limits. None means that it meets every one that could apply."""
    limits = published_limits(choices)
    if not limits:
        return "unverified" if gap_mm < reach_mm(choices) else None
    passing = sum(gap_mm >= limit.minimum_mm for limit in limits)
    if passing == len(limits):
        return None
    return "depends" if passing else "below"


def reach_mm(choices: Choices) -> float:
    """The gap from which `judge` always returns None."""
    limits = published_limits(choices)
    if not limits:
        limits = tuple(limit for limit in _LIMITS if choices.outer_copper_oz is None
                       or limit.outer_copper_oz == choices.outer_copper_oz) or _LIMITS
    return max(limit.minimum_mm for limit in limits)


def compatible_colors(choices: Choices, gap_mm: float) -> tuple[MaskColor, ...]:
    """Named colors whose limit the gap meets with the chosen process and copper weight. Empty until both are chosen."""
    if choices.process is None or choices.outer_copper_oz is None:
        return ()
    return tuple(color for color in _COLORS if color != "other" and any(
        gap_mm >= limit.minimum_mm
        for limit in published_limits(Choices(choices.process, choices.outer_copper_oz, color))
    ))
