"""The packaged garage-controller fixtures: their designs, their cases, and the checks that fail on purpose."""

import importlib
import sys
from functools import cache
from pathlib import Path

from tracecad.sim import service

SIMULATION_DIR = Path(__file__).resolve().parents[1] / "examples/garage-controller/simulation"
# Each one is explained in "Failing checks in detail" of the README beside the fixtures. All other checks pass.
KNOWN_FAILURES = {
    "loader": {
        ("relay-stuck", "nominal"): {"closure-duration"},
        ("relay-stuck", "contact-short"): {"closure-duration"},
        ("usb-handover", "nominal"): {"buck-after"},
        ("usb-handover", "derated"): {"buck-after"},
        ("auto-reset", "nominal"): {"below-minimum-enabled"},
    },
    "stress": {
        ("decay-12v-heavy", "low-threshold"): {"fuse-i2t"},
        ("usb-transitions-heavy", "low-threshold"): {"fuse-peak"},
        ("usb-transitions-light", "low-threshold"): {"fuse-peak"},
        ("idle-decay", "late-reset"): {"below-minimum-enabled"},
    },
}


@cache
def fixture(name: str) -> dict:
    """The design of `loader` or `stress`. Tests must not change it."""
    sys.path.insert(0, str(SIMULATION_DIR))
    try:
        return importlib.import_module(name).load_design()
    finally:
        sys.path.remove(str(SIMULATION_DIR))


def cases(name: str) -> list[tuple[str, str]]:
    return [(bench["id"], corner["id"]) for bench in fixture(name)["simulation_spec"]["testbenches"] for corner in bench["corners"]]


@cache
def solved(name: str, bench: str, corner: str) -> service.Solution:
    """One case of a fixture, solved once per test run."""
    return service.solve(fixture(name), {"bench": bench, "corner": corner})


def failures(name: str, bench: str, corner: str) -> set[str]:
    return {check["name"] for check in solved(name, bench, corner).checks() if check["status"] != "pass"}
