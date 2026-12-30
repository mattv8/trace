# Review checks

Find out which connections or parts need attention on the selected revision, and what still blocks the release package.

## 1. Run checks

Select **Checks**. Three tabs keep separate results: **KiCad checks**, **Engineering review** and **Release package**. Trace opens the tab that needs attention first, and the number beside **Checks** counts what is open.

Open **KiCad checks** and select **Run checks**. The table lists every finding, including Trace’s own design checks, so it can have rows while KiCad is **Clean**. Choose a rule under **All rules** to narrow it.

If a transient KiCad stop shows **Run checks again**, select it to rerun. Any timeout or ordinary process exit needs investigation.

![A routed-path finding with supply and return summaries and a Show route link](shot:checks)

## 2. Follow up

For example, `generic_symbols` means Trace drew the pins as passive. Ask your agent to compare the pin numbers and types with the datasheet, then rerun the checks after any change. Parts with sourced `pin_roles` also get checks for driver conflicts and undriven inputs. A `pin_driver_uncertain` warning is closed by a pin review in **Engineering review**.

For a `routed_path` finding, read the **Supply route** and **Return path** summary. When available, select **Show route ↗** to inspect the highlighted path on Layout.

**Engineering review** shows what closes each open item and has a prompt for your agent. See [Review engineering warnings](/docs/review/).

## 3. Review a proposed edit

Open **Proposed changes** below the tabs. Compare the moved references, changed nets and added or removed copper before your agent saves the edit. Read its warnings even when the status is **ready**. The results below still describe the saved revision.

![A ready proposal that adds the missing tracks, above the saved board’s findings](shot:proposal)

Ask the agent to resolve partial or failed checks before applying the edit. After saving, run checks on the new revision.

## 4. See what blocks the package

Open **Release package**. It lists only what still blocks the build, with a button or prompt for the next step. A blocker with a saved engineering decision shows its action, the person responsible and any limit. **Release package** shows `Lab: X of Y match` with an **Exploratory** tag beside a skipped qualification. If a package step stops at its time limit under server load, it advises **Recheck package** once the server is idle. **Post-build bench checks** can list exploratory simulations still open. A prototype approval accepts them open, but an exploratory simulation never counts as qualification. [Download project files](/docs/files/) explains the build.

## Next

- [Review engineering warnings](/docs/review/)
- [Inspect the layout](/docs/layout/)
- [Download project files](/docs/files/)
