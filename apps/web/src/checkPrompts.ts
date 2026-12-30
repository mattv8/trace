const PROJECT_PLACEHOLDER = '[project]'
const SHORT_REVISION_LENGTH = 12

/** Kept identical to REVIEW_PROMPT in tracecad/review_prompt.py by tests/test_review_prompt.py. */
export const REVIEW_PROMPT_TEMPLATE = `Review the release checks for my Trace project [project].

Read project_notes, project_review and release_decisions for the current revision. Report automatic failures, eligible exceptions and advisory engineering notes separately. Explain each result using its source. An open note does not block the package.

Only record an authorized exception with release_decide and a specific reason. Keep failed results visible. Do not weaken design rules or assertions, report simulations or emulation as measurements, or place an order.`

/** Design text is data, so it must not start new lines that read as instructions. */
function oneLine(text: string): string {
  return text.replace(/\s+/g, ' ').trim()
}

function projectLabel(project: string, revision?: string): string {
  const name = oneLine(project)
  return revision ? `${name} (revision ${oneLine(revision).slice(0, SHORT_REVISION_LENGTH)})` : name
}

export function buildReviewPrompt(project: string, revision?: string): string {
  return REVIEW_PROMPT_TEMPLATE.replaceAll(PROJECT_PLACEHOLDER, () => projectLabel(project, revision))
}
