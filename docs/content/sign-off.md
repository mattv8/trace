# Sign off a package

Read what remains open before you release the files for a prototype board.

## 1. Build the package

Open **Files** on the current revision. Under **PCBWay package**, select **Run checks and build package**, or **Run again** if a package has already run. Wait for it to finish.

![The package sign-off list in Files](shot:sign-off)

## 2. Read the points

Open **Sign-off**. **Errors** lists failed checks. **Open points** lists records that still need work. **Measure on the first board** lists checks that need the finished board. **Simulation**, **Firmware** and **Warnings** show other things to consider. **Settled by your agent** shows records the agent resolved with a source.

Each record shows its ID, title and risk; first-board points also show their limit. Open **Details** to read more, including why a resolved record does not count. If a risk is missing, select **Copy prompt for your agent** and send it to your agent. The agent can settle a record with a source or write what could happen, who acts and what remains to do. Build the package again after changes.

If a check could not run, run the package again. A missing record or an open record without a written risk also prevents sign-off.

Routed-path errors and warnings appear in this list. A `release_coverage` warning identifies
release benches whose coverage changed. Companion diagnostic runs never gate sign-off.

## 3. Sign off and download

Read the list, including any errors. You can sign off even with errors. Add a **Note (optional)** if you wish, select **Sign off…**, then **Sign off**. Even an empty list needs your sign-off. Download the ZIP from **Files**.

With accounts, only the signed-in project owner can sign. Without accounts, anyone who can open Trace can sign; the server cannot tell people and agents apart. There is no agent tool to sign. A design change or a new package run ends the sign-off. A signed-off package stays open after a reload. **Run again** asks for confirmation first and withdraws the ZIP until the owner signs off the new run.

Sign-off is not a certification. Trace places no order. Check the files and measure the points marked **Measure on the first board** on the first board before ordering more.

## Next

- [Download project files](/docs/files/)
- [Review checks](/docs/checks/)
