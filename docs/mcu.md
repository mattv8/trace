# Local MCU instruction emulators

These independent, local Node.js adapters are not part of the web API or MCP.
They read only the binary file explicitly named on the command line; they do not
upload firmware or project files. Node.js 20.19 or later and npm 10 or later are
required.

```sh
cd tools/mcu
npm ci
npm test
node cli.js avr /absolute/path/firmware.bin --steps 10000 --time-ms 1
node cli.js rp2040 /absolute/path/firmware.bin --steps 10000 --time-ms 1
```

The result is JSON: `{"target":"avr|rp2040","events":[{"time_ms":0,"pin":"PB0","level":1}],"limitations":[...]}`.
Events use simulated time in milliseconds and binary levels. AVR records changes
to enabled port output latches; RP2040 records changes into driven GPIO states,
including a newly enabled low output. Input, high impedance, external circuits,
and analog behavior are not represented.

The AVR target is an ATmega328P instruction core with ports B, C and D at a
fixed 16 MHz. Supply a raw little-endian flash image, at most 32 KiB, starting
at address zero. Timers and other peripherals are not attached. The RP2040
target executes raw little-endian instructions directly from flash address
`0x10000000`; it does not run a boot ROM, load UF2, or apply reset vectors.
The code must perform any necessary hardware setup itself. Peripheral fidelity
is limited by the emulator, and neither target establishes real hardware timing
or correctness.

Defaults are 100,000 instructions and 10 ms simulated time; limits are at most
1,000,000 instructions, 1,000 ms simulated time and 10,000 events. Execution
stops at the first limit or when the RP2040 core waits. An instruction may
cross the simulated-time limit. These are simulated-time and instruction bounds,
not a wall-clock deadline. No network or API operation is involved in running
the CLI.

Dependencies are pinned in `tools/mcu/package-lock.json`: avr8js 0.21.1 and
rp2040js 1.4.4, both MIT licensed. Their full license texts are distributed in
their respective `node_modules/<package>/LICENSE` files after `npm ci`; source:
[avr8js](https://github.com/wokwi/avr8js) and
[rp2040js](https://github.com/wokwi/rp2040js).

## Closed-loop AVR and RC demonstration

`closed-loop.js` is a separate, local-only model. It reads an explicitly named
Trace `design.json` and trusted raw AVR binary. It accepts **exactly** two
components: `R1` pins 1/2 on nets `PB0`/`PB1`, and `C1` pins 1/2 on nets
`PB1`/`GND`. There can be no connectors, other parts, or other loads. Values are
positive decimal strings with an optional `p`, `n`, `u`, `m`, `k`, or `M` SI
multiplier; units are ohms and farads respectively. See the maintained fixture
`tools/mcu/fixtures/design.json`. This strict qualification is not a general
Trace circuit solver.

Reproduce the executable fixture and tests without an assembler (run from
`tools/mcu`, after `npm ci`):

```sh
npm test
# SBI DDRB,0; SBI PORTB,0; SBIS PINB,1; RJMP -2;
# CBI PORTB,0; RJMP -1
firmware="$(mktemp "${TMPDIR:-/tmp}/trace-avr-rc.XXXXXX")"
printf '\040\232\050\232\031\233\376\317\050\230\377\317' > "$firmware"
node closed-loop.js fixtures/design.json "$firmware" --steps 20000 --time-ms 1
rm "$firmware"
```

The JSON includes the interpreted R, C and time constant, bounded time/voltage
samples, and timestamped PB0/PB1 transitions with capacitor voltage. The tests
run real AVR instructions, check the input crossing precedes the output switch,
and compare the crossing time at two different resistance values to the
analytical RC response.

Assumptions: 16 MHz core; zero initial capacitor voltage; ideal 5 V high and
0 V low source with zero output impedance; an unconfigured PB0 is treated as
an ideal 0 V source; PB1 has infinite input impedance and no pull-up. Firmware
that enables PB1 output or its pull-up is rejected. PB1 is high on a rising
crossing of 3 V and low on a falling crossing of 1.5 V; these hysteresis
thresholds are **assumptions**, not guaranteed ATmega328P limits. The model
solves the exponential RC response exactly over each instruction's elapsed
cycles and applies output changes and samples the threshold at instruction
boundaries. Switching and threshold times are therefore quantized to those
boundaries. There is no supply droop, leakage, tolerance, load, parasitic,
ADC, real-world timing or hardware validation. These results cannot establish
electrical safety.

Defaults and maxima for instruction and simulated-time limits are the same as
the AVR CLI above; at most 10,000 transitions and 1,001 voltage samples are
returned. A single instruction can cross the time limit. No wall-clock timeout
is promised. Only the supplied local files are read; no web or API is involved.
