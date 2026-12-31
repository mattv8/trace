# Download project files

Download files for the selected revision and build its manufacturing package.

## 1. Open Files

Select **Files**. **Manufacturing package** sits above **Design files**. Download `.kicad_pro`, `.kicad_sch` and `.kicad_pcb` together for KiCad.

![Files view with a package that is ready to build above the design files](shot:files)

**Earlier owner sign-offs** are historical and can’t authorize a submission.

![Earlier owner sign-off shown below the filtered design files](shot:history)

## 2. Clear the blockers

If the package is **Locked**, select **Resolve in Checks** and inspect **Release package**. Fix failed or incomplete checks before rebuilding.

![Release package showing the checks that block a build](shot:blockers)

Firmware runs are optional. A failed qualification blocks the package until an identical test passes or an editor records an override with a reason. The failure stays visible.

## 3. Build the package

Check **Manufacturing target** in **Checks → Release package** (**Change…** saves a new revision). Its profile and scope (**Fabrication & assembly** or **Bare board**) set files and checks. For PCBWay, also set the choices for [pad spacing](/docs/pad-spacing/).

Once unblocked, select **Build manufacturing package**. The build runs checks, simulation and manufacturing rules and can find new blockers. If only the last run blocks it, select **Recheck package**.

When the package is **Ready**, select **Download manufacturing-submission.zip**. Read recorded exceptions and **Excluded from assembly**. Trace places no order.

## 4. Record a release decision

In **Release decisions**, inspect each available figure before accepting a result. It shows configured values against limits or assumptions, converter ramp droop, solver time steps, or emulated checks.

For a simulation warning, choose **Decide…** and record a reason with **Bypass once**, **Accept risk**, or **False positive**. Bypass applies once. For a failed firmware qualification, choose **Override…** and save a reason. Editors and editing agents can record or withdraw decisions on the current revision.

![Release decisions showing a simulation warning, its decision choices and an inline converter ramp droop figure](shot:first-article)

Decisions keep warnings and failures visible. Changes to the revision or inputs can invalidate them. Rebuild after changes and inspect the checklist and results.

## 5. Bring back a KiCad edit

On a four-layer board, edit parts, straight tracks and through vias in KiCad using `.kicad_pcb` from a completed check. Give your agent the file to run `pcb_edit_check`. Only a **ready** proposal can be saved.

## Next

- [Review checks](/docs/checks/)
- [Simulate a circuit](/docs/lab/)
