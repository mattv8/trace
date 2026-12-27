"""Revision-bound, fail-closed qualification of the bounded lab models."""

import hashlib
import itertools
import json
import math
import shutil

from . import evidence, lab
from .engine import Design

_SETTINGS = {"supply", "output", "voltage", "duration_s", "min_v", "max_v"}
_LIMITATION = "Simulation is not physical validation or a manufacturing safety certification."


def _finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _passive_settings(design: dict) -> dict:
    settings = design.get("simulation")
    if not isinstance(settings, dict) or set(settings) != _SETTINGS:
        raise ValueError("Passive simulation requires supply, output, voltage, duration_s, min_v and max_v.")
    for key in ("voltage", "duration_s", "min_v", "max_v"):
        if not _finite(settings[key]):
            raise ValueError(f"Passive {key} must be a finite number.")
    if not 0 <= settings["min_v"] <= settings["max_v"] <= settings["voltage"]:
        raise ValueError("Passive output limits must be ordered and within the supply voltage.")
    lab.PassiveSettings.model_validate({k: v for k, v in settings.items() if k not in ("min_v", "max_v")})
    return settings


def _valid_shape(result: dict) -> bool:
    x, traces = result.get("x"), result.get("traces")
    return (
        isinstance(x, list) and bool(x) and all(_finite(v) for v in x)
        and all(a < b for a, b in itertools.pairwise(x))
        and isinstance(traces, list) and bool(traces)
        and all(isinstance(t, dict) and isinstance(t.get("values"), list)
                and len(t["values"]) == len(x) and all(_finite(v) for v in t["values"])
                for t in traces)
    )


def _run(design: dict, settings: dict, passive: bool) -> tuple[dict, dict | None]:
    try:
        result = lab._analyze(design, settings)
        reasons = []
        if result.get("status") != "simulated":
            reasons.append("Result is not a complete simulation.")
        if result.get("engine") != "ngspice":
            reasons.append("Result is not from the ngspice solver.")
        if not _valid_shape(result):
            reasons.append("Missing, malformed or non-finite axis or traces.")
        checks = result.get("checks")
        if not isinstance(checks, list) or (not passive and not checks):
            reasons.append("Missing checks.")
        elif any(not isinstance(c, dict) or c.get("status") != "pass" for c in checks):
            reasons.append("A check failed or is unknown.")
        summary = {
            "settings": settings, "status": str(result.get("status", ""))[:200],
            "engine": str(result.get("engine", ""))[:200],
            "checks": checks[:30] if isinstance(checks, list) else [],
            "limitations": [str(v)[:500] for v in result.get("limitations", [])[:20]],
            "blockers": reasons,
        }
        return summary, result
    except Exception as error:  # noqa: BLE001 - qualification must fail closed
        return {"settings": settings, "status": "error", "engine": "", "checks": [],
                "limitations": [], "blockers": [f"Simulation error: {type(error).__name__}: {error!s}"[:500]]}, None


def _qualify_stimulus(run: dict, result: dict | None, capture_sha256: str) -> None:
    stimulus = result.get("stimulus") if isinstance(result, dict) else None
    run["stimulus"] = {"status": "rejected"}
    if type(stimulus) is not dict:
        run["blockers"].append("Stimulus is missing or malformed.")
        return
    required = {"kind", "method", "sha256"}
    keys, fields, invalid_names = [], {}, False
    diagnostic = {"status": "rejected"}
    for key, value in itertools.islice(stimulus.items(), 20):
        if type(key) is not str:
            keys.append("<non-string>")
            invalid_names = True
            continue
        key = key[:80]
        keys.append(key)
        if key in required and type(value) is str and len(value) <= 80:
            fields[key] = value
            diagnostic[key] = value
    diagnostic["keys"] = sorted(key[:80] for key in keys)
    run["stimulus"] = diagnostic
    if invalid_names:
        run["blockers"].append("Stimulus has non-string field names.")
        return
    extra = sorted(key[:80] for key in keys if key not in required)
    if extra or len(stimulus) > 20:
        suffix = " (additional keys omitted)" if len(stimulus) > 20 else ""
        run["blockers"].append(f"Stimulus has unexpected keys: {', '.join(extra)}{suffix}."[:500])
        return
    missing = sorted(required - set(keys))
    if missing:
        run["blockers"].append(f"Stimulus is missing required keys: {', '.join(missing)}.")
        return
    invalid = sorted(required - set(fields))
    if invalid:
        run["blockers"].append(f"Stimulus is not the pinned calculation. Invalid fields: {', '.join(invalid)}.")
        return
    gate = evidence.evaluate_stimulus(
        "export-stimulus",
        [{"method": fields["method"], "sha256": fields["sha256"], "interventions": []}],
        capture_sha256=capture_sha256,
    )
    if fields["kind"] != "capture" or not gate.passed:
        details = " ".join(gate.blockers)
        run["blockers"].append(f"Stimulus is not the pinned calculation. {details}".strip()[:500])
        return
    run["stimulus"] = fields


