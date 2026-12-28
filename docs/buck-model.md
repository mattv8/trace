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

Set `step_s` of a switching run to a fiftieth of the period. The examples then
need 100 to 175 samples per period. A Lab run may have as many as fit into the
memory. A study, a gate or a coupled run is limited to 100 000 recorded samples,
which cover about 570 periods. Keep the default integration method. Gear integration
may lengthen the on-time by up to 0.2 % of a period, but it is the better choice
to look at the switch pin between pulses at light load.

A run of the averaged form may use coarse steps: `step_s` of 500 µs is fine for a
board over seconds. The solver repeats a step in which the converter starts, stops
or reaches its current limit until that step is short. The input and enable
thresholds then still hold within 0.1 %, and the ramp of the reference and the
restart times within 1 %. Waveforms between two samples are not resolved.

Both forms are tested with a `reltol` from 1e-3 down to 1e-5, and in single runs
down to 1e-6. Of 104 random runs at 1e-6 with ngspice 45.2, five ended with an
error or took too long. The same circuits ran through at 1e-5. The solver allows no
error to an inductor that runs empty, so its steps can become too small there.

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
`OPERATING_POINT` instead of reported. The same refusal applies during a
transient, even before `record_from_s`, if the solver gives either body diode
a negative current beyond roundoff.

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
converter the swing back after a load step is less than 5 % of the first dip
there, and more than 80 % of it at a margin below 12°.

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
| `slope_recovery` | 0 | 0 disables recovery; otherwise 1 to 100,000 pulses over which the first-period ramp returns to the command. TI's simulation model uses about 200 |
| `slope_after_period` | 0 | Share of the ramp that continues beyond one period, from 0 to 1. TI's simulation model uses 0.225 |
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
ramp the output overshoots, by less than 3 % in our tests.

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
`peak_limit` − `slope_compensation` · t by default. One period is the longest t
that counts with the defaults.

| Converter | Declared | Overload at a duty cycle of 40 to 45 % | Drop-out, from one period on |
|---|---|---|---|
| Default values, 500 kHz | 6 A | 5.1 to 5.2 A | 4.0 A |
| LMR36510A, 400 kHz | 2 A | 1.6 to 1.7 A | 1.2 A |

Drop-out can therefore begin at a lower output voltage than the longest on-time
allows. The converter then reaches its limit first. TI describes the same for the
LMR36506 (SNVSBB6C, section 7.3.8), but with a fixed limit up to a duty cycle of
about 35 %. The model lowers it from the first moment on. At 35 % duty the
reduction is 12 % of the declared limit with the default values and 14 % for
the LMR36510A. If the two slopes then agree, that difference in amperes remains.

