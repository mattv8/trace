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
corner. It returns 0 only if each loop is closed and verified and each check passes. Allow tens of minutes for one
oscillator corner: Trace closes about a dozen loops and solves the circuit hundreds of times. `--solvers 4` lets four
emulator runs or circuit solutions work side by side.
`tracecad couple <project>` takes a stored project instead of a file.

| Example | Circuit | Try |
|---|---|---|
| `oscillator.json` with `lab-oscillator` | The firmware drives the opposite of what a comparator tells it, once that has lasted for 100 µs. An RC network sets the period. | All corners pass. The period follows R2 and C4. |
| `pump.json` with `lab-pump` | One lithium cell feeds a pump and, through a regulator, the chip that switches it. | Compare `nominal` with `cold` when another load switches on. On Linux x86-64 at `b0fbe60`, `nominal` closed with ngspice 45.2 and was inconclusive with 47; see [the pump replay](firmware-replay.md#run-the-pump). In `unplugged` the firmware stops because no current flows. In `weak` the pump pulls the supply of its own controller down. Below 3.0 V the chip may let go of the pump before the supervisor trips at 2.93 V. In `weak-early-reset` the supervisor trips at 3.08 V. A chip that takes longer to notice a reset may still see the supply collapse. Earlier verdicts used the requested step ratio even when the sample budget limited refinement. With the achieved ratio at `2228888`, `unplugged` closed with its intended failing check; `cold` and `weak-early-reset` were inconclusive; `weak` was unfinished at a 2 h host cap, and inconclusive in a 4 h run on `0f8836b` (`unbroken` and `lowest` failed, `stopped` unknown). |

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
| A finer solver moves an input event by more than the tolerance | Find the first such event in `inputs`. If it is the enable at power-on, [check the startup step](#check-the-startup-step). |
| The loop with, for example, `gpio34 rising late` leads to another conclusion | The result depends on where a real chip switches. Make the edge steeper, or change the circuit or the firmware. |
| The loop with, for example, `gpio34 found high at start 1` leads to another conclusion | The input is not settled when the chip starts, so the chip can find either level. Hold the enable low until the input is settled. |
| The loop with, for example, `gpio34 before enable` leads to another conclusion | The firmware sees two changes closer than twice the tolerance. If the circuit really orders them, a smaller `tolerance_s` shows it. |
| More than two inputs change at nearly the same time | The same. A slow edge counts as long as it takes: make it steeper, or move the others away from it. |
| An input turns around between its guaranteed levels | Nobody can say how often a real input switches there. Filter the net or give the circuit hysteresis of its own. |
| A check has no margin for times that are off by so much | The reason says what turns the check, or for which error it would still hold. Use a shorter `step_s` and a smaller `tolerance_s`, or give the check more room. |
| An output changes so soon after an edge that it can come before what it answers | See [an answer that ends its own cause](#times-are-not-exact). |
| Two changes or a pulse are known less well than they are long | Use a shorter `step_s` and a smaller `tolerance_s`. If the circuit really lets them come that close, move them apart. |
| A net comes as close to a level as the solver can be off, or may show other edges | It nearly switches the input. Give the net more room, or a smaller `reltol` if the solver's error is what is missing. If the loop can do without the pin, list it under `ignored`. |
| A net begins as close to a level and stays there | The same. Nobody can say on which side of the level it is, and no change shows it. |
| Only one of the two solvers' loops changes an output or an input | Near the end of the run, let the bench run a little longer or shorter. Elsewhere the firmware decides on less time than the solver resolves: use a shorter `step_s`, or give it more time. |
| `gpio18 unknown as high` changes what the chip sees at its inputs | A pad that nobody can state reaches the chip. Give the net a pull or a filter, so that it does not. |
| An output changes so close to the end of the run that a check may or may not see it | Let the bench run a little longer or shorter. |
| Times can be off by more than the run looks past its end | The loop looks 1% past its end. For the nominal pump example on ngspice 47, [use ngspice 45.2](firmware-replay.md#run-the-pump); for other circuits, check whether the run needs to look farther past its end. |
| The chip runs outside its operating range | Reset the chip earlier. If it only runs on for a moment before its reset, you can [assume that it keeps working](#what-a-verdict-assumes). |
| The chip starts while its supply is too low, or too soon after | Hold the enable low until the supply is valid, with an RC network or a supervisor. |
| More ways to settle it than the budget has variants | Raise `budget.variants`, or give the named inputs steeper edges. |

### Check the startup step

Look at `refined_shift_s` on the first `enable` edge. This compares the two solvers **with the same outputs**, before
the firmware can amplify a small difference. If its magnitude exceeds `tolerance_s`, halve the bench's `step_s` and
check the edge again. Keep going until the time settles within the tolerance, then check the verdict for the whole run.

For example, with a regulator behind a routed 5 V feed, the finer solver moved the first enable by 47.7 µs at a 50 µs
step (ngspice 45.2, `reltol` 0.001, tolerance 5 µs). At 25 µs the shift fell to 1.86 µs. With the outputs held fixed,
no input moved by more than 2.70 µs. These are historical measurements of the fixed-output shifts.

Running the firmware again in the finer loop moved the first comparator edge 200 µs later. Against the
[RC calculation](#when-each-edge-causes-the-next) from the first drive after boot, the largest corrected error was
291 µs. Even measuring intervals from the first comparator edge to remove the shared shift, the largest corrected
error was 23.85 µs. The 5 µs tolerance does not tell you how accurately you know those intervals.

### Fields

| Field | Meaning |
|---|---|
| `supply` | Pad, ground pad (the ground of the bench if left out), the voltage at which the chip switches on and off, its operating range, and how long the supply must be valid before the chip may start. `detector_v` lists the eight levels of the brown-out detector. `current` adds the chip's own consumption, on and off. |
| `supply.below_range` | The longest time for which you assume that the chip keeps working below its operating range before it switches off, and why. See [what a verdict assumes](#what-a-verdict-assumes). Without it, any such time makes the result inconclusive. |
| `enable` | Pad, thresholds and the shortest low pulse that surely resets the chip. Without it only the supply decides. |
| `pins` | `output` gives the driver's resistances, `input` its thresholds. `pull_ohm` is needed if the firmware or a reset turns on an internal pull. `strap` is the level the pin needs at a start. |
| `low`, `high` | The voltages that surely read as low and high, in volts or as a share of the supply. |
| `rising`, `falling` | Where the input is assumed to switch between them. |
| `unknown` | The longest time a pad's drive may be unknown while the firmware configures it, with a reason. |
| `ignored` | Each connected GPIO that the loop leaves out, with a reason. |
| `tolerance_s` | The allowance for timing error that the two solvers do not show. Choose it well below the margins of your checks and above the solver's resolution. It is only one part of the [timing estimate](#times-are-not-exact). |
| `shortest_pulse_s` | The shortest pulse on an input, or dip of the supply, that matters. The finer solver must take at least two steps in it. |
| `corners` | Chip spread of one bench corner: `drive_scale`, `pull_scale`, `detector_offset_v`. |
| `prior_run_s` | How long the device has run before. Without it every run starts from a blank flash, and the first boot formats its storage. |
| `fault` | One [scheduled fault](esp32-lab.md#fault-acceptance), such as `t=2000000000:stall=pro`. |
| `image_sha256` | Pins the flash image. |
| `repeats`, `step_ratio`, `reltol_ratio` | How often the loop repeats and the divisors for the finer solver's maximum step and relative tolerance. `reltol_ratio` divides the tolerance actually used in the first solve, with a floor of `1e-7`. The sample budget can limit the step reduction. |
| `budget` | What the loop may cost: `rounds`, `events` and `emulated_s` limit each loop, the time that it goes on after the bench included. `variants` limits the loops and solutions that settle other valid outcomes (1024), and `chips` is the size of the sample (8). `solvers` is how many circuit solutions or emulator runs may run at the same time (1); it changes no result, and `--solvers` sets it for one run. |

## Read the result

`closed` is a verdict on the checks. It assumes that solver error shrinks with the step. If each edge causes the
next, [timing errors can accumulate](#when-each-edge-causes-the-next) even when both loops agree.

| Status | Meaning |
|---|---|
| `closed` | One history on which both sides agree was found, and found again from scratch. None of the [alternatives listed below](#what-closed-covers) changes a check. |
| `inconclusive` | Trace could not verify the result. The observations may be incomplete, the conclusion may depend on an assumption nobody can justify, or an alternative could not finish or be tried. `reasons` names the problem and the earliest time at which it matters. |
| `unfinished` | A budget ran out, or the firmware answered an event that the solver could not place closely enough. The histories agree up to `agreed_until_s`. |
| `failed` | One side could not run, or a replay contradicted what it had shown before. If the reason says that the solver is too coarse, use a shorter step or a larger tolerance. |

Each entry of `inputs` and `outputs` has its time in nanoseconds since power-on. `resets` names the origin of
each reset: `enable`, `brown-out detector`, `software during brown-out`, `watchdog`, `software`,
`second core start` or `scheduled fault`. `outside_range` lists every time the chip ran outside its supply range,
and `ends_off` says whether it was switched off at the end. `events_sha256` is the same for the same history.

`variants` lists every verifying loop, how far it moved the events, and its `problem` if it does not confirm the
conclusion. Trace stops at the first kind of problem, so more can follow once you have solved it. `unknown_states`
lists every time the emulator cannot state what a pad does. `verified` means that neither the chip nor a check
noticed which state it had. `effort` counts loops, solutions and emulator runs. `margin_runs` are the solutions with
[outputs that come a little earlier or later](#times-are-not-exact).

### How much finer was the second solve?

In a verified pair, `refinement` gives the corner's `requested_ratio`, `nominal_max_step_s` and `finer_max_step_s`.
`achieved_ratio` divides the first configured maximum by the second. The smaller of that ratio and the request is
`effective_ratio`. Trace uses this one ratio for timing corrections, residuals and check margins. It does not change
the requested solver settings, the tolerance for finding an edge or the chip's switching rules.

For a declared bench, the first maximum is `solver.max_step_s` if given, otherwise `step_s`. The finer maximum
cannot be less than `duration_s` divided by 60,000, to leave room for edges and extra stops. For example, the
2.6 s pump asks for a reduction from 100 to 25 µs, but gets 43.333… µs, a ratio of 30/13. A 3.2 s bench that
requests a ratio of 2.5 from 100 µs gets 53.333… µs instead of 40 µs, a ratio of 1.875. The built-in garage
circuit sets its own maxima directly. A solver can take much shorter steps locally. The ratio of configured
maxima does not establish that every step, or the error in every step, shrank by that factor.

Each circuit adapter must expose its configured maximum as `max_step_s` in seconds. The two finer solves, with
fixed outputs and in the firmware loop, must use the same maximum. Missing or invalid maxima, sample gaps that
exceed them, or a reduction of less than 1.5 make the result `inconclusive`. A passing check becomes `unknown`.
Trace reports the reason rather than using the requested ratio as a fallback. It omits `refinement` and the
estimates that depend on it when it cannot establish a valid pair. An unfinished nominal loop still reports
`unfinished`. Older reports without `refinement` do not demonstrate what reduction the solver was configured to use.

### Did the samples cover the run?

Trace checks the full time axis of every circuit observation, including intermediate rounds, repeats, fresh solves,
alternatives and moved outputs. Samples must advance in time and reach the [end of the extended loop](#how-the-loop-closes).
The chip must see the same samples, with only the extra edges declared by the test jig. A history cropped to the
displayed end of the bench cannot establish this. A missing interval can hide a transition and the answer to it.

Even a full time axis can belong to a chip view that stopped looking too soon. Before using any events, Trace checks
the pad history, the end of the displayed solution, the chip view's horizon and its cutoff for changes that can still
matter. These settings must match the unrounded times of this corner. The last solver sample has a separate check
against the full extended end.

`couple_corners` now returns `inconclusive` with a reason for inconsistent adapter evidence, including mismatched
pads or a stale end time that previously raised an internal error. If the nominal observation itself is untrustworthy,
Trace returns an empty `checks` list and no history digests. If a later observation is invalid, Trace keeps the
nominal failures, marks nominal passes `unknown` and retains usable timing measurements. Neither case earns
refinement credit. The command exits nonzero even with empty checks or another corner that closed.

Normally the first sample must be at zero. The built-in garage solver starts with uncharged storage and reports
its first point after the initial integration step. The adapter must account for the interval from zero using
the declared supply ramps, the disabled power path and the absence of early jig, pad or pull changes. It does
not insert a voltage sample or infer the initial state from the first measured voltage.

Only a `closed` corner includes a `coverage` summary. `verified_observations` counts checked circuit observations,
not individual samples. `expected_end_s` and `earliest_end_s` compare the required and earliest recorded ends.
`latest_start_s` is the latest first sample, `initial_intervals` counts the intervals justified before sampling,
and `largest_gap_s` is the largest observed step across those observations. A complete trace can still show
`refined_shift_s` even if its adapter cannot substantiate the step ratio. A measured shift alone cannot verify a check.

`estimates` states how good the numbers are. They come from solving again and are not proven bounds:

| Value | Meaning |
|---|---|
| `residual_s` | The largest difference between the two sides, in a new run of each. |
| `refined_shift_s` | How far a finer solver moves an event when the firmware does the same. It must stay below the tolerance. |
| `loop_shift_s` | How far events move when the finer solver closes its own loop, up to where the two loops have other events. Firmware can answer a nanosecond with a millisecond, so this is reported and only the conclusion must hold. |
| `shortest_seen_s` | Twice the largest observed gap between samples in the finer solve with fixed outputs. A shorter pulse can go unnoticed. |
| `switching_s` | How much too early a comparator or switch can flip. It must stay below the tolerance too. It equals the solver's step if the solver could not look closer at all of them. |
| `interpolation_s` | The error of placing a crossing between two solver samples. |
| `known_to_s` | Estimated error of an absolute time. Take the largest absolute shift of a matched input or pad change between the two loops, multiply by `effective_ratio` / (`effective_ratio` − 1), then add `tolerance_s`, `untold_s` and `finer_left_s`. This assumes the error shrinks in proportion to the step. Both loops can miss [accumulated error](#when-each-edge-causes-the-next). |
| `untold_s` | What the firmware of the nominal loop was not told: moves that were left when it closed, and inputs that pass their undefined range quickly. |
| `finer_left_s` | The moves that were left when the finer solver's own loop closed, by the same factor. Its pads follow the times that its firmware was told, so it can point beside the true time by that much. |
| `smallest_turn_v` | The finer loop's voltage allowance for judging a turn and the room at a level. It is twice the sum of `reltol` times the largest absolute supply voltage and `vntol`. A declared bench uses its requested `reltol` divided by `reltol_ratio`, with a floor of `1e-7`; the built-in garage uses its deck's tolerance. A smaller reversal between guaranteed levels counts as part of one edge. |

## What `closed` covers

A datasheet leaves some things about a chip open, and a solver has errors. `closed` means the checks kept their verdicts
in the tests below. These tests use two assumptions:

- A **valid chip** switches each input, in each direction, at one point between its guaranteed levels, and keeps this point
  during a run. An input that lies between the two points when the chip starts can come up either way. The chip takes its own
  time to notice a low enable. Each time nobody can state a pad, this has a state of its own: low, released or high.
- A **valid solver** in this model has the timing error estimated from the two loops, plus the allowances described under
  [times are not exact](#times-are-not-exact). A real solver can exceed that estimate even when both loops agree.

Trace settles what is uncertain in the ways that this table lists, and requires the same conclusion each time:

| What is uncertain | What Trace tries |
|---|---|
| Where an input or the enable switches | The earliest and the latest valid point. Every direction of every input varies on its own. |
| What the chip finds at an input that lies between its two switching points when it starts | Low and high, for every input and every start on its own. Nothing of what the input was before counts, because it was off. |
| How soon the chip notices a low enable | At once, and after `minimum_low_s`. |
| Which of two changes comes first, if they are closer than twice the tolerance | Either one, and an order counts as tried only if a loop credited with it places both crossings. At a start, the chip finds the new value or sees it change just after. At a switch-off, it misses the change or has had twice the tolerance to answer it. A settled pair keeps its order while the loop closes, even if a third change comes near. If the closed loop still has all three close together, the result is inconclusive. |
| A pad the emulator cannot state | Low, released and high, as near as the emulator's record allows, for every time at which this happens on its own. Neither the chip's inputs nor a check may notice the difference. |
| Every output while the chip runs below its range | All low, and all high, in the nominal loop. This is a sensitivity test and proves nothing about what the chip does then. |
| Chips between the extremes | A sample of `budget.chips` chips, each with its own switching points, its own time to notice a low enable and its own levels on unknown pads. |
| The error of the solver | A smaller maximum step, with the same outputs and in a loop of its own. This is done for the nominal loop. The finer loop follows the remaining timing moves as long as each round at least halves them and shows the same raw changes within the tolerance. It must reach the same conclusion and find nothing else that is uncertain. It needs no margins of its own. |
| The exact time of every change | Every check is judged with the [worst sum of errors](#times-are-not-exact), in the nominal loop and in every loop of the rows above, except the finer one. |

The first five settle each other in all combinations: a loop that opens something new is followed by loops that settle
that, too, with everything else as it is there. At the end Trace compares what the loops left open with what was settled,
and the loops on which the verdict rests with those that were judged. A rest makes the result inconclusive. Which changes count as the same in two loops is set out in [which events are the same](#which-events-are-the-same). Each loop is
judged like the first one, by its circuit, its checks, its doubts and its resets.

What has no such list of outcomes makes the result inconclusive at once: more than two changes at nearly the same time,
an input that turns around between its guaranteed levels, and a pulse shorter than twice the tolerance. So does a range in
which an input may switch, or the chip may start, that holds two other changes: a chip in the middle would see an order that no
extreme shows.

### Times are not exact

Trace estimates a change's time from the time shown plus its **signed** shift in the finer loop times
`effective_ratio` / (`effective_ratio` − 1). For example, with a fourfold reduction in maximum step, a change that comes 3 µs earlier in the
finer loop is tested 4 µs earlier. This correction assumes that the finer loop still has a quarter of the original error.
The report keeps the time shown.

Around that estimate Trace allows up to `tolerance_s` of unseen error. For a pad's drive or pull, the model lets this
error depend on the output, the direction and whether the pulse is odd or even. It stays the same for each such group
during a run.

To the unseen part comes what the firmware of a loop was not told:

- the moves that were left when [the loop closed](#how-the-loop-closes), and those that were left when the finer loop closed.
- for every edge that takes an input through its undefined range within `tolerance_s`, the longest time by which another
  valid chip sees it earlier or later. If these times together are more than the tolerance, Trace settles the longest of them
  like any other switching point.

Trace solves the circuit again with moved outputs, and every check has to keep its status:

1. At the corrected times. Every matched change moves by its own error, as the finer loop shows it. If another loop has a change that the
   nominal one or the finer one does not have, it can be off by `known_to_s`, either way.
2. Around these times, with several changes moved at once by the unseen part: all earlier, all later, all pulses longer, all
   shorter, and the same with every other pulse against the rest and with each output against all others. Two changes that
   follow each other closely also move towards each other on their own: until right before they meet, until right after, and as
   far as they can. This can close a dead time or lose a pulse. A pulse that a move would remove is also tried at its shortest.
3. Around these times, with one kind of change at a time, earlier and later. What each takes at most from the distance to a
   limit is added up. To it comes what two close changes take where they meet, if that is more than both take on their own, and
   what a finer solver changes of the value with the same outputs. If the sum reaches the limit, the check has no margin.

A check that is a time or a frequency (`delay`, `longest_above`, `longest_below`, `settling_time`, `frequency`) is also compared
with its limit: the time between two changes can be off by twice the unseen part.

This is done for the nominal loop, for every loop that settles something, for the sample, and for every state of an unknown
pad. The finer loop is closed for the nominal chip, and the other loops take over the error of the same change. It is not a
proof. A check that only fails if several pulses change at the same time can be missed, for example an upper limit on the
shortest pulse. No metric of a bench asks for that, only an adapter with checks of its own can.

If only one of the two solvers' own loops has a change, and `known_to_s` can bring that into the run, the result is inconclusive:
the checks were never asked about a run with this change and without it. Trace names such a change as a one-sided change in the reasons.

The chip has to see the same edges, too. So with each moved circuit its inputs, its enable and its supply must leave their
guaranteed levels as often as before. And in every loop Trace compares the distances at the corrected times with the unseen
part: between two changes whose order it did not try, and between the two ends of a pulse. In volts it compares how close a net
comes to a level that it does not pass, or hardly passes, and how close it lies to one from the start. If one of these is too
small, the result is inconclusive and names it.

Two changes farther apart than twice the tolerance can still be closer than their estimated error. Trace does not try the
opposite order in that gap, so the result is inconclusive.

**The length of an emulated boot depends on nanoseconds of the enable.** In the finer loop, events after boot moved by
57 µs in the pump example and 200 µs in the garage with contact feedback. Events that move together keep their distance
from each other. For an absolute time after boot, look at `known_to_s` before setting a limit.

**An answer that ends its own cause needs time.** In an oscillator the firmware turns a capacitor around as soon as a
comparator flips. If it answers faster than about four times the tolerance, a moved output comes before the flip, the comparator
never flips, and the result is inconclusive. That is why the firmware of the oscillator example samples its input twice,
100 µs apart, before responding. It does not check for changes between the samples.
Without this it answers after 0.42 µs, and at the declared tolerance of 5 µs the verdict is inconclusive and names these
0.42 µs, although the waveform looks perfect. Such a board needs a tolerance below a quarter of the answering time, and a solver
that is as exact.

An event that no output of the chip causes, such as a comparator that flips on a source, does not move: it is as exact as in
a bench without firmware. If it flips at 200.0 µs and really would at 200.9 µs, a limit at 200.5 µs passes unless the finer
solver shows the difference, so look at `switching_s` and use a shorter step for such a check.

### Which events are the same

Trace compares the events of one solve with those of another: the nominal loop, the finer loop, and each variant.
Its matching uses the following evidence, depending on the kind of event:

- **Same causes so far.** Both solves had the same outputs and told the firmware the same on and off times, up to that event.
- **Same crossing.** A variant's settled crossing of an input or the enable lies within the window where it can fall, or it is placed.
- **Refined crossing.** A crossing before the first difference in drive is confirmed. Otherwise, when the fixed-output
  solve matches the nominal crossing, it is confirmed if the finer crossing is within `tolerance_s` of the fixed-output
  crossing, or if the corrected solve confirms the predicted correction within `tolerance_s`. The nominal and finer
  crossings can therefore move by more than the tolerance.
- **Outputs by reaction.** An output is matched by its reaction, how many inputs of each channel the chip was told in its
  boot before it, and by the nearest counterpart in the same state.
- **Low-voltage periods by start.** A period below the supply range is matched by its starting crossing, in the same boot.
- **Orders by placement.** An order counts as tried only if a loop credited with it places the two crossings. The placed
  times are the physical switch times. Gating after switch-off is allowed.

If the evidence for an event does not establish a match, Trace adds a reason and the corner ends without a verdict.
The reasons are:

- **one-sided change:** a change that only one loop has, and that can enter the run;
- **distance without the correction:** a distance checked without the correction it would borrow, using the largest
  observed timing shift instead;
- **pad correction not attributed:** a pad correction that cannot be attributed to a change at that time on its GPIO;
- **low-voltage period without a counterpart:** a period below the supply range with no match in the same boot;
- **order nobody tried:** an order that no loop placed.

These reasons add to the earlier reading. The earlier reading and its reasons are unchanged.

All of this is simulation and emulation. It is not a measurement on hardware.

### When each edge causes the next

In the oscillator, a late comparator edge delays the firmware's answer. That delays the next edge, which adds its own
error. If both loops drift the same way, their difference shows only part of the drift. A shorter step can even make it
worse. With the drive times held fixed and `reltol` at 0.001, ngspice 45.2 put falling edges on average 0.2 µs late at
50 µs steps and 2.0 µs late at 12.5 µs steps. These are errors per falling edge against the RC calculation.

Look down `inputs` for `refined_shift_s` or `loop_shift_s` that grows in magnitude as the edge count rises. The first
compares the same drive times; the second includes the firmware's response. Growth is a warning. Small shifts cannot
rule out an error shared by both loops.

We compared the oscillator with the RC calculation starting at the first drive after boot, using the capacitor's charge
then and the firmware's response time to each edge. This tests how errors build up **after boot**, not the absolute
time of boot. In the historical runs with 50 µs steps and `reltol` at 0.001, the largest error in a shown edge over the four corners was
10.24 µs on ngspice 45.2 and 0.65 µs on 47. On 45.2 the corrected time missed the RC calculation by as much as
16.49 µs, more than the 5 µs allowance. The frequency and voltage checks still passed in the RC calculation.

The [oscillator example](../examples/coupling/oscillator.json) now sets `solver.reltol` to 0.0001.
With this input and the verifier at `20151d03`, native Linux ngspice 45.2 closed all four corners
and both [feed comparisons](firmware-replay.md#run-the-oscillator-and-routed-feed). All 18 checks
passed: frequency between 51 and 83 Hz and capacitor voltage between 0.79 and 2.51 V.
The largest shown error over the four plain corners fell to 0.611 µs.
Each pair below gives the error in µs at **0.001 → 0.0001**. Positive means late. The last column includes
every edge in the run, so an earlier miss counts even if the last edge is close.

| Corner | Edges | Last shown − RC | Last corrected − RC | Largest absolute corrected error |
|---|---:|---:|---:|---:|
| Fast | 22 | +10.244 → −0.611 | −16.487 → +2.359 | 16.487 → 4.413 |
| Nominal | 20 | +3.915 → −0.516 | +2.175 → −2.604 | 6.607 → 3.054 |
| Slow | 18 | +6.492 → −0.452 | +5.323 → +0.179 | 5.323 → 1.313 |
| Wide | 16 | +7.654 → −0.165 | +2.362 → +3.661 | 2.890 → 4.304 |

At `wide` the tighter setting **increased** the largest corrected error from 2.890 to 4.304 µs.
The ideal feed gave a peak error of 0.202 µs before correction and 2.725 µs after it.
Check each corner and leave room for error to accumulate across dependent edges.

**A small shift with fixed outputs can hide a large one in the loop.** With the extracted copper feed,
25 µs steps and `reltol` 0.0001 on 45.2, the largest input shift with the outputs fixed
was about 0.192 µs. In the finer solver's own loop, enable moved by 0.003 µs, the first comparator edge by 200.041 µs
and the last by 214.086 µs. The report gives the finer input shifts, not the finer output times. It cannot tell us
exactly when during boot or the firmware's response the difference arose.

The table gives **peak absolute errors in µs**, shown → corrected, against the RC calculation. The first comparison
uses the shown first drive after boot as the start. The second measures intervals from the first comparator edge,
so a shift shared by all comparator edges cancels.

| `reltol` and refinement used | From the first drive | From the first comparator edge | `known_to_s` in µs |
|---|---:|---:|---:|
| 0.001, historical requested ratio 4 | 15.677 → 290.689 | 15.681 → 23.854 | 281.676 |
| 0.0001, historical requested ratio 4 | 0.309 → 286.818 | 0.313 → 20.100 | 292.055 |
| 0.0001, measured effective ratio 3 | 0.309 → 322.632 | 0.313 → 22.574 | 327.937 |

The sample budget limited the finer maximum step to 8.333… µs instead of 6.25 µs.
The last row comes from a fresh run using the achieved ratio of 3 and a correction factor of 3/2,
instead of 4/3. The RC comparison used both extremes of the simulated rail. Even after removing
the shift shared by the comparator edges, the corrected peak exceeds 5 µs. All six reports
give `known_to_s` greater than 5 µs. The checks establish frequency and voltage swing for
these cases, **not** 5 µs absolute timing accuracy.

### What `closed` leaves out

- firmware, or a check, that only reacts to a narrow range of times, for example firmware that reads an input just as it
  changes. An event time is off by up to the tolerance, a chip between the extremes switches at some other time, and the
  sample can miss both.
- an unknown pad that changes while it is unknown, for example into a check that counts pulses.
- pulses shorter than `shortest_pulse_s`, and turns of a net smaller than `smallest_turn_v`.
- an output that changes within twice the tolerance before a switch-off. It may be missing. Such a pulse is at most twice
  the tolerance long, also if `shortest_pulse_s` is smaller.
- how short a pulse gets that the end of the run cuts off.
- errors that differ from pulse to pulse in any other way than odd and even, including [drift from edge to edge](#when-each-edge-causes-the-next)
  that the finer loop misses. `known_to_s` can underestimate it.
- errors in the times at which the chip's own supply current (`supply.current`) switches on and off.
- anything that no check of the bench asks for. Only without checks must every event stay the same.

### What stays open

These are limits of the matching above that remain open.

- A change that jumps twice, so that its three times lie on one line through the three output positions, passes the
  corrected-solve test.
- Solves with moved pads compare edges by value and position.
- A balanced replacement on a variant's input channel, after its first output difference, is not detected.
- In a variant loop, a pad keeps the correction of the nominal loop's pad unless the evidence shows that they differ: its
  reaction differs, or, where the reaction cannot be mapped because an input moved across the pad, the counterpart is not
  the nearest change of that pad in the same state in the same boot. A replacement that is also the nearest one passes.
- The corrected solve keeps the nominal loop's supply current, which follows the told on and off times.
- ESP32 outputs caused by timers are matched by the input they follow, not by a proven cause.
- A pulse that really moves with its output is told apart from a replacement only by the corrected solve.
- The order of three close changes near a reset is unchanged. The low corner in
  [Losing power during a door command](#losing-power-during-a-door-command) has no verdict for that reason.

### What a verdict assumes

A chip whose supply fails runs on for a moment below its operating range until something resets it. No datasheet says what
it does then. With `supply.below_range` you state that it keeps working for at most this long, and why. Trace proves
nothing about it. A verdict that rests on it says so, in `assumes` and in the line of `result`: from when and for how long,
the lowest voltage, your reason, and what else this covers, such as code that runs from a flash with too little supply.

If you do not want to assume it, leave the field out: the result is then `inconclusive` for every loss of supply that
the chip survives by even a microsecond.

A board that keeps its chip below the range gets no verdict at all. The pump example without its supervisor is one: while the
motor runs, the chip has 2.67 V, and it is never switched off. Nobody states what a chip does there, so the result is
`inconclusive` whatever the checks say.

## How the loop closes

Each simulator is deterministic and causal: a later input does not change what it did before. So Trace runs the
firmware with a complete history of inputs, solves the whole circuit with the resulting outputs, and looks for
the first input the firmware was not told about, or was told in another order. Everything before that moment is
final. The new event joins the history, and both run again from power-on. When a round finds no difference beyond the
tolerance, the firmware is told the circuit's exact times, until all moves together are below a tenth of the tolerance. If
the solver wavers and never gets there, up to the whole tolerance may be left. Whatever is left adds to the
[error with which the checks are judged](#times-are-not-exact). The two histories then solve the whole system. There is no
time step between the two sides and no added delay.

The loop is longer than the bench, by 2 % and at least eight tolerances. In the first half of this time the loop can show
something that truly comes before the end of the bench. So this half is treated like the bench itself: the firmware hears of
it, and whatever is open there is settled. The second half only holds the answers to it. If a time can be off by more than one
half, the result is inconclusive. The checks and the report end with the bench.

The chip is off while its supply is below `on_v` or its enable is low. Its pads then float, and it boots again
when both return. Its flash keeps its contents. The chip's own current is a load on its supply pad.

The finer solver that checks the result has shorter steps, and also divides those of the first one that are long enough
to matter, the longest first, as long as it has room for more stops. Otherwise both would take the same steps after each
edge and make the same error.

A comparator or a switch flips between two solver steps. Trace finds these places and solves the circuit again
with steps up to 4096 times shorter around them. This locates individual flips. It does not bound the error of a
[chain of flips](#when-each-edge-causes-the-next).

## The built-in garage circuit

`tracecad.circuits.garage.coupling` closes the same loop with the deck of the garage example. `couple_garage` verifies it at every
corner. `run_coupled` closes it once and reports it on a grid of times, as `trace.garage-coupling/2`. Reports from before had
no `schema` and came from a loop with one step of delay. These fields differ:

| Field | Before | Now |
|---|---|---|
| `events` | A pad's change, seen by the circuit up to one step later | The exact time of each change. A state that the emulator cannot give is listed as `X`, `Z0` or `Z1`, no longer as released. |
| `samples` | At most 16 steps. A dip between two of them made the result inconclusive. | At most 10,000 times, each with the state at that time. The grid has no influence on the events. |
| `limitations` | The error of the sampling | What nobody can vouch for, with its time, and when the chip is assumed to keep working below its range |

An adapter like this one brings checks of its own. A check that is made of times states its margin as `margin_s`: how far, in
seconds, the closest length that it compares is from its limit. In `lengths` it can state all of them, each with the two pad
changes between which it lies, as the garage's checks do. Then its circuit is only solved at the
[corrected times](#times-are-not-exact). For any other check Trace also moves the outputs around these times.

A check that has nothing to measure must say `unknown`, not `pass`. If a moved circuit then gives it something to measure, its
status changes, and Trace sees that.

### Losing power during a door command

Cut the built-in garage circuit's 20 V supply from 3.1 to 3.6 s during a door command. The replay
uses release ngspice 45.2, a budget of 4,096 variants and the real
[request-pin controller](../firmware/esp32_guest/lab_controller/README.md) in the emulator.
It covers neither the production image nor a physical board.

| Corner | Timing code used | Verdict | Report SHA-256 prefix |
|---|---|---|---|
| Nominal | `a326964`, with the finer-loop and replay-order fixes only | `closed`; all three checks passed in 1,607 variants and 1,657 solver runs | `d8027477` |
| Low | `a326964`, with the finer-loop and replay-order fixes only | `inconclusive`; all three checks were `unknown`. The report warns that the detector may see other edges with the finer output timing. | `90a4650b` |
| High | `d8578db`, with both timing fixes | `closed`; all three checks passed in 1,033 variants | `4bcb0b27` |

Both passing verdicts [assume the chip keeps working below 3 V](#what-a-verdict-assumes) until reset.
Across the alternatives, the nominal report assumes operation down to 2.763 V and for up to 366 µs;
the high report assumes operation down to 2.687 V and for up to 582 µs. The high report warns that
the emulator would not notice a flash command below the flash's 2.7 V operating limit.

Before the timing fixes, the earlier ngspice 45.2 replay was `inconclusive` at nominal. Trace
left the checks unknown because the detector and reset were 20.6 µs apart and the estimated
uncertainty was 21.1 µs. Trace only tries both orders
within 20 µs for this bench. The remaining shift in the finer loop was 281 ns; at the achieved
step ratio of 2 it added 1.124 µs to the two-event allowance. One more round with the fix
cleared that particular doubt.

At low, a third nearby transition used to make Trace lose the selected detector/reset order during
replay. The follow-up at `a326964` found that replaying the same waveform while retaining the
selected order removed the reported difference in detector edges. It did not settle the three
transitions: with the finer output times the raw detector crossings were 17.1 µs before switch-off
and 19.9 µs after. Each time was known to 10 µs, so both falls could reach the running chip.

**Earlier comparison with ngspice 47.** The nominal corner closed. The interruption cut the
first door contact closure short at 101 ms. After the reboot, a new request at 6.6 s closed it for 250 ms. The light and lock
contacts stayed open. All three checks passed. The low corner was inconclusive and the high corner closed on that build.

The earlier nominal verdict [assumes the chip keeps working below 3 V](#what-a-verdict-assumes) until reset. In the history shown,
`outside_range` spans 316 µs, down to 2.796 V. Across the alternatives, `assumes` covers up to 366 µs and down to
2.763 V. Neither the simulation nor the emulator establishes how a physical chip behaves there.

The declared 10 µs tolerance allows for unseen error. The estimated error of an **absolute** time (`known_to_s`)
is 17.1 µs after including the finer loop's shift and the remaining differences. The checks ask whether each contact
follows its pad. Moving both together leaves that delay unchanged. The closest door timing limit in the history shown
was 323 µs away. All 1,607 variants agreed on the checks and resets, even when individual events differed.

Each boot leaves some relay pad states unknown. An earlier attempt had only six of the default
1,024 variants left when the next set needed 144. Its three checks were `unknown` and the run was
`inconclusive`. The archived
ngspice 47 comparison used 4,096 variants with the same 10 µs tolerance.

That comparison used the `lab-controller` application (`firmware.bin` SHA-256 prefix `ee54c72be241`,
Trace fixture `130dc6c`) and the [pinned controller source](firmware-replay.md#build-the-guests).
Its initial 4 MiB flash image was `4edace2cc8ba`;
the flash after the 1.5 s prior run was `eb1ee4e0d09f`.
The separate emulator tests used `native-rmt` (`e286ae185f92`, Trace fixture `6807ebf`) from the same controller
source. With the recorded pad history, the built-in circuit generated identical decks at both steps on the run's
frozen source (`1143299`) and on `5b98dcb`, before the solver added stops to locate events. The historical
report did not retain every time axis. Matching these decks cannot establish coverage; the verdict needs fresh verification.

Two other nominal scenarios were documented as `inconclusive` in `2228888` and were not repeated here: a loss of supply with
the production image, and a supply that bounces at the start. If all three relay pads were high in the last 0.3 ms
before the reset, the rail would fall faster, and the chip's own
brown-out detector would act 7 to 10 µs before the supervisor's reset. The tolerance of 10 µs cannot order these two, and the
[test with all outputs low and high](#what-closed-covers) may leave nothing open.

A run of `couple_garage` that lasts longer than 4.5 s gets longer solver steps, so that a solution stays short.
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
- With [extracted copper](parasitics.md), the chip's pins, its current and its supply sit behind the copper, at the pads of the
  chip itself. Name its `ground_pad` for that. The supply and the ground cannot both have an entry of their own, because the
  one of the supply already holds the drop in its ground.
- One chip and one bench per loop. The ADC, buses and radio of the chip see no circuit.
- The older `tracecad/sim/firmware/protocol.py` couples adapters that cannot be run again, with one step of delay.
