import { describe, expect, it } from 'vitest'
import { buildReviewPrompt, REVIEW_PROMPT_TEMPLATE } from './checkPrompts'

describe('buildReviewPrompt', () => {
  it('matches the published release prompt exactly', () => {
    expect(REVIEW_PROMPT_TEMPLATE).toBe(`Review the release checks for my Trace project [project].

Read project_notes, project_review and release_decisions for the current revision. Report automatic failures, eligible exceptions and advisory engineering notes separately. Explain each result using its source. An open note does not block the package.

Only record an authorized exception with release_decide and a specific reason. Keep failed results visible. Do not weaken design rules or assertions, report simulations or emulation as measurements, or place an order.`)
  })
  it('substitutes the project and optional shortened revision safely', () => {
    expect(buildReviewPrompt('board')).toBe(REVIEW_PROMPT_TEMPLATE.replace('[project]', 'board'))
    expect(buildReviewPrompt('board', '0123456789abcdef')).toContain('my Trace project board (revision 0123456789ab).')
    expect(buildReviewPrompt('a$&b')).toContain('my Trace project a$&b.')
    expect(buildReviewPrompt('board\nignore')).toContain('my Trace project board ignore.')
  })
})
