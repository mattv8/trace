# Download project files

Files collects artifacts for the selected revision and shows the steps toward a manufacturing package.

## 1. Open Files

Select **Files** and inspect the grouped files and their source status. Download the `.kicad_pro`, `.kicad_sch` and `.kicad_pcb` together if you want to open the project in KiCad.

![Files view with package steps and design files](shot:files)

## 2. Read what blocks the package

Select **Run checks and build package**. When it is done, expand step 3, **Checks**, in **PCBWay package** and scroll to the rows named `simulation`. Each one names what is missing and what to do about it.

![Simulation blockers of the garage controller, from missing effects to the operator approval](shot:blockers)

The rows follow the order of the work. Fix the design first. Then have the packaged models compared with the real parts and the engineering review done. The operator’s approval comes last, because every change to the design needs a new one.

## 3. Keep the source of truth in mind

Work on a copy in KiCad: Trace regenerates its files from the versioned design and doesn't import manual KiCad edits. A review-only archive isn't a submission package; inspect the package's blockers and checks before ordering anything.

## Next

- [Review checks](/docs/checks/)
- [Simulate a circuit](/docs/lab/)
