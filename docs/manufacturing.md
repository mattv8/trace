# Review a manufacturing package

## Choose the manufacturing target

A manufacturing target sets the fabrication rules, the artifacts and the
vendor label of a package. It has these parts:

- `profile`: `generic`, `jlcpcb`, `pcbway` or `oshpark`. Each profile is a peer.
  `generic` is the default.
- `scope`: `assembly` (fabrication and assembly) or `bare_board`.
- `vendor`: an optional name of 1 to 60 printable characters. Only `generic`
  accepts one, and it only labels the package. A name that matches a profile
  (`jlcpcb`, `pcbway`, `oshpark`, `osh park`, `generic`) is rejected. Choose
  the matching profile instead.
- `pcbway`: optional process, outer copper weight and solder mask color choices,
  rejected with any other profile. They select the applicable published
  [pad spacing limit](#pcbway-pad-spacing); they do not change the board.
  `process` is `standard`, `advanced` or `advanced_prototype`. `outer_copper_oz`
  is the integer 1, 2 or 3. `solder_mask_color` is `green`, `blue`, `red`,
  `purple`, `black`, `white`, `yellow`, `matte_black`, `matte_green` or `other`.

The target is saved in `design.json` as `fabrication`. A design without that
field uses `generic`, `assembly` and no vendor.

| Profile | Scopes | Minimum board, both sides | Minimum board, assembly | Minimum drill | BOM columns in `bom.csv` | Capability references |
|---|---|---|---|---|---|---|
| Generic | Fabrication & assembly, Bare board | 5.0 mm | 5.0 mm | 0.20 mm | `Designator,Quantity,Value,Footprint,MPN` | None; Trace's general limits |
| JLCPCB | Fabrication & assembly, Bare board | 5.0 mm | 10.0 mm | 0.20 mm | `Comment,Designator,Footprint,MPN` | [JLCPCB: PCB & PCBA capabilities](https://jlcpcb.com/capabilities/pcb-capabilities) |
| PCBWay | Fabrication & assembly, Bare board | 5.0 mm | 10.0 mm | 0.15 mm | `Designator,Quantity,Value,Footprint,MPN` | [PCBWay: PCB capabilities](https://www.pcbway.com/capabilities.html), [PCBWay: assembly file requirements](https://www.pcbway.com/helpcenter/pcb_assembly_ordering/What_files_are_requested_for_assembly_production_.html) |
| OSH Park | Bare board only | 6.35 mm | 6.35 mm | 0.254 mm | None | [OSH Park: 2 and 4 layer design rules](https://docs.oshpark.com/services/) |

Trace checks both the width and the height of the board against the minimum.
It checks every Excellon tool diameter in the drill files and every pad drill
in `project_footprints` against the minimum drill.

Choose the target in **Checks → Release package**, under **Manufacturing
target**. Select **Change…**, pick a **Profile**, enter an optional **Vendor
name (optional)** for `generic`, choose a **Scope**, then select **Save as new
revision**. Saving an unchanged target creates no revision. OSH Park locks the
scope to **Bare board**.

Agents use `POST /api/projects/{name}/fabrication` with the JSON fields
`expected`, `profile`, `scope`, `vendor` and optional `pcbway`. With MCP, call
`pcb_fabrication(name, expected, profile, scope, vendor=None, pcbway=None)`.
Pass `profile` and `scope` on every call. They have no defaults, so a call cannot reset the
profile by omission. A save with a stale `expected` revision returns a conflict
(HTTP 409). Read the project again before you retry.

For example, the HTTP request body can set all three choices:

```json
{"expected":"<revision>","profile":"pcbway","scope":"assembly","pcbway":{"process":"standard","outer_copper_oz":1,"solder_mask_color":"black"}}
```

The equivalent MCP call is:

```text
pcb_fabrication(name="<project>", expected="<revision>", profile="pcbway", scope="assembly", pcbway={"process":"standard","outer_copper_oz":1,"solder_mask_color":"black"})
```

Omitting `pcbway` or passing null keeps saved choices when the profile stays
PCBWay and drops them when it changes. In a `pcbway` object, omitted fields keep
their saved values; null fields clear them to **Not decided**. When all choices
are undecided, the stored `fabrication.pcbway` key is absent. An unchanged target,
including these choices, creates no revision.

### PCBWay pad spacing

Trace compares copper edges of pads on the same part and side with the minimum
spacing PCBWay publishes for a solder mask bridge. It reports one warning per
part as `pcbway_pad_spacing`, with evidence ID `pad-spacing-<ref>` using the
lowercase reference, for example `pad-spacing-u1`. Only pads with both copper and
a mask opening on the same side count, so paste-only apertures and holes without
copper are left out. Pads that form one land are left out too: the same pad
number, a net tie, or touching pads that share a net or have no number. Gaps between two parts are not
covered.
When a pad shape cannot be measured exactly, a reported gap is a lower bound:
the true gap is at least that value. Unreadable outlines are not verified.

The status compares each gap with every published limit that the choices leave
possible. A gap equal to the limit passes.

- `below`: the gap is under all of them, so no published limit accepts it.
- `depends`: some accept it and others do not. The open choices decide.
- `unverified`: PCBWay publishes no limit for the choices, or a pad cannot be
  measured exactly.

The `pad_spacing` field of the finding holds the affected pairs with their side
and gap, the choices, the limits that apply, compatible colors and the source.
Split pads that repeat a number appear once per pair with their tightest exact gap,
and once more with a lower bound when one of them cannot be measured exactly.
A saved revision has the finding at once. Checks and manufacturing jobs measure
the filled board again, and the latest of them decides what the review shows.

The finding is independent of `mask_web_narrow`, which checks the gap between
mask openings against 0.075 mm. Trace does not change pads or remove a bridge.
The warning is advisory for automatic production releases; a legacy first
article requires a sourced decision. A changed target or board reopens the
decision. When a change removes the warning, its inherited decision goes too;
earlier revisions keep it.

The following limits were checked against [PCBWay's solder mask capabilities](https://www.pcbway.com/pcb_prototype/PCB_Solder_mask.html)
on 2026-12-31. All other combinations are unlisted.

| Process | Outer copper | Solder mask color | Minimum pad spacing |
| --- | --- | --- | --- |
| Standard PCB | 1 oz | Green, Blue, Red, Purple | 0.19 mm |
| Standard PCB | 1 oz | All other colors, including Other | 0.22 mm |
| Standard PCB | 2 oz | Green, Blue, Red, Purple | 0.20 mm |
| Standard PCB | 2 oz | All other colors, including Other | 0.22 mm |
| Standard PCB | 3 oz | Green, Blue, Red, Purple | 0.25 mm |
| Standard PCB | 3 oz | White, Black | 0.30 mm |
| Standard PCB | 3 oz | Matte black | 0.35 mm |
| Advanced PCB | 1 oz | Green | 0.1778 mm (7 mil) |
| Advanced PCB | 1 oz | Black | 0.2286 mm (9 mil) |
| Advanced PCB | 2 oz | Green | 0.2032 mm (8 mil) |
| Advanced PCB | 2 oz | Black | 0.2540 mm (10 mil) |
| Advanced PCB (prototype) | 1 oz | Green | 0.1524 mm (6 mil) |
| Advanced PCB (prototype) | 1 oz | Black | 0.2032 mm (8 mil) |

### Scope: assembly or bare board

**Fabrication & assembly** builds a package for a board that a manufacturer
fabricates and assembles. It adds the paste layers, `bom.csv`, `positions.csv`
and `assembly.pdf` to the package. It runs the assembly checks: paste apertures,
thermal holes under paste, the assembly drawing, and unplaced references in the
placement file. Parts marked `board-only` are listed under **Excluded from
assembly**.

**Bare board** builds fabrication files only. It leaves out the paste layers,
`bom.csv`, `positions.csv` and the assembly drawing. The checklist says that no
BOM, placement file or assembly checks were run, and no parts are excluded.

Bare board still requires these checks: ERC, DRC, schematic parity, the
simulation and firmware gates, the land patterns, pad numbering and pin 1, the
board stackup, mask and drill Gerber validation, the `board.kicad_pcb` parse
check, the `F.Fab` reference and pin-1 marks, and placement inside the board
outline.

<a id="evidence-the-package-requires"></a>
## Manufacturing evidence records

Both scopes track these records:

- `board-stackup` ("Board stackup")
- `land-patterns` ("Land patterns")
- `pinout-polarity` ("Pad numbering and pin 1")

**Fabrication & assembly** also tracks these:

- `assembly-process` ("Assembly process")
- `placement-origin` ("Placement origin"). This record must be a `decision`
  with a non-empty `source` and `text`.

**Bare board** waives `assembly-process` and `placement-origin` from review
findings and the checklist unless a project evidence rule names them.

On automatic production builds, open or missing records do not block the
submission ZIP; Trace lists them under **Advisory evidence and findings** in
`manufacturing-checklist.md`. Legacy first-article builds still require every
record for the chosen scope to be resolved with a source, cannot defer them,
and list each entry in `required_evidence`.

Confirm the stackup, copper weights, finish, tolerances, slots and sourcing with
the manufacturer named by your profile. For `placement-origin`, confirm that the
assembler accepts KiCad footprint origins in `Mid X` and `Mid Y`. An axial
resistor's origin, for example, can be pad 1 rather than the body centre.

## Routed paths and release coverage

Design rules may declare `routed_paths`. Their result block is attached to checks,
manufacturing, preview and `route_candidate` jobs. Only checks and manufacturing
emit `routed_path` findings: failure is an error, unknown is a warning, and pass
emits none.

The engineering review also reports `release_coverage` warnings identifying
release benches whose coverage was reduced. Companion diagnostic runs do not
gate manufacturing; review the package blockers before ordering.

Open **Checks → Release package** on the current revision. Select **Build
manufacturing package**, here or in **Files**. The build runs the production
checks and can find additional blockers. Open engineering review items and
historical sign-offs are context, not production gates.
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
   `simulation_spec`, the blockers name what the design still lacks.
3. Compare the BOM, manufacturer part numbers, fitted quantities and placement
   against the assembly drawing. Confirm the items in the
   [evidence table](#evidence-the-package-requires) and record useful decisions
   and sources in project evidence. **Checks → Engineering notes** and
   `project_review` show advisory records. For placement origin, confirm the
   assembler accepts KiCad footprint origins in `Mid X` and `Mid Y`. An axial
   resistor's origin, for example, can be pad 1 rather than the body center.
   Generated passive schematic pins do not verify the maker’s pin functions.
   For a design with `simulation_spec`, the findings also name pads that the
   design does not list, up to 30 per part. Check them too. Recording an
   intended no-connect with an empty net removes its finding.
4. Run the package job again after editing the design or evidence. Each edit
   creates a new revision. Changing only the manufacturing target reopens the
   five evidence records and the assembly-specific checks. Engineering, pin and
   footprint reviews reopen on any design change outside `notes`, and firmware
   assignments do not carry over to the new revision.
   If a job fails before it can export files, inspect the job error.
   Otherwise, read `manufacturing-checklist.md`. The job also writes
   `manufacturing-review.zip` for inspection. `job_status` lists it, but the web app
   does not offer it, because it is not a submission.
5. Only a current, eligible job provides `manufacturing-submission.zip`.
   **Files** and **Release package** then show **Ready** and the download.
   Verify `SHA256SUMS.txt`, inspect the Gerbers and drill data in a separate
   viewer, and overlay placement on the fabrication outline. All three use the
   top-left board origin in millimetres, positive Y upward. Confirm rotation and
   polarity with the assembler. Trace places no order.

The submission ZIP holds neutral file names:

- `bom.csv`, with the columns of the profile in the table above (assembly only)
- `positions.csv`, with `Designator,Mid X,Mid Y,Layer,Rotation` (assembly only)
- `assembly.pdf` (assembly only)
- the Gerber and drill files, with paste layers only for assembly

The checklist, `manufacturing-checklist.md`, shows **Profile** and **Vendor** on
separate lines. Trace escapes the vendor name before it writes it there.

## Evidence rules before export

Each engineering review item reports where its requirement comes from.
`project_required` is true when a design rule requires the item. `profile_required`
is true when the package profile requires it, and `null` until the first export,
because the profile is not evaluated before then. `required` combines the two.
These fields describe the evidence record, not automatic production eligibility.
`accepts_sources` lists which sources can satisfy the item, in order: `project_rule`,
`circuit_model`, `built_in` and `profile`. Before the first export, the profile's
category limits still apply, for example `placement-origin` accepts only a
decision. Trace registers no built-in record for the five manufacturing evidence
IDs, so record them in project evidence.

## Release decisions and legacy first articles

Production is the default for the web app, API and MCP. Required checks,
artifact integrity and required simulation runs must pass; a decision cannot
waive their failures. Selected simulation warnings can be recorded as **Bypass
once** for the next build, **Accept risk**, or **False positive**. An unresolved
firmware qualification failure can only be overridden. An editor or editing
agent records a reason; no second approval is required. The original result,
decision and attribution remain in the package. A changed revision or relevant
inputs can invalidate a decision, and a decision can be withdrawn.

Use `release_decisions`, `release_decide` and `release_withdraw` through MCP
to inspect, record and withdraw decisions. Rebuild a package after its decisions
change. Historical sign-offs do not authorize a production download.

<a id="first-article"></a>
Legacy first-article builds remain an explicit compatibility path, not the
default production flow. Their prototype-only archive is
`manufacturing-first-article.zip`, with `first-article.json` and its checklist.
Keep historical records and measurements; neither a simulation nor an
emulation is a physical measurement.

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
card with the failed runs and **Open Firmware Lab →**. An identical passing
test clears the failure; an editor or editing agent can instead record an
override with a reason. The failed result remains visible.

With nothing qualified and nothing failed, the gate step `firmware` is
`skipped`, never `pass`. **Release package** then says **Firmware not run
(optional)**. `manufacturing-checklist.md` says under **Firmware qualification** that
the firmware is not run or not complete, so it is not verified. The review
handoff says "not run or not complete (optional)". Neither counts as evidence
that the firmware works.

Statements about chips are still useful, because they record which parts need
no program. The web app does not list the chips; ask your agent to use
`firmware_chips` and `firmware_declare`, described in
[Declare and inspect MCUs](firmware-lab.md#declare-and-inspect-mcus). Saving
statements starts a new revision. Its pin review and all five manufacturing
evidence records reopen, and it has no firmware assignments or test results yet.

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
Rules add findings; errors and structural failures can block the manufacturing
package, while evidence records provide context. A design whose circuit is one of the Lab's circuit models gets the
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

For a design with `simulation_spec`, follow the [simulation qualification
contract](simulation.md#qualification). The worker reruns the required matrix;
a standalone Lab run cannot substitute for the package checks.
The worker also compares the generated board's pad assignments to the design.

For a resistor/capacitor network, set `simulation` in `design.json`.
This example expects 2.4–2.6 V at `OUT` after 10 ms with a 5 V supply:

```json
{"supply":"VIN","output":"OUT","voltage":5,"duration_s":0.01,"min_v":2.4,"max_v":2.6}
```

The worker checks ngspice operating point, DC sweep and transient results.
The target applies to the final transient sample. Record sources and review the
network and its limits independently where appropriate.
