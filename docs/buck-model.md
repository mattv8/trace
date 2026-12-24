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
the input is too low. The benches `loop-injection` check the output level only.
They are inputs for the [loop measurement](#measure-the-loop-response).

## Model your own converter

1. Bind the controller to `buck_averaged` and map the terminals `vin`, `gnd`,
   `en`, `fb` and `sw` to its pads. Any pad numbers and nets work. The
   [parameters](#parameters) come from the data sheet. State the source of each
   value in the design notes.
2. Keep the inductor, capacitors, feedback divider and feed-forward capacitor as
   ordinary components. Exactly one inductor may connect to the switch pin, and
   no other converter may drive that inductor. Several converters may feed one
   output through their own inductors.
3. Give the inductor and the capacitors their real values in the corner's
   `variations`: winding resistance and capacitor series resistance as
   `esr_ohm`, the capacitance left at the operating voltage as `derating` or a
   `bias` curve, and the inductor's saturation as a `bias` curve.
4. Keep the board's input capacitor when the supply has a resistance. Without
   it the input voltage jumps with every change of the converter's current, and
   the run may end with an error.
5. For the switching form, change only the model id. Set `initial_load` to the
   load current and `initial_v` of the output to its regulated value. The run
   then [starts near regulation](#how-a-run-starts) instead of at soft start.
   Record only the end with `solver.record_from_s`.

A switching run needs roughly 170 samples per period, so the limit of 100 000
recorded samples covers about 600 periods. Set `step_s` to a fiftieth of the
period. Keep the default integration method. Gear integration lengthens the
on-time by up to 0.1 % of a period, but it is the better choice to look at the
switch pin between pulses at light load.

A run of the averaged form may use coarse steps: `step_s` of 500 µs is fine for a
board over seconds. The solver repeats a step in which the converter starts, stops
or reaches its current limit until that step is short. The input and enable
thresholds then still hold within 0.1 %, and the ramp of the reference and the
restart times within 1 %. Waveforms between two samples are not resolved.

Both forms are tested with a `reltol` from 1e-3 down to 1e-6, and with 1e-5 where
an overload ends in a restart pause. With a smaller one a run may end with an
error, because the solver allows no error to an inductor that runs empty. With
ngspice 45.2 and trapezoidal integration one of 360 board runs ended with an error
at the default tolerance. A slightly different `reltol`, for example 9e-4, or gear
integration gets past such a point.

### How a run starts

Without `initial_v` the averaged form starts settled, as if its supply had
always been on. The switching form starts at rest and runs through its soft
start.

With `initial_v` the declared voltages are the only history of both forms:

- **Soft start** goes on from where the output stands: from the beginning at
  0 V, halfway at half the regulated voltage. A converter that is disabled or
  below its input threshold starts from the beginning once it turns on.
- **The inductor** carries no current, and the amplifier has not integrated an
  error yet.
- **The restart timers** hold nothing but this start. An overload that exists at
  time zero is timed from there. An output at half its voltage means that half of
  the soft start has passed, and `hiccup_on` counts from its beginning. An output
  within 5 % of its regulated voltage belongs to a converter that started long
  ago.

`initial_load` adds a steady load to that history. The amplifier then starts
with the command for this load, provided that the output starts within 5 % of
its regulated voltage.

An output that you do not declare starts settled if the nets with an `initial_v`
belong to a section that only ground or an ideal source connects with it. In the
same section the run is refused, and the message names the net whose voltage is
missing.

The averaged form checks the operating point of an output that is not declared.
If the solver settles at one that the converter cannot hold, for example with a
current into an output above its set point, the run is refused with
`OPERATING_POINT` instead of reported.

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
print(loop.margins())  # crossover 23.6 kHz, phase margin 57.6 degrees, gain margin 21.7 dB
```

With an `ac` bench the function sweeps the averaged form. With a `tran` bench
and a `sine` source it returns the gain at that frequency from the switching
form. Use a phase margin of 45° or more as a first target. In the tested
converter the swing back after a load step was 15 to 19 % of the first dip at a
margin of 34°, 61 to 83 % at 17°, and as large as the dip at 8°.

Results at a load that makes the converter skip pulses are no stability
statement. The regulator then reacts pulse by pulse.

## Parameters

Values are in SI units. Currents refer to the inductor.

| Parameter | Default | Meaning |
|---|---|---|
| `switching_frequency` | 500 kHz | Clock frequency |
| `reference` | 0.8 V | Regulated feedback voltage |
| `amplifier_gm`, `amplifier_resistance` | 200 µA/V, 5 MΩ | Error amplifier transconductance and output resistance |
| `compensation_resistance`, `compensation_capacitance`, `compensation_hf_capacitance` | 20 kΩ, 1.5 nF, 10 pF | Series R and C, and the parallel C, at the amplifier output |
| `current_gain` | 10 A/V | Peak inductor current per volt of amplifier output |
| `slope_compensation` | 1 A/µs | Ramp subtracted from the peak command |
| `peak_limit`, `valley_limit` | 6 A, 4.5 A | High-side limit [at a very short on-time](#how-the-forms-work), and the current below which the next pulse may start |
| `minimum_peak` | 0.6 A | Smallest pulse in light-load operation |
| `zero_cross` | 50 mA | Current at which the low side turns off with diode emulation |
| `light_load_rise` | 0.005 | Relative output rise when the pulse rate falls to zero |
| `forced_pwm` | 0 | 1 keeps the fixed frequency at light load, with a [limited reverse current](#how-the-forms-work) |
| `high_resistance`, `low_resistance` | 40 mΩ, 20 mΩ | On resistance of the switches |
| `diode_voltage`, `dead_time` | 0.7 V, 20 ns | Body diode drop and the time both switches are off |
| `minimum_on`, `minimum_off`, `maximum_on` | 80 ns, 100 ns, 10 µs | Shortest high and low time and longest high time of the switch pin. The last two make up one period in dropout |
| `soft_start` | 2 ms | Ramp time of the reference |
| `uvlo_rising`, `uvlo_falling` | 4.0 V, 3.6 V | Input thresholds |
| `enable_rising`, `enable_falling` | 1.2 V, 1.1 V | Enable thresholds |
| `quiescent`, `shutdown` | 100 µA, 2 µA | Input current without switching, and disabled |
| `overlap_time` | 10 ns | Time in which the high side takes over the current; loss V·I·t per period |
| `switch_capacitance`, `gate_charge` | 200 pF, 10 nC | Charge C·V + Q drawn per pulse |
| `short_circuit_voltage` | 0 (off) | Feedback voltage below which the current limit counts as a short circuit |
| `hiccup_delay`, `hiccup_on`, `hiccup_off` | 1 ms, 10 ms, 50 ms | Time until a running converter stops, least running time after a start, and pause |
| `initial_load` | 0 | Switching form only: [start near regulation](#how-a-run-starts) with this load current |

## How the forms work

**Controller.** Both forms use the same supply and enable comparators, soft
start, error amplifier, compensation network, limits and restart timers. Every
start runs the whole soft start: the reference rises from zero within
`soft_start`, and the output follows it as fast as the loop allows. After a fast
ramp the output overshoots, by up to 2.1 % in our tests.

The comparators see their pins through a filter of 1 µs, which is an assumption. It
takes no current from the pins.
An interruption that ends before the filter has fallen to the threshold goes
unnoticed. From 5 V to a threshold of 1.1 V that takes 1.5 µs. Any longer one stops
the converter until the soft start, the amplifier and the timers are empty, which
takes about 1 µs. Then the soft start begins again.

**Short circuit.** The converter stops when its current limit has held feedback
below `short_circuit_voltage` for `hiccup_delay`. It pauses for `hiccup_off` and
starts again. After a start it runs for at least `hiccup_on`, which gives it
time to charge its output. Low feedback alone is no short circuit: a slow start
and a deep dropout do not reach the current limit.

- The count to `hiccup_delay` begins once the amplifier asks for the peak limit.
  After a sudden short circuit that can take some periods.
- Short overloads add up. Between them the count falls back with a time constant
  of a tenth of `hiccup_delay`, which is an assumption.

**Peak limit.** The slope compensation lowers the limit during the pulse. After an
on-time t, counted from the request of the pulse, the pulse ends at
`peak_limit` − `slope_compensation` · t. One period is the longest t that counts.

| Converter | Declared | Overload at a duty cycle of 40 to 45 % | Drop-out, from one period on |
|---|---|---|---|
| Default values, 500 kHz | 6 A | 5.1 to 5.2 A | 4.0 A |
| LMR36510A, 400 kHz | 2 A | 1.6 to 1.7 A | 1.2 A |

Drop-out can therefore begin at a lower output voltage than the longest on-time
allows. The converter then reaches its limit first. TI describes the same for the
LMR36506 (SNVSBB6C, section 7.3.8), but with a fixed limit up to a duty cycle of
about 35 %. The model lowers it from the first moment on. Up to that duty cycle its
limit is therefore too low, by up to 12 % with the default values and 14 % for the
LMR36510A.

**Power.** At every moment the input takes the power that the switches put into the
switch pin, and losses that are never negative. This also holds during a start, an
unplugged supply or a reconnection. The averaged form has a small capacitance
behind its switch pin, which stands for the sampling of the current loop. It may
return energy that the input has paid for up to some periods before. An output
above the input feeds it, through the body diode of the high side, or through the
high side itself while the converter asks for current.

**Light load.** With diode emulation the converter skips pulses and takes up no
current, also when another source holds the output above its set point, as long as
the output is below the input.

With forced PWM a light load gets a pulse of at least the minimum on-time in
every period, and the current may reverse. At a reverse current of half of
`peak_limit` the low side turns off until the next period. Forced PWM begins when
soft start has finished. Until then the converter works with diode emulation, so
a start does not discharge an output that is already charged.

At the reverse limit the low side turns off at a fixed current, without slope
compensation. Below a duty cycle of 50 % its pulses then alternate, and an average
of regular pulses is up to 60 % beside the real one. The averaged form shows this
limit only for a short time, for example while it pulls down a charged output. That
takes up to 45 % less time than with the pulses of the switching form, and the
average current passes the limit by up to 6 %. A run in which the converter stays
there for more than 100 periods is refused with `REVERSE_LIMIT`. Then another
source holds the output up, or the output was charged far above its set point. Use
the switching form: its current keeps to the limit within 2 %. An operating point
(`op`) there may be refused with `OPERATING_POINT` instead.

TI describes the constant frequency, the limited reverse current and the start
for the
[LMR36506 (SNVSBB6C, sections 7.4.3.3 and 7.3.7)](https://www.ti.com/lit/ds/symlink/lmr36506.pdf).
Two details are assumptions: the half of `peak_limit`, where that part has 0.7 A,
and shortest pulses at the full frequency while the output is too high, when that
part may lower its frequency.

**Switching form.** A clock requests pulses. The high side turns on after the
dead time, takes over the inductor current within the overlap time, and turns
off when the current reaches the command less the slope compensation. Limits,
minimum times and zero-current detection act on every pulse. On- and off-times
count from the edges of the switch pin itself, as TI defines them (SNVSBD7B,
section 6.8, note 2). A minimum on- or off-time below 15 ns is refused. The
finite current edges give realistic spikes behind the inductance of an input
capacitor or of extracted wiring.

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
| Delay before a short circuit stops it | 4 ms (3–5) | First burst in figure 7-5, 1 ms per pixel |
| DC gain | 1250 A/V (550–1500) | Load regulation in figures 8-5 and 8-7 |
| Smallest pulse in operation | 0.40 A (0.28–0.45) | Figure 6-2 |
| Output rise without load | 0.54 % (0.45–0.60) | Figures 8-5, 8-7 and 8-9 less half of the ripple |
| Switching losses | 186 pF (171–218), 11.1 nC (10.5–11.2), 7.7 ns (5.1–10.5) | Efficiency above 0.3 A in figures 8-4, 8-6 and 8-8 |

## Evidence

Measured with ngspice 47 and repeated by the tests on ngspice 45.2.

**Switching form against an exact solver.** The reference propagates each
interval between switching events with matrix exponentials and shares no code
with the model. It covers continuous conduction in regulation only: it has no
current limit, skips no pulses, and knows no soft start, restart or forced PWM.

| Check | Result |
|---|---|
| 60 random converters, 160 kHz to 2 MHz, 0.5 A to 10 A, with a load step | Every pulse matches; peak current within 0.7 % of the ripple; output within 16 ppm |
| Largest step halved three times, trapezoidal and gear integration | On-time within 0.1 % of a period; peak current within 0.1 %; output within 16 ppm |
| Load step from half to full load, both integration methods | Dip within 0.1 %; settling time within 1 % |

**Switching form against closed forms and declared values.** These are the
evidence for what the exact solver leaves out.

| Check | Result |
|---|---|
| Ripple current, output ripple, conduction boundary, pulse skipping, dropout, current limit, soft start | Within 6 % of the closed forms |
| Voltage spike at the input pin behind 0.5 nH to 3 nH in the input capacitor | Within 25 % of L·I/t |
| Slope compensation removed at 75 % duty cycle | Pulses alternate, as theory predicts |
| On- and off-times at the switch pin, 250 random combinations of the four declared times, both integration methods | None shorter or longer than declared by more than 1.5 % or 0.15 % of a period |
| Restart after a short circuit, 40 random converters | Pauses and running times within 1 % of the declared ones |
| Forced PWM at light load, 212 random starts above and below the set point | A pulse in every period; output within 0.001 % of the averaged form |

**Averaged form.**

| Check | Result |
|---|---|
| Loop gain of 80 random converters against sampled-data theory (R. B. Ridley, 1991) | Crossover within 1.1 %, phase margin within 0.6°, gain margin within 0.7 dB |
| Loop gain against a sine injected into the switching form | Within 2.5 % and 1° up to a fifth of the switching frequency; 5 % and 5° in discontinuous conduction |
| Operating point against the average of the switching form, 2 % to 100 % load | Output within 6 ppm, or 0.13 % while pulses are skipped; input current within 1 % |
| Input power against the sum of the loss formulas at full load | Losses within 3 % |
| Load steps, line steps and start-up against the switching form | Dip and overshoot of a load step within 1 %; output within 7 mV for a line step, 28 mV during start-up |
| 1080 random converters through ramp, load steps, brown-out and supply removal | All complete; typically 0.16 s, at most 0.54 s for 60 ms with a 50 µs step |
| Input and enable thresholds, found by bisection with steps of 2 to 500 µs, both integration methods | Within 0.08 % of the declared values |
| Restart after a short circuit, 200 random converters with steps up to 30 % of the shortest time | Pauses and running times within 1 % of the declared ones |
| Another source holds the output 0.2 to 50 % above the set point, 504 operating points | No reverse current with diode emulation, at most the reverse limit with forced PWM; 2 to 4 points with forced PWM and a stiff source end with an error |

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
  ripple.
- The averaged form ignores the minimum on-time. Where the duty cycle would need
  shorter pulses, the switching form keeps the minimum on-time and lowers its
  frequency. Use it to check a high input with a low output. In an overload the
  averaged form therefore shows too little current: typically 5 % less, and 14 % in
  the worst of 9000 random overloads.
- An ideal source on a net with a large capacitor that carries no current itself,
  for example one that only raises the return, can stop a run of the switching form
  with an error. The solver holds the current of every voltage source to 1 pA, and
  the rounding of the capacitor's current is more. Give the source a resistance of
  1 mΩ or a load.
- For the same reason the averaged form takes back current faster with forced
  PWM. A reverse current also holds the switch pin high during the dead times,
  which lengthens the shortest pulse of the switching form. After a start above
  the set point the outputs differ by up to 4 % for about 20 periods.
- Near a crossover of a fifth of the switching frequency and a phase margin
  below about 10°, the averaged form is slightly optimistic. Confirm such a
  design with the switching form.
- An operating point with a constant-current load above the current limit may be
  refused. Start with a smaller load and step or ramp it.
- At the edge of dropout the output of both forms swings slowly, by up to 8 % in
  our tests, because the amplifier winds up while the duty cycle is at its limit.
- In dropout a pulse that the current ends just before the maximum on-time does
  is resolved to one solver step of the switching form.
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
constants of version 2 and shares its errors. The example in
`examples/garage-controller` uses version 3. Pass `--model lmr36510a=2` to its
scripts to repeat an older result.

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
