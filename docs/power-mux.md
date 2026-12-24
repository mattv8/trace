# Power multiplexer models

Use these models when a rail can run from two supplies, such as USB and a battery, and you need to
know whether it survives the change. During a change the part disconnects one input before it connects
the other. In between, only the output capacitors feed the load.

| Model | Use it for |
|---|---|
| `tps2116` | The TI TPS2116DRLR in its package. Defaults are typical datasheet values |
| `power_mux` | Any other two-input part. Declare its values; the defaults describe no product |

Both are exploratory approximations. They support `op` and `tran` and never count as qualification.

## Check a supply change

1. Bind the part and its output capacitors. Give each capacitor the capacitance it keeps at its
   working voltage and its series resistance: `"variations":{"C3":{"derating":0.5,"esr_ohm":0.01}}`.
2. Add a `tran` bench that removes one supply. A source `contact` unplugs it, a `pwl` source lets it sag
   or shorts it.
3. Declare the load as a `current` if it is a regulator or logic. A resistor draws less as the rail falls
   and hides part of the droop.
4. Assert the `min` of the rail. Probe `primary` and `secondary` to see which input carries the load.
5. Add a corner with twice the delay. TI publishes only typical delays, so this shows the sensitivity,
   not a guaranteed worst case.

```json
{"id": "twice-the-delay", "parameters": {"U1": {
  "switchover_delay_1v8": 35.4e-6, "switchover_delay": 12.4e-6, "switchover_delay_5v": 16e-6}}}
```

Compare the result with this estimate:

```text
droop = load current × (switchover delay / storage + series resistance)
0.5 A × 6.2 µs / 47 µF = 66 mV
```

The bench step does not have to resolve the gap. The models make the solver do that.

## Run the examples

`examples/power-mux` holds three small circuits of its own. They are simulation examples without routing,
not reviewed products.

```sh
uv run --frozen tracecad import examples/power-mux/usb-battery.json
uv run --frozen tracecad lab usb-battery-mux --settings '{"bench":"usb-unplugged","corner":"nominal"}'
```

| Design | Circuit | Lowest rail when the main supply goes |
|---|---|---|
| `usb-battery-mux` | USB or a Li-ion cell, whichever is higher | 3.48 V. With the cell at 3.3 V: 2.99 V, or 2.56 V with only 4.7 µF left, which fails |
| `backup-supply-mux` | 3.3 V rail with priority over a coin cell | 2.84 V. With an aged cell 1.99 V, which fails |
| `dual-adapter-mux` | Two 12 V supplies on the generic model | 10.30 V. With a ten times slower part 6.92 V, which fails |

The cases that fail do so on purpose. The notes in each design name them.

## What happens during a change

A path conducts once its timer has run for the switchover delay. The timer runs only while the path is
selected, the other path is open and the output is not above the input. Four effects follow:

- **A lower new input is undershot.** The path first waits until the output has fallen to 17 mV above the
  new input. Then the delay starts. The lowest output is `input + 17 mV − load current × delay / storage`.
- **A missing second input turns the output off.** With MODE high, a low PR1 selects IN2 even if nothing
  is connected there.
- **A weak input can chatter.** Losing the load lifts the input again. If that moves PR1 by more than its
  hysteresis, the part reconnects, loses the input, and repeats. TI states that PR1 has no hysteresis.
  External hysteresis larger than that lift stops it. A capacitor at PR1 or at the input bridges short
  dips, but on a slow decline it only delays the chatter.