def _check_passive(runs: list[dict], results: list[dict | None], settings: dict) -> None:
    finals = []
    for run, result in zip(runs, results, strict=True):
        mode = run["settings"]["mode"]
        if not result or not _valid_shape(result):
            finals.append(None)
            continue
        traces = result["traces"]
        matching = [t for t in traces if t.get("name") == settings["output"] and t.get("unit") == "V"]
        if len(matching) != 1:
            run["blockers"].append("Expected exactly one output voltage trace.")
            finals.append(None)
            continue
        values, axis = matching[0]["values"], result["x"]
        run["output_v"] = {"min": min(values), "max": max(values), "final": values[-1]}
        tolerance = max(1e-8, settings["voltage"] * 1e-6)
        physical = all(-tolerance <= value <= settings["voltage"] + tolerance for value in values)
        expected_end = settings["duration_s"] if mode == "tran" else settings["voltage"]
        endpoint = math.isclose(axis[-1], expected_end, rel_tol=1e-6, abs_tol=1e-12)
        if mode != "op":
            endpoint = endpoint and len(axis) > 1 and math.isclose(axis[0], 0, abs_tol=1e-12)
        bounded = mode != "tran" or settings["min_v"] <= values[-1] <= settings["max_v"]
        for name, passed in (("Passive physical bounds", physical), ("Analysis endpoint", endpoint),
                             ("Transient final output bounds", bounded)):
            run["checks"].append({"name": name, "status": "pass" if passed else "fail"})
            if not passed:
                run["blockers"].append(f"{name} failed.")
        finals.append(values[-1])
    if len(finals) >= 2 and all(v is not None for v in finals[:2]):
        converged = math.isclose(finals[0], finals[1], rel_tol=1e-5, abs_tol=1e-8)
        runs[1]["checks"].append({"name": "OP/DC convergence", "status": "pass" if converged else "fail"})
        if not converged:
            runs[1]["blockers"].append("OP and DC solutions disagree.")
    else:
        runs[1]["blockers"].append("OP/DC convergence could not be checked.")


def design_digest(design: dict) -> str:
    payload = json.dumps(design, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


# The supervised board with the fingerprint its routing was stamped with, and with the one a save gives it
# once further unused pads are listed as no-connects.
GARAGE_LAYOUTS = frozenset({
    "b2d67a4a627173e2e697aaba8e7582f9d5ea013b89043a53228644df521c23bb",
    "cee6f305718d81cf22977a37cd4ef824b94ed41b478cea9cad8677413ec02d0f",
})


def garage_layout_matches(design: dict) -> bool:
    """Only the supervised board uses extracted feed and reservoir resistances."""
    if not any(part["ref"] == "U7" for part in design["components"]):
        return True
    board = Design.model_validate(design)
    if board.routing is None:
        return False
    # The router fingerprint describes pads and obstacles, not the copper itself.
    geometry = [
        board.width, board.height, board.layers, board.autoroute, board.constraints.model_dump(mode="json"),
        sorted((part.ref, part.x, part.y, part.rotation, part.footprint) for part in board.components),
        board.routing.model_dump(mode="json"),
    ]
    return hashlib.sha256(json.dumps(geometry, sort_keys=True).encode()).hexdigest() in GARAGE_LAYOUTS


def simulate(design: dict, revision: str) -> dict:
    """Run qualifying lab analyses, keeping the returned report bounded."""
    if isinstance(design, dict) and design.get("simulation_spec") is not None:
        # The general spec branch is ahead of the legacy lab profiles.
        from .sim.qualification import qualify

        return qualify(design, revision)
    report = {"revision": revision, "design_sha256": "", "profile": "unsupported",
              "passed": False, "blockers": [], "runs": [], "limitations": [_LIMITATION]}
    try:
        report["design_sha256"] = design_digest(design)
        profile, _, reason = lab._profile(design)
        report["profile"] = profile
        if profile == "garage" and not garage_layout_matches(design):
            report["blockers"].append("Garage layout differs from the board used for copper resistance extraction.")
            return report
        if not shutil.which("ngspice"):
            report["blockers"].append("ngspice is unavailable.")
        capture_sha256 = None
        model = lab.model_named(profile)
        if model is not None:
            capture_sha256 = model.capture_sha256() if model.capture_sha256 is not None else None
            requests = [dict(request) for request in model.qualification]
        elif profile == "passive":
            try:
                passive = _passive_settings(design)
            except (ValueError, TypeError) as error:
                report["blockers"].append(f"Invalid passive simulation settings: {error!s}"[:500])
                return report
            base = {k: passive[k] for k in ("supply", "output", "voltage", "duration_s")}
            requests = [{**base, "mode": mode} for mode in ("op", "dc", "tran")]
        else:
            report["blockers"].append(f"Unsupported profile: {reason}"[:500])
            return report
        if not requests:
            report["blockers"].append("No qualification runs are defined for this circuit model.")
        results = []
        for request in requests:
            run, result = _run(design, request, profile == "passive")
            # The validated settings record identifies each run, including default fault.
            if result and isinstance(result.get("settings"), dict):
                run["settings"] = result["settings"]
            if capture_sha256 is not None:
                try:
                    _qualify_stimulus(run, result, capture_sha256)
                except Exception:  # noqa: BLE001 - every stimulus failure blocks this run
                    run["stimulus"] = {"status": "rejected"}
                    run["blockers"].append("Stimulus examination failed.")
            report["runs"].append(run)
            results.append(result)
        if profile == "passive":
            _check_passive(report["runs"], results, passive)
        for index, run in enumerate(report["runs"], 1):
            run["passed"] = not run["blockers"]
            report["blockers"].extend(f"Run {index}: {reason}" for reason in run["blockers"])
        report["passed"] = not report["blockers"]
    except Exception as error:  # noqa: BLE001 - qualification must fail closed
        try:
            detail = f"Qualification error: {type(error).__name__}: {error!s}"[:500]
        except Exception:  # noqa: BLE001 - even exception formatting can fail
            detail = "Qualification error."
        report["blockers"].append(detail)
    return report
