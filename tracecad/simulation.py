"""Bounded ngspice analysis of explicitly supplied passive networks."""

import math
import os
import re
import shutil
import subprocess
import tempfile


def _number(value: object, name: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be numeric")  # noqa: TRY004 - invalid JSON input
    try:
        value = float(value)
    except (ValueError, OverflowError):
        raise ValueError(f"{name} is out of range") from None
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{name} is out of range")
    return value


def _net(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise ValueError("invalid net name")
    return value


def number(value: object, name: str, minimum: float, maximum: float) -> float:
    return _number(value, name, minimum, maximum)


def net(value: object) -> str:
    return _net(value)


def analyze(design: dict, settings: dict) -> dict:
    """Analyze a two-terminal R/C network; values use ohms and farads."""
    if not isinstance(design, dict) or not isinstance(settings, dict):
        raise ValueError("design and settings must be objects")  # noqa: TRY004 - invalid JSON input
    components = design.get("components")
    if not isinstance(components, list) or not 1 <= len(components) <= 64:
        raise ValueError("expected 1 to 64 components")
    supply = _net(settings.get("supply"))
    output = _net(settings.get("output"))
    if supply == "GND":
        raise ValueError("supply cannot be ground")
    voltage = _number(settings.get("voltage"), "voltage", 0.001, 1000)
    mode = settings.get("mode")
    if mode not in ("op", "dc", "tran"):
        raise ValueError("unsupported mode")
    duration = _number(settings.get("duration_s"), "duration_s", 1e-9, 1000) if mode == "tran" else None
    nodes = {"GND": 0, supply: 1}
    lines = ["Trace passive network"]
    refs = set()
    for index, component in enumerate(components, 1):
        if not isinstance(component, dict):
            raise ValueError("invalid component")  # noqa: TRY004 - invalid JSON input
        ref = component.get("ref")
        if not isinstance(ref, str) or not re.fullmatch(r"[RC][0-9]+", ref) or ref in refs:
            raise ValueError("only unique resistor and capacitor references are supported")
        refs.add(ref)
        pins = component.get("pins")
        if not isinstance(pins, dict) or set(pins) != {"1", "2"}:
            raise ValueError("components must have exactly pins 1 and 2")
        names = [_net(pins[pin]) for pin in ("1", "2")]
        for name in names:
            if name not in nodes:
                nodes[name] = len(nodes)
        raw = component.get("value")
        if isinstance(raw, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", raw):
            raw = float(raw)
        limits = (1e-15, 1e3) if ref[0] == "C" else (1e-3, 1e12)
        value = _number(raw, "component value", *limits)
        lines.append(f"{ref[0]}{index} {nodes[names[0]]} {nodes[names[1]]} {value:.17g}")
    if output not in nodes or supply not in {net for c in components for net in c["pins"].values()}:
        raise ValueError("supply and output must be connected to the network")
    if mode == "tran":
        lines.append(f"V1 1 0 PULSE(0 {voltage:.17g} 0 {duration / 10000:.17g} {duration / 10000:.17g} {duration * 2:.17g} {duration * 4:.17g})")
        command = f"tran {duration / 200:.17g} {duration:.17g} 0 {duration / 200:.17g} uic"
    else:
        lines.append(f"V1 1 0 {voltage:.17g}")
        command = "op" if mode == "op" else f"dc V1 0 {voltage:.17g} {voltage / 200:.17g}"
    vector = "traceout" if output == "GND" else f"v({nodes[output]})"
    lines.extend((".control", "set noaskquit", command))
    if mode == "tran":
        lines.append("linearize")
    if output == "GND":
        lines.append("let traceout = v(1) - v(1)")
    lines.extend((f"print {'time ' if mode == 'tran' else ''}{vector}", "quit", ".endc", ".end"))
    executable = shutil.which("ngspice")
    if not executable:
        return {"status": "unavailable", "reason": "ngspice not installed", "points": []}
    try:
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [executable, "-b"], input="\n".join(lines) + "\n", text=True,
                capture_output=True, timeout=5, check=True, cwd=directory,
                env={"HOME": directory, "LC_ALL": "C", "PATH": os.defpath},
            )
    except (OSError, subprocess.SubprocessError):
        return {"status": "unavailable", "reason": "ngspice failed or timed out", "points": []}
    if re.search(r"(?i)\b(error|singular|failed)\b", result.stderr):
        return {"status": "unavailable", "reason": "ngspice reported an error", "points": []}
    points = []
    for line in result.stdout.splitlines():
        match = re.fullmatch(r"\s*\d+\s+([-+\d.eE]+)\s+([-+\d.eE]+)\s*", line)
        if match:
            x, measured = map(float, match.groups())
            if not math.isfinite(x) or not math.isfinite(measured):
                return {"status": "unavailable", "reason": "non-finite simulation result", "points": []}
            points.append({"x": x, "voltage_v": measured})
    if mode == "op":
        match = re.search(r"(?im)^\s*(?:v\(\d+\)|traceout)\s*=\s*([-+\d.eE]+)", result.stdout)
        if match:
            measured = float(match.group(1))
            if math.isfinite(measured):
                points = [{"x": 0.0, "voltage_v": measured}]
    if not points or len(points) > 201:
        return {"status": "unavailable", "reason": "invalid ngspice output", "points": []}
    return {"status": "simulated", "mode": mode, "points": points}
