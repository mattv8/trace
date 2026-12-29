"""The packaged garage-controller fixtures: their designs, their cases, and the checks that fail on purpose."""

import importlib
import math
import sys
from functools import cache
from pathlib import Path

from tracecad.sim import service
from tracecad.sim.backends import ngspice

SIMULATION_DIR = Path(__file__).resolve().parents[1] / "examples/garage-controller/simulation"

# Independent of the fixture builders: each bench specifies its corners and (minimum, maximum) by check.
NOMINAL = ("nominal",)
DRIVES = ("nominal", "weak-drive", "strong-drive")
SUPPLIES = ("nominal", "derated")
LOW_THRESHOLD = ("low-threshold",)
OPEN = (None, 1e-6)
IDLE = {"door-idle": OPEN, "light-idle": OPEN, "lock-idle": OPEN}
DOOR_NEIGHBORS = {"light-stays-open": OPEN, "lock-stays-open": OPEN}
CONTACT = {"led-on": (0.003, None), "contact-on": (0.001, None), "contact-release": OPEN, "one-closing": (1, 1)}
PULSE = {**CONTACT, "command-duration": (0.247, 0.253)}
DOOR = {**PULSE, **DOOR_NEIGHBORS}

RAIL = (3.0, 3.6)
HIGH = (2.475, None)
LOW = (None, 0.6)
POWER = {
    "supply-maximum": (None, 3.6), "below-minimum-enabled": (None, 0.001),
    "fuse-i2t": (None, 0.0276), "fuse-margin": (None, 0.14),
}
RUNNING = {**POWER, "controller-supplied": RAIL, "controller-released": HIGH}
STEADY = {**RUNNING, "supply-holds": (3.0, None)}
STARTUP = {**STEADY, **IDLE, "nominal-rail": RAIL}
DECAY = {**RUNNING, **IDLE, "rail-before-cutoff": RAIL, "rail-off": LOW, "reset-asserted": LOW}
RESET_IDLE = {**STEADY, **IDLE, "en-level": HIGH, "boot-level": HIGH}
STRESS_DECAY = {**RUNNING, "fuse-peak": (None, 2.0), "rail-before-cutoff": RAIL}
TRANSITIONS = {**RUNNING, "fuse-peak": (None, 2.0), "handover-minimum": (3.0, None)}

EXPECTED = {
    "loader": {
        "door-command": (DRIVES, DOOR),
        "light-command": (DRIVES, {**PULSE, "door-stays-open": OPEN, "lock-stays-open": OPEN}),
        "lock-command": (DRIVES, {
            **CONTACT, "door-stays-open": OPEN, "light-stays-open": OPEN, "command-duration": (2.2 - 0.003, 2.2 + 0.003),
        }),
        "relay-idle": (NOMINAL, IDLE),
        "relay-interrupted": (NOMINAL, {**DOOR_NEIGHBORS, "two-pulses": (2, 2), "contact-release": OPEN}),
        "relay-stuck": (("nominal", "led-open", "contact-open", "contact-short"), {
            **DOOR_NEIGHBORS, "closure-duration": (None, 0.25),
        }),
        "input-reverse": (SUPPLIES, {**POWER, **IDLE, "reverse-protection": (None, 1.0), "controller-stays-off": LOW}),
        "input-inrush": (SUPPLIES, STARTUP),
        "startup": (SUPPLIES, STARTUP),
        "usb-handover": (SUPPLIES, {
            **STEADY, **IDLE, "handover-minimum": (3.0, None), "handover-before": RAIL, "handover-after": RAIL,
            "usb-present": (4.5, 5.1), "buck-before": RAIL, "buck-after": (None, 1.0),
        }),
        "brownout": (SUPPLIES, DECAY),
        "slow-decay": (SUPPLIES, DECAY),
        "auto-reset": (NOMINAL, RESET_IDLE),
        "auto-reset-both-low": (NOMINAL, RESET_IDLE),
        "auto-reset-boot-select": (NOMINAL, {**STEADY, **IDLE, "en-level": HIGH, "boot-level": LOW}),
        "auto-reset-reset-request": (NOMINAL, {
            **POWER, **IDLE, "en-level": LOW, "boot-level": HIGH, "controller-supplied": RAIL,
            "supply-holds": (3.0, None), "controller-held-in-reset": LOW,
        }),
    },
    "stress": {
        "decay-12v-heavy": (LOW_THRESHOLD, STRESS_DECAY),
        "decay-12v-light": (LOW_THRESHOLD, STRESS_DECAY),
        "decay-30v-heavy": (LOW_THRESHOLD, STRESS_DECAY),
        "decay-30v-light": (LOW_THRESHOLD, STRESS_DECAY),
        "usb-transitions-heavy": (LOW_THRESHOLD, TRANSITIONS),
        "usb-transitions-light": (LOW_THRESHOLD, TRANSITIONS),
        "usb-only": (NOMINAL, {
            **STEADY, "cc1": (0.35, 0.5), "cc2": (0.35, 0.5), "vbus-sense": (3.2, 3.6), "mux-primary-reverse": (-0.001, None),
        }),
        "tvs-disturbance": (NOMINAL, {
            **STEADY, "tvs-current": (None, -0.001), "protected-clamp": (36.7, 53.3), "fuse-peak": (None, 2.0),
        }),
        "door-stress": (NOMINAL, DOOR),
        "door-weak": (NOMINAL, DOOR),
        "door-strong": (NOMINAL, DOOR),
        "weak-start": (("nominal", "fast-monitor"), {**POWER, "rail-up-within-90-ms": RAIL}),
        "idle-decay": (("nominal", "late-reset", "late-reset-busy"), {**RUNNING, "rail-before-cutoff": RAIL}),
        "accessory-insertion": (("nominal", "stiff-30v", "weak-supply"), {
            "insertion-arrived": (19.0, None), "insertion-i2t": (None, 0.010488), "converter-input": (None, 65.0),
        }),
        "usb-retention": (("nominal", "large-storage"), {**STEADY, "buck-discharged": (None, 1.0)}),
        "powered-bridge": (NOMINAL, {**STEADY, "en-level": HIGH, "boot-level": HIGH}),
    },
}


