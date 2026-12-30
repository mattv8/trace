# Download project files

Download the files of the selected revision and build its manufacturing package.

## 1. Open Files

Select **Files**. **PCBWay package** stands above the grouped **Design files**. Download the `.kicad_pro`, `.kicad_sch` and `.kicad_pcb` together to open the project in KiCad.

![Files view with a package that is ready to build above the design files](shot:files)

**Earlier owner sign-offs** below the files are historical records. They can’t authorize a submission.

![Earlier owner sign-off shown below the filtered design files](shot:history)

## 2. Clear the blockers

If the package is **Locked**, select **Resolve in Checks** and inspect **Release package**. Fix failed or incomplete checks before rebuilding.

![Release package showing the checks that block a build](shot:blockers)

Firmware runs are optional. An unresolved failed qualification blocks the package until an identical test passes or an editor records a firmware override with a reason. The failure remains in the results.

## 3. Build the package

Once nothing known blocks it, select **Build PCBWay package**. The build runs the checks, simulation and PCBWay rules, so it can find new blockers. If only the last run blocks the package, **Recheck package** in **Release package** repeats it after your fix.

When the package is **Ready**, select **Download pcbway-submission.zip**. Read the recorded exceptions and **Excluded from assembly** list. Trace places no order.

## 4. Record a release decision

For a selected simulation warning, open **Release decisions**, choose **Decide…**, and record a reason with **Bypass once**, **Accept risk**, or **False positive**. Bypass applies to the next build only. For a failed firmware qualification, **Override…** is the only decision; enter a reason and save it. An editor or an agent with edit access can record or withdraw decisions on the current revision.

![Release decisions showing a simulation warning and its decision choices](shot:first-article)

Decisions do not turn warnings or failures into passes. Changes to the revision or relevant inputs can invalidate them. Rebuild after a decision changes, and inspect the package checklist and original results.

## 5. Bring back a KiCad edit

On a four-layer board you can move parts and edit straight tracks and through vias in KiCad. Start with the `.kicad_pcb` from a completed check of this revision. Give your agent the edited file and ask it to use `pcb_edit_check`. Only a **ready** proposal can be saved.

## Next

- [Review checks](/docs/checks/)
- [Simulate a circuit](/docs/lab/)
