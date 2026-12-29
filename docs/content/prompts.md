# Prompts for your agent

Use these prompts as starting points. Name your project and describe the change you want before allowing an agent to edit it.

## 1. Review the current design

```text
Inspect my indicator project's current revision and notes. Explain its supply, reed switch, LED and current-limiting path. List assumptions, open connections, component ratings and pin mappings that still need independent verification. Do not change the design.
```

## 2. Make a bounded change

```text
Inspect my indicator project and its current revision. I want this change: [describe it]. Keep the indicator isolated from mains wiring. Explain any missing information before editing, use the current revision for the change, then run validation and report the actual findings and the new revision.
```

## 3. Examine a result

```text
Inspect the latest Lab result for my project. Name its revision, bench, corner, model limitations and failed or unknown checks. Explain what was simulated and what still needs physical measurement. Do not change the project.
```

## 4. Prepare the sign-off

Use this prompt to prepare the package for the owner to read and sign off.

```text
Prepare the sign-off for my Trace project [project].

1. Read project_notes and project_review for the current revision.
2. Compare each open record with this revision and the datasheets it cites. Correct its text if parts changed.
3. Resolve a record if a source that applies to this revision settles it. A simulated or emulated result is never a measurement.
4. For every other record save a disposition: what it needs, who is responsible, the one action that remains, and the risk in one line: what can happen if this is wrong or never done. Say it so a person who does not know the circuit understands it. Use built-board with the deciding limit for what only the finished board can show. Add missing records as open.
5. If records have no rule, propose evidence rules and save them with project_rules after I agree, together with the existing ones.
6. After the last change copy the firmware with firmware_reuse and run its scenarios. Then start manufacturing_export and ask job_status until it has finished.
7. Leave a project_note, send me the link from preview_open and name the points that worry you most. You can't sign off for me, and don't change the design only to make a warning go away.
```

## 5. Check a routed path

```text
Add a routed-path check rule for [source pad] to [destination pad] with [limits and return-path requirements]. Preserve the other rules, run checks, and explain any finding.
```

## 6. Try a diagnostic bench

```text
Create and run a companion diagnostic bench for [behavior] on the current revision without changing release coverage. Report its results and limitations.
```

## 7. Reuse firmware

```text
Reuse firmware from [source project] in [destination project] for [device]. Report the provenance and any scenarios skipped for pin or signal mismatch.
```

## Next

- [Review the schematic](/docs/schematic/)
- [Sign off a package](/docs/sign-off/)
- [Read Lab results](/docs/results/)
