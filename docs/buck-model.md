# Step-down converter models

Trace models a synchronous step-down converter with peak current control in two
forms that share one controller and one set of parameters:

| You want to know | Use | Analyses |
|---|---|---|
| Operating point, losses, dropout, start-up, load and line steps, seconds of operation of a whole board, loop gain and phase margin | averaged form: `buck_averaged`, `lmr36510a` | `op`, `tran`, `ac` |
| Ripple, peak current, pulse pattern, switching frequency, input current edges, loop gain by injection | switching form: `buck_switching`, `lmr36510a_switching` | `tran` |

`buck_averaged` and `buck_switching` describe no product. You declare the values
of your converter. `lmr36510a` and `lmr36510a_switching` carry the values of the
TI LMR36510ADDAR. Both forms are behavioral approximations. They support a
design review and do not replace a measurement on the board.

## Try the examples

`examples/converters` holds two unrelated converters, each in both forms:

```sh
uv run tracecad import examples/converters/lmr36510a-5v.json
uv run tracecad lab lmr36510a-5v --settings '{"bench":"load-step","corner":"nominal"}'
uv run tracecad import examples/converters/lmr36510a-5v-switching.json
uv run tracecad lab lmr36510a-5v-switching --settings '{"bench":"ripple","corner":"full-load"}'
```

- `lmr36510a-5v` is TI's application circuit for 24 V to 5 V at 1 A.
- `step-down-1v8` is an invented 500 kHz controller for 12 V to 1.8 V at 3 A. Its
  binding lists every controller value except forced PWM and the restart after a
  short circuit, so it is the template for your own part.

The operating points `dropout` and `undervoltage` fail their check on purpose:
the input is too low.

## Model your own converter

