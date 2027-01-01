"""Sourced model characterization, separate from unmeasured assumptions.

These values describe exploratory models, not physical measurements or approval.
"""

from .parts import PART_ASSUMPTIONS, PARTS

_MODELS = {
    "aqy212sx": ("AQY212S", ()),
    "lmr36510a": ("LMR36510A", (
        "buck_efficiency", "buck_current_loop_gain", "buck_proportional_gain", "buck_integral_gain",
    )),
    "tps2116": ("TPS2116", ("mux_priority_hysteresis",)),
    "tps63802": ("TPS63802DLAR", ("tps63802_current_gain", "tps63802_feedback_gain", "tps63802_current_ramp")),
    "tps22950": ("TPS22950C", ()),
    "bq24074": ("BQ24074", ()),
    "tps3808g01": ("TPS3808G01", ()),
    "tps389001dser": ("TPS389001DSER", ("tps3890_assertion_delay", "tps3890_sink_resistance")),
    "ap2112": ("AP2112K-3.3", ("ldo_current_limit",)),
    "ss110": ("SS110", ()),
    "smaj33a": ("SMAJ33A", ("tvs_dynamic_resistance",)),
    "fuse0466": ("0466.750NR", ()),
    "tlv803ea29": ("TLV803EA29", ()),
    "tlv803ea29dckr": ("TLV803EA29", ()),
}


def lookup(model: str) -> dict:
    """Return independent copies of documented limits and explicit assumptions."""
    if not isinstance(model, str) or model not in _MODELS:
        raise ValueError("unknown characterization model")
    part, assumptions = _MODELS[model]
    return {
        "part": part,
        "facts": {name: limit._asdict() for name, limit in PARTS[part].items()},
        "assumptions": {name: PART_ASSUMPTIONS[name]._asdict() for name in assumptions},
    }
