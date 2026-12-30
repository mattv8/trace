# Prompts for your agent

Name your project and describe the change you want before an agent edits it.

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

Use this after the checks run. Open engineering items provide context and do not themselves block a production package.

```text
Review the release checks for my Trace project [project].

Read project_notes, project_review and release_decisions for the current revision. Report automatic failures, eligible exceptions and advisory engineering notes separately. Explain each result using its source. An open note does not block the package.

Only record an authorized exception with release_decide and a specific reason. Keep failed results visible. Do not weaken design rules or assertions, report simulations or emulation as measurements, or place an order.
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