1. Bind the controller to `buck_averaged` and map the terminals `vin`, `gnd`,
   `en`, `fb` and `sw` to its pads. Any pad numbers and nets work. The
   [parameters](#parameters) come from the data sheet. State the source of each
   value in the design notes.
2. Keep the inductor, capacitors, feedback divider and feed-forward capacitor as
   ordinary components. Exactly one inductor may connect to the switch pin.
3. Give the inductor and the capacitors their real values in the corner's
   `variations`: winding resistance and capacitor series resistance as
   `esr_ohm`, the capacitance left at the operating voltage as `derating` or a
   `bias` curve, and the inductor's saturation as a `bias` curve.
4. For the switching form, change only the model id. Set `initial_load` to the
   load current and `initial_v` of the output to its regulated value. The run
   then starts near regulation instead of at soft start. Record only the end
   with `solver.record_from_s`.

A switching run needs about 150 samples per period, so the limit of 100 000
recorded samples covers about 650 periods. Set `step_s` to a fiftieth of the
period. Keep the default integration method. Gear integration lengthens the
on-time by up to 0.1 % of a period, but it is the better choice to look at the
switch pin between pulses at light load.

### Measure the loop response

Put a resistor of about 10 Ω between the output and the top of the feedback
divider, as for a network analyser, and a source across it. The examples have
one. `measure` returns the loop gain:

```python
import json
from pathlib import Path
from tracecad.sim.devices import buck_loop

design = json.loads(Path("examples/converters/lmr36510a-5v.json").read_text())
loop = buck_loop.measure(design, {"bench": "loop-response", "corner": "full-load"}, "inject")
print(loop.margins())  # crossover 23.7 kHz, phase margin 57.7 degrees, gain margin 21.6 dB
```

With an `ac` bench the function sweeps the averaged form. With a `tran` bench
and a `sine` source it returns the gain at that frequency from the switching
form. Use a phase margin of 45° or more as a first target. In the tested
converter the swing back after a load step was 15 to 19 % of the first dip at a
margin of 34°, 61 to 83 % at 17°, and as large as the dip at 8°.

Results at a load that makes the converter skip pulses are no stability
statement. The regulator then reacts pulse by pulse.

## Parameters

Values are in SI units. Currents refer to the inductor. A binding accepts only
positive numbers, so leave out a parameter that should stay 0 or off.

| Parameter | Default | Meaning |
|---|---|---|
| `switching_frequency` | 500 kHz | Clock frequency |
| `reference` | 0.8 V | Regulated feedback voltage |
| `amplifier_gm`, `amplifier_resistance` | 200 µA/V, 5 MΩ | Error amplifier transconductance and output resistance |
| `compensation_resistance`, `compensation_capacitance`, `compensation_hf_capacitance` | 20 kΩ, 1.5 nF, 10 pF | Series R and C, and the parallel C, at the amplifier output |
| `current_gain` | 10 A/V | Peak inductor current per volt of amplifier output |
| `slope_compensation` | 1 A/µs | Ramp subtracted from the peak command |
| `peak_limit`, `valley_limit` | 6 A, 4.5 A | High-side limit, and the current below which the next pulse may start |
| `minimum_peak` | 0.6 A | Smallest pulse in light-load operation |
| `zero_cross` | 50 mA | Current at which the low side turns off |
| `light_load_rise` | 0.005 | Relative output rise when the pulse rate falls to zero |
| `forced_pwm` | 0 | 1 keeps the fixed frequency at light load |
| `high_resistance`, `low_resistance` | 40 mΩ, 20 mΩ | On resistance of the switches |
| `diode_voltage`, `dead_time` | 0.7 V, 20 ns | Body diode drop and the time both switches are off |
| `minimum_on`, `minimum_off`, `maximum_on` | 80 ns, 100 ns, 10 µs | Pulse limits; the last two set the duty cycle in dropout |
| `soft_start` | 2 ms | Ramp time of the reference |
| `uvlo_rising`, `uvlo_falling` | 4.0 V, 3.6 V | Input thresholds |
| `enable_rising`, `enable_falling` | 1.2 V, 1.1 V | Enable thresholds |
| `quiescent`, `shutdown` | 100 µA, 2 µA | Input current without switching, and disabled |
| `overlap_time` | 10 ns | Time in which the high side takes over the current; loss V·I·t per period |
| `switch_capacitance`, `gate_charge` | 200 pF, 10 nC | Charge C·V + Q drawn per pulse |
| `short_circuit_voltage`, `hiccup_on`, `hiccup_off` | off, 10 ms, 50 ms | Restart after a short circuit: feedback trip voltage, running time and pause |
| `initial_load` | off | Switching form only: start near regulation with this load current |

## How the forms work

**Controller.** Both forms use the same supply and enable comparators, soft
start, error amplifier, compensation network, limits and restart timer.

**Switching form.** A clock requests pulses. The high side turns on after the
dead time, takes over the inductor current within the overlap time, and turns
off when the current reaches the command less the slope compensation. Limits,
minimum times and zero-current detection act on every pulse. The finite current
edges give realistic spikes behind the inductance of an input capacitor or of
extracted wiring.

**Averaged form.** The switch pin carries the average of one period. The average
inductor current follows from the triangle geometry of the present pulse, which
covers continuous and discontinuous conduction, skipped pulses, dropout and
current limit in one expression. A small capacitance at the switch pin
reproduces the sampling delay of peak current control (V. Vorperian, PCIM 1990).
An `ac` analysis therefore shows the loop including that delay.

## LMR36510A values

Limits come from the data sheet SNVSBD7B: thresholds, current limits, switch
resistances, timing, soft start, supply current and restart. The model manifest
lists each value with its section. TI does not publish the following values.
They are assumptions with a range, derived from published curves and equations:

| Assumption | Value (range) | Derivation |
|---|---|---|
| Slope compensation | 0.32 A/µs (0.32–0.64) | Equation 5 bounds the inductance that avoids subharmonic oscillation |
| Loop gain above the zero | 22 A/V (20–34) | Load steps in figures 8-17 and 8-19 |
| Compensation zero | 8.8 kHz (5.3–9.1) | Same fit |
| DC gain | 1250 A/V (550–1500) | Load regulation in figures 8-5 and 8-7 |
| Smallest pulse in operation | 0.40 A (0.28–0.45) | Figure 6-2 |
| Output rise without load | 0.54 % (0.45–0.60) | Figures 8-5, 8-7 and 8-9 less half of the ripple |
| Switching losses | 186 pF (171–218), 11.1 nC (10.5–11.2), 7.7 ns (5.1–10.5) | Efficiency above 0.3 A in figures 8-4, 8-6 and 8-8 |

## Evidence

Measured with ngspice 47 and repeated by the tests on ngspice 45.2.

**Switching form against an exact solver.** The reference propagates each
interval between switching events with matrix exponentials and shares no code
with the model.

| Check | Result |
|---|---|
| 60 random converters, 160 kHz to 2 MHz, 0.5 A to 10 A, with a load step | Every pulse matches; peak current within 0.7 % of the ripple; output within 16 ppm |
| Largest step halved three times, trapezoidal and gear integration | On-time within 0.1 % of a period; peak current within 0.1 %; output within 16 ppm |
| Load step from half to full load, both integration methods | Dip within 0.1 %; settling time within 1 % |
| Ripple current, output ripple, conduction boundary, pulse skipping, dropout, current limit, soft start | Within 6 % of the closed forms |
| Voltage spike at the input pin behind 0.5 nH to 3 nH in the input capacitor | Within 25 % of L·I/t |
| Slope compensation removed at 75 % duty cycle | Pulses alternate, as theory predicts |

**Averaged form.**

| Check | Result |
|---|---|
| Loop gain of 80 random converters against sampled-data theory (R. B. Ridley, 1991) | Crossover within 1.1 %, phase margin within 0.6°, gain margin within 0.7 dB |
| Loop gain against a sine injected into the switching form | Within 2.5 % and 1° up to a fifth of the switching frequency; 5 % and 5° in discontinuous conduction |
| Operating point against the average of the switching form, 2 % to 100 % load | Output within 6 ppm, or 0.13 % while pulses are skipped; input current within 1 % |
| Input power against the sum of the loss formulas at full load | Losses within 3 % |
| Load steps, line steps and start-up against the switching form | Dip and overshoot of a load step within 1 %; output within 7 mV for a line step, 28 mV during start-up |
| 1080 random converters through ramp, load steps, brown-out and supply removal | All complete; typically 0.16 s, at most 0.54 s for 60 ms with a 50 µs step |

**LMR36510A against published figures.** Rows marked as fitted gave the
assumptions above. The others are independent.

| Figure | Data sheet | Model |
|---|---|---|
| 8-16, 3.3 V, 0.1 A ↔ 1 A | −99 / +86 mV | −105 / +92 mV |
| 8-18, 5 V, 0.1 A ↔ 1 A | −167 / +167 mV | −179 / +149 mV |
| 8-10, 5 V output at 4.51 V input and 0.1 / 0.5 / 1 A | 4.44 / 4.29 / 4.10 V | 4.42 / 4.29 / 4.12 V |
| 8-11, 12 V output at 11.44 V input and 0.1 / 0.5 / 1 A | 11.32 / 11.19 / 11.02 V | 11.28 / 11.14 / 10.97 V |
| 8-17 and 8-19, 0.5 A ↔ 1 A (fitted) | −54 / +57 mV, −94 / +97 mV | −58 / +59 mV, −88 / +89 mV |
| 8-4, 8-6, 8-8, efficiency above 0.3 A (fitted) | 80.6 % to 96.4 % | within 1.5 points |
| 8-4, 8-6, 8-8, efficiency from 10 mA to 0.3 A | 60 % to 95 % | within 4 points |
| 8-4, 8-6, 8-8, efficiency from 1 mA to 10 mA | 37 % to 93 % | within 12 points, worst at 1 mA and 48 V |
| 8-12, input current without load | 28 to 32 µA | 28 to 36 µA |
| 7-10, frequency in dropout | 151 kHz | 141 kHz |
| 8-21, ripple at 5 V, 1 A | 0.53 A and 7 to 8 mV | 0.47 A and 5 mV |

One second of a small board with 20 load steps takes 1.6 s with version 3 and
0.9 s with version 2. Runs of the garage controller take about as long as before.

## Limits

- At half load and an input between about 1.05 and 1.7 times the output, figure
  7-10 shows the LMR36510A lowering its frequency. The model holds 400 kHz until
  the minimum off-time is reached. Expect up to twice the modelled ripple there.
- The switching form does not model switch-pin ringing, package inductance, EMI
  or heating. Neither form checks voltage, current or temperature ratings.
- While pulses are skipped, the averaged output is the valley of the real
  ripple. Pulses shorter than the minimum on-time exist only in the switching
  form.
- Near a crossover of a fifth of the switching frequency and a phase margin
  below about 10°, the averaged form is slightly optimistic. Confirm such a
  design with the switching form.
- An operating point with a constant-current load above the current limit may be
  refused. Start with a smaller load and step or ramp it.
- The transconductance, slope and losses of a real part vary. Use corners over
  the ranges in the manifest.

## Versions of `lmr36510a`

A design that pins a model digest keeps its version. Every other design uses
version 3. That version reads the real feedback divider and refuses the
parameters `feedback_ratio`, `efficiency`, `current_limit`, `maximum_duty`,
`loop_r`, `kp` and `ki` of the older ones. Remove them, or pin version 2 with
the digest `d412cf755438f6ffcadc7e2c03f1558c207eac08426e8911d33ce815ac2d59a0`.

| Version | Loop | Differences |
|---|---|---|
| 1, 2 | Assumed constants, fixed efficiency of 80 % | Overstate load steps two to four times. The output floats up without load: 3.50 V in a transient and 3.67 V in an operating point for a 3.37 V design. Version 3 and the switching form hold 3.39 V |
| 3 | Derived from published curves | Conduction modes, losses and dropout as described here. Needs the inductor at the switch pin |

The built-in garage circuit model has its own averaged converter with the
constants of version 2 and shares its errors. The garage example pins version 2.

## TI's simulation model

TI offers an [unencrypted PSpice transient model, SNVMBX9 Rev. A](https://www.ti.com/lit/zip/SNVMBX9)
for the LMR36510A. No value above was taken from it.

- Archive SHA-256
  `8d08e4990f5d2a681f9dffb0e5253c5fa054a32e965e1d35626844e1bb0008d8`,
  `LMR36510A_TRANS.LIB` SHA-256
  `f0860152779a7e061b0cfb096bbc30715ae924d8efd442933c06d36f195a1118`.
- The unmodified library does not run in ngspice 42 or 47: it uses PSpice
  expressions that ngspice rejects.
- A local, mechanical translation of the syntax ran in ngspice 47. Three of nine
  cases collapsed, and others showed extra pulses of about 46 ns and up to
  515 kHz. Tighter tolerances ended the runs.
- Where it ran, a 0.5 A ↔ 1 A step at 5 V gave −81 / +77 mV. This model gives
  −87 / +85 mV on the same circuit, and the data sheet shows −94 / +97 mV. For
  0.1 A ↔ 1 A at 3.3 V the translated model gave −73 / +44 mV, this model
  −116 / +84 mV, and the data sheet shows −99 / +86 mV.

The archive reserves TI's rights and disclaims warranties. It contains no
separate license, so do not commit, bundle or redistribute the model or a
translation of it. Obtain it from TI and review the
[TI copyright terms](https://www.ti.com/legal/terms-conditions/copyright.html).
