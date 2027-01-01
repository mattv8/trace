# Review checks

Find which connections or parts need attention and what blocks the release package.

## 1. Run checks

Select **Checks**. The two tabs show **KiCad checks** and **Release package**. The badge counts release blockers, including eligible exceptions that still need a decision. Engineering notes do not count.

Open **KiCad checks** and select **Run checks**. The table includes Trace’s design checks, so it can have rows while KiCad is **Clean**. Choose a rule under **All rules** to narrow it.

If a transient KiCad stop shows **Run checks again**, select it to rerun. Any timeout or ordinary process exit needs investigation.

![A routed-path finding with supply and return summaries and a Show route link](shot:checks)

## 2. Follow up

`generic_symbols` means Trace drew the pins as passive. Compare them with the datasheet, then rerun checks after changes. For parts with sourced `pin_roles`, driver conflicts and undriven inputs are errors. A `pin_driver_uncertain` warning is advisory. Check enable signals and record findings in project evidence.

If the datasheet identifies two or more pins as one power output, ask your agent to give their `power_out` roles the same `driver_group`. All members must share one component and one connected net. Trace counts the group once and names every pin in a conflict. Matching pin names alone never group outputs. KiCad’s generated pins remain passive, so ERC cannot verify these roles.

For a `routed_path` finding, read the **Supply route** and **Return path** summary. When available, select **Show route ↗** to inspect the highlighted path on Layout.

With a PCBWay target, Trace also [checks pad spacing](/docs/pad-spacing/) against PCBWay’s published limits.

Expand **Engineering notes** to see the recorded context for this revision. See [Review engineering warnings](/docs/review/).

## 3. Review a proposed edit

Open **Proposed changes** below the tabs. Compare the moved references, changed nets and added or removed copper before your agent saves the edit. Read its warnings even when the status is **ready**. The results below still describe the saved revision.

![A ready proposal that adds the missing tracks, above the saved board’s findings](shot:proposal)

Ask the agent to resolve partial or failed checks before applying the edit. After saving, run checks on the new revision.

## 4. See what blocks the package

Open **Release package** to see automatic checks, blockers and any release decisions. If qualification was skipped, **Exploratory** Lab matches show which cases you have tried. They don’t replace the required runs. If a step timed out under server load, select **Recheck package** once the server is idle.

Ask your agent to use `simulation_inspect` to see exploratory Lab matches beside the manufacturing simulation status for the same revision. It reports the same status as **Release package** (`project_review`); Lab passes do not count as qualification.

An oversized simulation names its bench, corner and cap; a matching Lab pass does not clear it.

An editor or editing agent can record a reason for an eligible exception. The original result remains visible. [Download project files](/docs/files/) explains the build.

## Next

- [Review engineering warnings](/docs/review/)
- [Inspect the layout](/docs/layout/)
- [Download project files](/docs/files/)
