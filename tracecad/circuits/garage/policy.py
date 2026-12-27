import hashlib
import json

from tracecad.engine import Design
from tracecad.lab_models import ExportPolicy

# What decides the copper of the supervised board: size, layers, constraints, the parts in order with their places
# and footprints, the net of every pin, and the saved routing. Values and other text are left out. Once with the
# fingerprint the routing was stamped with, and once with the one a save gives it after unused pads become no-connects.
STAMPED_LAYOUT = "cd3195ac2fce2f31ede6463732fe3a8bf2545e790178c49e15ecd5204d6df8b1"
RESTAMPED_LAYOUT = "3a2546eaf975864a4435474d085e7fafd34a15dbb8f783cb2e29a324a6f09851"
# The pads of its footprints that the supervised design does not list.
UNUSED_PADS = frozenset(
    (ref, pin)
    for ref, pads in {
        "J1": "MP", "J2": "MP", "J3": "A8 B8",
        "U1": "10 12 14 16 17 18 19 20 22 23 24 25 26 28 29 30 31 32 33 34 37 4 5 6 7 9",
        "U4": "1 10 11 12 13 14 15 16 17 18 22 24", "U5": "4",
    }.items()
    for pin in pads.split()
)


def layout_matches(design: dict) -> bool:
    """Only the supervised board uses extracted feed and reservoir resistances."""
    if not any(part["ref"] == "U7" for part in design["components"]):
        return True
    board = Design.model_validate(design)
    if board.routing is None:
        return False
    # Saved routing reaches the board only while its fingerprint fits the pads. The stamped fingerprint fits one
    # no-connect listing; the restamped one also fits when unused pads are listed, and nothing else may change.
    geometry = [
        board.width, board.height, board.layers, board.autoroute, board.constraints.model_dump(mode="json"),
        [(part.ref, part.x, part.y, part.rotation, part.footprint) for part in board.components],
        board.routing.model_dump(mode="json"),
    ]
    pins = sorted((part.ref, pin, net) for part in board.components for pin, net in part.pins.items())
    stamped = hashlib.sha256(json.dumps([*geometry, pins], sort_keys=True).encode()).hexdigest()
    restamped_pins = [(ref, pin, net) for ref, pin, net in pins if net or (ref, pin) not in UNUSED_PADS]
    restamped = hashlib.sha256(json.dumps([*geometry, restamped_pins], sort_keys=True).encode()).hexdigest()
    return stamped == STAMPED_LAYOUT or restamped == RESTAMPED_LAYOUT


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
