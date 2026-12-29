# Download project files

Files collects artifacts for the selected revision and shows the steps toward a manufacturing package.

## 1. Open Files

Select **Files** and inspect the grouped files and their source status. Download the `.kicad_pro`, `.kicad_sch` and `.kicad_pcb` together if you want to open the project in KiCad.

![Files view with package steps and design files](shot:files)

For an older revision, look below the file groups for **Earlier owner sign-offs**. These records show when someone signed and any note they left. They cannot authorize a new submission. Run the current package checks before ordering.

![Earlier owner sign-off shown below the filtered design files](shot:history)

## 2. Read what blocks the package

Leave **Production** selected and select **Run checks and build package**. When it is done, expand step 3, **Checks**, in **PCBWay package** and find **Checks gate**. Read each blocker, including any missing firmware evidence or assembly decisions.

The **Checks gate** separates **KiCad** from **Engineering decisions**. **Not checked** is not a pass. Read **Actions** and **All gate findings, including actions**; a withheld submission is a consequence of other blockers. **Not run** cases differ from failed assertions.

![Open decisions, firmware qualification and placement blockers in an example project](shot:blockers)

Under **Package files**, check which board-only features were excluded from purchasing and placement.

## 3. Review a first article

If a measurement needs a built prototype, ask your agent to record who will measure it, what to measure and the deciding limit. Select **First article** and read the proposed deferrals and exploratory simulations. Installation measurements and other pre-order work still block the package.

Only the signed-in project owner can choose **Review approval…** and **Approve first article**. A shared token cannot approve. Then select **Build first-article package**.

![The owner reviewing the startup measurement, its limit and the first-article confirmation](shot:first-article)

Use `pcbway-first-article.zip` only for the prototype. Its checklist names the measurements that stay open. Record each result and source before requesting production. A failure needs a new passing capture. Changing the hardware reopens passing first-board tests and requires new approval.

## 4. Check the archive

Trace regenerates its files from the versioned design. For a checked edit on a four-layer board, start with the `.kicad_pcb` from a completed check of the current revision. Move parts and edit straight tracks and through vias in KiCad, keeping the original netlist, footprints, track widths and via sizes.

Give your agent the edited file and base revision. Ask it to use `pcb_edit_check`, show the changes and follow the native checks. Unsupported edits or a newer revision require another check; only `pcb_route_apply` saves a ready proposal.

A review-only archive isn't a submission package; inspect the package's blockers and checks before ordering anything.

## Next

- [Review checks](/docs/checks/)
- [Simulate a circuit](/docs/lab/)
