import hashlib
import json

from tracecad.engine import Design
from tracecad.lab_models import ExportPolicy

# The supervised board with the fingerprint its routing was stamped with, and with the one a save gives it
# once further unused pads are listed as no-connects.
LAYOUTS = frozenset({
    "b2d67a4a627173e2e697aaba8e7582f9d5ea013b89043a53228644df521c23bb",
    "cee6f305718d81cf22977a37cd4ef824b94ed41b478cea9cad8677413ec02d0f",
})


def layout_matches(design: dict) -> bool:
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
    return hashlib.sha256(json.dumps(geometry, sort_keys=True).encode()).hexdigest() in LAYOUTS


def run_reasons(runs: object) -> list[str]:
    from .model import GARAGE_QUALIFICATION, GarageSettings

    expected = [GarageSettings.model_validate(request).model_dump() for request in GARAGE_QUALIFICATION]
    if not isinstance(runs, list) or any(not isinstance(run, dict) for run in runs):
        return ["simulation: garage run inventory does not match current policy"]
    if [run.get("settings") for run in runs] != expected:
        return ["simulation: garage run inventory does not match current policy"]
    reasons = []
    for index, run in enumerate(runs, 1):
        scenario = run["settings"]["scenario"]
        required = {"Source handover", "Handover continuity"} if scenario in {
            "handover", "handover_command"
        } else set()
        if scenario == "handover_command":
            required.add("Command pulse width")
        checks = run.get("checks")
        if required and (not isinstance(checks, list) or any(
            sum(isinstance(check, dict) and check.get("name") == name
                and check.get("status") == "pass" for check in checks) != 1
            for name in required
        )):
            reasons.append(f"simulation: run {index} missing required garage policy checks")
    return reasons


def blockers(design: dict) -> list[str]:
    return [] if layout_matches(design) else ["Garage layout differs from the board used for copper resistance extraction."]


def design_reasons(design: dict, profile: object) -> list[str]:
    reasons = []
    if profile != "garage":
        reasons.append("simulation: profile does not match the garage circuit")
    if not layout_matches(design):
        reasons.append("simulation: garage layout does not match extracted copper")
    return reasons


EXPORT = ExportPolicy(blockers=blockers, design_reasons=design_reasons, run_reasons=run_reasons)
