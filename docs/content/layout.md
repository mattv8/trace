# Inspect the layout

Inspect the copper and parts on the selected revision.

## 1. Open Layout

Select **Layout** to inspect the board. Use **Measure** when you need a distance.

![Bottom silkscreen showing the board name, revision and connector labels](shot:layout)

## 2. Label the board

Ask your agent to label the silkscreen:

```text
Add the board name and revision, and label the power polarity and connector pins on the silkscreen.
```

Labels do not move copper. Checks report text over pads or the board edge.

## 3. Change the board and its parts

Use `pcb_route_check` to check size, keepouts, plane cutouts, project footprints, placements and replacement copper together. If saved copper no longer fits, ask for a new route. `pcb_route_apply` saves only after native checks succeed. `pcb_board` saves a draft size or layer count immediately.

Ask for **board-only** mounting holes, bare test pads or fiducials to keep them out of purchasing and placement files. If converting an existing pad, remove its old Lab model binding using `testbench_apply`. Check the test-pad nets in **Layout**. Use an ordinary component for a soldered test point.

For a drill clearance error, use the reported pad and gap to move the track or via. Rerun native checks.

For a missing footprint, give your agent the maker’s drawing and page. Compare the project footprint’s dimensions and pin numbers with the drawing before recording a decision under **Checks → Review** through your agent.

## 4. Improve placement and routing

Ask your agent to propose moves before it changes the layout:

```text
Read pcb_capabilities and pcb_geometry for [project]. Can Trace route this board? Suggest moves and wait for my answer. Then place and route it, fix the findings, run pcb_validate and report the new revision and remaining issues.
```

If the board exceeds Trace’s routing limits, `pcb_route_export` prepares a four-layer board for an external router such as FreeRouting. Ask your agent to check the returned copper before saving it.

## 5. Review the board

Check for unrouted connections, clearance problems and footprints that need verification. A rendered layout doesn't prove the board is ready for manufacture. After an edit, check reopened reviews and [reuse firmware](/docs/firmware/) for the new revision where appropriate.

## Next

- [Review checks](/docs/checks/)
- [Download project files](/docs/files/)