def measure(probe: str, metric: str, requirement: str, **fields) -> dict:
    return {"probe": probe, "metric": metric, "requirement": requirement, **fields}


def command(channel: str, release: float, drive: str = "relay-drive") -> dict:
    contact = f"{channel}-contact"
    return {
        "led-on": measure(f"{channel}-led", "at", drive, at=0.020),
        "contact-on": measure(contact, "at", "relay-contact", at=0.020),
        "contact-release": measure(contact, "at", "relay-contact", at=release),
        "command-duration": measure(contact, "longest_above", "relay-contact", threshold=0.001),
        "one-closing": measure(contact, "pulse_count", "relay-contact", threshold=0.001),
    }


# A passing limit is meaningful only for the specified signal, threshold and interval.
MEASUREMENTS = {
    **{f"{channel}-{state}": measure(f"{channel}-contact", "peak_abs", "relay-idle")
       for channel in ("door", "light", "lock") for state in ("idle", "stays-open")},
    "two-pulses": measure("door-contact", "pulse_count", "relay-contact", threshold=0.001),
    "closure-duration": measure("door-contact", "longest_above", "stuck-closure", threshold=0.001),
    "supply-maximum": measure("rail", "max", "supply"),
    "below-minimum-enabled": measure("rail", "below_while_enabled", "reset-latency",
                                     threshold=3.0, reference="en", reference_threshold=0.6),
    "fuse-i2t": measure("fuse", "i2t", "fuse"),
    "fuse-margin": measure("fuse-melting", "max", "fuse-heat"),
    "fuse-peak": measure("fuse", "peak_abs", "stress-fuse"),
    "reverse-protection": measure("protected", "peak_abs", "reverse"),
    "controller-stays-off": measure("rail", "peak_abs", "supply"),
    "controller-supplied": measure("rail", "at", "supply", at=0.249),
    "controller-released": measure("en", "at", "reset-levels", at=0.249),
    "controller-held-in-reset": measure("en", "max", "reset-levels"),
    "supply-holds": measure("rail", "min", "supply", start=0.250),
    "nominal-rail": measure("rail", "last", "supply"),
    "handover-before": measure("rail", "at", "supply", at=0.240),
    "handover-after": measure("rail", "last", "supply"),
    "usb-present": measure("usb", "last", "supply"),
    "buck-before": measure("buck", "at", "supply", at=0.240),
    "buck-after": measure("buck", "last", "discharge"),
    "rail-before-cutoff": measure("rail", "at", "supply", at=0.240),
    "rail-off": measure("rail", "last", "discharge"),
    "reset-asserted": measure("en", "last", "reset-levels"),
    "en-level": measure("en", "last", "reset-levels"),
    "boot-level": measure("boot", "last", "reset-levels"),
    "cc1": measure("cc1", "last", "stress-usb"),
    "cc2": measure("cc2", "last", "stress-usb"),
    "vbus-sense": measure("vbus-sense", "last", "stress-usb"),
    "mux-primary-reverse": measure("mux-primary", "min", "stress-reverse"),
    "tvs-current": measure("tvs", "min", "stress-clamp", start=0.250, stop=0.252),
    "protected-clamp": measure("protected", "max", "stress-clamp"),
    "rail-up-within-90-ms": measure("rail", "at", "stress-start", at=0.100),
    "insertion-arrived": measure("protected", "last", "insertion-condition"),
    "insertion-i2t": measure("fuse", "i2t", "stress-insertion"),
    "converter-input": measure("protected", "max", "stress-insertion"),
    "buck-discharged": measure("buck", "last", "stress-retention"),
}
BENCH_MEASUREMENTS = {
    "door-command": command("door", 0.285),
    "light-command": command("light", 0.285),
    "lock-command": command("lock", 2.2 + 0.035),
    **{bench: command("door", 0.285, "stress-relay") for bench in ("door-stress", "door-weak", "door-strong")},
    "relay-interrupted": {"contact-release": measure("door-contact", "at", "relay-contact", at=0.335)},
    "usb-handover": {"handover-minimum": measure("rail", "min", "supply", start=0.240, stop=0.300)},
    **{bench: {"handover-minimum": measure("rail", "min", "stress-handover", start=0.200)}
       for bench in ("usb-transitions-heavy", "usb-transitions-light")},
    "tvs-disturbance": {
        "controller-supplied": measure("rail", "at", "supply", at=0.300),
        "controller-released": measure("en", "at", "reset-levels", at=0.300),
        "supply-holds": measure("rail", "min", "supply", start=0.300),
    },
}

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


