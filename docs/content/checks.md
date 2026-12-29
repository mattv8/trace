# Review checks

Find out which connections or parts need attention on the selected revision.

## 1. Run checks

Select **Checks**, then **Run checks**. Choose a rule under **All rules** to see its findings.

![Checks showing board findings and the Signed off package badge](shot:checks)

## 2. Follow up

For example, `generic_symbols` means Trace drew the pins as passive. Ask your agent to compare the pin numbers and types with the datasheet, then rerun the checks after any change. The package badge shows its status; select **View package** to see what stays open for your [sign-off](/docs/sign-off/).

## 3. Review a proposed edit

Open **Proposed changes** to see a checked edit before your agent saves it. Compare the moved references, changed nets and added or removed copper. The findings inside this section apply to the proposal. The table below it still describes the saved revision.

![A ready SENSOR track proposal above the saved board’s findings](shot:proposal)

Ask the agent to resolve partial or failed checks before applying the edit. After saving, run checks on the new revision.

## Next

- [Sign off a package](/docs/sign-off/)
- [Inspect the layout](/docs/layout/)
- [Download project files](/docs/files/)
