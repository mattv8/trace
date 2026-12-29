"""The published prompt for preparing a sign-off."""

PREPARE_SIGN_OFF_PROMPT = """Prepare the sign-off for my Trace project [project].

1. Read project_notes and project_review for the current revision.
2. Compare each open record with this revision and the datasheets it cites. Correct its text if parts changed.
3. Resolve a record if a source that applies to this revision settles it. A simulated or emulated result is never a measurement.
4. For every other record save a disposition: what it needs, who is responsible, the one action that remains, and the risk in one line: what can happen if this is wrong or never done. Say it so a person who does not know the circuit understands it. Use built-board with the deciding limit for what only the finished board can show. Add missing records as open.
5. If records have no rule, propose evidence rules and save them with project_rules after I agree, together with the existing ones.
6. After the last change copy the firmware with firmware_reuse and run its scenarios. Then start manufacturing_export and ask job_status until it has finished.
7. Leave a project_note, send me the link from preview_open and name the points that worry you most. You can't sign off for me, and don't change the design only to make a warning go away."""
