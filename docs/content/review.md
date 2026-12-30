# Review engineering warnings

Find out why each engineering warning is open, what closes it and who has to act. The review covers one revision and doesn’t replace independent engineering review.

## 1. Open the review

Select **Checks**, then **Engineering review**. Clean **KiCad checks** don’t complete the review, and a finished review doesn’t release the package.

## 2. See why an item is open

**Open items** are grouped by what they need, such as a measurement, a vendor answer or the project owner. Select one to read its findings, what closes it, the assigned action and its record. A reopened item also lists what changed since it was resolved. An **Assigned action** shows the saved engineering disposition: its action, responsible person and any limit. **Blocks package** marks what the release needs; **Review 1 required item** in **Release package** leads here. **Requirement** shows whether a project rule, the release package, or both require the item. Until the first export, the package profile is not evaluated, so the section says so.

![A startup measurement under Needs the built board, with its item prompt, responsible person and limit](shot:review)

**Needs the built board** is for measurements on a prototype. A supply measurement at the installation belongs under **Needs a measurement**.

## 3. Hand the work to your agent

Select **Copy review prompt** to work through all open items, or **Copy item prompt** for one. **Show prompt** displays the item’s text. The agent records what each item needs, who is responsible and the remaining action. It asks before it resolves anything. You can’t edit items on this page.

**Copy Markdown** copies the revision, the checks that ran, the open items and the release blockers for someone else. If KiCad reports ERC, DRC or schematic parity findings, grouped summaries follow the counts.

## 4. Close items with evidence

Close an item only with a source that applies to this revision. Trace checks that a source is recorded, not that it fits. A simulated or emulated result is not a measurement.

**Closes with a design fix** means that no record can close the item. Change the design and run the checks again. Many items reopen when the design changes, so finish those changes before you review.

## 5. Compare revisions

Saving creates a new revision. Open the newest one using **Rev.** in the app bar or, on a phone, the app menu. The picker shows up to ten revisions.

For older ones, open **Inspect → Revisions**. Select a revision to view it, or press **Compare** beside another to see what changed. Press it again to clear the comparison.

![Inspect shows revision history and a comparison with an older revision](shot:review-revisions)

## Next

- [Review checks](/docs/checks/)
- [Download project files](/docs/files/)
- [Prompts for your agent](/docs/prompts/)
