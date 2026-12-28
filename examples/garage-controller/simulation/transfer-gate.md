# Transfer gate

CI uses a [case matrix](../../../docs/case-matrices.md) to check that the garage
controller keeps its supply, its controller and one door command intact while it
changes between accessory power and USB.

The gate is a regression test on a simulated example board. It grants no
manufacturing approval, and the [qualification runs](built-in-model.md#run-the-supply-transfer)
are unchanged. A pass does not cover parts, layouts or loads outside its cases.

- [Run the gate](#run-the-gate)
- [What the gate requires](#what-the-gate-requires)
- [Results and accuracy](#results-and-accuracy)

## Run the gate

You need `uv` and `ngspice` on PATH.

```sh
uv run --frozen python -m tracecad.circuits.garage.transfer --workers 3 --out transfer.json
```

Give it no more workers than the machine has free cores: the Lab's 12 s limit for
one solve applies here too, and an overloaded machine reports timeouts.

To split the work, run each shard and then judge all reports together:

```sh
uv run --frozen python -m tracecad.circuits.garage.transfer --workers 2 --shard 1/2 --out part-1.json
uv run --frozen python -m tracecad.circuits.garage.transfer --workers 2 --shard 2/2 --out part-2.json
uv run --frozen python -m tracecad.circuits.garage.transfer --merge part-1.json part-2.json --out transfer.json
```

The guide to case matrices explains the
[options, exit codes and shards](../../../docs/case-matrices.md#run-a-gate) and
[how to read a failure](../../../docs/case-matrices.md#read-a-failure).

The merge refuses reports from other code, dependencies, boards, commands or
ngspice builds, and works out again which deck belongs to each case.

Each case records the ngspice version with the SHA-256 of its executable, the
integration method, whether the first method had to be replaced, and the SHA-256
of the deck that was solved and of every solver sample.

## What the gate requires

The 108 cases cross these axes. Each case starts one 250 ms door command at
500 ms and changes the accessory supply at 600 ms.

| Axis | Values |
|---|---|
| `direction` | `loss`: the accessory supply drops within 1 µs. `decay`: it falls to zero in 150 ms. `return`: it comes back within 1 µs while USB powers the board. |
| `input_v` | 12, 20, 30 V |
| `load_ma` | 100, 500 mA |
| `corner` | `nominal`, `low`, `high`: the Lab's component corners |
| `switchover` | `typical`: 6.2 µs with both mux paths off. `doubled`: 12.4 µs, a sensitivity study, not a guaranteed worst case. |

All checks use the solver's own samples. Every case is tied to the digest of the
deck that the present code builds for it. The tests compare every value of the
three corners with the number from its source, and pin the decks that hold these
values. The Lab's checks for this scenario apply, except that its **Source
handover** check does not fit a returning accessory supply. The gate adds:

| Check | Requirement |
|---|---|
| Declared conditions | The samples show the case's own conditions. The accessory source follows its declared course within 1 mV in every sample, USB stays at 5 V, the load draws its current within 1 %, and the buck settles within 0.1 % of the voltage of its corner. |
| Source change | The mux selector changes once, to the required source: within 10 ms of a loss, within the 150 ms ramp, or 12–35 ms after a return. The input capacitors can carry the lightest load for at most 4.9 ms. A return waits for U7's 12–28 ms release delay and the buck's start of at most 6 ms. |
| Break before make | The samples of the selector tell when the declared delay closes the old path and opens the new one. The old path lets go within 1 µs of its time, and the new one conducts at most 1 µs before its own. If the new one starts later, its source must lie below the rail until then. From the last sample with current in the old path to the first in the new one, at least the declared delay passes. While both paths are off, the samples are at most half that delay apart. |
| Supply paths | The old path carries the load from 550 ms until an abrupt loss or, in the other directions, until the selector changes. The new one carries it from 5 ms after the change to the end. The new path stays below 1 mA until the selector changes, and the old one from the takeover on. |
| Supply continuity | 3V3 never exceeds 3.6 V. From 450 ms to the end it stays at or above 3.0 V, EN stays above 0.75 × 3V3 and the MCU runs. The slopes beside the samples do not point below 3.0 V either. |
| Command width | The GPIO is high for 250 ms ± 0.1 ms, whatever the captured command says. |
| Command span | The GPIO is high and the contact is closed from before the selector changes until the new path carries current. |
| Contact timing | The contact follows the GPIO within 50 µs of the closed-form delays of the relay model. |
| Sample coverage | Samples cover the whole run, never more than 0.505 ms apart. |

The names of the reported metrics end in their unit: `_v`, `_a` or `_s`. These
need an explanation:

| Metric | Meaning |
|---|---|
| `source_gap_s` | Time between two samples whose current exceeds 1 mA in either direction: the last one of the old path and the first one of the new path |
| `takeover_delay_s` | Time that the new source waits for the rail to fall |
| `break_step_s` | Longest time between two samples while the mux keeps both paths off |
| `rail_dip_indicator_v` | Lowest point where the slopes beside two samples meet, a hint at a missed dip |
| `reverse_path_a` | Largest current from the rail back into a source |
| `command_lead_s`, `command_lag_s` | Time that the contact was closed before the change and after the takeover |

## Results and accuracy

All 108 cases pass. Runs on 2026-12-26, with R15 at 33 kΩ, gave:

| Metric | ngspice 47, macOS arm64 | Release ngspice 45.2, Linux x86-64 |
|---|---|---|
| Lowest 3V3, typical delay | 3.09128157 V | 3.09130048 V |
| Lowest 3V3, doubled delay | 3.04702039 V | 3.04703926 V |
| Highest 3V3 | 3.49986597 V | 3.49986570 V |
| Contact closure | 249.191–249.826 ms | 249.184–249.827 ms |

The weakest cases are an abrupt loss at 500 mA in the low corner. The input
voltage hardly matters there: 12, 20 and 30 V differ by less than 0.05 mV. They
leave 91 mV of margin above 3.0 V, or 47 mV with the doubled delay. With the
earlier 51 kΩ it was 88 and 44 mV.

Three comparisons support these minima. The tests repeat the first two and allow
0.5 mV:

- **Finer time steps, three cases.** Solver time points every 250 ns around the
  change move the weakest minimum of each direction by at most 0.29 mV.
- **A separate solution, three cases.** A fixed-step Runge-Kutta program for the
  mux, storage and USB regulator differs by at most 0.13 mV and 0.05 µs. It covers
  an abrupt loss at 500 mA in the low corner: 12 V with both delays, and 30 V with
  the doubled one.
- **Other solver builds, all 108 cases.** The two ngspice versions differ by at most
  0.25 mV. CI solves every case again on x86-64 and keeps the report as the
  artifact `transfer-gate`.

These comparisons check the solution of the model, not the model. The
[Lab limitations](built-in-model.md#run-the-supply-transfer) still apply: typical
delays, estimated capacitance under bias, an assumed supply and an open-loop
command.

`rail_dip_indicator_v` is an indicator, not a bound. It lies at most 0.4 mV below a
sampled minimum, but between flat samples it sees nothing.

The tests also solve circuits and commands that the gate must reject:

| Changed | Result |
|---|---|
| Original circuit without U7, 20 V, 100 mA, nominal corner | 3V3 falls to 1.4 V. The contact closes for 101 ms instead of 250 ms. |
| Storage bank C28 removed, doubled delay | 3V3 falls to 2.97 V. The supervisor resets the MCU. |
| C28 and the MCU rail capacitors at a fifth of their value | 3V3 falls to 2.90 V. The supervisor resets the MCU. |
| Mux 20 times slower | 3V3 falls to 2.3 V on a loss and 2.5 V on a return. |
| No USB | No source takes the load over. |
| Command 1 ms too short or too long, or a captured command of 249 ms | The width check fails, although the command spans the change. |
| Command before or after the change, second pulse, second output | The check for that defect fails. |
| A run counted for another voltage, load, corner, direction or delay | The samples contradict the declared case. |
| Samples removed around the change | The samples left do not show the break. |

Removing C28 alone at the typical delay still passes with 3.041 V. The gate does
not prove that every part is necessary.

With a light load the rail can stay above the new source for up to 0.16 ms. The
new path then waits much longer than the mux delay, which only the release of the
old path still shows.

In 37 cases the USB path starts with reverse current, because the Lab's mux model
blocks only above 42 mV. `reverse_path_a` reports its peak: up to 0.82 A on
ngspice 47 and 0.50 A on 45.2. The peak depends on the solver's time steps, so do not
read it as a rating. With steps 4 and 16 times finer, two 12 V cases give 0.50 and
0.32 A at the typical delay, and 0.67 and 0.59 A at the doubled one. With 51 kΩ both stay
between 0.30 and 0.33 A, so the peak may be higher now. The pulse lasts about 1 to 3 µs
and carries about 0.1 µC with either resistor. No check limits it.