- **Two similar inputs can alternate.** In highest-input mode the loaded input sags below the other one.
  TI advises against this mode for two inputs of the same voltage and recommends input capacitors
  ([TPS2117 datasheet SLVSGZ5A](https://www.ti.com/lit/ds/symlink/tps2117.pdf), section 7.3.2; same logic).

Above 1 V at the output a change skips the soft start. Below 1 V the output starts again with the turn-on
delay and the slew of a cold start.

## Parameters

Voltages are in volts, times in seconds. Section numbers refer to the
[TPS2116 datasheet SLVSFG1A](https://www.ti.com/lit/ds/symlink/tps2116.pdf).

| Parameter | `tps2116` default | Source |
|---|---|---|
| `on_resistance` | 0.04 Ω | 6.5 at 3.3 V; 0.059 Ω maximum |
| `priority_reference` | 1.0 | 6.5; 0.92 to 1.08 |
| `priority_hysteresis` | 0.004 | Assumption; [TI states there is none](https://e2e.ti.com/support/power-management-group/power-management/f/power-management-forum/1158888/tps2116-hysteresis-of-the-vref-comparator) |
| `uvlo`, `uvlo_hysteresis` | 1.6, 0.05 | Lowest rated input; the hysteresis is an assumption |
| `input1_margin`, `input2_margin` | 0.1, 0.2 | 6.5 test conditions: IN2 wins 0.2 V above IN1 and gives way 0.1 V below it |
| `switchover_delay_1v8`, `switchover_delay`, `switchover_delay_5v` | 17.7, 6.2 and 8 µs | 6.6 at 1.8, 3.3 and 5 V. Set all three for a constant delay |
| `reverse_blocking`, `reverse_release` | 0.042, 0.017 | 6.5 |
| `reverse_response` | 2 µs | 6.5 |

`power_mux` has one `switchover_delay` for every voltage. It adds `mode_low`, `mode_high`,
`startup_delay` (to 10 % of the output), `startup_rise` (10 to 90 %) and `restart_voltage`, which the
`tps2116` takes from sections 6.5, 6.6 and 7.3.2. Its terminals are `gnd`, `out`, `in1`, `pr1`, `mode` and
`in2`; map them to any pads.

New `tps2116` bindings use version 3. A saved design keeps the version whose digest it stores; a binding
without a digest follows the current version. Versions 1 and 2 have no gap between the inputs and
therefore no droop.

## How far to trust it

| Compared with | Result |
|---|---|
| Closed forms for the droop, 492 runs per solver, steps from 1.25 to 300 µs | 1 % deeper on average, at most 9.6 mV of 1860 mV |
| Declared delay, 0.1 µs to 1 ms | Gap 0.3 to 1 % longer, never shorter. The paths never overlap |
| Datasheet turn-on delay and rise at 1.8, 3.3 and 5 V | Within 5 % |
| TI's PSpice model, lowest point after PR1 crosses 1 V | 6.4 against 6.3 µs at 3.3 V, 8.2 against 7.3 µs at 5 V |
| TI's PSpice model, 5 V to 3.3 V with 10 Ω and 10 µF | 3.12 V against 3.26 to 3.29 V |
| TI's measured waveform, figure 6-12 at 5 V and 10 Ω | 8 µs without a supply against about 3.4 µs |

Ngspice 47 and 45.2 give the same results. In the last two rows the models follow the datasheet where
other evidence is milder. TI's PSpice model reconnects 2 µs after the output has reached a lower input,
but both timing diagrams show the whole delay. The measured waveform has a shorter gap than the table,
so the model shows about twice its droop.

The built-in garage Lab has its own multiplexer. In 72 cases with identical inputs both switch in the
same order and settle within 20 µV. The Lab decides 13 to 23 µs late and connects the new input
gradually, so its rail dips up to 28 mV deeper with nominal parts and 67 mV in its low corner. Without
those two simplifications the lowest voltages agree within 1 mV.

## Limits

- The models decide within 0.25 µs. No response time is published, so the pace and depth of chatter are
  indicative only.
- Only resistance limits the inrush into a rail that steps up, and the current into a shorted input until
  its path opens. There is no current limit, thermal shutdown or temperature dependence.
- The ST output, supply current and leakage are not modelled, nor is the reset after an input collapses
  faster than 1 V in 10 µs.
- An operating point has no reverse current. Between two close inputs in highest-input mode it can split
  the load, which the transient then resolves.
- Every change of input costs about 100 solver samples. With five probes, a bench that chatters for about
  a thousand changes fills the 16 MiB output limit and is refused. Shorten it or probe less.
