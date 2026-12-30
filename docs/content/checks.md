# Review checks

Find out which connections or parts need attention on the selected revision, and what still blocks the release package.

## 1. Run checks

Select **Checks**. Three tabs keep separate results: **KiCad checks**, **Engineering review** and **Release package**. Trace opens the tab that needs attention first, and the number beside **Checks** counts what is open.

Open **KiCad checks** and select **Run checks**. The table lists every finding, including Trace’s own design checks, so it can have rows while KiCad is **Clean**. Choose a rule under **All rules** to narrow it.

If a transient KiCad stop shows **Run checks again**, select it to rerun. A timeout or an ordinary process exit needs investigation instead.

![A routed-path finding with supply and return summaries and a Show route link](shot:checks)

## 2. Follow up

For example, `generic_symbols` means Trace drew the pins as passive. Ask your agent to compare the pin numbers and types with the datasheet, then rerun the checks after any change.

For a `routed_path` finding, read the **Supply route** and **Return path** summary. When available, select **Show route ↗** to inspect the highlighted path on Layout.

**Engineering review** shows what closes each open item and has a prompt for your agent. See [Review engineering warnings](/docs/review/).

## 3. Review a proposed edit

Open **Proposed changes** below the tabs. Compare the moved references, changed nets and added or removed copper before your agent saves the edit. The list refreshes while Checks is open. Read the proposal’s warnings even when its status is **ready**: an enclosure collision, for example, needs a mechanical change. The results below still describe the saved revision.

![A ready proposal that adds the missing tracks, above the saved board’s findings](shot:proposal)

Ask the agent to resolve partial or failed checks before applying the edit. After saving, run checks on the new revision.

## 4. See what blocks the package

Open **Release package**. It lists only what still blocks the build, with a button or prompt for the next step. [Download project files](/docs/files/) explains the build.

## Next

- [Review engineering warnings](/docs/review/)
- [Inspect the layout](/docs/layout/)
- [Download project files](/docs/files/)
