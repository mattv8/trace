# Download project files

Files collects artifacts for the selected revision and shows the steps toward a manufacturing package.

## 1. Open Files

Select **Files** and inspect the grouped files and their source status. Download the `.kicad_pro`, `.kicad_sch` and `.kicad_pcb` together if you want to open the project in KiCad.

![Files view with package steps and design files](shot:files)

## 2. Read what stays open

Select **Run checks and build package**, or **Run again** if a package has already run. When it is done, read the checks and the open points under **Sign-off**. Package runs and file groups show **Needs sign-off**, **Signed off**, **Blocked** or **Stale**. Follow [Sign off a package](/docs/sign-off/) to understand the list, write up missing risks and sign off.

## 3. Keep the source of truth in mind

Trace regenerates each board from the saved design. For a four-layer board, start with the `.kicad_pcb` from a completed check of the current revision. Move parts and edit straight tracks and through vias in KiCad. Keep the original netlist, footprints, track widths and via sizes.

Give your agent the edited file and the base revision. Ask it to use `pcb_edit_check`, show the changes and follow the native checks. Unsupported edits or a newer revision require another check. Only `pcb_route_apply` saves a ready proposal.

Before sign-off, review files can be available, but the submission ZIP cannot be downloaded. After sign-off, inspect the ZIP before ordering anything.

## Next

- [Review checks](/docs/checks/)
- [Sign off a package](/docs/sign-off/)
- [Simulate a circuit](/docs/lab/)
