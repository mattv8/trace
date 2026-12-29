# Tracking a Trace revision in Git

Run these commands from the Git repository root. An agent can call
`project_snapshot(name)` to find the current revision, then
`project_git_snapshot(name, revision)` to inspect the manifest before writing.
Use the full revision ID in place of `REVISION_ID` below. For a local project
set `TRACE_HOME` to the absolute path of the Trace store before changing
directories. For a hosted project use the connection options below.

Each checkout tracks one project. Git history preserves earlier versions at
stable paths. The agent reviews, stages, commits and pushes with its own Git
credentials. Trace never performs these actions or needs GitHub repository access.

Before the first stage or commit of a snapshot, add these lines to the
repository-root `.gitattributes`, preserving any existing attributes:

```gitattributes
/hardware/design.json -text
/hardware/board.kicad_pro -text
/hardware/board.kicad_sch -text
/hardware/board.kicad_pcb -text
/hardware/diagnostic-suite.json -text
/trace.json text eol=lf
```

The hardware entries preserve the exported bytes across checkouts, including
on systems with Git's `core.autocrlf` enabled. The manifest uses LF line endings.
Review existing attribute rules for conflicts rather than overwriting the file.

```sh
tracecad git init my-board --revision REVISION_ID --firmware U1:firmware/U1:esp32
tracecad git check
git add .gitattributes trace.json hardware firmware/U1/README.md
```

```text
trace.json
hardware/
  design.json
  board.kicad_pro
  board.kicad_sch
  board.kicad_pcb
firmware/
  U1/
    README.md
```

`trace.json` records the project and revision, SHA-256 digests for the four
source files, component parts, assigned firmware image digests at export
time, and your firmware mappings. A new assignment can change the manifest
even for the same board revision. A Git edit does not change Trace. To bring
back supported four-layer placement and routing edits, submit the KiCad
board to `pcb_edit_check` against the exported revision, inspect `job_status`
and use `pcb_route_apply` only on a ready candidate. Start with the checked
board from Files when KiCad rewrites the file format. Project notes are not
part of the snapshot. Board notes (`design.notes`) are, inside `design.json`.

The board embeds edited silkscreen, but the four source files don't include
the generated `TraceArtwork` library. To resolve those footprints locally,
make a fresh working copy of `hardware/` and run the worker's library
preparation there with the same Trace version and KiCad 10 stock libraries.
The following command runs from the Trace source checkout. Replace the path
with your working copy; the command writes local library tables there.

```sh
uv run python -c 'from pathlib import Path; from tracecad.kicad_libraries import prepare_libraries; prepare_libraries(Path("/path/to/hardware-copy"))'
```

Without a firmware mapping the checkout is board-only. To map an existing
PlatformIO repository at `~/GitRepos/my-firmware`, run from its Git
root instead:

```sh
tracecad git init my-board --revision REVISION_ID --firmware U1:.:tinypico
git add .gitattributes trace.json hardware
```

The firmware target `tinypico` is an assertion, separate from the Trace board
part for U1 (here an ESP32-MINI-1-N4). This mapping does **not** establish that they are
compatible. Repeat `--firmware REF:PATH:TARGET` for multiple references. A
missing `firmware/REF` path is created with a descriptive README; other mapped
directories must already exist. Stage the README yourself if desired.

The firmware digest covers selected Git **index** blobs, not all working-tree
files: sources under `src`, `include`, `lib`, `test`, `tests`, `tools`,
`components`, and `main`, plus common root build/source files. Generated
directories and private environment and key files are excluded. Stage source
changes before syncing; unstaged changes to selected tracked files are refused.
The digest is an asserted source association, not proof of a build or
compatibility.

```sh
git add src
tracecad git sync --revision NEXT_REVISION_ID
tracecad git check
git add trace.json hardware
```

Commit the initial snapshot before syncing. `check` works offline and compares the hardware bytes and selected firmware
index to the manifest. Sync refuses modified managed hardware and unsafe
paths. Review changes before committing.
If a sync is interrupted, inspect the diff and save any work you need.
Restore `trace.json` and the four managed hardware files from the last
commit together before retrying. Individual files are replaced atomically,
but the checkout is not a single transaction.

For a server with accounts, call `project_git_snapshot` for a ticket, then add
`--url ORIGIN --ticket TICKET` to `init` or `sync`. The ticket downloads only
that revision. It is valid for 10 minutes, even if you disconnect the agent in
the meantime, and ends when Trace restarts; call the tool again for a new one.
Agents do not need a key. Update `tracecad` if it does not recognise `--ticket`.

Without `--ticket`, the command sends `TRACE_TOKEN` if set; only a server without
accounts accepts it. Never place the token in `trace.json` or the repository.
HTTP is accepted only for loopback. Without `--url`, the CLI reads the local
store at `TRACE_HOME`.
