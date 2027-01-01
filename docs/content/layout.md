# Inspect the layout

Inspect the copper and parts on the selected revision.

## 1. Open Layout

Select **Layout** to inspect the board. Use **Measure** when you need a distance.

In the upper right of the board, **Layers** toggles layers and presets, and **Objects** finds parts and nets.

Look for unrouted connections, clearance problems and footprints that need verification. A rendered layout doesn't prove complete routing or that a board is ready for manufacture.

## 2. Label the board

Ask your agent to label the silkscreen:

```text
Add the board name and revision, and label the power polarity and connector pins on the silkscreen.
```

Labels do not move copper. Checks report text over pads or the board edge.

## 3. Inspect a routed path

From a routed-path finding in Checks, select **Show route ↗**. The supply route and return
path have distinct highlights. With Copper Fields displayed, the route is outlined instead.
Open **Inspector** for route details, then select **Clear route** or press **Esc** to clear it.

![A highlighted supply and return route on Layout with route details in Inspector](shot:layout)

## 4. Change the board and its parts

Use `pcb_route_check` to check size, keepouts, plane cutouts, project footprints, placements and replacement copper together. If saved copper no longer fits, ask for a new route. `pcb_route_apply` saves only after native checks succeed. `pcb_board` saves a draft size or layer count immediately.

Ask for **board-only** mounting holes, bare test pads or fiducials to keep them out of purchasing and placement files. If converting an existing pad, remove its old Lab model binding using `testbench_apply`. Check the test-pad nets in **Layout**. Use an ordinary component for a soldered test point.

For a drill clearance error, use the reported pad and gap to move the track or via. Rerun native checks.

For a missing footprint, give your agent the maker’s drawing and page. Compare the project footprint’s dimensions and pin numbers with the drawing before recording a decision under **Checks** through your agent.

Use the same pad number for separate lands of one terminal. Assign its net and role once. Trace routes each land and rejects touching or overlapping copies of that number. Check every connection in the native DRC report. Lab binds the terminal once; parasitic extraction can still reject repeated numbers.

The stock `RF_Module:ESP32-C6-MINI-1` footprint includes an antenna keepout. A project footprint named `esp32-c6-mini-1` or with a hyphenated suffix gets the same keepout automatically. For another project footprint name, set `antenna_keepout` to `esp32-c6-mini-1`. Trace checks the stock pad-1 and nine-pad-49 orientation; an unsupported pattern or a missing keepout on a component identified as this module blocks routing. Verify the module maker’s antenna and placement requirements independently.

## 5. Improve placement and routing

Ask your agent to propose moves before it changes the layout:

```text
Read pcb_capabilities and pcb_geometry for [project]. Can Trace route this board? Suggest moves and wait for my answer. Then place and route it, fix the findings, run pcb_validate and report the new revision and remaining issues.
```

If the board exceeds Trace’s routing limits, `pcb_route_export` prepares a four-layer board for an external router such as FreeRouting. Ask your agent to check the returned copper before saving it.

Every change creates a new revision, so you can go back to an earlier layout.
You can also ask for custom track widths per net or per segment.

For a local repair on a four-layer board, name the nets the agent may change. `pcb_edit_check` can work above 300 pads on boards up to 60 × 60 mm. It keeps other tracks and vias fixed. If the search stops, review the obstacles before widening the selection.

```text
Repair only TEMP_COLD. Keep the USB pair fixed. Use pcb_artwork to inspect D12's pin 1 marking and move the text in footprint coordinates. Check both changes together and show me the proposed copper and native findings.
```

Ask for `pcb_fit` with your enclosure walls, cutouts, battery, connector and plug envelopes in millimetres. Give the board origin and rotation. Positive Z is above the board. Missing dimensions mean unknown clearance. The agent can save these boxes with the same checked edit. Replacing a footprint clears its old marks and fit boxes, so supply the new dimensions.

## 6. Review the board

Check for unrouted connections, clearance problems and footprints that need verification. A rendered layout doesn't prove the board is ready for manufacture. After an edit, check reopened reviews and [reuse firmware](/docs/firmware/) for the new revision where appropriate.

## Next

- [Review checks](/docs/checks/)
- [Download project files](/docs/files/)
