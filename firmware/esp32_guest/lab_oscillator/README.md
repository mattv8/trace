# Guests for closed loops

This standalone PlatformIO project holds two small programs for
[closed loops with a circuit](../../../docs/firmware-coupling.md). They are emulator
diagnostics, not product firmware or evidence about physical hardware.

| Environment | Module | Pins | What it does |
|---|---|---|---|
| `lab-oscillator` | ESP32-MINI-1 | GPIO18 out, GPIO34 in | Samples the input twice, 100 µs apart, and drives its opposite if the samples agree. The circuit between the pins sets the period. |
| `lab-pump` | ESP32-WROOM-32E | GPIO26 pump, GPIO35 float switch, GPIO39 motor current | Runs the pump while the float switch pulls GPIO35 low. |

`lab-pump` keeps the pump off for 200 ms after every boot. It looks at its inputs once
per millisecond. If no motor current appears within 50 ms, or it disappears later, the
pump stays off until the next boot. The program prints each state as `LAB_PUMP <state>`.

The circuits are [`oscillator.json`](../../../examples/coupling/oscillator.json) and
[`pump.json`](../../../examples/coupling/pump.json) in `examples/coupling`.
