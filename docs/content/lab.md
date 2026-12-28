# Simulate a circuit

Use **Lab** to try a door command on a model of the garage door controller. This example is separate from the reed-switch indicator.

## 1. Open a project with a model

Open `garage-simulation-full` and choose **Lab**, then **Circuit**. This [full example](https://github.com/mattv8/trace/tree/development/examples/garage-controller/simulation) adds testbenches to the garage controller. If you have the simpler `garage-controller` example instead, you can run its built-in scenarios.

**Don’t fabricate or power the garage controller draft.**

## 2. Run the door command

On the latest revision, open **New simulation**. Choose the `door-command` testbench and the `nominal` corner, then select **Run bench**. The testbench defines the inputs and what to check. The corner sets the operating conditions.

![New simulation with door-command and nominal selected above Run bench](shot:bench)

For `garage-controller`, choose the door scenario and select **Run scenario** instead.

## 3. Check the result

Open the completed run under **Simulation results**. The line above the board counts its checks. In this example, all seven passed, but the models are still unverified. **Lab checks**, below the board, shows the value, allowed range and margin of each check. **Run details** holds the engine, the models and their corrections. The copper overlay requires a routed board and a general circuit simulation.

![Circuit Lab showing the door-command run at the nominal corner, with the board beside the scope](shot:lab)

Does the 3.3 V rail stay above 3.0 V when USB takes over? The [garage transfer studies](https://github.com/mattv8/trace/blob/development/docs/variability.md#example-the-garage-transfer) show the results and how to repeat them from the command line. In `recovering-limit`, the converter gradually restores its current limit. In `every-range`, recovery is off by default.

On a board with a [TPS389001DSER supervisor](https://github.com/mattv8/trace/blob/development/docs/simulation.md#check-a-tps389001dser-reset), ask your agent to bind the six pins and probe the rail and EN. For a brownout check, add up **all** the time EN exceeds 0.6 V while the rail is below 3.0 V. Two short dips can exceed a 1 ms limit together. If the run says **Timestep too small**, the solver could not finish. The check has no result. The same holds if the board states operating limits for the part and a run leaves them: the result is **Unavailable** and names the limit.

## Next

- [Read Lab results](/docs/results/)
- [Explore Firmware Lab](/docs/firmware/)
