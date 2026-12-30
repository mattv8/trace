# Download project files

Download the files of the selected revision and build its manufacturing package.

## 1. Open Files

Select **Files**. **PCBWay package** stands above the grouped **Design files**. Download the `.kicad_pro`, `.kicad_sch` and `.kicad_pcb` together to open the project in KiCad.

![Files view with a package that is ready to build above the design files](shot:files)

**Earlier owner sign-offs** below the files are historical records. They can’t authorize a submission.

![Earlier owner sign-off shown below the filtered design files](shot:history)

## 2. Clear the blockers

If the package is **Locked**, select **Resolve in Checks**. **Release package** then shows only what blocks it, for example **Review 1 required item**. Use **Copy prompt** to hand a blocker to your agent.

![Release package with one required engineering item and a failed PCBWay rule](shot:blockers)

Firmware runs are optional. Chips without firmware don’t block the package, but a failed run does until an identical test passes.

## 3. Build the package

Once nothing known blocks it, select **Build PCBWay package**. The build runs the checks, simulation and PCBWay rules, so it can find new blockers. If only the last run blocks the package, **Recheck package** in **Release package** repeats it after your fix.

When the package is **Ready**, select **Download pcbway-submission.zip**. Have it reviewed independently before you order, and read which parts are **Excluded from assembly**. Trace places no order.

## 4. Sign off post-build checks

Some measurements need the built board. **Post-build bench checks** then appears by itself in **Release package**, with who measures what and the limit. It also lists approved simulation models that nobody has compared with hardware.

![The owner reviewing a startup measurement and its limit before approving a prototype build](shot:first-article)

**Check package** looks for other blockers before anyone approves. Only the signed-in project owner can select **Review approval…** and **Approve prototype build**. Then build the package and download `pcbway-first-article.zip`. Use it for the prototype only: production still needs each measurement recorded with its source. A failed one needs a new passing capture.

## 5. Bring back a KiCad edit

On a four-layer board you can move parts and edit straight tracks and through vias in KiCad. Start with the `.kicad_pcb` from a completed check of this revision. Give your agent the edited file and ask it to use `pcb_edit_check`. Only a **ready** proposal can be saved.

## Next

- [Review checks](/docs/checks/)
- [Simulate a circuit](/docs/lab/)
