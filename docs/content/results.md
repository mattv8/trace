# Read Lab results

Lab results describe a model under the selected conditions. They are simulations and calculations, not measurements on a physical board.

## 1. Inspect a simulation

In **Lab → Circuit**, select a result under **Simulation results**. Read its bench, corner, checks and model limitations before interpreting the waveforms. A completed run doesn't make failed or unknown checks pass.

## 2. Explore copper results

When the fields are ready, open **3D View** and select **Show** beside the result. In **View → Results**, choose **Voltage drop**. Drag the time slider to see how the drop changes during the run.

Select **Play** to follow the current on the board in **Lab**, **Layout**, or **3D View**. With your system’s Reduce Motion setting on, stationary arrows show the current’s direction until you start playback. The dashes then move slowly. **Pause** or moving the slider brings the arrows back.

Turn off **Peak over run** to play. An operating point has no playback.

![Garage controller playing voltage-drop results in 3D View, with Pause beside the time slider](shot:results)

In this run, the largest listed drop on the 3.3 V supply was 8.46 mV from U3 to U1. Ask your agent which traces carry that current and how the drop compares with the supply limits. **Don’t fabricate or power the garage controller draft.**

An **Approximate** tag doesn’t mean that copper is missing. Select a place to read the reason below the list. Most often the simulation has one voltage for the whole net, so Trace calculates the drop from resistance alone. Fast current changes can cause a larger drop. If current has to cross a gap in a net’s copper, the net gets no value instead; Inspect lists it under **Validity and stack → Nets without a value**.

## Next

- [Simulate a circuit](/docs/lab/)
- [Use a result prompt](/docs/prompts/)
