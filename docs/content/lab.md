# Simulate a circuit

**Lab** simulates the circuit of any project that has a model. This walkthrough uses an example controller board, separate from the reed-switch indicator.

## 1. Open a project with a model

Open your project and choose **Lab**, then **Circuit**. To follow along, use `garage-simulation-full`. This [full example](https://github.com/mattv8/trace/tree/development/examples/garage-controller/simulation) adds testbenches to the board. If you have the simpler `garage-controller` example instead, you can run its built-in scenarios.

**Don’t fabricate or power this example board. It is a draft.**

## 2. Run a testbench

On the latest revision, open **New simulation**. Choose the `door-command` testbench or a companion bench such as `door-diagnostic`, shown below with its **Diagnostic** tag. Choose the `nominal` corner, then select **Run bench**. The testbench defines the inputs and what to check. The corner sets the operating conditions.

![New simulation with a diagnostic testbench selected and its Diagnostic tag](shot:bench)

For `garage-controller`, choose the door scenario and select **Run scenario** instead.

The **Testbench** picker groups release and diagnostic benches. Diagnostic runs never gate production or change release coverage.

## 3. Check the result

Open the completed run under **Simulation results**. The line above the board counts its checks. In this example, all seven passed, but the models are still unverified. **Lab checks**, below the board, shows the value, allowed range and margin of each check. Select **Run details** to open the engine, model corrections, neutral parameter notes and limitations in **Inspect**. Warnings and notices about the run stay above the board. The copper overlay requires a routed board and a general circuit simulation. Hover or focus a channel, readout row, measurement, spectrum row, or place in **Scope** or **Places** to highlight the probed pad, field point, or difference span on the board beside it (**Traces** or **3D model**). Hovering or focusing a row under **Simulation results** previews that run's Scope places, connections, and one Place with its calculated value, or its declared probes before fields are calculated. The preview switches no result, moves no board and starts no calculation.

On a wide screen, a waveform puts **Board** beside **Scope**, with **Places** below them; on a very wide screen all three sit side by side. A compact operating-point result puts **Places** below **Scope**, beside **Board**. On a narrower screen the panels stack.
Within **Scope**, channels dock to the left of the chart when there is room and stack above it when space is tighter.

Hover the chart to read every signal in **Scope** at that moment, and click to pin the cursor. Where many samples share one pixel, a card shows their range; the readout below shows the single sample at the cursor. Zoom in with **+**, then drag, swipe sideways, or hold Shift and use the wheel to scroll. The shape or letter at the right names a trace; it does not mark a value.

In **Run details**, check **Packaged device models** and the **Models** table for provenance.
Each packaged device lists its **Pins**. A terminal can cover several pads on one net, and
**Control pins** names the pins that set its behavior. Some behavioral models are unverified;
a completed run does not verify them.

Open **About this circuit model** to inspect **Ports without device behavior**.
**Boundary** and **Pin map only** identify connections, not simulated loads or
switches. **Bench loads and sources** lists the selected bench's declared inputs.

![The door-command result with Board beside Scope and calculated copper Places below](shot:lab)

The result summary line shows an `N above rating` badge when a steady load is above a published continuous rating, and **Exploratory** when a signal generator drives the run. An exploratory run is not a qualification pass. A delay check names its crossing, with the threshold and direction for each signal. An override outside a part's published range is flagged above the board, and a neutral parameter note sits in **Run details**. A device whose calculated current is above its continuous rating gets a loading advisory, which is a calculation, not a failure. Protection parts include the Taiwan Semiconductor SMF6.0A, `smf6_0a_tsc`. Ask your agent to read a model's limitations at a pinned release with `model_inspect`.

Check the **Requirement** column for **Assumed limit**. The [results guide](/docs/results/) shows a failure against an illustrative target.

To vary uncertain inputs together, use a [study](https://github.com/mattv8/trace/blob/development/docs/variability.md). The [example studies](https://github.com/mattv8/trace/blob/development/examples/garage-controller/simulation/tolerance-studies.md) examine the 3.3 V rail during USB takeover and explain how to repeat them from the command line. In `recovering-limit`, the converter gradually restores its current limit; in `every-range`, recovery is off by default.

For a [TPS389001DSER supervisor](https://github.com/mattv8/trace/blob/development/docs/simulation.md#check-a-tps389001dser-reset), ask your agent to bind the pins and probe the rail and EN. Add up **all** the time EN exceeds 0.6 V while the rail is below 3.0 V. A run outside the part's stated operating limits is **Unavailable**, and its limitations show above the board.

**Timestep too small** means the solver stopped. Look above the board for the failure time and net, when available. Inspect transitions around that time, including on other nets. A failed solve has no usable waveform or checks and cannot qualify the board.

For a BQ24074 with ITERM open, ask your agent to mark pad `15` with an empty net (`""`) and keep `"iterm": "15"` in the full `pin_map`. To upgrade a pinned v1 binding, reapply it without the old digest. [Version 2](https://github.com/mattv8/trace/blob/development/docs/usb-charging.md) accepts the open terminal and smooths the transition at 1.8 V. Termination remains unsimulated.

For a [TPS63802 buck-boost supply](https://github.com/mattv8/trace/blob/development/docs/tps63802.md), try `load-step` at 3.0, 3.45 and 4.4 V. Compare VOUT and power good as the load rises to 1 A. Version 2 supports operating-point (`op`), transient (`tran`) and small-signal (`ac`) checks. The [3.45 V example](https://github.com/mattv8/trace/blob/development/examples/converters/tps63802-3v45.json) uses adjustable datasheet and assumption corners and `operating_limits`. Pinned v1 remains `tran`-only. Switching ripple, loop stability on the real part and hardware accuracy still need independent checks.

## 4. Resume a campaign

Ask your agent to use `simulation_campaign_create` with your saved benches and any extra ones. A campaign keeps up to 128 cases on one revision. In **Circuit**, expand the campaign under **Simulation results**. **Run remaining batch** starts up to 32 missing cases. Choose **Refresh progress** to see which corners finished. Ask your agent to read a finished case by its ID. The ID stays readable and comparable after the full waveforms age out.

![The USB recovery campaign has one completed case and one missing corner](shot:campaign)

The [USB charging example](https://github.com/mattv8/trace/blob/development/docs/usb-charging.md) compares two charger modes under a weak source. Near input lockout, the simulated ILIM pin voltage falls even with the same setting resistor. Check the input current before and after the load step. A case with no assertions is unknown even when the solver finishes. Campaigns do not qualify the board.

For larger runs, ask your agent to start a [bulk campaign batch](https://github.com/mattv8/trace/blob/development/docs/case-matrices.md#bulk-campaign-batches) from a revision or existing campaigns. It can check, stop, or resume the batch without changing those campaigns.

## Next

- [Read Lab results](/docs/results/)
- [Explore Firmware Lab](/docs/firmware/)
