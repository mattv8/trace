"""The published prompt for checking automatic release eligibility."""

REVIEW_PROMPT = """Review the release checks for my Trace project [project].

Read project_notes, project_review and release_decisions for the current revision. Report automatic failures, eligible exceptions and advisory engineering notes separately. Explain each result using its source. An open note does not block the package.

Only record an authorized exception with release_decide and a specific reason. Keep failed results visible. Do not weaken design rules or assertions, report simulations or emulation as measurements, or place an order."""
