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

## 3. Review the board

Look for unrouted connections, clearance problems and footprints that need verification. A rendered layout doesn't prove complete routing or that a board is ready for manufacture.

## 4. Ask your agent to change it

Ask your agent to improve the placement and routing. It checks first whether Trace's router can take the board, proposes moves and waits for your answer before it places and routes anything.

```text
Improve the layout of my [project] board. Read pcb_capabilities and pcb_geometry first and tell me whether Trace's own router takes this board. Suggest which parts to move and why, and wait for my answer. Then place and route it, fix every finding that pcb_route or pcb_route_check reports, run pcb_validate and tell me the new revision and what is still open.
```

If the board is too large for Trace's router, the agent can export it with `pcb_route_export` for an external router such as FreeRouting, which you install on your own computer. Trace then checks the copper that comes back before it becomes a revision. This needs a four-layer board; your agent can switch a two-layer board to four layers first.

For a local repair on a four-layer board, name the nets the agent may change. `pcb_edit_check` can work above 300 pads on boards up to 60 × 60 mm. It keeps other tracks and vias fixed. If the search stops, review the obstacles before widening the selection.

```text
Repair only TEMP_COLD. Keep the USB pair fixed. Use pcb_artwork to inspect D12's pin 1 marking and move the text in footprint coordinates. Check both changes together and show me the proposed copper and native findings.
```

Ask for `pcb_fit` with your enclosure walls, cutouts, battery, connector and plug envelopes in millimetres. Give the board origin and rotation. Positive Z is above the board. Missing dimensions mean unknown clearance. The agent can save these boxes with the same checked edit. Replacing a footprint clears its old marks and fit boxes, so supply the new dimensions.

## Next

- [Review checks](/docs/checks/)
- [Download project files](/docs/files/)
