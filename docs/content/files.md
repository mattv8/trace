# Download project files

Files collects artifacts for the selected revision and shows the steps toward a manufacturing package.

## 1. Open Files

Select **Files** and inspect the grouped files and their source status. Download the `.kicad_pro`, `.kicad_sch` and `.kicad_pcb` together if you want to open the project in KiCad.

![Files view with package steps and design files](shot:files)

## 2. Keep the source of truth in mind

Work on a copy in KiCad: Trace regenerates its files from the versioned design and doesn't import manual KiCad edits. A review-only archive isn't a submission package; inspect the package's blockers and checks before ordering anything.

## Next

- [Review checks](/docs/checks/)
- [Simulate a circuit](/docs/lab/)
