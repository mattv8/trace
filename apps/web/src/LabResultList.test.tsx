import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabResultList } from './LabResultList'
import type { LabResultSummary } from './lab'

const row = (id: string, revision: string, source: LabResultSummary['source']): LabResultSummary => ({
  id, revision, source, created: '2026-01-01T00:00:00Z', status: 'simulated', engine: 'engine', axis: 's',
  settings: { scenario: id }, checks: { pass: 1, fail: 0, unknown: 0 }, check_status: {}, traces: [], points: 0, waveform_sha256: null,
})
const props = { results: [] as LabResultSummary[], revision: 'current', selected: '', fresh: new Set<string>(), loading: false, error: '', unsupported: false, hasRuns: false, onSelect: (_id: string) => {}, onRetry: () => {} }
const render = (overrides: Partial<typeof props> = {}) => renderToStaticMarkup(<LabResultList {...props} {...overrides} />)

describe('LabResultList', () => {
  it('shows the appropriate loading, error, empty and unsupported states', () => {
    expect(render({ loading: true })).toContain('Loading circuit results…')
    expect(render({ error: 'failed' })).toContain('role="alert"')
    expect(render({ error: 'failed' })).toContain('Retry')
    expect(render()).toContain('No simulations yet. Run one here, or ask an agent.')
    expect(render({ hasRuns: true })).toContain('No results yet.')
    expect(render({ hasRuns: true })).not.toContain('No simulations yet')
    expect(render({ unsupported: true })).toBe('')
    expect(render({ unsupported: true, loading: true })).toContain('Loading circuit results…')
    expect(render({ unsupported: true, error: 'failed' })).toContain('Retry')
    expect(render({ unsupported: true, results: [row('old', 'old', 'page')] })).toContain('Older revisions (1)')
  })
  it('shows rows, source words, badges, selected and fresh state', () => {
    const html = render({ results: [row('a', 'current', 'page'), row('b', 'current', 'agent'), row('c', 'current', 'cli')], selected: 'a', fresh: new Set(['b']) })
    expect(html).toContain('aria-current="true"')
    expect(html).toContain('data-status="info" data-variant="tag">New')
    expect(html).toContain('data-variant="count">3')
    expect(html).toContain('Simulated')
    expect(html).toContain('1 pass')
    expect(html).toContain('From the page')
    expect(html).toContain('From an agent')
    expect(html).toContain('From the command line')
  })
  it('groups old revisions and opens them for an older selection', () => {
    const results = [row('old', '1234567890123456', 'page')]
    expect(render({ results })).toContain('Older revisions (1)')
    expect(render({ results })).toContain('<span class="mono muted">123456789012</span>')
    expect(render({ results })).not.toMatch(/id="lab-older-results" open/)
    expect(render({ results, selected: 'old' })).toMatch(/id="lab-older-results" open/)
  })
})