def assert_declarations(bench: str, assertions: list[dict], limits: dict) -> None:
    measurements = MEASUREMENTS | BENCH_MEASUREMENTS.get(bench, {})
    names = {row.get("id") for row in assertions}
    assert names == limits.keys(), (bench, "id", names ^ limits.keys())
    seen = set()
    for row in assertions:
        key = row["id"]
        assert key not in seen, (bench, key, "duplicate id")
        seen.add(key)
        low, high = limits[key]
        expected = {"id": key, **measurements[key]}
        if low is not None:
            expected["minimum"] = low
        if high is not None:
            expected["maximum"] = high
        assert row.keys() == expected.keys(), (bench, key, row.keys() ^ expected.keys())
        for field, value in expected.items():
            assert row[field] == value, (bench, key, field, row[field], value)


@cache
def fixture(name: str) -> dict:
    """The design of `loader` or `stress`. Tests must not change it."""
    sys.path.insert(0, str(SIMULATION_DIR))
    try:
        design = importlib.import_module(name).load_design()
    finally:
        sys.path.remove(str(SIMULATION_DIR))
    benches = design["simulation_spec"]["testbenches"]
    actual = [(bench["id"], corner["id"]) for bench in benches for corner in bench["corners"]]
    assert sorted(actual) == sorted(cases(name)), (name, set(actual) ^ set(cases(name)))
    for bench in benches:
        _, limits = EXPECTED[name][bench["id"]]
        assert_declarations(bench["id"], bench["assertions"], limits)
    return design


def cases(name: str) -> list[tuple[str, str]]:
    return [(bench, corner) for bench, (corners, _) in EXPECTED[name].items() for corner in corners]


# These tests judge circuit results; the 20 s limit protects the server, and CI runners differ >2x in speed.
def solve_design(design: dict, bench: str, corner: str = "nominal") -> service.Solution:
    return service.solve(design, {"bench": bench, "corner": corner}, ngspice.MAX_TIMEOUT_SECONDS)


@cache
def solved(name: str, bench: str, corner: str) -> service.Solution:
    """One case of a fixture, solved once per test run."""
    return solve_design(fixture(name), bench, corner)


def assert_case_checks(name: str, bench: str, corner: str) -> None:
    solution = solved(name, bench, corner)
    _, limits = EXPECTED[name][bench]
    assert_declarations(bench, solution.bench["assertions"], limits)
    checks = solution.checks()
    failures = KNOWN_FAILURES[name].get((bench, corner), set())
    names = {check["name"] for check in checks}
    assert names == limits.keys(), names ^ limits.keys()
    assert checks and len(checks) == len(names), "empty or duplicate checks"
    for check in checks:
        key = check["name"]
        assert (check["minimum"], check["maximum"]) == limits[key], check
        assert check["status"] == ("fail" if key in failures else "pass"), check
    for trace in solution.wave["traces"]:
        assert all(map(math.isfinite, trace["values"])), trace["name"]
