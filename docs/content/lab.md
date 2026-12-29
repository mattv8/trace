# Simulate a circuit

**Lab** simulates the circuit of any project that has a model. This walkthrough uses an example controller board, separate from the reed-switch indicator.

## 1. Open a project with a model

Open your project and choose **Lab**, then **Circuit**. To follow along, use `garage-simulation-full`. This [full example](https://github.com/mattv8/trace/tree/development/examples/garage-controller/simulation) adds testbenches to the board. If you have the simpler `garage-controller` example instead, you can run its built-in scenarios.

**Don’t fabricate or power this example board. It is a draft.**

## 2. Run a testbench

On the latest revision, open **New simulation**. Choose the `door-command` testbench and the `nominal` corner, then select **Run bench**. The testbench defines the inputs and what to check. The corner sets the operating conditions.

![New simulation with door-command and nominal selected above Run bench](shot:bench)

For `garage-controller`, choose the door scenario and select **Run scenario** instead.

## 3. Check the result

Open the completed run under **Simulation results**. The line above the board counts its checks. In this example, all seven passed, but the models are still unverified. **Lab checks**, below the board, shows the value, allowed range and margin of each check. **Run details** holds the engine, the models and their corrections. The copper overlay requires a routed board and a general circuit simulation.

![Circuit Lab showing the door-command run at the nominal corner, with the board beside the scope](shot:lab)

Check the **Requirement** column for **Assumed limit**. The [results guide](/docs/results/) shows a failure against an illustrative target.

To vary all uncertain inputs of a circuit together, use a [study](https://github.com/mattv8/trace/blob/development/docs/variability.md). The [studies of the example board](https://github.com/mattv8/trace/blob/development/examples/garage-controller/simulation/tolerance-studies.md) show whether its 3.3 V rail stays above 3.0 V when USB takes over, and how to repeat them from the command line. In `recovering-limit`, the converter gradually restores its current limit. In `every-range`, recovery is off by default.

On a board with a [TPS389001DSER supervisor](https://github.com/mattv8/trace/blob/development/docs/simulation.md#check-a-tps389001dser-reset), ask your agent to bind the six pins and probe the rail and EN. For a brownout check, add up **all** the time EN exceeds 0.6 V while the rail is below 3.0 V. Two short dips can exceed a 1 ms limit together. If the run says **Timestep too small**, the solver could not finish. The check has no result. The same holds if the board states operating limits for the part and a run leaves them: the result is **Unavailable** and names the limit.

## 4. Resume a campaign

Ask your agent to use `simulation_campaign_create` with your saved benches and any extra ones. A campaign keeps up to 128 cases on one revision. In **Circuit**, expand the campaign under **Simulation results**. **Run remaining batch** starts up to 32 missing cases. Choose **Refresh progress** to see which corners finished.

![The USB recovery campaign has one completed case and one missing corner](shot:campaign)

The [USB charging example](https://github.com/mattv8/trace/blob/development/docs/usb-charging.md) compares two charger modes under a weak source. Near input lockout, the simulated ILIM pin voltage falls even with the same setting resistor. Check the input current before and after the load step. A case with no assertions is unknown even when the solver finishes. Campaigns do not qualify the board.

## Next

- [Read Lab results](/docs/results/)
- [Explore Firmware Lab](/docs/firmware/)
