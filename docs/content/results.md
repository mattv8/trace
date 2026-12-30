# Read Lab results

Lab results describe a model under the selected conditions. They are simulations and calculations, not measurements on a physical board.

## 1. Inspect a simulation

In **Lab → Circuit**, select a result under **Simulation results**. The line above the board names its testbench and corner and counts its checks. Read these, and the model limitations under **Run details**, before interpreting the waveforms. A completed run doesn't make failed or unknown checks pass.

Companion bench results carry a **Diagnostic** tag and do not gate manufacturing production.

For current and charge checks, read the direction shown with the result before
interpreting a sign. Charge is calculated from solver samples in coulombs; it is
not a physical measurement.

In **Lab checks**, read **Requirement** beside a failure. **Assumed limit** means the design declares a target rather than a confirmed limit. It still counts as a failure. In this simulated dropout test, the converter gives 4.203 V against a 4.9 V minimum. Older results may only name the requirement.

![Failed regulation check with its assumed limit, negative margin and requirement text](shot:assumed-limit)

## 2. Explore copper results

Open **3D View**. In **Inspect**, choose a run under **Simulation** and **Voltage drop** under **Visualization**. Drag the time slider to see how the drop changes during the run.

**Layout** and **Lab** then show the same run. If a run has no copper results yet, choosing it starts their calculation, which can take several minutes. To make room in **Inspect**, select the name of a section. It stays folded until you open it again.

Copper Fields can be calculated for diagnostic and release runs. They are calculated, not measured.

If memory runs short, a quantity that cannot fit says "Not calculated: not enough memory." Other quantities without data still say "Not in this result." A check of one net or one time window uses less memory. When a picture expires, its places and checks stay readable. For many results at once, ask your agent to use `lab_fields_batch`.

Hover or focus a row in **Places** or **Connections** to highlight its pads, trace segment, whole net, or start-to-stop span on the board. The view does not move. Targets on the opposite side of the board appear dashed, with their side named. These highlights are calculated overlays, not measurements.

Hovering or focusing a same-revision run under **Simulation results** in **Lab** previews its Scope places, connections, and one Place with its value, or its declared probes before fields are calculated, on the board. The copper colours and legend stay on the selected result, and the preview starts no calculation.

Select **Play** to follow current in **Lab**, **Layout**, or **3D View**. With Reduce Motion on, arrows show direction until playback starts; **Pause** or moving the slider restores them.

Turn off **Peak over run** to play. An operating point has no playback.

![The example board showing voltage-drop results in 3D View, with Inspect open at Simulation, Visualization and Places and the 3V3 drop highlighted from U3.2 to U1.3](shot:results)

In this run, the largest listed drop on the 3.3 V supply was 8.46 mV from U3 to U1. Ask your agent which traces carry that current and how the drop compares with the supply limits. **Don’t fabricate or power this example board. It is a draft.**

An **Approximate** tag doesn’t mean that copper is missing. Select a place to read the reason below the list. Most often the simulation has one voltage for the whole net, so Trace calculates the drop from resistance alone. Fast current changes can cause a larger drop. If current has to cross a gap in a net’s copper, the net gets no value instead; Inspect lists it under **Validity and stack → Nets without a value**.

## Next

- [Simulate a circuit](/docs/lab/)
- [Use a result prompt](/docs/prompts/)
