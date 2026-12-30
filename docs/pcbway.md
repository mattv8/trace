# Review a PCBWay package

## Routed paths and release coverage

Design rules may declare `routed_paths`. Their result block is attached to checks,
manufacturing, preview and `route_candidate` jobs. Only checks and manufacturing
emit `routed_path` findings: failure is an error, unknown is a warning, and pass
emits none.

The engineering review also reports `release_coverage` warnings identifying
release benches whose coverage was reduced. Companion diagnostic runs do not
gate manufacturing; review the package blockers before ordering.

Open **Checks → Release package** on the current revision. It lists what
blocks the package and hides the build until those items are resolved. Then
select **Build PCBWay package**, here or in **Files**. The build can find
more blockers, because some records are required only once the gate has run.
**Review N required items** opens the engineering review, which can hold more
open items than the package needs.
If nothing but the last run blocks the package, **Recheck package** repeats it.
With MCP, call `manufacturing_export(name, revision)`, then
`job_status(name, id)` using the returned job ID. An agent can start it while
items are open. Read the gate and the findings before choosing any files.

1. Check the revision and the results of ERC, DRC and schematic parity.
   Correct missing connections, mismatched footprints and unresolved findings
   in the source design. Record intentional no-connects with an empty net
   string on the relevant pad.
2. Inspect `simulation.json` for the design digest, settings, checks and
   limitations. The worker runs the models itself. Missing, partial, failed
   or unsupported simulations block the submission ZIP. A built-in circuit
   model brings its own qualification. That of the controller example runs
   ngspice at three corners; see [buck-model.md](buck-model.md) for its limits.
   The LED example currently has a partial model. For a design with
   `simulation_spec`, the blockers name what the design still lacks, even
   before an operator approval exists.
