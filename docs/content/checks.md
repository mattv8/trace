# Review checks

Find out which connections or parts need attention on the selected revision, and what still blocks the release package.

## 1. Run checks

Select **Checks**. The two tabs show **KiCad checks** and **Release package**. The badge counts release blockers, including eligible exceptions that still need a decision. Engineering notes do not count.

Open **KiCad checks** and select **Run checks**. The table lists every finding, including Trace’s own design checks, so it can have rows while KiCad is **Clean**. Choose a rule under **All rules** to narrow it.

If a transient KiCad stop shows **Run checks again**, select it to rerun. Any timeout or ordinary process exit needs investigation.

![A routed-path finding with supply and return summaries and a Show route link](shot:checks)

## 2. Follow up

For example, `generic_symbols` means Trace drew the pins as passive. Compare the pins with the datasheet, then rerun checks after any change. For parts with sourced `pin_roles`, driver conflicts and undriven inputs are errors. A `pin_driver_uncertain` warning is advisory. Check the enable signals and record any findings in the project evidence.

For a `routed_path` finding, read the **Supply route** and **Return path** summary. When available, select **Show route ↗** to inspect the highlighted path on Layout.

Expand **Engineering notes** to see the recorded context for this revision. See [Review engineering warnings](/docs/review/).

## 3. Review a proposed edit

Open **Proposed changes** below the tabs. Compare the moved references, changed nets and added or removed copper before your agent saves the edit. Read its warnings even when the status is **ready**. The results below still describe the saved revision.

![A ready proposal that adds the missing tracks, above the saved board’s findings](shot:proposal)

Ask the agent to resolve partial or failed checks before applying the edit. After saving, run checks on the new revision.

## 4. See what blocks the package

Open **Release package** to see automatic checks, blockers and any release decisions. If qualification was skipped, **Exploratory** Lab matches show which cases you have tried. They don’t replace the required runs. If a step timed out under server load, select **Recheck package** once the server is idle.

An editor or editing agent can record a reason for an eligible exception. The original result remains visible. [Download project files](/docs/files/) explains the build.

## Next

- [Review engineering warnings](/docs/review/)
- [Inspect the layout](/docs/layout/)
- [Download project files](/docs/files/)
