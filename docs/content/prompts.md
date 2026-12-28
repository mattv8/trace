# Prompts for your agent

Use these prompts as starting points. Name your project and describe the change you want before allowing an agent to edit it.

## 1. Review the current design

```text
Inspect my indicator project's current revision and notes. Explain its supply, reed switch, LED and current-limiting path. List assumptions, open connections, component ratings and pin mappings that still need independent verification. Do not change the design.
```

## 2. Make a bounded change

```text
Inspect my indicator project and its current revision. I want this change: [describe it]. Keep the indicator isolated from the opener and its wiring. Explain any missing information before editing, use the current revision for the change, then run validation and report the actual findings and the new revision.
```

## 3. Examine a result

```text
Inspect the latest Lab result for my project. Name its revision, bench, corner, model limitations and failed or unknown checks. Explain what was simulated and what still needs physical measurement. Do not change the project.
```

## Next

- [Review the schematic](/docs/schematic/)
- [Read Lab results](/docs/results/)
