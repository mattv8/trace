# Run firmware in closed loop with a circuit

Use a coupling to find out what a circuit and its firmware do together: a load that resets its own
controller, a contact the firmware waits for, a supply that returns in the middle of a boot. Trace runs a
real ESP32 build in the [emulator](esp32-lab.md) and any [declared circuit](simulation.md) in ngspice until
both agree on every event, and then checks how far the result can be trusted.

This is a simulation of both sides. It is not a measurement and qualifies nothing. Run only firmware you trust.

## Run an example

You need ngspice, Docker, the [emulator image](esp32-lab.md#the-emulator-image) and PlatformIO.

```sh
pio run -d firmware/esp32_guest/lab_oscillator
uv run python -m tracecad.sim.firmware.couple examples/coupling/oscillator.json \
  --build firmware/esp32_guest/lab_oscillator/.pio/build/lab-oscillator \
  --image trace-emulator:local --corner nominal --report oscillator.json
```

The command prints the verdict and writes every event to the report. It returns 0 only if each loop is closed
and verified and each check passes. One corner takes 5 to 10 minutes. `tracecad couple <project>` takes a
stored project instead of a file.

| Example | Circuit | Try |
|---|---|---|
| `oscillator.json` with `lab-oscillator` | The firmware drives the opposite of what a comparator tells it. An RC network sets the period. | All corners pass. The period follows R2 and C4. |
| `pump.json` with `lab-pump` | One lithium cell feeds a pump and, through a regulator, the chip that switches it. | `nominal` passes. In `cold` another load resets the chip while the pump runs. In `unplugged` the firmware stops because no current flows. In `weak` the pump pulls the supply of its own controller down, and the result is `inconclusive`: the supervisor trips at 2.93 V, but below 3.0 V the chip may let go of the pump, and then no reset comes. In `weak-early-reset` it trips at 3.08 V, and the pump resets the chip at every start. |

## Couple your own circuit

1. Bind the ESP32 as a `port` and declare a `tran` bench that starts with every supply at zero. The bench's
   duration is the length of the run, 60 s at most.
2. Give nodes that switch a physical capacitance. A comparator with feedback, or a MOSFET with an inductor,
   has no solution in small steps without one.
3. Add the chip to `simulation_spec.couplings`:

   ```json
   {
     "id": "oscillator", "bench": "power-on", "ref": "U1", "target": "esp32-mini-1-n4",
     "tolerance_s": 5e-6, "shortest_pulse_s": 5e-5,
     "supply": {"pad": "3", "ground_pad": "1", "on_v": 2.3, "off_v": 2.3, "operating_v": [3.0, 3.6], "settle_s": 5e-5},
     "enable": {"pad": "8", "minimum_low_s": 5e-5, "thresholds": {
       "low": {"volts": 0.6}, "high": {"supply_fraction": 0.75},
       "rising": {"supply_fraction": 0.5}, "falling": {"supply_fraction": 0.5}}},
     "pins": [
       {"gpio": 18, "pad": "30", "output": {"high_ohm": 33, "low_ohm": 33}, "pull_ohm": 45000},
       {"gpio": 34, "pad": "9", "input": {
         "low": {"supply_fraction": 0.25}, "high": {"supply_fraction": 0.75},
         "rising": {"supply_fraction": 0.5}, "falling": {"supply_fraction": 0.5}}}]
   }
   ```

   Trace refuses a pad that is not the one of the module's datasheet, and a GPIO that the board connects but the
   coupling leaves out. If such a GPIO does not matter, list it under `ignored` with a reason.
4. Write checks for the bench as for any other. They are what the verdict is about.
5. Run one corner. If the verdict is `inconclusive`, look up its reasons.

| Reason | What to do |
|---|---|
| The solver's steps are too long to see every pulse | Use a shorter `step_s`. If pulses that short cannot matter to the board, raise `shortest_pulse_s`. |
| A finer solver moves an input event by more than the tolerance | Use a shorter `step_s` or a larger `tolerance_s`. |
| The loop with, for example, `gpio34 rising late` leads to another conclusion | The result depends on where a real chip switches. Make the edge steeper, or change the circuit or the firmware. |
| The answer depends on whether one input or another changes first | The firmware sees two changes closer than twice the tolerance. If the circuit really orders them, a smaller `tolerance_s` shows it. |
| The chip runs outside its operating range | Reset the chip earlier. If it only runs on for a moment before its reset, declare `below_range`. |
| The chip starts while its supply is too low, or too soon after | Hold the enable low until the supply is valid, with an RC network or a supervisor. |
| More than the budget of variants | Raise `budget.variants`, or give the named inputs steeper edges. |

### Fields

| Field | Meaning |
|---|---|
| `supply` | Pad, ground pad, the voltage at which the chip switches on and off, its operating range, and how long the supply must be valid before the chip may start. `detector_v` lists the eight levels of the brown-out detector. `current` adds the chip's own consumption, on and off. |
| `supply.below_range` | The longest time the chip may run below its operating range before it switches off, with a reason. Without it, any such time makes the result inconclusive. |
| `enable` | Pad, thresholds and the shortest low pulse that surely resets the chip. Without it only the supply decides. |
| `pins` | `output` gives the driver's resistances, `input` its thresholds. `pull_ohm` is needed if the firmware or a reset turns on an internal pull. `strap` is the level the pin needs at a start. |
| `low`, `high` | The voltages that surely read as low and high, in volts or as a share of the supply. |
| `rising`, `falling` | Where the input is assumed to switch between them. |
| `unknown` | The longest time a pad's drive may be unknown while the firmware configures it, with a reason. |
| `ignored` | Each connected GPIO that the loop leaves out, with a reason. |
| `tolerance_s` | How far a finer solver may move an event. Compare it with the shortest time your circuit cares about. |
| `shortest_pulse_s` | The shortest pulse on an input, or dip of the supply, that matters. The finer solver must take at least two steps in it. |
| `corners` | Chip spread of one bench corner: `drive_scale`, `pull_scale`, `detector_offset_v`. |
| `prior_run_s` | How long the device has run before. Without it every run starts from a blank flash, and the first boot formats its storage. |
| `fault` | One [scheduled fault](esp32-lab.md#fault-acceptance), such as `t=2000000000:stall=pro`. |
| `image_sha256` | Pins the flash image. |
| `repeats`, `step_ratio`, `reltol_ratio` | How often the loop repeats, and how much finer the verifying solver is. |
| `budget` | What the loop may cost: `rounds`, `events` and `emulated_s`. `variants` limits the loops and runs that try other valid outcomes (64), and `chips` is the size of the sample (8). |

## Read the result

| Status | Meaning |
|---|---|
| `closed` | Both sides agree on every event, twice, and the conclusion holds in every [verifying loop](#what-closed-covers). |
| `inconclusive` | The loop closed, but its conclusion depends on something nobody can state, or a verifying loop could not finish. `reasons` names it and the time from which it matters. Checks that passed become `unknown`. |
| `unfinished` | A budget ran out, or the firmware answered an event that the solver could not place closely enough. The histories agree up to `agreed_until_s`. |
| `failed` | One side could not run, or a replay contradicted what it had shown before. If the reason says that the solver is too coarse, use a shorter step or a larger tolerance. |

Each entry of `inputs` and `outputs` has its time in nanoseconds since power-on. `resets` names the origin of
each reset: `enable`, `brown-out detector`, `software during brown-out`, `watchdog`, `software`,
`second core start` or `scheduled fault`. `outside_range` lists every time the chip ran outside its supply range,
and `ends_off` says whether it was switched off at the end. `events_sha256` is the same for the same history.

`variants` lists every verifying loop, how far it moved the events, and its `problem` if it does not confirm the
conclusion. `orders_tried` counts the runs with events in another order. `unknown_states` lists every time the
emulator cannot state what a pad does. `verified` means that the conclusion was the same for each of its levels.

`estimates` states how good the numbers are. They come from solving again and are not proven bounds:

| Value | Meaning |
|---|---|
| `residual_s` | The largest difference between the two sides, in a new run of each. |
| `refined_shift_s` | How far a finer solver moves an event when the firmware does the same. It must stay below the tolerance. |
| `loop_shift_s` | How far events move when the finer solver closes its own loop, up to where the two loops have other events. Firmware can answer a nanosecond with a millisecond, so this is reported and only the conclusion must hold. |
| `shortest_seen_s` | Two of the finer solver's largest steps. A shorter pulse can go unnoticed. |
| `switching_s` | How much too early a comparator or switch can flip. It must stay below the tolerance too. It equals the solver's step if the solver could not look closer at all of them. |
| `interpolation_s` | The error of placing a crossing between two solver samples. |

## What `closed` covers

A datasheet leaves some things about a chip open, and a solver has errors. Trace tries the other valid outcomes
and requires the same conclusion each time:

| What is uncertain | What Trace tries |
|---|---|
| Where an input or the enable switches | The earliest and the latest valid point. Every direction of every input varies on its own, in all combinations. |
| A net that turns around in the undefined range | One chip for every way to notice some of these turns and not others. Turns within 1 % of the range count as one. |
| How soon the chip notices a low enable | At once, and after `minimum_low_s`. |
| Chips between these extremes | A sample of `budget.chips` chips, each with its own switching points and its own time to notice a low enable. |
| A pad the emulator cannot state, and every output while the chip runs below its range | Low and high, in all combinations. |
| Two events closer than twice the tolerance | Every order, also around a start and a switch-off. |
| The error of the solver | Steps `step_ratio` times shorter, with the same outputs and in a loop of its own. |

Each of these runs is judged by the same rules as the first one. A new doubt, another reset or an undeclared pin
state in any of them makes the result inconclusive.

`closed` does not cover:

- firmware that only reacts to a narrow range of times between the extremes. The sample can miss it.
- pulses shorter than `shortest_pulse_s`.
- the phase of a loop that runs free for many edges. Small errors add up there, so compare `loop_shift_s` with the
  margins of your checks.
- anything that no check of the bench asks for. Only without checks must every event stay the same.

## How the loop closes

Each simulator is deterministic and causal: a later input does not change what it did before. So Trace runs the
firmware with a complete history of inputs, solves the whole circuit with the resulting outputs, and looks for
the first input the firmware was not told about, or was told in another order. Everything before that moment is
final. The new event joins the history, and both run again from power-on. When a round finds no difference, the two
histories solve the whole system. There is no time step between the two sides and no added delay.

The chip is off while its supply is below `on_v` or its enable is low. Its pads then float, and it boots again
when both return. Its flash keeps its contents. The chip's own current is a load on its supply pad.

The finer solver that checks the result divides every step of the first one, not only the longest. Otherwise both
would take the same short steps after each edge and make the same error.

A comparator or a switch flips between two solver steps. Trace finds these places and solves the circuit again
with steps up to 4096 times shorter around them. With ngspice 47, the oscillator example stays within 0.7 µs of
the exact solution at every corner, after 16 to 23 edges that each cause the next.

## Limits

- The emulator runs instructions at a fixed rate. Peripheral timing follows the chip's clocks, but the length
  of a computation does not. A boot takes about 0.35 s in the emulator, and up to 0.3 ms more or less when the
  chip starts a few nanoseconds earlier or later.
- About 50 to 70 comparator or switch events per run are placed closely. A later one ends the loop if the
  firmware answers it, and makes the result inconclusive if not. A solver step below the tolerance avoids that.
- Every feedback event costs one more emulator run of a few seconds.
- An input switches once each time it passes its undefined range. Noise can make a real one switch several times.
- Below 2.7 V the module's flash may return anything. Trace accepts code that runs then only inside `below_range`,
  because the reset at its end defines every state again. A command to the flash in that time could also change what
  it holds, so it leaves the result inconclusive to the end of the run. That happens to every chip that boots before
  its supply is back above 2.7 V. Hold its enable low until then.
- Pads have no clamp diodes. A pin driven above its supply does not feed the chip.
- One chip and one bench per loop. The ADC, buses and radio of the chip see no circuit.
- The older `tracecad/sim/firmware/protocol.py` couples adapters that cannot be run again, with one step of delay.
