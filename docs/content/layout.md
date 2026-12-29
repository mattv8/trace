# Inspect the layout

Layout shows the board, its copper layers and component placement for the selected revision.

## 1. Open Layout

Select **Layout**, then use **View** to show or hide layers. Select a net to follow its copper; use **Measure** when you need a distance.

![Board layout with its layer controls](shot:layout)

## 2. Review the board

Look for unrouted connections, clearance problems and footprints that need verification. A rendered layout doesn't prove complete routing or that a board is ready for manufacture.

## 3. Ask your agent to change it

Ask your agent to improve the placement and routing. It checks first whether Trace's router can take the board, proposes moves and waits for your answer before it places and routes anything.

```text
Improve the layout of my [project] board. Read pcb_capabilities and pcb_geometry first and tell me whether Trace's own router takes this board. Suggest which parts to move and why, and wait for my answer. Then place and route it, fix every finding that pcb_route or pcb_route_check reports, run pcb_validate and tell me the new revision and what is still open.
```

If the board is too large for Trace's router, the agent can export it with `pcb_route_export` for an external router such as FreeRouting, which you install on your own computer. Trace then checks the copper that comes back before it becomes a revision. This needs a four-layer board; your agent can switch a two-layer board to four layers first.

Every change creates a new revision, so you can go back to an earlier layout.

## Next

- [Review checks](/docs/checks/)
- [Download project files](/docs/files/)