By default the limit never recovers. Set `slope_recovery` to 200 and
`slope_after_period` to 0.225 to approximate TI's simulation model (SNVMBX9
Rev. A, [see below](#tis-simulation-model)). It returns the first-period ramp
of earlier pulses to the command, averaged over the given number of pulses, and
continues the ramp at 22.5 % beyond one period. The option is off by default
because it narrowly misses the figure 8-18 overshoot check.

For period T and slope S, the turn-off level is command − S·T times
`min(t/T, 1) + slope_after_period * max(t/T - 1, 0) - returned`.
After each pulse, `returned` moves toward `min(t_on/T, 1)` by
`1 - exp(-1/slope_recovery)`. The command is capped at `peak_limit` and, with
diode emulation, the level is at least `minimum_peak`. A pulse begins only below
the valley limit; maximum on-time can end it below both limits. The converter
retains `returned` while off. A declared output voltage initializes it to output
over input voltage if soft start has finished, otherwise zero. An externally held
output or a declared switch-pin voltage alone does not establish pulse history.

Figure 7-6 of SNVSBD7B shows a rise of similar
duration on one part of TI: at a constant valley of 1.43 A the peak climbs to
2.20 A with time constants of 5.7 and 6.5 ms in two bursts, read from the
figure. An earlier trial of recovery gave 7.7, 6.6, 5.6 and 4.5 ms at
12, 24, 48 and 60 V in. Its peak
rose by 285 to 107 mA, that of the figure by 92 and 32 mA. TI does not state
the input voltage of the figure, so the size of the rise stays open.

What that costs, for the averaged form with 0.8 A per period at 400 kHz: with
typical limits nothing in dropout at 4.5 V in and a 5 V set point, up to the
rated 1 A. With the lowest limits of SNVSBD7B, section 6.5 (1.6 A peak, 1.0 A
valley), it holds 3.3 V within 1 % only up to 0.92, 0.96 and 1.08 A at 4.5, 5
and 7 V in, where TI's equation 1 allows 1.05, 1.06 and 1.10 A. With 0.96 A
per period at 340 kHz it holds only 0.79 A at 4.5 V in. In dropout at 4.5 V in
and a 5 V set point it gives 3.41 V at 0.9 A, where the longest pulse allows
4.14 V. With the recovery, both forms of the trial held 3.3 V within 1 % at
97 % of the load of equation 1, with the lowest limits, at both ends of the ramp
range and at 4.5, 5, 7 and 12 V in. We did not repeat the trial's rise
and load tests with the final model.

With recovery enabled, the averaged form follows input voltage and diode drop
through two states with a tenth-period time constant. Without these states the
pulse formulas depend on each other at one instant beyond one period, and
rounding while off or a source resistance can stop ngspice with "Timestep too
small". Settled values are unchanged, but a fast input reaches the pulses late:
in a simulated 5.25 V to 3.7 V dip lasting 0.4 µs, the lowest output moved by
3 mV. With `forced_pwm`, recovery is not qualified in dropout or reverse current.

The following comparison used a development version before the final peak
and pulse timing corrections. We did not repeat it with the final model.
At 756 simulated steady dropout and overload points, the averaged form
was at most 20 mV above the pulse-by-pulse form. With a constant-current
overload it was more than 20 mV lower at 30 points, by up to 84 mV, and by
1.07 V at one collapsed output (lowest limits, late share 0, 5.5 V input,
1.3 A). In 360 simulated supply losses it was never more than 10 mV above.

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
compensation. Below a duty cycle of 50 % its pulses then alternate, so an average
of regular pulses can overstate the reverse current. The averaged form shows this
limit only for a short time, for example while it pulls down a charged output.

In `test_the_averaged_form_brings_a_highly_charged_output_down_too_fast` a
300 µF output starts at 160 % of its set point. On ngspice 47 the first sample
below 105 % came at 134.23 µs in the averaged form and 205.39 µs in the
switching form. That is 34.6 % less time on this circuit. The test accepts
15 to 45 % less. The reverse current checks in `tests/test_converter_start.py`
allow 6 % over the limit in the averaged form and 2 % in the switching form.

If the converter stays at its reverse limit for more than 100 periods, the
averaged form refuses the run with `REVERSE_LIMIT`. Then another source holds
the output up, or the output was charged far above its set point. Use the
switching form. An operating point (`op`) there may be refused with
`OPERATING_POINT` instead.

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
| Slope compensation | 0.8 A per clock period (0.64–0.96); 0.32 A/µs at 400 kHz | Half the falling slope at the bound of equation 5, M = 0.625; ±20 % assumes the relative spread of ISC in SNVSBD7B, section 6.5 |
| Loop gain above the zero | 22 A/V (20–34) | Load steps in figures 8-17 and 8-19 |
| Compensation zero | 8.8 kHz (5.3–9.1) | Same fit |
| Delay before a short circuit stops it | 4 ms (3–5) | First burst in figure 7-5, 1 ms per pixel |
| DC gain | 1250 A/V (550–1500) | Load regulation in figures 8-5 and 8-7 |
| Smallest pulse in operation | 0.40 A (0.28–0.45) | Figure 6-2 |
| Output rise without load | 0.54 % (0.45–0.60) | Figures 8-5, 8-7 and 8-9 less half of the ripple |
| Switching losses | 186 pF (171–218), 11.1 nC (10.5–11.2), 7.7 ns (5.1–10.5) | Efficiency above 0.3 A in figures 8-4, 8-6 and 8-8 |

The ramp is 0.8 A per clock period at any clock frequency. If you change
`switching_frequency`, change `slope_compensation` in A/s in proportion: 0.8 A
times the frequency, for example 0.368 A/µs at 460 kHz.

## Evidence

The tests hold every number in the next three tables, on ngspice 47 and 45.2. A
number is the largest difference that they accept.

**Switching form against an exact solver.** The reference propagates each
interval between switching events with matrix exponentials and shares no code
with the model. It covers continuous conduction in regulation only: it has no
current limit, skips no pulses, and knows no soft start, restart or forced PWM.

| Check, with both integration methods | Accepted |
|---|---|
| Every pulse of four converters, 200 kHz to 1.5 MHz, through a step of the input voltage by a quarter | Edges 0.5 % of a period; peak and valley current 2 % of the ripple; output 50 ppm |
| Largest step from a 25th to a 100th of a period | On-time 0.2 % of a period; peak current 0.1 %; output 30 ppm |

**Switching form against closed forms and declared values.** These are the
evidence for what the exact solver leaves out.

| Check | Accepted |
|---|---|
| Ripple current, output ripple, conduction boundary, pulse skipping, dropout, current limit, soft start | 6 % |
| Voltage spike at the input pin behind 2 nH in the input capacitor | 25 % of L·I/t |
| Slope compensation lowered to a fifth of the falling current slope, at a duty cycle of 75 % | Pulses must alternate, as theory predicts. With the whole slope they may not |
| On- and off-times at the switch pin in dropout, 10 combinations of the declared times | 1.5 %, or 0.15 % of a period |
| Forced PWM at light load, 6 starts above and below the set point | A pulse in every period; output 0.05 % from the averaged form |

**Averaged form.**

| Check | Accepted |
|---|---|
| Loop gain of 12 random converters against sampled-data theory (R. B. Ridley, 1991) | Crossover 2 %, phase margin 1°, gain margin 1 dB |
| Loop gain against a sine injected into the switching form, four converters | 3 % and 5° up to a tenth of the switching frequency, 6 % in discontinuous conduction; 12 % at a fifth of it |
| Operating point against the average of the switching form, four converters | Output 20 ppm and input current 0.5 %; while pulses are skipped, 0.2 % and 1 % |
| The same in dropout, two converters at 10 to 100 % load | Output 0.05 %, input current 0.5 % |
| Losses at full load against the sum of the loss formulas, four converters | 3 % |
| Load steps, line steps and start-up against the switching form, two converters | Swing of the output 6 % for load steps and start-up. Root mean square of the difference: 10 % of the swing, 25 % from light load, 35 % for a line step, and 5 % of the output during start-up |
| 12 random converters through ramp, load steps, brown-out and supply removal, steps of 50 µs | Every run ends; settled output 1.5 % |
| Input and enable thresholds, steps of 20 and 500 µs | 0.1 % |
| Restart after a short circuit, 6 random converters, steps of 2 to 20 periods | Pauses 1 %. Running times 1 %, and up to 60 periods until the amplifier asks for the limit |
| Another source holds the output 2 to 50 % above the set point | No reverse current with diode emulation, at most the reverse limit with forced PWM |
| Energy at the input against that at the switch pin, 21 boards with starts, stops, reconnected supplies and an output that is lifted above the input | In no stretch of a run does the pin give more than the input has paid for, within 0.1 % of what flowed |

**Random circuits.** An independent set of tests in `tests/test_converter_campaign.py`
checks both forms against this guide. The ordinary tests run a small sample.
To exercise more circuits, run:

```sh
TRACE_CONVERTER_CAMPAIGN=4 uv run pytest tests/test_converter_campaign.py
```

Some tests expect `REVERSE_LIMIT`. They check when a charged output or another
source keeps the converter at its reverse limit in forced PWM.

**LMR36510A against published figures.** Rows marked as fitted gave the
assumptions above. The others are independent. The tests hold the rows that say
what they accept. The others were compared once with this version, on 2026-12-24.

| Figure | Data sheet | Model | Accepted |
|---|---|---|---|
| 8-16, 3.3 V, 0.1 A ↔ 1 A | −99 / +86 mV | −105 / +94 mV | 12 % and 5 mV |
| 8-18, 5 V, 0.1 A ↔ 1 A | −167 / +167 mV | −180 / +151 mV | 12 % and 5 mV |
| 8-17 and 8-19, 0.5 A ↔ 1 A (fitted) | −54 / +57 mV, −94 / +97 mV | −58 / +59 mV, −87 / +89 mV | 12 % and 5 mV |
| 8-10, 5 V output at 4.51 V input and 0.1 / 0.5 / 1 A | 4.44 / 4.29 / 4.10 V | 4.42 / 4.29 / 4.11 V | 0.6 % |
| 8-11, 12 V output at 11.44 V input and 0.1 / 0.5 / 1 A | 11.32 / 11.19 / 11.02 V | 11.28 / 11.14 / 10.97 V | 0.6 % |
| 8-7, 5 V, output at 10 and 100 mA over that at 0.3 A | +0.67 / +0.33 % | +0.57 / +0.29 % | 0.15 points |
| 8-4, 8-6, 8-8, efficiency at 0.98 A (fitted) | 80.6 % to 95.8 % | 80.3 % to 95.7 % | 1 point |
| The same above 0.3 A (fitted) | 80.6 % to 96.4 % | within 1.6 points | |
| The same from 10 mA to 0.3 A | 60 % to 95 % | within 4 points | 4 points, for two cases at 10 mA |
| The same from 1 mA to 10 mA | 37 % to 93 % | within 12 points, worst at 1 mA and 48 V | |
| 8-12, input current without load at 12 / 24 / 48 V | 30 / 28 / 30 µA | 33 / 30 / 29 µA | 15 % |
| 7-10, frequency in dropout and at 9 V input, 1 A | 151 / 417 kHz | 141 / 400 kHz | 8 % |
| 8-14, start-up of 3.3 V at 1 A | 4.2 ms | 4.3 ms | 10 % |
| 7-5, short circuit: first burst / later ones / pauses | 4.0 / 25.3 / 94.9 ms; section 7.3.3 says 20 ms for the later ones | 4.0 / 19.9 / 94.1 ms | 1 ms / 19 to 26.3 ms / 2 ms |
| 8-21, ripple at 5 V, 1 A | 0.53 A and 7 to 8 mV | 0.47 A and 5 mV | |

On 2026-12-24 with ngspice 47 on arm64, `lmr36510a` version 3 took 1.2 to 1.6
times the processor time of version 2 in five stress cases of a controller board.
In another case it took a tenth (1.2 s against 12.9 s).

## Limits

- For the 1 A cases in figures 8-10 and 8-11, a conservative screen for the
  averaged LMR36510A subtracts a full period of slope compensation:
  `peak_limit` − `slope_compensation` / `switching_frequency` ≥ 1 A.
  At 400 kHz, 1.6 A with 0.8 A per period leaves 0.8 A.
  The screen cannot predict actual dropout or tell whether a combination of
  parameters is physically possible. For example, it excludes a case that
  leaves 0.999 A yet matches figure 8-10 within 0.6 % at 4.51 V in and a
  1 A load (`tests/test_garage_example_joint.py`).
- Avoid holding the input or enable pin exactly at a threshold: solver rounding
  can switch the converter on and off, give a false output or exhaust the run time.
- At half load and an input between about 1.05 and 1.7 times the output, figure
  7-10 shows the LMR36510A lowering its frequency. The model holds 400 kHz until
  the minimum off-time is reached. Expect up to twice the modelled ripple there.
- The switching form does not model switch-pin ringing, package inductance, EMI
  or heating. Neither form checks voltage, current or temperature ratings.
- While pulses are skipped, the averaged output is the valley of the real
  ripple.
- The averaged form ignores the minimum on-time. Where the duty cycle would need
  shorter pulses, the switching form keeps the minimum on-time and lowers its
  frequency. Use it to check a high input with a low output. The averaged form
  shows too little current there in an overload, and with forced PWM it brings a
  charged output down faster.
- An ideal source on a net with a large capacitor that carries no current itself,
  for example one that only raises the return, can stop a run of the switching form
  with an error. The solver holds the current of every voltage source to 1 pA, and
  the rounding of the capacitor's current is more. Give the source a resistance of
  1 mΩ or a load.
- With forced PWM another source may push a current back into the output. A step of
  that current moves the output less in the averaged form than with the pulses, by
  4 % on average and by up to 13 %, most at duty cycles below about 30 %. Use the
  switching form for such a step. The settled values agree, output and inductor
  current within 0.01 % and input current within 2 %. The same step of an ordinary
  load agrees within 2.1 %. These are 10 random converters with this version,
  measured on 2026-12-24.
- Near a crossover of a fifth of the switching frequency and a phase margin
  below about 10°, the averaged form is slightly optimistic. Confirm such a
  design with the switching form.
- An operating point with a constant-current load near or above the current limit
  may be refused. Declare the output with `initial_v`, or start with a smaller load
  and step or ramp it.
- At the edge of dropout the output of both forms can swing slowly, because the
  amplifier winds up while the duty cycle is at its limit.
- In dropout a pulse that the current ends just before the maximum on-time does
  is resolved to one solver step of the switching form.
- The transconductance, slope and losses of a real part vary. Use corners over
  the ranges in the manifest.

## Versions of `lmr36510a`

A design that pins a model digest keeps its version. Every other design uses
version 5. Version 3 and later read the real feedback divider and refuse the
parameters `feedback_ratio`, `efficiency`, `current_limit`, `maximum_duty`,
`loop_r`, `kp` and `ki` of the older ones. Remove them, or pin version 2 with
the digest `d412cf755438f6ffcadc7e2c03f1558c207eac08426e8911d33ce815ac2d59a0`.
To pin version 3, use digest
`2bbcb5b69cff540779bbf223ab410e67180cb5d5ad874ae20709c0d7879aa464`.

| Version | Loop | Differences |
|---|---|---|
| 1, 2 | Assumed constants, fixed efficiency of 80 % | Overstate load steps two to four times. The output floats up without load, further in an operating point than in a transient. Version 3 holds it as the switching form does |
| 3 | Derived from published curves | Conduction modes, losses and dropout as described here. Needs the inductor at the switch pin. Stated slope compensation range: 0.32 to 0.64 A/µs |
| 4 | Derived from published curves | Same circuits as version 3; only the stated slope compensation range differs |
| 5 | Derived from published curves | Optional slope recovery and late ramp; defaults write the same circuits as version 4 |

The built-in circuit model of the [controller example](../examples/garage-controller/simulation/built-in-model.md)
has its own averaged converter with the constants of version 2 and shares its
errors. The example's [benches](../examples/garage-controller/simulation/README.md)
use version 5 with the same default circuit; its `recovering-limit` study enables
recovery. Pass `--model lmr36510a=2` to its
scripts to repeat an older result.

The switching form's version 3 adds the same options and writes the same default
circuits as version 2. Version 2 likewise writes the same circuits as version 1;
only the stated range of the slope compensation differs. Version 3 of the
averaged form and version 1 of the switching form keep their old range in the
record. Lab shows a notice that the upper end of that range was twice TI's
value.

## TI's simulation model

TI offers an [unencrypted PSpice transient model, SNVMBX9 Rev. A](https://www.ti.com/lit/zip/SNVMBX9)
for the LMR36510A. Its ramp confirms the estimate above: 0.79 A per period,
ending at a fixed voltage, so it follows the clock. The earlier range reached
1.6 A per period at 400 kHz, twice that value. TI's loop gain and zero, 34 A/V
and 5.3 kHz, equal ends of the ranges above. The optional recovery
([Peak limit](#how-the-forms-work)) meets the other published values that the
tests check, but its figure 8-18 overshoot is 141.93 mV in the averaged and
141.83 mV in the pulse-by-pulse form, where the test needs at least 141.96 mV
(TI: 167 mV, read in steps of 5 mV). It misses by up to 0.13 mV, so recovery
is off by default and the test bound is unchanged.

- Archive SHA-256
  `8d08e4990f5d2a681f9dffb0e5253c5fa054a32e965e1d35626844e1bb0008d8`,
  `LMR36510A_TRANS.LIB` SHA-256
  `f0860152779a7e061b0cfb096bbc30715ae924d8efd442933c06d36f195a1118`.
- The unmodified library does not run in ngspice 42 or 47: it uses PSpice
  expressions that ngspice rejects.
- A local, mechanical translation of the syntax ran in ngspice 47. Three of nine
  cases collapsed, and others showed extra pulses of about 46 ns and up to
  515 kHz. Tighter tolerances ended the runs.
- Where it ran, a 0.5 A ↔ 1 A step at 5 V gave −81 / +77 mV, and the data sheet
  shows −94 / +97 mV. For 0.1 A ↔ 1 A at 3.3 V it gave −73 / +44 mV against
  −99 / +86 mV in the data sheet.
- That translation is not part of this repository, so no test repeats these runs.

The archive reserves TI's rights and disclaims warranties. It contains no
separate license, so do not commit, bundle or redistribute the model or a
translation of it. Obtain it from TI and review the
[TI copyright terms](https://www.ti.com/legal/terms-conditions/copyright.html).
