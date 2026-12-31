# Review engineering warnings

Use engineering notes to understand the assumptions behind a revision. These records don’t require approval to build a package.

## 1. Read the notes

Select **Checks** and expand **Engineering notes**. When a record has a description or a source, Trace shows it beside its status. A design change can reopen an older record without making it a release blocker.

![Engineering notes on the selected revision](shot:review)

An assigned action shows what to do, who is responsible and any recorded limit. Check the model’s published range when a note flags a parameter override. For PCBWay warnings, see [pad spacing](/docs/pad-spacing/).

The note also shows which rule calls for the record and what evidence it accepts. Trace evaluates the package profile at the first export. An open record is advisory even when a project rule calls for it.

## 2. Find out what blocks the package

Select **Release package**. A failed automatic check needs a correction or a successful rerun. Only eligible firmware failures and selected simulation warnings offer [release decisions](/docs/files/).

## 3. Ask an agent about a record

Ask your agent to compare the record with the current revision and the source it cites. A simulated or emulated result is not a physical measurement. Recording evidence changes the revision; recording or withdrawing a release decision does not.

## 4. Compare revisions

Saving creates a new revision. Use the revision picker in the app bar or, on a phone, the app menu. It shows up to ten numbered revisions with dates, for example `Rev. 1 (Dec 29, 8:18 PM)`; revision hashes are not shown.

For older ones, open **Inspect → Revisions**. Select a revision to view it, or press **Compare** beside another to see what changed. Press it again to clear the comparison. On canvas views, **Inspect** also has collapsible **Checks** and **BOM** sections. **Inspect → Status** lists the remaining project destinations and marks the active one.

![Inspect shows revision history and a comparison with an older revision](shot:review-revisions)

## Next

- [Review checks](/docs/checks/)
- [Download project files](/docs/files/)
- [Prompts for your agent](/docs/prompts/)
