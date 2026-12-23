# Exploratory garage-controller simulation

Generate either fixture from the repository root. Both use all 62 components
of the seeded example. Use an empty local Trace store for these first imports:

```sh
uv run --frozen python examples/garage-controller/simulation/loader.py > garage-simulation.json
uv run --frozen tracecad import garage-simulation.json
uv run --frozen python examples/garage-controller/simulation/stress.py > garage-stress.json
uv run --frozen tracecad import garage-stress.json
```

`garage-simulation-full` has 31 cases. `garage-simulation-stress` adds 11
cases in a separate project to stay within the 32-run limit. The seeded
project keeps its original Lab profile. Both copies retain the draft's
evidence and physical design metadata. Each loader locks the current model
digests; regenerate after a deliberate model update. For later imports use
`--expected` with the target project's current revision.

In Lab, select a bench and corner, then run it. Inspect the individual
checks even when the solver completes. For the complete local regression
matrix with ngspice installed, run `uv run --frozen pytest -q tests/test_opener*.py`.

## Interpreting the results

- `door-command` and `light-command` drive 250 ms GPIO pulses; `lock-command`
  drives 2.2 s. Contact duration comes from the simulated load current.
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
  The simulated minimum is 3.296 V, but the unloaded buck retains more
  than 3.2 V against the assumed 1 V discharge target. Repeated transitions
  reach 3.280 V with the 6.6 Ω load. The packaged mux models cold-start
  slew but omits the switching gap. Use the [built-in transfer scenarios](../../../docs/simulation.md)
  to check dead time, MCU operation and command width.
- Fuse I²t integrates the entire declared window. Comparing it with a typical
  melting integral is a screening calculation, not a trip prediction:
  the model omits cooling. The 20 V slow decay yields about 0.037 A²s
  against 0.0276 A²s. Repeated transitions also exceed the illustrative
  2 A peak limit (about 21 A with the specified edges and source impedance).
  The 60 V disturbance through 100 Ω exercises
  the TVS approximation, not a rated surge waveform.

## Assumptions and missing evidence

The MCU and USB bridge are boundary ports with assumed external sources, not
firmware. The wall panel is an assumed differential 24 V / 2.4 kΩ fixture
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