3. Compare the BOM, manufacturer part numbers, fitted quantities and placement
   against the assembly drawing. Confirm the stackup, copper weights, finish,
   tolerances, slots, assembly sides and sourcing choices with
   [PCBWay](https://www.pcbway.com/capabilities.html). Record the decisions
   and sources in project evidence. The required IDs are `pcbway-stackup`,
   `pcbway-assembly`, `pcbway-pinout`, `pcbway-footprints` and
   `pcbway-placement-origin`. The gate lists these records in
   `required_evidence`, each marked satisfied or not. A package built by an
   older Trace release has no such list; build it again. **Checks →
   Engineering review** and the MCP tool `project_review` show every open item
   with what can close it. For `pcbway-placement-origin`, confirm the assembler
   accepts KiCad footprint origins in `Mid X` and `Mid Y`. An axial resistor's
   origin, for example, can be pad 1 rather than the body center. Generated
   passive schematic pins require a separate `pin-review` against datasheets.
   For a design with `simulation_spec`, the findings also name pads that the
   design does not list, up to 30 per part. This review has to check all of
   them too. Recording an intended no-connect with an empty net removes its
   finding, not the review.
4. Run the package job again after editing evidence. Each edit creates a new
   revision. Changes outside the evidence list reopen the engineering, pin
   and PCBWay reviews. Changes to the design's `notes` do not reopen them.
   Recheck the edited design before resolving them.
   If a job fails before it can export files, inspect the job error.
   Otherwise, read `pcbway-checklist.md`. The job also writes
   `pcbway-review.zip` for inspection. `job_status` lists it, but the web app
   does not offer it, because it is not a submission.
5. Only a current, eligible job provides `pcbway-submission.zip` for independent
   operator review. **Files** and **Release package** then show **Ready** and
   the download. Verify `SHA256SUMS.txt`, inspect the Gerbers and drill
   data in a separate viewer, and overlay placement on the fabrication outline.
   All three use the top-left board origin in millimetres, positive Y upward.
   Confirm rotation and polarity with the assembler. Trace places no order.

## Required evidence before export

Each engineering review item reports where its requirement comes from.
`project_required` is true when a design rule requires the item. `profile_required`
is true when the package profile requires it, and `null` until the first export,
because the profile is not evaluated before then. `required` combines the two.
`accepts_sources` lists which sources can satisfy the item, in order: `project_rule`,
`circuit_model`, `built_in` and `profile`. Before the first export, the profile's
category limits still apply, for example `pcbway-placement-origin` accepts only a
decision. Trace registers no built-in record for `pcbway-*` IDs, so record them
in project evidence.

## First article

There is one **Build PCBWay package** button and no release to choose. The
page builds a first article, a package for a prototype only, when a check
needs the built board or when an operator-approved simulation uses a model
without a physical characterization. **Post-build bench checks** then appears
in **Checks → Release package**, and the project owner has to approve it before
the build. Until then **Check package** runs the production gate on the same
revision, so you can find other blockers before anyone approves. It cannot
release the prototype. Otherwise the page builds the production package. The MCP tool
`manufacturing_export` always builds the production package.

After upgrading from single sign-off, rebuild old packages with matching
web and worker versions. Prior sign-offs remain in job history but do not
authorize a download under either release policy. Existing `risk` notes
remain part of their records.

A measurement at the installation is due before ordering. A measurement that
needs the built board can be proposed with `project_evidence`:

```json
{"id":"startup-voltage","category":"task","status":"open",
 "text":"Check startup on the first assembly",
 "disposition":{"needs":"built-board","responsible":"Bench engineer",
                "action":"Scope TP1 during power-up","limit":"Peak below 3.6 V"}}
```

Only a signed-in project owner can approve the displayed deferrals and
exploratory simulations, with **Review approval…** and **Approve prototype
build**. There is no approval by shared token or MCP.
The approval covers the revision, firmware evidence and exploratory model
list. A new revision, changed evidence or a newer package attempt invalidates
the previous download. The owner must review a changed proposal again.

ERC, DRC, parity, failed firmware runs, sourcing, pin mapping, footprint, stackup,
assembly, placement, decisions and installation measurements still count.
For a general simulation the operator must review the exact design, models,
effects, ports, solver and compiled inputs. A packaged model without a
physical characterization can run as exploratory for this release only.
Every required run and assertion still has to pass.

The prototype ZIP is `pcbway-first-article.zip`. Read its checklist and
`first-article.json` before making a first board. The corresponding tasks
stay open. Replace each with a sourced, resolved `measurement` of the same
ID and an explicit `result` of `pass` or `fail`. A failed measurement blocks
release until a new measurement with new evidence passes. Deleting the
record or restoring an older snapshot cannot settle it.

Before approval you can correct a draft or move a test to an installation
measurement. Once approved, each deferred test stays with the project.
Changing the hardware reopens a passing first-board measurement. Repeat
the test and cite a fresh capture for the changed board. An older passing
capture cannot clear a later failure, even on the same board. Editing
notes alone does not invalidate the measurement.

## Geometry and assembly

For a checked resize use `pcb_route_check` with `expected`, component `upsert` and `remove` lists,
and any new `width`, `height`, `keepouts` or `plane_cutouts`. The two lists
replace only the constraints supplied. Omitted copper is checked against
the new geometry. If stale, submit the complete replacement `routing`.
Wait for `job_status` to say `ready` and call `pcb_route_apply` on the same
head. Revisit reopened reviews and reuse firmware explicitly. The separate
`pcb_board` tool saves a draft size or layer change without native checks.

`pcb_footprints` replaces the revision's `project_footprints` map. To change
a pattern with its placement and copper, give `pcb_route_check` the full
replacement map as `project_footprints` instead. Omit it to keep existing
definitions or pass `{}` to clear them. A
component names a definition as `Project:jack`. For example:

```json
{"jack":{"source":"Maker land pattern, page 5",
 "courtyard":{"x":-2,"y":-2,"width":4,"height":4},
 "outline":{"x":-1,"y":-1,"width":2,"height":2},
 "pads":[{"number":"1","x":0,"y":0,"width":1,"height":1,"shape":"rect"}]}}
```

Rectangles start at their top left; pad positions are centres. Units are mm.
Pads are `rect`, `circle`, `oval` or `roundrect`; `roundrect_rratio` specifies
the rounded-corner ratio. Pads can also declare `angle`, `solder_mask_margin`,
`solder_paste_margin`, `solder_paste_margin_ratio` and `paste`. `drill` makes
a plated hole. Generated footprints place the `F.Fab` reference at the body
centre and add a pin-1 dot. The source
is a citation, never a file to fetch. Record a sourced `decision` under
`footprint-jack` after comparing it to the drawing. Removing the last use
retires that decision into revision history unless an independent rule
requires it. Using the pattern again needs a fresh review.

For a KiCad mounting hole, bare `TestPoint_Pad_*` or fiducial, set
`assembly` to `board-only` and map all numbered pads. An unnumbered hole
has `pins: {}`. These features remain in the native checks, but the checklist
lists them separately from purchased and placed parts.

Assembly findings include `mask_web_narrow`, `thermal_holes_under_paste` and
`assembly_export_mismatch`. They skip `board-only` parts. Export checks inspect
artifact structure and completeness, not manufacturing suitability or geometric
parity of the plots.

Native `drc.json` and `parity.json` must agree. A disagreement leaves the
native result unknown, blocks production and first-article release, and removes
the submission ZIP. Skipped release cases are reported separately from failed
assertions.

Worker termination diagnostics distinguish memory, signal, timeout,
cancelled, exit and unknown stops. KiCad reserves 896 MiB and uses the shared
`kicad.lock`. A transient job can be retried through
`POST /api/projects/{name}/jobs/{job_id}/retry` or hosted MCP `job_retry`;
the Checks retry control is limited to transient stops other than timeout or
exit. Files says "Run it again." when that control is applicable.

A timeout also records `contended` (the field lock was held or the cgroup CPU was throttled while
the job ran), `retry_advised` (equal to `contended`) and `elapsed_ms`. It keeps `transient` false, so a
timeout still fails closed. A timed-out `parity.json` is removed, has `status` `failed`, and makes no
gate eligible.

Trace checks the distance from copper to the **drilled edge** separately
from pad copper clearance. This includes round alignment holes and slotted
holes in footprints. When `pcb_route_check` rejects a segment or via, use
the reported gap and pad reference to move it. Saved copper retains its
historical identity but is checked against the current drill geometry.
Native KiCad DRC still runs on each accepted candidate.

`pcb_silkscreen` replaces all labels. Each has an `id`, `text` and centre
`x`, `y` in mm. Choose `top` or `bottom` for `side`, a clockwise rotation
in quarter turns (`0`, `90`, `180`, `270`), `height` of at least 0.8 mm
and `line_width` of at least 0.15 mm. Check both legend layers, assembly
drawing and Gerbers. Labelling alone does not reroute copper.

## Chips without firmware

Firmware qualification is optional. A chip without a statement, a
microcontroller without firmware and a missing or unfinished test do not block
the package. An unresolved failed qualification run does, also when its
firmware is no longer assigned. **Release package** then shows a **Firmware**
card with the failed runs, a prompt and **Open Firmware Lab →**. An identical
passing test clears the failure. A qualification that Trace cannot match to the
current revision blocks too.

With nothing qualified and nothing failed, the gate step `firmware` is
`skipped`, never `pass`. **Release package** then says **Firmware not run
(optional)**. `pcbway-checklist.md` says under **Firmware qualification** that
the firmware is not run or not complete, so it is not verified. The review
handoff says "not run or not complete (optional)". Neither counts as evidence
that the firmware works.

Statements about chips are still useful, because they record which parts need
no program. The web app does not list the chips; ask your agent to use
`firmware_chips` and `firmware_declare`, described in
[Declare and inspect MCUs](firmware-lab.md#declare-and-inspect-mcus). Saving
statements starts a new revision. Its pin and PCBWay reviews reopen, and it has
no firmware assignments or test results yet.

The checklist lists the statements under **Non-programmable declarations**. Its
section **Chips accepted from KiCad's library** gives, for each chip that Trace
accepts without a statement, the reference, KiCad's version when known, the
entry, the category and the link. Trace does not check the links.

## Evidence for intentional overhangs and design rules

A courtyard overhang warning can be accepted with a resolved `decision` named
`overhang-<ref>` (lowercase ref, such as `overhang-u1`), with nonblank text
and source. The software checks only those fields; a human reviewer must check
the source. Errors and findings without a reference still block.

An open record can carry a `disposition` with `needs` (`measurement`, `built-board`,
`vendor`, `owner`, `review`, `design` or `software`), `responsible` (up to 80
characters) and `action` (up to 240 characters). A resolved record has none.
`project_evidence` takes one record or a list and saves one revision. An older
Trace release can read a project with dispositions, but not save it.

The release gate carries each open record's disposition into its action. The action keeps the
whole `disposition.action` text, not its first sentence. `responsible` is the disposition's
`responsible`, or the rule's when there is none, and `needs` and `limit` come from the disposition
when present. `source` is `disposition` when a disposition was used and `finding` when the action
fell back to the finding. The finding's original description appears as `finding` only when it
differs from the action. Saved evidence is not rewritten.

A design states its requirements as `rules.evidence`. The controller example has `contacts` (a
measurement of external load voltage/current against PhotoMOS ratings, limited
to 48 V and 0.5 A), `led-drive` (calculation or datasheet), `component-values`
(datasheet or decision), and `isolation` (decision). Design or generated-source
changes reopen every required decision and overhang evidence, except
measurement-only rules such as `contacts`. Changes to the design's `notes` do
not reopen them. Evidence alone does not establish safety; verify the
conclusions.

## Rules a design states for itself

A design can state its own rules in `design.json`, under `rules`. Any design
may use them, whatever its name. They are checked on every save:

- `nets`: each net lists the exact pads on it. `[]` means the net must not be
  used.
- `pads`: each pad is on the named net, or `""` for no connection. A pad is
  written `REF.PIN`, such as `U1.13`.
- `values`: each part has the given value. Resistances compare as numbers, so
  `10k`, `10000` and `10kΩ` agree; `m` is milli and `M` is mega. Other values
  compare as text, without case.
- `evidence`: each entry names an evidence ID and what must be known, and lists
  the categories that may resolve it. A rule with only the `measurement`
  category may also set `max_voltage_v` and `max_current_a`, which the measured
  text must stay within. With `"required": false` the entry may be missing, but
  only the listed categories resolve it.

A rule can name a part that does not exist; the design then gets a finding,
unless the rule only asks for no connection.
Rules only add findings, and each such finding blocks the manufacturing
package. A design whose circuit is one of the Lab's circuit models gets the
evidence rules of that model's example too, with or without rules of its own.
If a change makes the circuit differ from the model, Trace saves the model's
evidence rules with the design, so that they stay in force. If the design has
its own rule for the same record, the stricter of both holds. `project_rules`
can change or remove them afterwards. Restoring an earlier revision copies it
exactly, so rules that only the newer revision had, or had more strictly, no
longer apply. `project_restore` names them in `dropped_rules`.
Call `design_schema` for the exact fields. In an existing project, the MCP tool
`project_rules` replaces all rules at once.

For example, a timer that must keep its spare output unused and whose rail is
measured:

```json
"rules": {
  "nets": {"PWR_EN": ["R9.1", "U7.2"], "SPARE": []},
  "pads": {"U7.3": ""},
  "values": {"R9": "10k"},
  "evidence": [
    {"id": "rail", "about": "rail voltage and current", "categories": ["measurement"],
     "max_voltage_v": 5, "max_current_a": 1}
  ]
}
```

## Sourced pin roles

A component can record the electrical role of each pin in `pin_roles`, with the
source it comes from. Roles are `input`, `output`, `bidirectional`, `tri_state`,
`passive`, `free`, `unspecified`, `power_in`, `power_out`, `open_collector`,
`open_emitter` and `no_connect`. An output or tri-state pin can name an enable
pin and its active level. Trace checks the roles on every save:

- `pin_driver_conflict` (error): two active push-pull drivers share a net, or one
  shares it with an open-collector or open-emitter driver.
- `pin_driver_uncertain` (warning): a tri-state driver whose enable cannot be
  shown exclusive shares a net with other drivers. The `pin-review` record closes it.
- `pin_undriven_input` (error): an input net has no possible driver, every pin on
  it has a role, and the net is not in `rules.external_drivers`.

`rules.external_drivers` lists nets that a source outside the design drives, such
as a connector. Generated passive pins keep their `generic_symbols` warning, and
sourced roles do not remove it, so `pin-review` still applies.

## Passive circuit targets

For a design with `simulation_spec`, follow the [general simulation review
contract](simulation.md#qualification). A general design needs independent
operator evidence; a successful Lab run cannot enable a submission download.
The worker also compares the generated board's pad assignments to the design.

For a legacy resistor/capacitor network, set `simulation` in `design.json`.
This example expects 2.4–2.6 V at `OUT` after 10 ms with a 5 V supply:

```json
{"supply":"VIN","output":"OUT","voltage":5,"duration_s":0.01,"min_v":2.4,"max_v":2.6}
```

The worker checks ngspice operating point, DC sweep and transient results.
The target applies to the final transient sample. Record a sourced, resolved
`engineering-review` decision for the network and its limits. The gate checks
the presence of evidence; the reviewer must verify the sources and conclusions.
