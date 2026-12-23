"""Apply bounded component variations to resolved model manifests."""

import math
from copy import deepcopy

from .contracts import Corner


def apply_variations(ref: str, manifest: dict, corner: Corner | dict) -> dict:
    """Return a varied copy, using 25 °C as the nominal temperature."""
    if isinstance(corner, dict):
        corner = Corner.model_validate(corner)
    result = deepcopy(manifest)
    variation = corner.variations.get(ref)
    if variation is None:
        return result
    unsupported = [name for name in ("esl_h", "bias", "temperature") if getattr(variation, name) is not None]
    if unsupported:
        raise ValueError(f"no model for the variation: {', '.join(unsupported)}")
    temperature = corner.temperature_c if corner.temperature_c is not None else 25
    factor = (1 + (variation.tolerance_pct or 0) / 100) * (variation.derating or 1)
    factor *= 1 + (variation.tempco_ppm or 0) * (temperature - 25) / 1_000_000
    if factor <= 0 or not math.isfinite(factor):
        raise ValueError("invalid effective variation factor")
    if any(value is not None for value in (variation.tolerance_pct, variation.derating, variation.tempco_ppm)):
        value = result.get("parameters", {}).get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError("variation requires a positive nominal value")
        effective = value * factor
        if not math.isfinite(effective) or effective <= 0:
            raise ValueError("invalid effective value")
        result["parameters"]["value"] = effective
    for name in ("esr_ohm", "saturation_a"):
        value = getattr(variation, name)
        if value is not None:
            result[name] = value
    return result
