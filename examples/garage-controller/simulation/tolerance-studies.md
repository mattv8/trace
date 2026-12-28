# Tolerance studies of the supply transfer

These [studies](../../../docs/variability.md) vary the uncertain inputs of the garage
controller together.

The garage controller loses its 12 V accessory supply while USB is present.
The ESP32 module needs at least 3.0 V. Three studies move 58 inputs together and
look for the lowest rail. `every-range` allows every combination.
`rated-converter` leaves out those that break the
[1 A rule](#why-the-second-study-restricts-the-model). The peak and valley
current limits of the converter move together, so each study has 57 independent axes.
`recovering-limit` uses `every-range` with the `recovering` bench corner, which
sets U2's `slope_recovery` to 200 and `slope_after_period` to 0.225.

Both default studies pass. The lowest rail is 3.066 V, 66 mV above the limit. Before
R15 changed from 51 kΩ, the lowest rail was 3.025 V. With 33 kΩ
the supply monitor asks for the change to USB at 4.68 V (4.50 to 4.86 V in the Lab's corners) instead of 4.24 V, while the
converter has more input voltage left. This is the result with
the default current limit. With recovery, the lowest simulated rail across
the six variants on both machines was 3.06626 V, 66.26 mV above the limit;
see [what the result does not cover](#what-the-result-does-not-cover).

| Solver and machine, R15 = 33 kΩ | Study | Cases | Lowest rail on the study grid | Lowest on the finer grid | Verdict |
|---|---|---|---|---|---|
| Release ngspice 45.2, Linux x86-64 | `every-range` | 2,785; all pass | 3.066299 V (`attribution-0298`) | 3.066352 V | `PASS` |
| Release ngspice 45.2, Linux x86-64 | `rated-converter` | 3,022; all pass | 3.066293 V (`search-1638`) | 3.066352 V | `PASS` |
| Release ngspice 45.2, Linux arm64 | `every-range` | 3,052; all pass | 3.066280 V (`attribution-0298`) | 3.066352 V | `PASS` |
| Release ngspice 45.2, Linux arm64 | `rated-converter` | 3,118; all pass | 3.066327 V (`attribution-0369`) | 3.066352 V | `PASS` |

No case lacked a result. Varying one input at a time in 97 single changes gave
a minimum of 3.116401 V. The 108-case [transfer gate](transfer-gate.md) goes
lower, to 3.047 V. It solves the built-in Lab circuit, whose corners count the
tolerance of the converter's reference twice.

## Before R15 changed

With 51 kΩ both studies passed too, but with 25 mV to spare:

| Solver and machine, R15 = 51 kΩ | Study | Cases | Lowest rail on the study grid | Lowest on the finer grid |
|---|---|---|---|---|
| Release ngspice 45.2, Linux x86-64 | `every-range` | 2,669 | 3.025327 V (`attribution-0281`) | 3.025444 V |
| Release ngspice 45.2, Linux x86-64 | `rated-converter` | 3,220 | 3.025478 V (`search-1598`) | 3.025699 V |
| Release ngspice 45.2, Linux arm64 | `every-range` | 2,904 | 3.025310 V (`attribution-0306`) | 3.025557 V |
| Release ngspice 45.2, Linux arm64 | `rated-converter` | 2,838 | 3.066312 V (`search-0914`) | 3.066352 V |

These runs were made at `58c08d1`, a commit from before a rebase.
On `development` the same change is `450970f`. The converter model, the
study code and the garage design are the same in both.

The two `rated-converter` searches ended 41 mV apart. The rail had two separate
low points: one where USB already carries the board, and a lower one
during the change, where the converter stops as early as possible. The arm64
search stayed at the first. So a search can miss the lowest combination. With
33 kΩ all four searches end at the first point.

## Why the old range failed

Slope compensation lowers the converter's peak current limit during each
pulse, so a long pulse gets less current. The old range let it reach
0.64 A/µs at any clock. At the lowest clock, 340 kHz, that is 1.9 A in one
period. TI's documents support 0.8 A per period, and TI's simulation model
keeps it at any clock ([derivation](../../../docs/buck-model.md#lmr36510a-values)). The
`buck-ramp` input now covers 0.64 to 0.96 A per period. The other 57 inputs
kept their ranges and no circuit of the model changed. All numbers in this
section are for R15 = 51 kΩ.

| Solver and machine | Study | Cases | Lowest rail on the study grid | Lowest on the finer grid | Below 3.0 V |
|---|---|---|---|---|---|
| Release ngspice 45.2, Linux x86-64, `92fbc41` | `every-range` | 2,715 | 2.907651 V (`search-0940`) | 2.907794 V | 343 |
| Release ngspice 45.2, Linux arm64, `92fbc41` | `every-range` | 2,983 | 2.907507 V (`search-0689`) | 2.907793 V | 640 |
| Release ngspice 45.2, Linux x86-64, before `08d9378` | `rated-converter` | 2,771 | 3.066316 V (`attribution-0294`) | 3.066352 V | none |
| Archived ngspice 47, macOS arm64, `0f8836b` | `every-range` | 2,807 | 2.907649 V | 2.907850 V | 343 |
| Archived ngspice 47, macOS arm64, `0f8836b` | `rated-converter` | 2,896 | 3.066293 V | 3.066340 V | none |

Both release `every-range` rows were run at `92fbc41` on 26 December 2026. The
x86-64 row equals the result that the guide to studies gave for v0.45.0. The release
`rated-converter` row is that earlier result; it was not run again. Its 3.0663 V
was not the lowest rail of the old range either: the combination that gives
3.0255 V with today's range was part of it and met the rule.

Every failing case of the two release searches has a ramp of at least 1.6 A
per period, twice the supported value. To see how far away the failure is, we
solved 40 of the 640 failing arm64 combinations again with less ramp and
everything else unchanged: the 20 with the smallest ramp and the 20 with the
lowest rail. They fall below 3.0 V from 1.47 A per period in the least
favorable case, 1.8 times the supported value, and from 1.81 A in the most
favorable one. At 0.96 A, the top of today's range, all 40 stay at or above
3.0258 V. This was not a search for the smallest failing ramp. With 33 kΩ
the worst arm64 case stays at or above 3.0427 V up to 3.2 A per period, the highest
value tried.

## What decides the worst case now

In the worst case the change itself no longer decides. The lowest rail is the
level that the USB path holds with its weakest parts. The last column says how
much higher the lowest rail of the x86-64 search is with that one input back at
nominal:

| Input | End of its range | Gain at nominal |
|---|---|---|
| USB regulator | lowest | 86.8 mV |
| Board temperature | hottest | 20.3 mV |
| Copper resistance of the 3.3 V rail | highest | 15.8 mV |
| Multiplexer resistance | highest | 9.8 mV |
| Copper of the USB path | highest | 8.0 mV |

With 51 kΩ the delay of the multiplexer, the converter's reference and the
supply monitor decided it. None of the converter's inputs is among these five.

## What the result does not cover

- **Margin and search:** No search proves that a worse combination does not
  exist. Counts do not estimate yield; nothing was measured on a board.
- **Current limit:** By default the ramp lowers the model's current limit for
  good; the optional recovery approximates TI's simulation model. A part that
  recovers can deliver more current than the default model. The stricter check
  uses `recovering-limit` in six variants: as shipped, averaging over 50 pulses,
  no averaging during the event (100,000 pulses), late share 0 and 1, and
  high-side resistance up to 0.70 Ω. Each runs on release ngspice 45.2 on arm64
  and natively on x86-64. A pass requires every case to have a result at or above
  3.0 V, every finer run to pass, and each margin to be at least ten times the
  change under finer settings. A negative control with the four storage capacitors
  at one fifth of their value must fail. The two states' time constant is varied
  from 0.02 to 1 period on the 40 lowest cases, and every report's circuits are
  compiled again from the commit and compared.

  The first x86-64 attempt was **incomplete**. With four studies running at
  once, 64 of 2,906 cases in the main study and 87 of 2,625 with 50 pulses
  reached the solver's 20 s limit. All 151 passed in isolation in at most
  9.38 s. Those diagnostic results do not fill gaps in the first attempt.
  We repeated all seven x86-64 runs with two studies at a time, keeping the
  same circuits, limits and rules. We kept the original arm64 runs.

  All 19,072 arm64 and 18,332 repeated x86-64 cases across the six variants
  passed, including 169 finer runs in total. The negative controls caught
  676 and 728 cases below 3.0 V respectively. Varying the time constant
  moved the lowest rail by at most 0.050 mV in the 40 cases tested.
- **Input below 4.2 V:** After the loss of the 12 V supply, the converter's
  input falls below 4.2 V, the lowest that TI recommends. How the part behaves
  there is not specified. A weaker gate drive would raise the resistance of its
  high-side switch. With up to 0.70 Ω, 1.5 times TI's maximum, the lowest rail
  of 2,780 arm64 cases is 3.066280 V, and all pass.
- **Ramp spread:** TI states none, so 20 % is assumed. The study also assumes
  that a part with a slower clock keeps its ramp per period, as TI's simulation
  model does.

The studies use the averaged converter form. To compare it with the switching
form, we solved the converter alone in both forms, fed with the input voltage and
the load current of the x86-64 worst case with 51 kΩ. Averaged over a clock period, both
agree within 4 mV until the multiplexer disconnects the converter. The rail
reaches its lowest point after that.

## Run the studies

From the repository root, generate the design once with the
[current generator](joint.py) and
[copper data](copper.json). The
generated `joint.json` has SHA-256
`f5b63bef726147c8bbbb67b2616334af6caaf7d16c71c84b84b9af7aa7139812`.
The main `recovering-limit` runs used this design at `9f26c4a` before rebase.
The earlier `every-range` and `rated-converter` runs used the design with SHA-256
`260ede7dcc8dc464f898ca3b8230d263e7c2cbc1ad62e3cc0085c3e6f7cb058c`.
The commands below use the models in your checkout and the ngspice on
`PATH`. Use the release build for a comparison with the release rows above.

```sh
uv run --frozen python examples/garage-controller/simulation/joint.py > joint.json
uv run --frozen python -m tracecad.sim.study joint.json \
  --study every-range --workers 6 --report every-range-report.json
uv run --frozen python -m tracecad.sim.study joint.json \
  --study rated-converter --workers 6 --report rated-converter-report.json
uv run --frozen python -m tracecad.sim.study joint.json \
  --study recovering-limit --workers 6 --report recovering-limit-report.json
```

Changing a part can move the worst case, and a replay of the old one misses that. Run the
`every-range` and `rated-converter` searches again, then all 53 [packaged benches](README.md),
on one revision.

Run the commands separately. `every-range` exits with code 0 when it passes;
a failed study writes its report and exits with code 1. To repeat the runs
with 51 kΩ, check out `450970f`. To repeat the old range, check out `92fbc41`. Its `joint.json` has SHA-256
`1b2ea1ea739e771631dc86ef19b1cade63e74aa3793ef7cda4910d9af1dd223b`.

## Why the second study restricts the model

**We added the rule after the old unrestricted failure.** We recorded it at
12:53 on 24 December 2026, before the first run with it. Today `every-range`
passes without the rule; `rated-converter` remains for comparison with older
results. In `rated-converter` the peak limit minus the slope compensation over
one **full clock period** must be at least 1.0 A. A switch can turn off before
the period ends.

[TI's data sheet SNVSBD7B](https://www.ti.com/lit/ds/symlink/lmr36510.pdf)
lists a 1 A output current and a 4.2 V minimum input (§6.3). It describes
the low-side limit as setting the maximum load current and notes that the
high side can trip first, for example at high input voltage (§7.3.3).
In the [model](../../../docs/buck-model.md#how-the-forms-work) the ramp can instead make the
high side limit current at **low** input voltage, when pulses get longer.
Figures 8-10 and 8-11 show typical 1 A dropout points of 4.095 V and
11.020 V from 4.51 V and 11.44 V. The preliminary model gave 4.114 V and
10.965 V at nominal, but only 2.729 V and 7.237 V with the peak and valley
limits at 1.6 A and 1.0 A, 0.8 A per period and a 400 kHz clock.

The full-period rule cannot identify actual dropout or establish which
combinations are physically possible. For example, at 400 kHz with 0.8 A
per period, a 1.799 A peak limit and its linked 1.14925 A valley limit,
the calculation leaves 1.799 − 0.800 = **0.999 A**. The rule excludes this
combination. Yet at 4.51 V in and 1 A out the model gives **4.113994 V**,
within the [test's 0.6 % tolerance](../../../tests/test_garage_example_joint.py) of the
point in figure 8-10.

The separate built-in Lab study passes since R15 has 33 kΩ, but only just:
**3.0027 V**. With 51 kΩ it failed at 2.9997 V.
Its monitor delay is fixed and its low corner counts the converter reference
tolerance twice. Using 0.985 V instead of 0.970 V alone gives 3.0473 V.
The packaged model uses a monitor delay that depends on overdrive. Its 3V3
copper inductance is an estimate.
