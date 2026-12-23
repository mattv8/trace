"""Native garage solver predictions for predeclared, non-qualifying comparisons.

Call ``solver_prediction(design, settings, pulses, inputs, channels, board=path)`` before
capture, then create a GaragePlan using its digests, conditions and channel
declarations. Store GaragePlan.digest independently. At comparison call
``compare_frozen(plan, captures, predictions, independently_stored_digest)``.
Captures must be independent measurements, not solver-generated fixtures.
This cannot prove acquisition independence or validate the physical model.
Point characterization is held constant despite transient conditions.
"""

import hashlib
import hmac
import json
from pathlib import Path

import sexpdata

from tracecad.garage_sensitivity import Input, predict
from tracecad.sim.garage_correlation import GaragePlan, compare_garage
from tracecad.sim.measurements import Capture, Channel, Prediction
from tracecad.sim.parity import board_parity

_VECTORS = {
    ("supply", "3V3"): ("v(3V3)", "V"),
    ("supply", "ACC_IN"): ("v(ACC_IN)", "V"),
    ("handover", "MUX_PR1"): ("v(MUX_PR1)", "V"),
    ("en", "EN"): ("v(EN)", "V"),
    ("converter_input_voltage", "buck_input_voltage"): ("v(ACC_PROTECTED)", "V"),
    ("converter_input_current", "buck_input_branch_current"): ("i(Vbuckin)", "A"),
    ("converter_output_voltage", "buck_output_voltage"): ("v(BUCK_3V3)", "V"),
    ("converter_output_current", "buck_inductor_current"): ("i(Vl1)", "A"),
    **{("gpio", f"gpio_{name}"): (f"v(gpio_{name})", "V") for name in ("door", "light", "lock")},
    **{("contact_current", f"contact_{name}"): (f"i(Vloop_{name})", "A")
       for name in ("door", "light", "lock")},
    **{("contact", f"contact_voltage_{name}"): (f"v({name.upper()}_A,{name.upper()}_B)", "V")
       for name in ("door", "light", "lock")},
}


def _digest(value: object) -> str:
    body = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(body.encode()).hexdigest()


def solver_prediction(design: dict, settings: dict, pulses: dict[str, float],
                      inputs: list[Input], channels: tuple[tuple[str, Channel], ...], *, board: Path) -> Prediction:
    """Run nominal ngspice and bind explicit named channels to native vectors."""
    if not isinstance(board, Path):
        raise TypeError("board must be a KiCad PCB Path")
    findings = board_parity(design, board)
    if any(finding.get("severity") == "error" for finding in findings):
        raise ValueError("board parity error")
    data = board.read_bytes()
    root = sexpdata.loads(data.decode("utf-8"))
    if any(isinstance(node, list) and len(node) > 1 and str(node[0]) == "footprint"
           and str(node[1]).startswith("SCHEMATIC-REVIEW-ONLY:") for node in root):
        raise ValueError("board contains placeholder footprints")
    if not any(isinstance(node, list) and node and str(node[0]) in ("segment", "arc", "via")
               for node in root):
        raise ValueError("board has no routed copper")
    if board_parity(design, board) != findings or board.read_bytes() != data:
        raise ValueError("board changed during parity check")
    board_digest = hashlib.sha256(data).hexdigest()
    for item in inputs:
        series = item.series
        if series.parameter == "feed_r" and series.provenance == "calculation" and series.route is None:
            raise ValueError("calculated feed needs routed board identity")
        if series.route is not None and series.route.board_sha256 != board_digest:
            raise ValueError("routed feed does not match prediction board")
    if not isinstance(channels, tuple) or not channels:
        raise ValueError("channels must be a nonempty tuple")
    bindings = []
    for kind, channel in channels:
        if not isinstance(channel, Channel) or (kind, channel.net) not in _VECTORS:
            raise ValueError("unsupported channel")
        vector, unit = _VECTORS[kind, channel.net]
        if channel.unit != unit:
            raise ValueError("unsupported channel unit")
        bindings.append((channel, vector))
    run = predict(design, settings, pulses, inputs).runs[0]
    if any(vector not in run.vectors for _, vector in bindings):
        raise ValueError("unsupported solver vector")
    model_digest = _digest({"deck": run.deck, "parameters": run.parameters_json,
                            "characterization": run.characterization_json,
                            "solver_version": run.solver_version, "note": run.numerical_note})
    conditions = (("solver_conditions_sha256", hashlib.sha256(run.conditions_json.encode()).hexdigest()),)
    return Prediction(model_digest, board_digest, run.vectors["time"],
                      tuple((channel.net, run.vectors[vector]) for channel, vector in bindings),
                      tuple((channel.net, channel.unit) for channel, _ in bindings), conditions)


def compare_frozen(frozen: GaragePlan, captures: tuple[Capture, ...],
                   predictions: dict[str, Prediction], frozen_digest: str) -> dict:
    """Require the independently stored plan digest before inspecting captures."""
    if not isinstance(frozen, GaragePlan) or not isinstance(frozen_digest, str) or not hmac.compare_digest(
        frozen.digest, frozen_digest
    ):
        raise ValueError("frozen plan anchor mismatch")
    for declaration in frozen.declarations:
        for kind, channel in declaration.channels:
            binding = _VECTORS.get((kind, channel.net))
            if binding is None or binding[1] != channel.unit:
                raise ValueError("unsupported channel binding")
    return compare_garage(frozen, captures, predictions, expected_digest=frozen_digest)
