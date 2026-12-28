"""The published prompt for reviewing engineering warnings."""

REVIEW_PROMPT = """Review the open engineering items of my Trace project [project].

1. Read project_notes and project_review for the current revision. Report the KiCad checks, the engineering review and the release package separately.
2. If records have no rule, propose evidence rules that say what may close them. After I agree, save them with project_rules together with the existing rules, because it replaces them all.
3. Compare each open record with this revision and the datasheets it cites. If parts changed since it was last resolved, correct its text first.
4. Give every open record a disposition: what it needs, who is responsible and the one action that remains. Add a missing record as open, and set a resolved one that does not count back to open. An item whose id starts with finding: has no record; tell me which design change would close it. Save all records in one project_evidence call.
5. Resolve a record only with a source that applies to this revision, and ask me first. A simulated or emulated result is never a measurement. Never resolve engineering-review yourself.
6. After the last change, copy the firmware with firmware_reuse and run its scenarios if the project has firmware. Then start pcb_validate and manufacturing_export, and ask job_status until both have finished.
7. Read project_review again and leave its handoff as a project_note. If it is too long for one note, leave the open items and the release blockers. Don't change the design to remove a warning, and don't place an order."""
