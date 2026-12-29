import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { Checks, summarizeRules } from './Checks'
import type { Finding } from './types'

const group = (code: string, severity: Finding['severity'], count = 1, message = code) => ({
  finding: { code, severity, message },
  count,
})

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
  it('preserves the findings, toolbar and notes hooks', () => {
    const html = renderToStaticMarkup(<Checks groups={[group('open_decision', 'warning', 2)]} notes={['A note']} submission={{ tone: 'warning', word: 'Needs sign-off' }} busy={false} running={false} onRun={() => {}} onPackage={() => {}} onSelect={() => {}} />)
    for (const id of ['checks-panel', 'checks-toolbar', 'checks-filters', 'checks-count', 'checks-package-status', 'checks-findings-panel', 'checks-rules', 'finding-table', 'finding-list']) {
      expect(html).toContain(`id="${id}"`)
    }
    expect(html).toContain('id="checks-title" class="page-title sr-only"')
    expect(html).toContain('<span class="badge" data-status="warning">Needs sign-off</span>')
    expect(html).toContain('tabindex="-1">Checks</h2>')
    expect(html).toContain('id="checks-master-detail"')
    expect(html).toContain('>Reports</th>')
    expect(html).toContain('Design and job findings for this revision. Identical findings share a row.')
    expect(html).toContain('class="finding" data-finding-code="open_decision" data-severity="warning"')
    expect(html).toContain('<details id="design-notes" class="details-panel">')
    expect(html).toContain('<summary>Board notes <span')
    expect(html).not.toContain('Design notes')
  })

  it('explains where the board notes were saved', () => {
    const html = renderToStaticMarkup(<Checks groups={[]} notes={['A note']} revision="53985e49847babcdef" busy={false} running={false} onRun={() => {}} onPackage={() => {}} onSelect={() => {}} />)
    expect(html).toContain('<p class="muted design-notes-intro">Facts about the board, saved with revision <span class="mono">53985e49847b</span>. They change only when the design changes.</p>')
    expect(html.indexOf('Facts about the board')).toBeLessThan(html.indexOf('<ul class="design-notes-list">'))
  })

  it('explains board notes without a revision', () => {
    const html = renderToStaticMarkup(<Checks groups={[]} notes={['A note']} busy={false} running={false} onRun={() => {}} onPackage={() => {}} onSelect={() => {}} />)
    expect(html).toContain('<p class="muted design-notes-intro">Facts about the board, saved with each revision. They change only when the design changes.</p>')
    expect(html).not.toContain('saved with revision')
  })

  it('omits the reports column when no findings repeat', () => {
    const html = renderToStaticMarkup(<Checks groups={[group('one', 'info')]} busy={false} running={false} onRun={() => {}} onPackage={() => {}} onSelect={() => {}} />)
    expect(html).not.toContain('>Reports</th>')
    expect(html).not.toContain('finding-reports')
  })

  it('keeps actions available without findings', () => {
    const html = renderToStaticMarkup(<Checks groups={[]} busy={false} running={false} onRun={() => {}} onPackage={() => {}} onSelect={() => {}} />)
    expect(html).toContain('id="checks-toolbar"')
    expect(html).toContain('Run checks')
  })
})
