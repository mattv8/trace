import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { Checks, summarizeRules } from './Checks'
import type { PackageView } from './package'
import type { EngineeringReviewState } from './useEngineeringReview'
import type { Finding } from './types'

const group = (code: string, severity: Finding['severity'], count = 1, message = code) => ({
  finding: { code, severity, message },
  count,
})

const noReview: EngineeringReviewState = { status: 'loading', review: null, retry: () => {}, chosen: null, choose: () => {} }
const idlePackage: PackageView = { state: 'idle', summary: 'Not run', jobId: '', steps: [], blockers: [], submissionFiles: [], reviewFiles: [] }
const handlers = { busy: false, running: false, onRun: () => {}, onPackage: () => {}, onSelect: () => {} }

describe('summarizeRules', () => {
  it('orders by worst severity, unique count and code', () => {
    expect(summarizeRules([
      group('info', 'info', 9), group('warning', 'warning', 2),
      group('z-error', 'error', 3), group('a-error', 'error', 4),
      group('warning', 'warning', 5, 'another'), group('mixed', 'info'),
      group('mixed', 'error', 2, 'another'),
    ])).toEqual([
      { code: 'mixed', severity: 'error', uniqueCount: 2 },
      { code: 'a-error', severity: 'error', uniqueCount: 1 },
      { code: 'z-error', severity: 'error', uniqueCount: 1 },
      { code: 'warning', severity: 'warning', uniqueCount: 2 },
      { code: 'info', severity: 'info', uniqueCount: 1 },
    ])
  })
})

describe('Checks', () => {
  it('keeps the findings hooks, the toolbar and the notes in Findings mode', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[group('open_decision', 'warning', 2)]} notes={['A note']} pkg={idlePackage} review={noReview} initialMode="findings" />)
    for (const id of ['checks-panel', 'checks-toolbar', 'checks-filters', 'checks-count', 'checks-findings-panel', 'checks-rules', 'finding-table', 'finding-list']) {
      expect(html).toContain(`id="${id}"`)
    }
    expect(html).toContain('id="checks-title" class="page-title sr-only"')
    expect(html).toContain('tabindex="-1">Checks</h2>')
    expect(html).toContain('id="checks-master-detail"')
    expect(html).toContain('>Reports</th>')
    expect(html).toContain('Design and job findings for this revision. Identical findings share a row.')
    expect(html).toContain('class="finding" data-finding-code="open_decision" data-severity="warning"')
    expect(html).toContain('<details id="design-notes" class="details-panel">')
    expect(html).toContain('<summary>Board notes <span')
    expect(html).not.toContain('Design notes')
  })

  it('opens on the review and keeps the findings table out of that mode', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[group('open_decision', 'warning', 2)]} pkg={idlePackage} review={noReview} />)
    expect(html).toContain('id="checks-summary"')
    expect(html).toContain('data-checks-mode="review" aria-pressed="true"')
    expect(html).toContain('data-checks-mode="findings" aria-pressed="false"')
    expect(html).toContain('id="checks-review-loading"')
    expect(html).not.toContain('id="finding-table"')
    expect(html).not.toContain('id="checks-filters"')
    expect(html).not.toContain('id="checks-handoff"')
  })

  it('shows the findings count on the Findings switch and keeps the package link', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[group('a', 'info'), group('b', 'error')]} pkg={idlePackage} review={noReview} />)
    expect(html).toContain('data-checks-mode="findings" aria-pressed="false">Findings <span>2</span>')
    expect(html).toContain('id="checks-package-status"')
    expect(html).toContain('>View package<')
  })

  it('explains where the board notes were saved', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[]} notes={['A note']} revision="53985e49847babcdef" pkg={null} review={noReview} initialMode="findings" />)
    expect(html).toContain('<p class="muted design-notes-intro">Facts about the board, saved with revision <span class="mono">53985e49847b</span>. They change only when the design changes.</p>')
    expect(html.indexOf('Facts about the board')).toBeLessThan(html.indexOf('<ul class="design-notes-list">'))
  })

  it('explains board notes without a revision', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[]} notes={['A note']} pkg={null} review={noReview} />)
    expect(html).toContain('<p class="muted design-notes-intro">Facts about the board, saved with each revision. They change only when the design changes.</p>')
    expect(html).not.toContain('saved with revision')
  })

  it('omits the reports column when no findings repeat', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[group('one', 'info')]} pkg={null} review={noReview} initialMode="findings" />)
    expect(html).not.toContain('>Reports</th>')
    expect(html).not.toContain('finding-reports')
  })

  it('keeps actions available without findings', () => {
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[]} pkg={null} review={noReview} initialMode="findings" />)
    expect(html).toContain('id="checks-toolbar"')
    expect(html).toContain('Run checks')
    expect(html).toContain('No findings to show')
  })

  it('offers the handoff copy and the folded handoff once the review is loaded', () => {
    const review: EngineeringReviewState = { status: 'ready', review: { revision: 'abc', kicad: { state: 'clean', erc: 0, drc: 0, parity: 0, problems: [], job_id: null, finished_at: null }, items: [], package: { state: 'not_run', output: null, firmware: null, steps: [], blockers: [], job_id: null, finished_at: null }, handoff: '# Handoff' }, retry: () => {}, chosen: null, choose: () => {} }
    const html = renderToStaticMarkup(<Checks {...handlers} groups={[]} pkg={null} review={review} />)
    expect(html).toContain('data-copy="handoff"')
    expect(html).toContain('Copy handoff')
    expect(html).toContain('<span class="sr-only"> for this revision</span>')
    expect(html).toContain('aria-label="Checks view"')
    expect(html).toContain('<summary>Review handoff</summary>')
    expect(html).toContain('id="checks-handoff-text"')
  })
})
