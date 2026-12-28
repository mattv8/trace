# Exploratory garage-controller simulation

Generate either fixture from the repository root. Both use all 62 components
of the seeded example. Use an empty local Trace store for these first imports:

```sh
uv run --frozen python examples/garage-controller/simulation/loader.py > garage-simulation.json
uv run --frozen tracecad import garage-simulation.json
uv run --frozen python examples/garage-controller/simulation/stress.py > garage-stress.json
uv run --frozen tracecad import garage-stress.json
```

`garage-simulation-full` has 31 cases. `garage-simulation-stress` adds 22
cases in a separate project to stay within the 32-run limit. The seeded
project keeps its original Lab profile. Both copies retain the draft's
evidence and physical design metadata. Each loader locks the current model
digests; regenerate after a deliberate model update. For later imports use
`--expected` with the target project's current revision.

To see what a device model changes, or to repeat an older result, bind a
released version instead of the current one:

```sh
uv run --frozen python examples/garage-controller/simulation/stress.py --model tps2116=2 > garage-stress.json
```

Results recorded before the current models used
`--model lmr36510a=2 --model tps2116=2 --model fuse0466=1 --model smaj33a=1
--model aqy212sx=1 --model tlv803ea29=1 --model tps3808g01=1`.

In Lab, select a bench and corner, then run it. Inspect the individual
checks even when the solver completes. For the complete local regression
matrix with ngspice installed, run `uv run --frozen pytest -q tests/test_garage_example_*.py`.

## Interpreting the results

- Where a bench checks for power and reset release, it requires 3V3 between
  3.0 and 3.6 V and EN at least 2.475 V at 249 ms from the start of the bench.
  `tvs-disturbance` checks both at 300 ms instead. Where present, `supply-holds`
  requires at least 3.0 V from 250 ms onward (300 ms for `tvs-disturbance`).
- `weak-start` checks for 3.0–3.6 V on 3V3 at 100 ms, 90 ms after the input
  ramp ends. `auto-reset-reset-request` checks 3V3 at 249 ms but requires EN
  to stay at or below 0.6 V. `input-reverse` requires the magnitude of 3V3
  to stay at or below 0.6 V. These electrical checks do not establish that
  the MCU runs firmware.
- `door-command` and `light-command` drive 250 ms GPIO pulses; `lock-command`
  drives GPIO32 for 2.2 s in a 2.24 s window. Contact duration comes from
  the simulated load current. The lock bench allows 3 ms of error.
  The [step-size test](../../../tests/test_garage_example_simulation.py) compares
  200 µs with 100 µs at all three corners. It requires the same verdicts and
  contact durations within 5 µs of each other. The earlier models used 50 µs;
  a separate 50 µs check on ngspice 47 also kept all verdicts and changed the
  duration by 0.27 µs.
  `relay-stuck` deliberately fails the illustrative closure limit for a held
  GPIO and for a shorted contact with the GPIO low. The observation window
  bounds the reported duration, not how long a real contact can stay closed.
- `slow-decay` drops 20 V to zero over 0.6 s. Its derated corner combines low
  supervisor and buck shutdown thresholds with maximum mux and winding
  resistance. The stress project covers 12 and 30 V. The pre-cutoff check
  requires a powered rail at 240 ms. A reset-latency failure means EN
  exceeded 0.6 V while the rail was below 3 V for more than the assumed
  1 ms allowance. This observes electrical levels, not CPU execution.
