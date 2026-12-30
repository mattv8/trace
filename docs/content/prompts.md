# Prompts for your agent

Name your project and describe the change you want before an agent edits it. **Checks** also has prompts with the project and revision filled in: **Copy review prompt**, **Copy item prompt** and, beside some release blockers, **Copy prompt**.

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

## 4. Review the engineering warnings

Use this after the checks run. **Copy review prompt** under **Checks → Engineering review** copies the same text for your project.

```text
Review the open engineering items of my Trace project [project].

1. Read project_notes and project_review for the current revision. Report the KiCad checks, the engineering review and the release package separately.
2. If records have no rule, propose evidence rules that say what may close them. After I agree, save them with project_rules together with the existing rules, because it replaces them all.
3. Compare each open record with this revision and the datasheets it cites. If parts changed since it was last resolved, correct its text first.
4. Give every open record a disposition: what it needs, who is responsible and the one action that remains. Add a missing record as open, and set a resolved one that does not count back to open. An item whose id starts with finding: has no record; tell me which design change would close it. Save all records in one project_evidence call.
5. Resolve a record only with a source that applies to this revision, and ask me first. A simulated or emulated result is never a measurement. Never resolve engineering-review yourself.
6. After the last change, copy the firmware with firmware_reuse and run its scenarios if the project has firmware. Then start pcb_validate and manufacturing_export, and ask job_status until both have finished.
7. Read project_review again and leave its handoff as a project_note. If it is too long for one note, leave the open items and the release blockers. Don't change the design to remove a warning, and don't place an order.
```

## 5. Check a routed path

```text
Add a routed-path check rule for [source pad] to [destination pad] with [limits and return-path requirements]. Preserve the other rules, run checks, and explain any finding.
```

## 6. Try a diagnostic bench

```text
Create and run a companion diagnostic bench for [behavior] on the current revision without changing release coverage. Report its results and limitations.
```

## 7. Run a bulk campaign batch

```text
Start a bulk simulation campaign batch for [project] at revision [revision] with request ID [unique request ID]. Run the saved cases, check its progress, and report failures, unknowns, errors and missing waveforms. Do not treat the batch as manufacturing qualification.
```

## 8. Reuse firmware

```text
Reuse firmware from [source project] in [destination project] for [device]. Report the provenance and any scenarios skipped for pin or signal mismatch.
```

## Next

- [Review the schematic](/docs/schematic/)
- [Review engineering warnings](/docs/review/)
- [Read Lab results](/docs/results/)
