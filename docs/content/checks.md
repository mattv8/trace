# Review checks

Find which connections or parts need attention and what blocks the release package.

## 1. Run checks

Select **Checks**, then **KiCad checks** and **Run checks**. The table includes Trace’s design checks, so it can have rows while KiCad is **Clean**. Choose a rule under **All rules** to narrow it. If a transient KiCad stop shows **Run checks again**, select it once. A timeout or other process exit needs investigation.

![A routed-path finding with supply and return summaries and a Show route link](shot:checks)

## 2. Follow up

`generic_symbols` means Trace drew the pins as passive. Compare them with the datasheet, then rerun checks. With [sourced pin roles](https://github.com/mattv8/trace/blob/development/docs/manufacturing.md#sourced-pin-roles), driver conflicts and undriven inputs are errors. Use [`driver_group`](https://github.com/mattv8/trace/blob/development/docs/simulation.md#input-reference) only for pins the datasheet identifies as one output on a single component and net.

For a `routed_path` finding, read **Supply route** and **Return path**, then select **Show route ↗** if available. Trace also [checks pad spacing](/docs/pad-spacing/) with a PCBWay target. Expand **Engineering notes** for this revision’s context.

## 3. Review a proposed edit

Open **Proposed changes** to compare moved references, changed nets and added or removed copper. Read its warnings even when the status is **ready**. The results below still describe the saved revision. Resolve partial or failed checks before your agent saves the edit, then run checks on the new revision.

![A ready proposal that adds the missing tracks, above the saved board’s findings](shot:proposal)

## 4. See what blocks the package

Open **Release package** for automatic checks, blockers and release decisions. **Exploratory** Lab matches show the cases you have tried. They don’t replace the required runs. If a step timed out under load, select **Recheck package** once the server is idle.

Ask your agent to use `simulation_inspect` to see Lab matches beside the manufacturing simulation status for the same revision. It agrees with **Release package** (`project_review`). An oversized simulation names its bench, corner and cap. If an existing job file can’t be read, Trace reports an error and withholds the result.

An editor can record a reason for an eligible exception. The original result stays visible. [Download project files](/docs/files/) explains the build.

## Next

- [Review engineering warnings](/docs/review/)
- [Inspect the layout](/docs/layout/)
- [Download project files](/docs/files/)
