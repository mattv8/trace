from datetime import date
from itertools import product
from typing import get_args
from urllib.parse import urlparse

import pytest

from tracecad.pcbway_mask import (
    SOURCE_URL,
    VERIFIED_ON,
    Choices,
    CopperWeight,
    MaskColor,
    Process,
    compatible_colors,
    judge,
    published_limits,
    reach_mm,
)

STANDARD = ("green", "blue", "red", "purple")
OTHER = ("black", "white", "yellow", "matte_black", "matte_green", "other")
RULES = (
    ("standard", 1, STANDARD, 0.19),
    ("standard", 1, OTHER, 0.22),
    ("standard", 2, STANDARD, 0.20),
    ("standard", 2, OTHER, 0.22),
    ("standard", 3, STANDARD, 0.25),
    ("standard", 3, ("black", "white"), 0.30),
    ("standard", 3, ("matte_black",), 0.35),
    ("advanced", 1, ("green",), 0.1778),
    ("advanced", 1, ("black",), 0.2286),
    ("advanced", 2, ("green",), 0.2032),
    ("advanced", 2, ("black",), 0.254),
    ("advanced_prototype", 1, ("green",), 0.1524),
    ("advanced_prototype", 1, ("black",), 0.2032),
)
ALL_CHOICES = list(product(
    (None, *get_args(Process)), (None, *get_args(CopperWeight)), (None, *get_args(MaskColor)),
))


@pytest.mark.parametrize("process,weight,colors,minimum", RULES)
def test_published_boundaries(process, weight, colors, minimum):
    for color in colors:
        choices = Choices(process, weight, color)
        limits = published_limits(choices)
        assert len(limits) == 1
        assert limits[0].minimum_mm == minimum
        assert limits[0].colors == (color,)
        assert judge(choices, round(minimum - 0.0001, 6)) == "below"
        assert judge(choices, minimum) is None
        assert judge(choices, round(minimum + 0.0001, 6)) is None


def test_catalog_is_complete_and_sorted():
    limits = published_limits(Choices())
    actual = {(limit.process, limit.outer_copper_oz, limit.colors, limit.minimum_mm) for limit in limits}
    assert actual == set(RULES)
    assert list(limits) == sorted(limits, key=lambda limit: (limit.process, limit.outer_copper_oz, limit.minimum_mm))


@pytest.mark.parametrize(("choices", "gap", "status"), [
    (Choices("standard", 1, "green"), 0.1899, "below"),
    (Choices("standard", 1, "green"), 0.19, None),
    (Choices("standard", 1, "green"), 0.20, None),
    (Choices("standard", 1, "black"), 0.20, "below"),
    (Choices("standard", 1, "black"), 0.2199, "below"),
    (Choices("standard", 1, "black"), 0.22, None),
    (Choices("standard", 1), 0.20, "depends"),
    (Choices("standard", 2, "green"), 0.20, None),
    (Choices("standard", 3, "green"), 0.20, "below"),
    (Choices("standard", 3), 0.24, "below"),
    (Choices(None, 1, "blue"), 0.18, "below"),
    (Choices("standard", 3, "yellow"), 0.34, "unverified"),
    (Choices("standard", 3, "yellow"), 0.35, None),
])
def test_acceptance_cases(choices, gap, status):
    assert judge(choices, gap) == status


@pytest.mark.parametrize("process,weight,color", ALL_CHOICES)
def test_reach_consistency_for_every_choice(process, weight, color):
    choices = Choices(process, weight, color)
    reach = reach_mm(choices)
    assert judge(choices, reach) is None
    assert judge(choices, round(reach - 0.000001, 6)) is not None
    limits = published_limits(choices)
    if limits:
        assert judge(choices, round(min(limit.minimum_mm for limit in limits) - 0.000001, 6)) == "below"
    else:
        assert judge(choices, round(reach - 0.000001, 6)) == "unverified"


@pytest.mark.parametrize(("weight", "minimum"), [(1, 0.22), (2, 0.22), (3, None)])
def test_other_standard(weight, minimum):
    choices = Choices("standard", weight, "other")
    if minimum is None:
        assert published_limits(choices) == ()
        assert judge(choices, 0.349999) == "unverified"
    else:
        assert published_limits(choices)[0].minimum_mm == minimum
        assert judge(choices, minimum) is None


def test_compatible_colors():
    assert compatible_colors(Choices(), 1) == ()
    assert compatible_colors(Choices("standard", 1, "black"), 0.20) == STANDARD
    assert compatible_colors(Choices("standard", 1), 0.22) == tuple(c for c in get_args(MaskColor) if c != "other")
    assert compatible_colors(Choices("standard", 3), 0.30) == (*STANDARD, "black", "white")
    assert compatible_colors(Choices("advanced", 1), 0.2) == ("green",)
    assert compatible_colors(Choices("advanced", 3), 1) == ()


def test_source_metadata():
    assert urlparse(SOURCE_URL).scheme == "https"
    assert date.fromisoformat(VERIFIED_ON).isoformat() == VERIFIED_ON
