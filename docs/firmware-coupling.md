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

The command prints the verdict and writes every event to the report. The first entry, `result`, has one line per
corner. It returns 0 only if each loop is closed and verified and each check passes. One corner takes several minutes.
`tracecad couple <project>` takes a stored project instead of a file.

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
| The loop with, for example, `gpio34 found high at start 1` leads to another conclusion | The input is not settled when the chip starts, so the chip can find either level. Hold the enable low until the input is settled. |
| The loop with, for example, `gpio34 before enable` leads to another conclusion | The firmware sees two changes closer than twice the tolerance. If the circuit really orders them, a smaller `tolerance_s` shows it. |
| More than two inputs change at nearly the same time | The same. A slow edge counts as long as it takes: make it steeper, or move the others away from it. |
| An input turns around between its guaranteed levels | Nobody can say how often a real input switches there. Filter the net or give the circuit hysteresis of its own. |
| A check has no margin for the time to which every time is known | The reason says for which error the check would still hold. Use a shorter `step_s` and a smaller `tolerance_s`, or give the check more room. |
| `gpio18 unknown as high` changes what the chip sees at its inputs | A pad that nobody can state reaches the chip. Give the net a pull or a filter, so that it does not. |
| A change so close to the end of the run | Let the bench run a little longer or shorter. |
| The chip runs outside its operating range | Reset the chip earlier. If it only runs on for a moment before its reset, you can [assume that it keeps working](#what-a-verdict-assumes). |
| The chip starts while its supply is too low, or too soon after | Hold the enable low until the supply is valid, with an RC network or a supervisor. |
| More ways to settle it than the budget has variants | Raise `budget.variants`, or give the named inputs steeper edges. |

### Fields

| Field | Meaning |
|---|---|
| `supply` | Pad, ground pad, the voltage at which the chip switches on and off, its operating range, and how long the supply must be valid before the chip may start. `detector_v` lists the eight levels of the brown-out detector. `current` adds the chip's own consumption, on and off. |
| `supply.below_range` | The longest time for which you assume that the chip keeps working below its operating range before it switches off, and why. See [what a verdict assumes](#what-a-verdict-assumes). Without it, any such time makes the result inconclusive. |
| `enable` | Pad, thresholds and the shortest low pulse that surely resets the chip. Without it only the supply decides. |
| `pins` | `output` gives the driver's resistances, `input` its thresholds. `pull_ohm` is needed if the firmware or a reset turns on an internal pull. `strap` is the level the pin needs at a start. |
| `low`, `high` | The voltages that surely read as low and high, in volts or as a share of the supply. |
| `rising`, `falling` | Where the input is assumed to switch between them. |
| `unknown` | The longest time a pad's drive may be unknown while the firmware configures it, with a reason. |
| `ignored` | Each connected GPIO that the loop leaves out, with a reason. |
| `tolerance_s` | How far any time in the result may be off. Every check has to hold for errors up to this, so choose it well below the margins of your checks and well above what the solver's steps allow. |
| `shortest_pulse_s` | The shortest pulse on an input, or dip of the supply, that matters. The finer solver must take at least two steps in it. |
| `corners` | Chip spread of one bench corner: `drive_scale`, `pull_scale`, `detector_offset_v`. |
| `prior_run_s` | How long the device has run before. Without it every run starts from a blank flash, and the first boot formats its storage. |
| `fault` | One [scheduled fault](esp32-lab.md#fault-acceptance), such as `t=2000000000:stall=pro`. |
| `image_sha256` | Pins the flash image. |
| `repeats`, `step_ratio`, `reltol_ratio` | How often the loop repeats, and how much finer the verifying solver is. |
| `budget` | What the loop may cost: `rounds`, `events` and `emulated_s` limit each loop. `variants` limits the loops and solutions that settle other valid outcomes (1024), and `chips` is the size of the sample (8). `solvers` is how many circuit solutions may run at the same time (1); it changes no result. |

## Read the result

| Status | Meaning |
|---|---|
| `closed` | One history on which both sides agree was found, and found again from scratch. None of the [alternatives listed below](#what-closed-covers) changes a check. |
| `inconclusive` | The loop closed, but its conclusion depends on something nobody can state, or an alternative could not finish or be tried. `reasons` names it and the earliest time at which it matters. Checks that passed become `unknown`. |
| `unfinished` | A budget ran out, or the firmware answered an event that the solver could not place closely enough. The histories agree up to `agreed_until_s`. |
| `failed` | One side could not run, or a replay contradicted what it had shown before. If the reason says that the solver is too coarse, use a shorter step or a larger tolerance. |

Each entry of `inputs` and `outputs` has its time in nanoseconds since power-on. `resets` names the origin of
each reset: `enable`, `brown-out detector`, `software during brown-out`, `watchdog`, `software`,
`second core start` or `scheduled fault`. `outside_range` lists every time the chip ran outside its supply range,
and `ends_off` says whether it was switched off at the end. `events_sha256` is the same for the same history.

`variants` lists every verifying loop, how far it moved the events, and its `problem` if it does not confirm the
conclusion. Trace stops at the first kind of problem, so more can follow once you have solved it. `unknown_states`
lists every time the emulator cannot state what a pad does. `verified` means that neither the chip nor a check
noticed which level it had. `effort` counts loops, solutions and emulator runs. `margin_runs` are the solutions with
[outputs that come a little earlier or later](#times-are-not-exact).

`estimates` states how good the numbers are. They come from solving again and are not proven bounds:

| Value | Meaning |
|---|---|
| `residual_s` | The largest difference between the two sides, in a new run of each. |
| `refined_shift_s` | How far a finer solver moves an event when the firmware does the same. It must stay below the tolerance. |
| `loop_shift_s` | How far events move when the finer solver closes its own loop, up to where the two loops have other events. Firmware can answer a nanosecond with a millisecond, so this is reported and only the conclusion must hold. |
| `shortest_seen_s` | Two of the finer solver's largest steps. A shorter pulse can go unnoticed. |
| `switching_s` | How much too early a comparator or switch can flip. It must stay below the tolerance too. It equals the solver's step if the solver could not look closer at all of them. |
| `interpolation_s` | The error of placing a crossing between two solver samples. |
| `known_to_s` | How far any time in the result can be off: the tolerance, or what the finer solver shows if that is more. |
| `smallest_turn_v` | The error of the finer solver in volts, twice `reltol` times the supply plus `vntol`. If a net turns around between its guaranteed levels by less than this, it counts as one edge. |

## What `closed` covers

A datasheet leaves some things about a chip open, and a solver has errors. `closed` speaks for every valid chip and every
valid solver, as far as the table and the list below it say:

- A **valid chip** switches each input, in each direction, at one point between its guaranteed levels, and keeps this point
  during a run. An input that lies between the two points when the chip starts can come up either way. The chip takes its own
  time to notice a low enable, and has a level of its own each time nobody can state a pad.
- A **valid solver** shows every time within `known_to_s` of the true one, with errors as described under
  [times are not exact](#times-are-not-exact).

Trace settles what is uncertain in the ways that this table lists, and requires the same conclusion each time:

| What is uncertain | What Trace tries |
|---|---|
| Where an input or the enable switches | The earliest and the latest valid point. Every direction of every input varies on its own. |
| What the chip finds at an input that lies between its two switching points when it starts | Low and high, for every input and every start on its own. Nothing of what the input was before counts, because it was off. |
| How soon the chip notices a low enable | At once, and after `minimum_low_s`. |
| Which of two changes comes first, if they are closer than twice the tolerance | Either one. At a start, the chip finds the new value or sees it change just after. At a switch-off, it misses the change or has had twice the tolerance to answer it. |
| A pad the emulator cannot state | Low and high, for every time at which this happens on its own. Neither the chip's inputs nor a check may notice the difference. |
| Every output while the chip runs below its range | All low, and all high, in the nominal loop. This is a sensitivity test and proves nothing about what the chip does then. |
| Chips between the extremes | A sample of `budget.chips` chips, each with its own switching points, its own time to notice a low enable and its own levels on unknown pads. |
| The error of the solver | Steps `step_ratio` times shorter, with the same outputs and in a loop of its own. This is done for the nominal loop. |
| The exact time of every change | Every check is judged with the [worst sum of errors](#times-are-not-exact) in every one of these loops. |

The first five settle each other in all combinations: a loop that opens something new is followed by loops that settle
that, too, with everything else as it is there. At the end Trace compares what the loops left open with what was settled,
and a rest makes the result inconclusive. Each loop is judged like the first one, by its circuit, its checks, its doubts
and its resets.

What has no such list of outcomes makes the result inconclusive at once: more than two changes at nearly the same time,
an input that turns around between its guaranteed levels, a pulse shorter than twice the tolerance, and a change within
the tolerance of the end of the run. So does a range in which an input may switch, or the chip may start, that holds two
other changes: a chip in the middle would see an order that no extreme shows.

### Times are not exact

Every time in a result can be off by `known_to_s`. Trace takes the error of an output's change to depend on the output, on
its direction, and on whether it is an odd or an even one, and to stay the same during a run. So two outputs, or two
pulses of one output, can be off in different ways. A check has to hold for the worst sum of such errors:

1. A check that is a time or a frequency (`delay`, `longest_above`, `longest_below`, `settling_time`, `frequency`) is
   compared with its limit. The time between two changes is off by up to twice the error.
2. Trace solves the circuit again with several changes moved at once: all earlier, all later, all pulses longer, all
   shorter, every other pulse against the rest, and each output against all others. Two changes that follow each other within
   twice the error also move towards each other on their own, which can close a dead time or lose a pulse. A pulse that a move
   would remove is also tried at its shortest. No check may change.
3. Each kind of change moves alone, earlier and later, and the largest effects on the value of the check are added up. If the
   sum reaches the limit, the check has no margin.

This is done for the nominal loop, for every loop that settles something, for the sample, and for every level of an unknown
pad. It is not a proof. A check that only fails if several pulses appear or vanish at the same time can be missed.

`closed` does not cover:

- firmware, or a check, that only reacts to a narrow range of times, for example firmware that reads an input just as it
  changes. An event time is off by up to the tolerance, a chip between the extremes switches at some other time, and the
  sample can miss both. An input that passes its undefined range within `tolerance_s` counts as certain.
- an unknown pad that changes while it is unknown, for example into a check that counts pulses.
- pulses shorter than `shortest_pulse_s`, and turns of a net smaller than `smallest_turn_v`.
- an output that changes within twice the tolerance before a switch-off. It may be missing. Such a pulse is at most twice
  the tolerance long, also if `shortest_pulse_s` is smaller.
- errors that differ from pulse to pulse in any other way than odd and even, or that grow from edge to edge. An oscillator
  whose every period passes its error on to the next one, and more of it each time, is an example. The finer solver's own
  loop shows such a growth in `loop_shift_s`, but only at the size that it has there.
- errors in the times at which the chip's own supply current (`supply.current`) switches on and off.
- anything that no check of the bench asks for. Only without checks must every event stay the same.

### What a verdict assumes

A chip whose supply fails runs on for a moment below its operating range until something resets it. No datasheet says what
it does then. With `supply.below_range` you state that it keeps working for at most this long, and why. Trace proves
nothing about it. A verdict that rests on it says so, in `assumes` and in the line of `result`: from when and for how long,
the lowest voltage, your reason, and what else this covers, such as code that runs from a flash with too little supply.

If you do not want to assume it, leave the field out: the result is then `inconclusive` for every loss of supply that
the chip survives by even a microsecond.

## How the loop closes

Each simulator is deterministic and causal: a later input does not change what it did before. So Trace runs the
firmware with a complete history of inputs, solves the whole circuit with the resulting outputs, and looks for
the first input the firmware was not told about, or was told in another order. Everything before that moment is
final. The new event joins the history, and both run again from power-on. When a round finds no difference beyond the
tolerance, the firmware is told the circuit's exact times, until all moves together are below a tenth of the tolerance. The
two histories then solve the whole system. There is no time step between the two sides and no added delay.

The circuit and the firmware run for one tolerance longer than the bench, to find what comes just after its end and may as
well come just before it. The checks and the report end with the bench.

The chip is off while its supply is below `on_v` or its enable is low. Its pads then float, and it boots again
when both return. Its flash keeps its contents. The chip's own current is a load on its supply pad.

The finer solver that checks the result has shorter steps, and also divides those of the first one that are long enough
to matter, the longest first, as long as it has room for more stops. Otherwise both would take the same steps after each
edge and make the same error.

A comparator or a switch flips between two solver steps. Trace finds these places and solves the circuit again
with steps up to 4096 times shorter around them. With ngspice 47, the oscillator example stays within 0.7 µs of
the exact solution at every corner, after 16 to 23 edges that each cause the next.

## The built-in garage circuit

`tracecad.sim.firmware.garage` closes the same loop with the deck of the garage example. `couple_garage` verifies it at every
corner. `run_coupled` closes it once and reports it on a grid of times, as `trace.garage-coupling/2`. Reports from before had
no `schema` and came from a loop with one step of delay. These fields differ:

| Field | Before | Now |
|---|---|---|
| `events` | A pad's change, seen by the circuit up to one step later | The exact time of each change. A state that the emulator cannot give is listed as `X`, `Z0` or `Z1`, no longer as released. |
| `samples` | At most 16 steps. A dip between two of them made the result inconclusive. | At most 10,000 times, each with the state at that time. The grid has no influence on the events. |
| `limitations` | The error of the sampling | What nobody can vouch for, with its time, and when the chip is assumed to keep working below its range |

A run of `couple_garage` that lasts longer than 4.5 s gets longer solver steps, because the deck ends a solution after 12 s.
`estimates.shortest_seen_s` says how short a pulse still shows.

`power`, `reset`, the command on GPIO27 and the contact on GPIO32 mean what they did: they show the circuit and the fixture,
also while the chip is off. An adapter that can only step is refused, because the loop runs the firmware again from power-on.

## Limits

- The emulator runs instructions at a fixed rate. Peripheral timing follows the chip's clocks, but the length
  of a computation does not. A boot takes about 0.35 s in the emulator, and up to 0.3 ms more or less when the
  chip starts a few nanoseconds earlier or later.
- About 50 to 70 comparator or switch events per run are placed closely. A later one ends the loop if the
  firmware answers it, and makes the result inconclusive if not. A solver step below the tolerance avoids that.
- Every feedback event costs one more emulator run of a few seconds.
- An input switches once each time it passes its undefined range. Noise can make a real one switch several times.
- Outside 2.7 to 3.6 V the module's flash may return anything. Trace judges that by the voltage in the circuit, whatever
  the brown-out detector sees. It accepts less than 2.7 V only inside `below_range`, because the reset at its end defines
  every state again. A command to the flash in that time, or a change of what it holds, leaves the result inconclusive to
  the end of the run. That happens to every chip that boots before its supply is back above 2.7 V. Hold its enable low
  until then. The emulator only notices these if it hears of the low supply, so declare `detector_v`. If it cannot hear of
  it, the verdict says that a command would have gone unnoticed.
- The emulated flash does not carry out every command like the real one, for example those for its security registers. Such
  a command leaves the result inconclusive to the end of the run, at any supply. ESP-IDF and Arduino programs do not usually
  send one.
- Pads have no clamp diodes. A pin driven above its supply does not feed the chip.
- One chip and one bench per loop. The ADC, buses and radio of the chip see no circuit.
- The older `tracecad/sim/firmware/protocol.py` couples adapters that cannot be run again, with one step of delay.
