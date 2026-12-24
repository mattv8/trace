"""Apply bounded component variations to resolved model manifests."""

import math
from copy import deepcopy
from itertools import pairwise

from .contracts import Corner, Variation

NOMINAL_TEMPERATURE_C = 25
_BIAS_LIMITATION = {
    "capacitor": "Capacitance follows the supplied DC-bias curve only: no hysteresis, frequency or AC-level dependence.",
    "inductor": "Inductance follows the supplied DC-current curve only: no core loss, hysteresis or frequency dependence.",
}
# A range check resolves a millionth of the end of the data. It takes the difference of two node voltages, each rounded
# at about 1e-16 of a common voltage, so shorter data than these would be judged by rounding.
_SHORTEST_BIAS = {"capacitor": (1e-3, "V"), "inductor": (1e-6, "A")}


def _ratio_at(curve: list[list[float]], celsius: float) -> float:
    """Interpolate a temperature curve, refusing to extrapolate it."""
    if not curve[0][0] <= celsius <= curve[-1][0]:
        raise ValueError(f"{celsius:g} °C is outside the supplied temperature curve")
    (left, low), (right, high) = next(pair for pair in pairwise(curve) if celsius <= pair[1][0])
    return low + (high - low) * (celsius - left) / (right - left)


def _apply_bias(manifest: dict, variation: Variation) -> None:
    kind = manifest.get("kind")
    if kind not in _BIAS_LIMITATION:
        raise ValueError(f"a {kind} has no bias curve")
    shortest, unit = _SHORTEST_BIAS[kind]
    if variation.bias[-1][0] < shortest:
        raise ValueError(f"the bias curve of a {kind} must reach at least {shortest:g} {unit}")
    manifest["bias_curve"] = [list(point) for point in variation.bias]
    manifest["limitations"] = [*manifest.get("limitations", []), _BIAS_LIMITATION[kind]]


def _models_saturation(manifest: dict, variation: Variation) -> bool:
    """Whether an inductance curve replaces the saturation rating that a linear inductor cannot honor."""
    if manifest.get("kind") != "inductor" or variation.bias is None:
        return False
    if variation.saturation_a is not None and variation.bias[-1][0] < variation.saturation_a:
        raise ValueError("the inductance curve must reach the saturation current")
    return True


def apply_variations(ref: str, manifest: dict, corner: Corner | dict) -> dict:
    """Return a varied copy, using 25 °C as the nominal temperature.

    An opened or shorted part shows nothing of its curves and never saturates, so its data need not cover the
    conditions of the corner.
    """
    if isinstance(corner, dict):
        corner = Corner.model_validate(corner)
    result = deepcopy(manifest)
    variation = corner.variations.get(ref)
    if variation is None:
        return result
    temperature = corner.temperature_c if corner.temperature_c is not None else NOMINAL_TEMPERATURE_C
    works = ref not in corner.faults
    factor = (1 + (variation.tolerance_pct or 0) / 100) * (variation.derating or 1)
    factor *= 1 + (variation.tempco_ppm or 0) * (temperature - NOMINAL_TEMPERATURE_C) / 1_000_000
    if works and variation.temperature is not None:
        factor *= _ratio_at(variation.temperature, temperature)
    if factor <= 0 or not math.isfinite(factor):
        raise ValueError("invalid effective variation factor")
    scales = (variation.tolerance_pct, variation.derating, variation.tempco_ppm, variation.temperature)
    if any(scale is not None for scale in scales):
        value = result.get("parameters", {}).get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError("variation requires a positive nominal value")
        effective = value * factor
        if not math.isfinite(effective) or effective <= 0:
            raise ValueError("invalid effective value")
        result["parameters"]["value"] = effective
    if works and variation.bias is not None:
        _apply_bias(result, variation)
    names = ["esr_ohm", "esl_h"]
    if works and not _models_saturation(result, variation):
        names.append("saturation_a")
    for name in names:
        value = getattr(variation, name)
        if value is not None:
            result[name] = value
    return result
