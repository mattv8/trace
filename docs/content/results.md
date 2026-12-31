# Read Lab results

Lab results describe a model under the selected conditions. They are simulations and calculations, not measurements on a physical board.

## 1. Inspect a simulation

In **Lab → Circuit**, select a result under **Simulation results**. The line above the board names its testbench and corner and counts its checks. Read any warnings or notices above the board first. Then select **Run details** to open the engine, model corrections, parameter notes and model limitations in **Inspect**. A completed run doesn’t make failed or unknown checks pass.

Companion bench results carry a **Diagnostic** tag and do not affect production eligibility. For current and charge checks, read the direction shown before interpreting a sign.

In **Lab checks**, read **Requirement** beside a failure. **Assumed limit** means a declared target, not a confirmed limit, and it still counts as a failure. Here the converter gives 4.203 V against a 4.9 V minimum. Older results may only name the requirement.

![Failed regulation check with its assumed limit, negative margin and requirement text](shot:assumed-limit)

## 2. Check component stress

**Component stress** appears below **Lab checks** when the design declares a limit for a capacitor or resistor. Each row gives the part, peak, allowed value, margin and cited source. Rows read **Exceeded**, **Within limit** or **Not verified**.

The peaks are calculated from this run’s simulated waveforms. They are not measurements, and the panel is not a safety or reliability rating. A part on the net with only a pin map gets a warning, because its clamping is not in this result.

![Component stress panel below Lab checks showing calculated peaks, an unmodeled protection warning and cited limits](shot:stress)

## 3. Explore copper results

Open **3D View**. Use **Layers** in the upper right to turn on the **Simulation overlay**, pick a quantity or mark, show or hide the KiCad **Board** and **Components**, and toggle calculated copper layers. For full opacity, slice and scale settings, open **Inspect → Visualization**. In **Inspect**, choose a run under **Simulation** and **Voltage drop** under **Visualization**. Drag the time slider to see the drop change during the run. Copper Fields are calculated for diagnostic and release runs, not measured. If a run has no copper results yet, choosing it starts their calculation, which can take several minutes.

If memory runs short, a quantity that cannot fit says "Not calculated: not enough memory." Other quantities without data still say "Not in this result." A check of one net or one time window uses less memory. When a picture expires, its places and checks stay readable. For many results at once, ask your agent to use `lab_fields_batch`.

Hover or focus a row in **Places** or **Connections** to highlight it on the board. The view does not move. Select **Play** to follow current in **Lab**, **Layout** or **3D View**. Turn off **Peak over run** to play. Playback and scrubbing appear only when the selected visualization varies over time or along a sweep. Impedance uses board geometry and does not vary as playback advances, so it has no time controls.

![The example board showing voltage-drop results in 3D View, with Inspect open at Simulation, Visualization and Places and the 3V3 drop highlighted from U3.2 to U1.3](shot:results)

In this run, the largest listed drop on the 3.3 V supply was 8.46 mV from U3 to U1. Ask your agent which traces carry that current and how the drop compares with the supply limits. **Don’t fabricate or power this example board. It is a draft.**

An **Approximate** tag doesn’t mean copper is missing. Select a place to read the reason. Usually the simulation has one voltage for the whole net, so the drop comes from resistance alone. If current must cross a gap in a net’s copper, the net gets no value and is listed under **Inspect → Validity and stack → Nets without a value**.

## Next

- [Simulate a circuit](/docs/lab/)
- [Use a result prompt](/docs/prompts/)
