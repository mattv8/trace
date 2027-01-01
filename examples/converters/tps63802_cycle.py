"""One ideal continuous-conduction PWM cycle for the 3.45 V, 1 A example.

This separate hand calculation holds the rails constant during each cycle.
It excludes ESR, losses, dead time, controller dynamics and pulse skipping.
See docs/tps63802.md for the assumptions behind the example frequencies.
"""

from typing import NamedTuple

VOUT = 3.45
LOAD_A = 1.0
INDUCTANCE_H = 0.47e-6
CAPACITANCE_F = 22e-6


class Cycle(NamedTuple):
    input_a: float
    peak_a: float
    ripple_v: float


def cycle(vin: float) -> Cycle:
    """Balance volt-seconds, then charge, over the phases of SLVSEU9D §9.4.1."""
    if vin == 3.0:
        frequency, charge, discharge = 2.1e6, 1 - vin / VOUT, 0
    elif vin == VOUT:
        # At equal rails any equal charge/discharge pair balances volt-seconds.
        # The 80% common phase is illustrative; TI does not specify it.
        frequency, charge, discharge = 1.4e6, 0.1, 0.1
    elif vin == 4.4:
        frequency, charge, discharge = 1.6e6, 0, 1 - VOUT / vin
    else:
        raise ValueError("use the 3.0, 3.45 or 4.4 V example")
    phases = (
        (charge / frequency, vin, False),
        (discharge / frequency, -VOUT, True),
        ((1 - charge - discharge) / frequency, vin - VOUT, True),
    )
    # First find how much charge reaches OUT for a zero starting current.
    current = delivered = 0.0
    for duration, voltage, connected in phases:
        change = duration * voltage / INDUCTANCE_H
        if connected:
            delivered += duration * (current + change / 2)
        current += change
    current = (LOAD_A - frequency * delivered) / (1 - charge)
    peak = current
    capacitor = input_charge = 0.0
    extrema = [capacitor]
    for duration, voltage, connected in phases:
        slope = voltage / INDUCTANCE_H
        if connected and slope:
            crossing = (LOAD_A - current) / slope
            if 0 < crossing < duration:
                extrema.append(capacitor + crossing * (current - LOAD_A) / 2)
        transferred = duration * (current + duration * slope / 2)
        if voltage != -VOUT:
            input_charge += transferred
        capacitor += (transferred if connected else 0) - duration * LOAD_A
        extrema.append(capacitor)
        current += duration * slope
        peak = max(peak, current)
    return Cycle(input_charge * frequency, peak, (max(extrema) - min(extrema)) / CAPACITANCE_F)


if __name__ == "__main__":
    for supply in (3.0, 3.45, 4.4):
        result = cycle(supply)
        print(f"{supply:g} V: ideal PWM peak {result.peak_a:.3f} A, capacitor ripple {result.ripple_v * 1000:.2f} mV p-p")
