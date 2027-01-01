# USB charging startup example

`examples/usb-charging.json` is a Trace Design for exploring the first 16 ms
after connecting a weak 5 V USB supply to a BQ24074 power path through a
TPS22950C. It is a simulation example, not a complete or qualified board.
Validate the part pinouts, footprints, layout and protection against the
datasheets before building hardware.

Run the `recover` transient in Lab for both the `usb100` and `external-ilim`
corners. The former drives EN2 low; the latter drives it to 3.3 V, with EN1
low in both. R1 is 19.2 kΩ and the switch's `current_scale` is 0.68: the
modeled low corner of its nominal 50 mA setting is about 34 mA. R2 is 3 kΩ,
and R3 is 1 kΩ. Both models taper their ILIM sensing current as their input
voltage falls, so an unpowered input doesn't drive the setting resistor.
They account for that taper when calculating the programmed limit.
Pull-ups on PGOOD, CHG and FLT are 100 kΩ; PGOOD and VIN are
observed, not driven. The 1 kΩ system resistor is always present.

The cell is a fixed 2.7 V source in series with 0.1 Ω, not a battery chemistry
or state-of-charge model. IN starts at 0 V, SYS at 2.66 V and BAT at 2.7 V;
the IN, SYS and BAT bypass capacitors are 1 µF, 4.7 µF and 4.7 µF. At 10 ms,
after recovery, the bench ramps an additional 70 mA system load over 0.1 ms.
Positive battery current means charging; negative means the cell supplies the
system. Compare the `charge`, `vin`, `pgood`, `switch_input` and
`charger_input` traces before and after the load step. With valid USB, the model
starts battery supplementation at about 40 mV below BAT. With no usable input,
for example below UVLO, SYS follows BAT with a load-dependent drop across an
approximate 50 mΩ path, not a fixed 40 mV drop. Battery-path short-circuit
protection is not modeled.

In the modeled late window, USB100 keeps VIN near 4.49 V, while external ILIM
falls near 3.23 V; both show approximately 34 mA from the switch and negative
battery current after the step. These are simulated values, not measurements.
The smoothed UVLO has unknown physical accuracy and can settle partially on;
real hardware may collapse and retry instead. The model does not predict that
cycling or prove stability. Check VIN and signed cell current on hardware.
This short startup example says nothing about SOC, thermal behavior, safety,
long-term charging or qualification.

The BQ24074 version 2 model blends the precharge and fast-charge requests
linearly between 1.79 V and 1.81 V BAT to help numerical convergence. This
transition is an approximation, not a validated device characteristic.
