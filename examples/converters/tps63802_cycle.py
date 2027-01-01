"""Ideal cycles and a lossy sweep for the 3.45 V, 1 A example.

The legacy cycle() holds the rails constant and excludes losses; sweep() and
the dropout report use the separate lossy analytical reference. Both exclude
dead time, controller dynamics and pulse skipping.
See docs/tps63802.md for the assumptions behind the example frequencies.
"""

from typing import NamedTuple

from tracecad.sim.characterization import tps63802_reference as reference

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


def sweep(vins=(3.0, 3.2, 3.45, 3.6, 3.8, 4.0, 4.4), *, load_a=LOAD_A, dcr_ohm=0.0, esr_ohm=0.0):
    """Calculate the lossy reference sweep; resistances are assumed values."""
    params = reference.ConverterParams(dcr_ohm=dcr_ohm, esr_ohm=esr_ohm)
    return reference.sweep_vin(vins, vout=VOUT, load_a=load_a, params=params)


if __name__ == "__main__":
    for supply in (3.0, 3.45, 4.4):
        result = cycle(supply)
        print(f"{supply:g} V: ideal PWM peak {result.peak_a:.3f} A, capacitor ripple {result.ripple_v * 1000:.2f} mV p-p")
    print("\nLossy sweep (TI typical switch resistances, DCR = ESR = 0):")
    print("VIN V | mode | f MHz | input A | peak A | ripple mV | efficiency")
    for point in sweep():
        print(f"{point.vin_v:.2f} | {point.mode} | {point.frequency_hz / 1e6:.6f} | "
              f"{point.input_a:.6f} | {point.peak_a:.6f} | "
              f"{point.total_ripple_v * 1000:.6f} | {point.efficiency:.6f}")
    print(f"Dropout boundary: {reference.dropout_boundary(VOUT, LOAD_A)}")
