# Inspect the layout

Layout shows the board, its copper layers and component placement for the selected revision.

## 1. Open Layout

Select **Layout** to inspect the board. Use **Measure** when you need a distance.

![Bottom silkscreen showing the board name, revision and connector labels](shot:layout)

## 2. Label the board

Ask your agent to put text on the silkscreen, such as the board name, revision, polarity or pinouts:

```text
Add the board name and revision, and label the power polarity and connector pins on the silkscreen.
```

Labels do not move copper. Checks report text over pads or the board edge.

## 3. Change the board and its parts

Ask your agent to check a new board size, keepouts, plane cutouts and placements together. It can submit replacement copper with the edit. If saved copper no longer fits, inspect the rejection and ask for a new route. Trace saves the revision only after the native checks succeed.

For an unplated hole, bare test pad or fiducial, ask for a **board-only** feature. Check the hole clearance and test-pad nets in **Layout**. These features stay on the PCB but do not appear in the purchasing or placement files. Use an ordinary component for a soldered test point.

If a track or via passes too close to a drill, the route check names the footprint and shows the actual and required gaps. Move the copper away from the hole or slot and rerun the native checks.

If a footprint is missing, give your agent the maker’s drawing and page. It can save a project footprint with pads, an outline and a courtyard. Compare the dimensions and pin numbers with the drawing before recording the decision under **Checks → Review** through your agent.

## 4. Review the board

Look for unrouted connections, clearance problems and footprints that need verification. A rendered layout doesn't prove complete routing or that a board is ready for manufacture.
After an edit, check reopened reviews and [reuse firmware](/docs/firmware/) for the new revision where appropriate.

## Next

- [Review checks](/docs/checks/)
- [Download project files](/docs/files/)
