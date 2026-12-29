# Review checks

Find out which connections or parts need attention on the selected revision.

## 1. Run checks

Select **Checks**, then **Run checks**. To see the rule findings, select **Findings** and choose a rule under **All rules**.

If a transient KiCad stop shows **Run checks again**, select it to rerun. A timeout or
an ordinary process exit needs investigation rather than that retry.

![A routed-path finding with supply and return summaries and a Show route link](shot:checks)

## 2. Follow up

For example, `generic_symbols` means Trace drew the pins as passive. Ask your agent to compare the pin numbers and types with the datasheet, then rerun the checks after any change. **Review** on the same page shows why each engineering item is still open; see [Review engineering warnings](/docs/review/).

For a `routed_path` finding, read the **Supply route** and **Return path** summary.
When available, select **Show route ↗** to inspect the highlighted path on Layout.

## 3. Review a proposed edit

In **Review** or **Findings**, open **Proposed changes** below the toolbar. Compare the moved references, changed nets and added or removed copper before your agent saves the edit. The list refreshes while Checks is open. Read the proposal’s warnings even when the native checks say **ready**. An enclosure collision, for example, needs a mechanical change. The results below still describe the saved revision.

![A ready SENSOR track proposal above the saved board’s findings](shot:proposal)

Ask the agent to resolve partial or failed checks before applying the edit. After saving, run checks on the new revision.

## Next

- [Review engineering warnings](/docs/review/)
- [Inspect the layout](/docs/layout/)
- [Download project files](/docs/files/)
