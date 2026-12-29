# Sign off a PCBWay package

## Routed paths and release coverage

Design rules may declare `routed_paths`. Their result block is attached to checks,
manufacturing, preview and `route_candidate` jobs. Only checks and manufacturing
emit `routed_path` findings: failure is an error, unknown is a warning, and pass
emits none.

The sign-off list also reports `release_coverage` warnings identifying release
benches whose coverage was reduced. Companion diagnostic runs do not gate
manufacturing; the owner still reviews and signs off the package.

Open **Files → PCBWay package** on the current revision. Select **Run checks
and build package**. With MCP, call `manufacturing_export(name, revision)`,
then `job_status(name, id)` using the returned job ID. Read the gate and the
findings before choosing any files.

1. Check the revision and the results of ERC, DRC and schematic parity.
   Correct missing connections and mismatched footprints in the source design.
   Record intentional no-connects with an empty net string on the relevant pad.
2. Inspect `simulation.json` for the design digest, settings, checks and limitations.
   The package run simulates the declared cases and reports failures, gaps
   and assumptions. See [simulation](simulation.md#qualification).
3. Compare the BOM, manufacturer part numbers, fitted quantities and placement
   against the assembly drawing. Confirm the stackup, copper weights, finish,
   tolerances, slots, assembly sides and sourcing choices with
   [PCBWay](https://www.pcbway.com/capabilities.html). Record the decisions
   and sources in project evidence. The required IDs are `pcbway-stackup`,
   `pcbway-assembly`, `pcbway-pinout`, `pcbway-footprints` and
   `pcbway-placement-origin`. The gate lists these records in
   `required_evidence`, each marked satisfied or not. A package built by an
   older Trace release must be built again. The package sign-off list and the MCP
   tool `project_review` show open items. For `pcbway-placement-origin`, confirm the assembler
   accepts KiCad footprint origins in `Mid X` and `Mid Y`. An axial resistor's
   origin, for example, can be pad 1 rather than the body center. Generated
   passive schematic pins require a separate `pin-review` against datasheets.
   For a design with `simulation_spec`, the findings also name pads that the
   design does not list, up to 30 per part. This review has to check all of
   them too. Recording an intended no-connect with an empty net removes its
   finding, not the pin check.
4. Run the package job again after editing evidence. Each edit creates a new
   revision. Changes outside the evidence list reopen the pin and PCBWay
   records. Changes to the design's `notes` do not reopen them.
   Recheck the edited design before resolving them.
   If a job fails before it can export files, inspect the job error.
   Otherwise, read `pcbway-checklist.md` and inspect `pcbway-review.zip`.
5. Read the points under **Sign-off**: errors, open records, first-board
   measurements, simulation, firmware and warnings. A broken or unrun check,
   a required topic without a record, or an open record without a written risk
   prevents sign-off. The owner may accept errors and other signable points.
   Even an empty list needs sign-off. With accounts, only the signed-in owner
   can sign in the browser; without accounts, anyone with access can sign,
   because the server cannot tell people and agents apart. MCP has no sign-off tool.
   Trace records the time, optional note and, with accounts, the owner's name.
   With accounts, it writes an audit entry before the sign-off takes effect.
   A design change, a new run or changed firmware results end the sign-off.
   It stays valid when the project gets another owner; the record names who signed.
6. After sign-off, download `pcbway-submission.zip`. Verify `SHA256SUMS.txt`, inspect the Gerbers and drill
   data in a separate viewer, and overlay placement on the fabrication outline.
   All three use the top-left board origin in millimetres, positive Y upward.
   Confirm rotation and polarity with the assembler. The ZIP contains the
   fabrication and assembly files and checklist. Sign-off is not a
   certification. Trace places no order.

For a first article, records that need `built-board` describe the `action`,
`responsible` person, `risk` and deciding `limit`. Measure them on the first
board before ordering more.

Six file facts may be accepted by the owner: `missing_mpn` (a part without an
MPN), `not_in_placement_file` (a part missing from `position.csv`),
`part_off_board`, `holes_off_board`, `empty_copper_layer` and
`no_plated_holes`. A broken export cannot be signed off.

The list also shows `interconnect_differs` and `interconnect_unverified` when
the copper used for a simulation differs from this board or cannot be checked.
A resolved record that does not count has an explanation in its findings.

## Board labels

`pcb_silkscreen` replaces the design's silkscreen labels without moving copper.
Each label has a unique `id` of 1–64 lowercase letters, digits or hyphens,
and `text` of 1–64 supported characters. `x` and `y` give the text centre in
millimetres from the board's top-left corner, with y downward. `height` defaults
to 1 mm and ranges from 0.8 to 20 mm. `line_width` defaults to 15% of height,
at least 0.15 mm; it cannot exceed a quarter of the height. `rotation` is 0,
90, 180 or 270 degrees clockwise as read on the printed side; `side` is `top`
or `bottom`, default `top`. A design can have at most 64 labels.

Checks report text over pads, mask openings or the board edge, and warn when
its centre is outside the board. Labels appear in the silkscreen Gerbers,
assembly drawing and 3D model.

## Chips without firmware

The package reports firmware findings for chips without a
statement or firmware evidence. A chip that Trace accepts from KiCad, or that
has a statement, does not count. Microcontrollers need firmware evidence.

The package page section **Chips without firmware** lists the chips of the
revision that still wait for a decision. Microcontrollers are not listed there.
For each chip, the section shows the reference, the part number, and KiCad's
entry with a prepared statement when KiCad has one. The prepared statement is a
proposal. Read it and change it if needed. A chip with
no part number, or one that KiCad files as a processor, cannot be confirmed
here. Its note says what to change.

Nothing is ticked when the section opens. Tick each chip that the design uses
as delivered, or use the link button that ticks every prepared chip. Then press
the confirm button, which names the number of ticked chips. Trace saves all
ticked chips in one new revision, or none of them.

Saving starts a new revision. Its pin and PCBWay reviews reopen, and firmware
assignments and test results do not carry over. Confirm chips before you assign
firmware. The **Lab** tab can copy firmware and scenarios from the older
revision; an agent can use `firmware_reuse`. See
[Use the Lab page](firmware-lab.md#use-the-lab-page). For a chip
that has no statement yet, the page can also ask the suppliers that have keys,
one press per chip. See
[Connect part suppliers](hosting.md#connect-part-suppliers).

The folded list **Accepted** shows the chips that need nothing: those with a
statement and those that Trace accepts from KiCad's library. For the latter,
the checklist, `pcbway-checklist.md`, has a section **Chips accepted from
KiCad's library**. Each line gives the reference, KiCad's version when known,
the entry, the category and the link. Trace does not check the link.

## Evidence for intentional overhangs and design rules

A courtyard overhang warning can be accepted with a resolved `decision` named
`overhang-<ref>` (lowercase ref, such as `overhang-u1`), with nonblank text
and source. The software checks only those fields; a human reviewer must check
the source. Errors and findings without a reference appear on the sign-off list.

An open record can carry a `disposition` with `needs` (`measurement`,
`built-board`, `vendor`, `owner`, `review`, `design` or `software`),
`responsible` (up to 80 characters), `action` and `risk` (each up to 240
characters). `risk` says what can happen if the issue is wrong or never done;
`limit` gives the deciding measured limit and is required for `built-board`.
A resolved record has no disposition.
`project_evidence` takes one record or a list and saves one revision. An older
Trace release can read a project with dispositions, but not save it.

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
Rules add findings to the package sign-off list. A design whose circuit is one of the Lab's circuit models gets the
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

## Passive circuit targets

For a design with `simulation_spec`, see the [package simulation](simulation.md#qualification).
The worker also compares the generated board's pad assignments to the design.

For a legacy resistor/capacitor network, set `simulation` in `design.json`.
This example expects 2.4–2.6 V at `OUT` after 10 ms with a 5 V supply:

```json
{"supply":"VIN","output":"OUT","voltage":5,"duration_s":0.01,"min_v":2.4,"max_v":2.6}
```

The worker checks ngspice operating point, DC sweep and transient results.
The target applies to the final transient sample. Verify the sources and conclusions.
