# Garage controller example

A relay controller with an ESP32, two supplies and three isolated contacts. It is one
example board, and it was the first one that Trace was tested with. Trace works with any
circuit: for yours, start with [Simulate a new circuit](../../docs/simulation.md).

**The board is a draft. Don't fabricate or power it.**

`uv run tracecad demo` creates it as the project `garage-controller`.

| Page | What it covers |
|---|---|
| [Packaged benches](simulation/README.md) | 53 cases with a `simulation_spec`, and why nine of their checks fail |
| [Built-in circuit model](simulation/built-in-model.md) | The model that the Lab uses for the seeded project |
| [Transfer gate](simulation/transfer-gate.md) | 108 cases of a change between two supplies, solved in CI |
| [Tolerance studies](simulation/tolerance-studies.md) | 58 inputs varied together |
| [Firmware in closed loop](simulation/firmware-loop.md) | ESP32 firmware in the emulator together with the board's circuit |
| [Firmware evidence](firmware/README.md) | Pulse and fault acceptance of the built-in fixture |
| [Network suite](network/README.md) | The production firmware on a simulated network |

Code that only this board needs is in [`tracecad/circuits/garage/`](../../tracecad/circuits/garage).