- `usb-handover` checks the minimum during transfer separately from recovery.
  The simulated minimum is 3.296 V. Repeated transitions
  reach 3.258 V with the 6.6 Ω load, and 3.237 V with twice the typical mux
  delay. The packaged mux leaves both paths off for the typical delay; see
  [how far to trust it](../../../docs/power-mux.md#how-far-to-trust-it). Use the
  [built-in transfer scenarios](../../../docs/simulation.md) for MCU operation
  and command width.
- `fuse-margin` asks the thermal fuse model how close its element came to
  melting, at 25 °C. `fuse-i2t` is the older check against the melting I²t, which
  holds for pulses up to 1 ms. Both are reported. See
  [power transients](../../../docs/power-transients.md#judge-a-fuse) for the limits.
- `accessory-insertion` first shows that the insertion took place: at least 19 V
  behind fuse and diode. That is a condition of the case, not a limit of the
  design. With an open fuse its other checks would pass too.
- `weak-start` starts from 20 V behind 100 Ω, which are assumed. The inrush of the
  converter pulls the input of U7 below its threshold for about 10.7 µs at a time.
  TI states twice how long a dip at 5 % overdrive has to last until U7 resets the
  board: 20 µs in table 6.6 and 9.9 µs in figure 6-5 (shallower parts of a curved
  dip count more slowly in the model). **It starts with both, but with the second
  by a narrow margin.** Behind 110 Ω U7 then resets it again and again.
- The 60 V disturbance through 100 Ω exercises
  the TVS approximation, not a rated surge waveform.

## Failing checks in detail

Nine checks fail across the 53 cases on both ngspice 45.2 and 47, and all of
them are known. Two `relay-stuck` checks fail by design. Some others fail
because of an idealized source or load, or because their limit does not apply.
The second column shows related checks under different conditions. Every
original bench, limit and check remains, and still fails where it failed. One
criterion was added: **the fuse is now judged by the heat of its element,
because its I²t limit holds only for pulses up to 1 ms.**

| Finding | Repeated with | What it shows |
|---|---|---|
| Built-in Lab **Power-down**: up to 2.94 ms with `v(run) > 0.5` while 3V3 is below 3 V. USB is absent and the programmed MCU load is zero | The packaged `idle-decay` bench checks EN above 0.6 V while 3V3 is below 3 V. At 29.5 mA: 1.3 ms with the latest reset, 0.7 ms with nominal parts. At 77.5 mA with the latest reset: 0.7 ms | The two longest intervals exceed 1 ms, but the checks observe different signals. Nobody has measured what this board draws while its supply fades |
| Fuse I²t of 0.039 A²s in a slow decay, above the 0.0276 A²s that melt it in a short pulse | The heat of the element in the same decays: at most 6 % of its melting rise | The I²t check still **exceeds its limit**, in `decay-12v-heavy`. The limit does not apply to a decay of 0.6 s. The current stays at 0.5 A, below the 0.75 A rating |
| 21 A peaks when the accessory supply returns | `accessory-insertion`: 21 A through 2 m of AWG 20, 7 A from a 2 Ω supply, 57 A from a stiff 30 V supply | Real for a stiff supply. One insertion uses 2 to 27 % of the melting I²t. For 1000 pulses Littelfuse allows 38 % each, if at least 10 s pass between them. The illustrative 2 A limit has no part behind it and still **fails** |
| Buck output above 3.2 V, 150 ms after USB has taken over | `usb-retention`: 1 V after 4.1 s, 4.9 s with large storage | Real. The converter has no discharge path of its own. The assumed 1 V after 150 ms still **fails** |
| `auto-reset`: EN above 0.6 V for 2.3 ms while the rail is still below 3 V | `powered-bridge`: never | The number comes from the bench. It holds DTR and RTS at 3.3 V before the USB bridge that drives them has power, and only that differs. This does not prove a clean start of a real board |

- **Time below 3 V** follows `C × (3.0 V − reset threshold) / I`, plus 0.24 ms to
  discharge EN. Only the storage behind the open mux counts, not that of the
  converter. The supply voltage makes no difference: `decay-12v-heavy` and
  `decay-30v-heavy` both take 0.34 ms.
- **The assumed load** is 20 mA for the MCU and 9.5 mA for the USB bridge. The
  20 mA are the lower end of what Espressif lists for a dual-core ESP32 at 80 MHz
  with its radio off, not a guaranteed minimum in a brown-out. The bridge is
  assumed to draw its typical current although no USB cable is connected.
- **The fuse** comes closest to melting in `input-inrush`, at 7 % of its melting
  rise at 25 °C. The slowest decay here takes 0.6 s; slower ones are not tested.
- **Insertion peaks** depend on the supply impedance, which nobody has measured.
  The three corners are examples, not limits. With the stiff 30 V supply, the
  lowest voltage at the connector near 15 µs, when D10 turns off, also depends on
  the solver: 28.7 V as shipped, 29.1 V with `gear` and 27.8 V at a quarter of
  the step (ngspice 47, arm64). Don't use it, or the diode's reverse peak, as a
  rating.
- In the [closed loop with firmware](../../../docs/firmware-coupling.md), the chip's
  brown-out detector acts 7 to 10 µs before the supervisor resets the chip if all
  three relays are driven as the supply collapses (about 26 µs after it with the
  relays off). The simulation can't order events that close, so nothing may rely
  on which one comes first.

## When the tolerances move together

Three studies move 58 inputs of this circuit together and look for the lowest
3.3 V rail. The ESP32 needs at least 3.0 V. With release ngspice 45.2 on Linux
x86-64 the two default-limit studies **pass**:

- `every-range` allows every combination. The lowest rail of its 2,785 cases
  is 3.066299 V, 66 mV above the limit.
- `rated-converter` leaves out combinations in which the calculation leaves
  the converter less than 1 A over a full clock period. The lowest rail of its
  3,022 cases is 3.066293 V. It dates from the time when
  `every-range` failed and stays for comparison. The rule cannot tell which
  combinations a real part can have.
- `recovering-limit` uses `every-range` with the `recovering` bench corner,
  setting U2's `slope_recovery` to 200 and `slope_after_period` to 0.225.

With the earlier 51 kΩ for R15 instead of 33 kΩ, the lowest rail was
3.025327 V. The supply monitor now asks for the change to USB at 4.68 V instead of
4.24 V.

With a recovering current limit, the lowest simulated rail was 3.06626 V,
66.26 mV above the limit. The first x86-64 attempt was incomplete. All six
variants passed on arm64 and in the full x86-64 repeat at lower machine load
([details](../../../docs/variability.md#what-the-result-does-not-cover)).

Until 26 December 2026, also with 51 kΩ but with a wider range of one input, `every-range` **failed**: 343 of 2,715 cases fell below
3.0 V, the lowest to 2.907651 V. The range was too wide. Slope
compensation lowers the converter's peak current limit during each pulse, and
the range let it take away 1.9 A in one clock period. TI's documents support
0.8 A. We solved 40 failing combinations again, with 51 kΩ and less of it: they fall below
3.0 V from 1.47 A at the earliest, and at 0.96 A, the top of today's range, all
stay at or above 3.0258 V. The [study page](../../../docs/variability.md#example-the-garage-transfer)
has the details.

What this does not show:

- A search does not prove that no worse combination
  exists. With 51 kΩ the `rated-converter` search on arm64 missed the lowest rail that the
  x86-64 search found, and ended 41 mV higher. The counts say nothing about
  yield, and nothing was measured on a board.
- By default slope compensation lowers the model's current limit for good.
  Optional recovery approximates TI's simulation model; see the
  [stricter check](../../../docs/variability.md#what-the-result-does-not-cover).
- After the loss of the 12 V supply, the converter's input falls below 4.2 V,
  the lowest that TI recommends. How the part behaves there is not specified.
  With a resistance of its high-side switch of up to 0.70 Ω, 1.5 times TI's
  maximum, all 2,780 cases on arm64 pass, and the lowest rail is 3.066280 V.
- TI states no spread for the slope compensation. 20 % is assumed.
- The separate built-in Lab study passes by only 2.7 mV, at 3.0027 V.

## Assumptions and missing evidence

In these 53 benches the MCU and USB bridge are boundary ports with assumed
external sources, not firmware. A separate
[closed-loop nominal check](../../../docs/firmware-replay.md#compare-the-built-in-and-packaged-garage-inputs)
couples the packaged board to the emulated request-pin controller under a 120 s
per-solve limit (for coupled runs only; ordinary runs stay at 20 s, and checks,
16 MiB and 100,000 points are unchanged). On `5f2db63` (ngspice 47) one
`200 → 100 µs` run closed with all four contact checks passing and a 4.43 ms
`press-length` margin; earlier 20 s attempts on `0f8836b` failed at 100 µs
(`5344b5`) and were inconclusive at 200 µs (`6f4cd2`), and the declared
`100 → 53.3 µs` pair was not repeated (scaling linearly from 10.42 MiB at 100 µs
estimates about 19.5 MiB at 53.3 µs, above 16 MiB). The wall panel is an assumed
differential 24 V / 2.4 kΩ fixture
with a 1 GΩ simulation reference; it is not evidence of real panel behavior or isolation
withstand. Relay drive resistance, rail load, source impedances and capacitor
derating are assumptions. The transfer and decay benches use fixed 3.3 V
effective values of 88 µF each for C16/C25/C28 and 53 µF for C17.
The derated and heavy stress cases use 80% of those estimates.
The slow-decay load is a 6.6 Ω approximation to
500 mA at 3.3 V that tapers with rail voltage, unlike the legacy sustained
current load. Outside programming scenarios the power benches leave the
bridge control lines high impedance. No actual accessory decay, contact load,
GPIO drive or startup glitches have been measured.

Before correlating predictions, freeze error limits and reserve independent
holdouts across units and operating points. Aim for at least three units for
initial component characterization. See [local correlation](../../../docs/hardware-correlation.md).
The draft requires independent engineering review and physical validation
before fabrication or energizing. Simulation cannot resolve those open items.
