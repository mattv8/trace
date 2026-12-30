# Review engineering warnings

Find out why each engineering warning is open, what closes it and who has to act. The review covers one revision. It does not change what blocks a release, and it does not replace independent engineering review.

## 1. Open the review

Select **Checks**. It opens on **Review**. The summary keeps three results apart: **KiCad checks**, **Engineering review** and **Release package**. Clean KiCad checks do not complete the engineering review, and the review does not release the package.

In Files, the package's **Checks gate** also separates **KiCad** from
**Engineering decisions**. **Not checked** means the decisions have not been
established, not that none are open.

## 2. See why an item is open

Items are grouped by what they need, such as a measurement, a vendor answer, the project owner or a reviewer. Select an item to read its detail:

- **Remaining action** names what is left to do and who is responsible.
- **Why it is open** also lists the parts that changed if the item was resolved before.
- **What can close it** names the evidence the item needs.

![A startup measurement under Needs the built board, with its responsible person and limit](shot:review)

**Needs the built board** is for measurements that require a prototype. A supply measurement at the installation belongs under **Needs a measurement**. A project footprint needs a sourced comparison with the maker’s drawing. Its review reopens when the geometry changes.

Routed-path errors and warnings appear as `routed_path` findings. A `release_coverage` warning identifies release benches whose coverage changed. Companion diagnostic runs do not gate sign-off.

## 3. Assign the open items

Ask your agent with the [review prompt](/docs/prompts/). For each open record, the agent saves what it needs, who is responsible and the one action that remains. It asks you before it resolves anything. Then it runs the checks again and leaves the handoff under **Notes**. The summary says **All assigned** once no record is missing an action. You can't edit items on the Checks page.

Saving creates a new revision. Open the newest one using **Rev.** in the app bar or, on a phone, the app menu. Its accessible name is **Revision**. The picker shows up to ten revisions, newest first, with a short hash and creation date and time. If the time is unavailable, it says **Creation time unavailable**; while it loads, only the hash may appear.

For older history, open **Inspect → Revisions**. Select a revision to view it, or use **Compare** beside another revision to compare it without changing the viewed revision. Press **Compare** again to clear it. The selected older revision stays in the picker.

![Inspect shows revision history and a comparison with an older revision](shot:review-revisions)

## 4. Close items with evidence

Close an item only with a source that applies to this revision. Trace checks that a source is recorded, not that it fits. A simulated or emulated result is not a measurement, so don't record it as one. If a part hangs over the board edge on purpose, record a sourced decision after someone has checked the clearance.

If an item says **No record can close this**, change the design and run the checks again. Trace reopens many items when the design changes, so make your changes first, then review.

## 5. Hand it over

**Copy handoff** copies the revision, the checks that ran, the open items and the release blockers as Markdown. If KiCad reports ERC, DRC or schematic parity findings, grouped summaries follow the counts. To read it first, open **Review handoff** below the list.

Trace places no orders. To review a prototype deferral, open [Files](/docs/files/).

## Next

- [Review checks](/docs/checks/)
- [Download project files](/docs/files/)
- [Prompts for your agent](/docs/prompts/)
