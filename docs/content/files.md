# Download project files

Files collects artifacts for the selected revision and shows the steps toward a manufacturing package.

## 1. Open Files

Select **Files** and inspect the grouped files and their source status. Download the `.kicad_pro`, `.kicad_sch` and `.kicad_pcb` together if you want to open the project in KiCad.

![Files view with package steps and design files](shot:files)

## 2. Read what stays open

Select **Run checks and build package**, or **Run again** if a package has already run. When it is done, read the checks and the open points under **Sign-off**. Package runs and file groups show **Needs sign-off**, **Signed off**, **Blocked** or **Stale**. Follow [Sign off a package](/docs/sign-off/) to understand the list, write up missing risks and sign off.

## 3. Keep the source of truth in mind

Work on a copy in KiCad: Trace regenerates its files from the versioned design and doesn't import manual KiCad edits. Before sign-off, the review files can be available, but the submission ZIP cannot be downloaded. After sign-off, download the ZIP and inspect its contents before ordering anything.

## Next

- [Review checks](/docs/checks/)
- [Sign off a package](/docs/sign-off/)
- [Simulate a circuit](/docs/lab/)
