# Inspect the layout

Layout shows the board, its copper layers and component placement for the selected revision.

## 1. Open Layout

Select **Layout** to inspect the board. Use **Measure** when you need a distance.

Look for unrouted connections, clearance problems and footprints that need verification. A rendered layout doesn't prove complete routing or that a board is ready for manufacture.

## 2. Label the board

Ask your agent to put text on the silkscreen, such as the board name, revision, polarity or pinouts:

```text
Add the board name and revision, and label the power polarity and connector pins on the silkscreen.
```

Labels do not move copper. Checks report text over pads or the board edge.

## 3. Inspect a routed path

From a routed-path finding in Checks, select **Show route ↗**. The supply route and return
path have distinct highlights. With Copper Fields displayed, the route is outlined instead.
Open **Inspector** for route details, then select **Clear route** or press **Esc** to clear it.

![A highlighted supply and return route on Layout with route details in Inspector](shot:layout)

## 4. Ask your agent to change it

Ask your agent to improve the placement and routing. It checks first whether Trace's router can take the board, proposes moves and waits for your answer before it places and routes anything.

```text
Improve the layout of my [project] board. Read pcb_capabilities and pcb_geometry first and tell me whether Trace's own router takes this board. Suggest which parts to move and why, and wait for my answer. Then place and route it, fix every finding that pcb_route or pcb_route_check reports, run pcb_validate and tell me the new revision and what is still open.
```

If the board is too large for Trace's router, the agent can export it with `pcb_route_export` for an external router such as FreeRouting, which you install on your own computer. Trace then checks the copper that comes back before it becomes a revision. This needs a four-layer board; your agent can switch a two-layer board to four layers first.

Every change creates a new revision, so you can go back to an earlier layout.
You can also ask for custom track widths per net or per segment.

## Next

- [Review checks](/docs/checks/)
- [Download project files](/docs/files/)
