# Simulate a circuit

**Lab** simulates the circuit of any project that has a model. This walkthrough uses an example controller board.

## 1. Open a project with a model

Open your project, choose **Lab**, then **Circuit**. To follow along, use the [full example](https://github.com/mattv8/trace/tree/development/examples/garage-controller/simulation), `garage-simulation-full`.

**Don’t fabricate or power this example board. It is a draft.**

## 2. Run a testbench

On the latest revision, open **New simulation**. Choose `door-command` or a companion bench such as `door-diagnostic`, shown below with its **Diagnostic** tag. Choose the `nominal` corner, then select **Run bench**. For `garage-controller`, choose the door scenario and select **Run scenario**.

![New simulation with a diagnostic testbench selected and its Diagnostic tag](shot:bench)

Diagnostic runs never gate production or change release coverage.

## 3. Check the result

Open the completed run under **Simulation results**. **Lab checks**, below the board, shows each check’s value, allowed range and margin. Here all seven passed, but the models are still unverified. Select **Run details** to open **Inspect**, with the engine, model corrections and limitations. Hover a channel, readout row or place in **Scope** or **Places** to highlight it on **Board**.

![The door-command result with Board beside Scope and calculated copper Places below](shot:lab)

Keep these limits in mind:

- Check **Packaged device models** and the **Models** table for provenance.
- An **Exploratory** run, driven by a signal generator, is not a qualification pass.
- Values are calculated from the models, never measured.
- The copper overlay needs a routed board and a general circuit simulation.
- **Timestep too small** means the solver stopped. A failed solve cannot qualify the board.

For uncertain inputs, run a [study](https://github.com/mattv8/trace/blob/development/docs/variability.md). The [TPS63802 example](https://github.com/mattv8/trace/blob/development/docs/tps63802.md) shows what its 3.45 V bench and averaged model can check.

## 4. Resume a campaign

Ask your agent to use `simulation_campaign_create` with your saved benches. A campaign keeps up to 128 cases on one revision. In **Circuit**, expand it under **Simulation results**, then select **Run remaining batch** to start up to 32 missing cases. **Refresh progress** shows which corners finished.

![The USB recovery campaign has one completed case and one missing corner](shot:campaign)

A case with no assertions is unknown even when the solver finishes. Campaigns do not qualify the board. For larger runs, see [bulk campaign batches](https://github.com/mattv8/trace/blob/development/docs/case-matrices.md#bulk-campaign-batches).

## Next

- [Read Lab results](/docs/results/)
- [Explore Firmware Lab](/docs/firmware/)
