import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { createRoot } from 'react-dom/client'
import { LabResultList } from './LabResultList'
import { formatRevisionDate, type RevisionMeta } from './RevisionSelect'
import type { LabResultSummary } from './lab'
import { createTestPage, installTestPage } from './reactTestPage'

afterEach(() => vi.unstubAllGlobals())

const row = (id: string, revision: string, source: LabResultSummary['source']): LabResultSummary => ({
  id, revision, source, created: '2026-01-01T00:00:00Z', status: 'simulated', engine: 'engine', axis: 's',
  settings: { scenario: id }, checks: { pass: 1, fail: 0, unknown: 0 }, check_status: {}, traces: [], points: 0, waveform_sha256: null,
})
const props: {
  revisionMeta: RevisionMeta
  results: LabResultSummary[]
  revision: string
  selected: string
  fresh: Set<string>
  loading: boolean
  error: string
  unsupported: boolean
  hasRuns: boolean
  showsFields: boolean
  onSelect: (id: string) => void
  onRetry: () => void
} = { revisionMeta: { history: ['current', '1234567890123456'], revision_created_at: { '1234567890123456': null } }, results: [] as LabResultSummary[], revision: 'current', selected: '', fresh: new Set<string>(), loading: false, error: '', unsupported: false, hasRuns: false, showsFields: false, onSelect: (_id: string) => {}, onRetry: () => {} }
const render = (overrides: Partial<typeof props> = {}) => renderToStaticMarkup(<LabResultList {...props} {...overrides} />)

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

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
  it('names expired and replaced fields in the rows', () => {
    expect(render({ results: [{ ...row('a', 'current', 'page'), fields: 'evicted', fields_code: 'EVICTED' }], showsFields: true })).toContain('>Fields expired<')
    expect(render({ results: [{ ...row('a', 'current', 'page'), fields: 'none', fields_code: 'REPLACED' }], showsFields: true })).toContain('>Fields replaced<')
  })
  it('shows rows, source words, badges, selected and fresh state', () => {
    const html = render({ results: [row('a', 'current', 'page'), row('b', 'current', 'agent'), row('c', 'current', 'cli')], selected: 'a', fresh: new Set(['b']) })
    expect(html).toContain('id="lab-current-results" class="record-list lab-result-cards"')
    expect(html).toContain('class="record lab-result-row"')
    expect(html).toContain('class="lab-result-source"')
    expect(html).toContain('aria-current="true"')
    expect(html).toContain('data-status="info" data-variant="tag">New')
    expect(html).toContain('data-variant="count">3')
    expect(html).not.toContain('Simulated')
    expect(html).toContain('1 pass')
    expect(html).toContain('>Page<')
    expect(html).toContain('>Agent<')
    expect(html).toContain('>Command line<')
  })
  it('puts the badges and the source on a second line after the title', () => {
    const html = render({ results: [row('a', 'current', 'agent')] })
    expect(html.indexOf('>a<')).toBeLessThan(html.indexOf('class="lab-result-meta"'))
    expect(html.indexOf('class="lab-result-meta"')).toBeLessThan(html.indexOf('>Agent<'))
  })
  it('groups old revisions and opens them for an older selection', () => {
    const results = [row('old', '1234567890123456', 'page')]
    expect(render({ results })).toContain('Older revisions (1)')
    expect(render({ results })).toContain('class="record-list lab-result-cards"')
    expect(render({ results })).not.toContain('id="lab-current-results"')
    expect(render({ results })).toContain('<span class="mono">Rev. 1</span> (Creation time unavailable)')
    expect(render({ results })).not.toContain('123456789012')
    expect(render({ results })).not.toMatch(/id="lab-older-results" open/)
    expect(render({ results, selected: 'old' })).toMatch(/id="lab-older-results" open/)
  })
  it('shows the creation date on older revision rows', () => {
    const revision = '1234567890123456'
    const created = '2025-06-01T12:34:00Z'
    const html = render({ results: [row('old', revision, 'page')], revisionMeta: { history: ['current', revision], revision_created_at: { [revision]: created } } })
    expect(html).toContain(`<span class="mono">Rev. 1</span> (${formatRevisionDate(created)})`)
    expect(html).not.toContain(revision.slice(0, 12))
  })
  it('gives every row its own hint handlers and leaves the markup as it is', async () => {
    const results = [row('a', 'current', 'page'), row('old', 'old', 'cli')]
    const handlersOf = new Map(results.map(({ id }) => [id, { onPointerEnter: vi.fn(), onPointerLeave: vi.fn(), onPointerCancel: vi.fn(), onFocus: vi.fn(), onBlur: vi.fn() }]))
    const list = <LabResultList {...props} results={results} rowHintProps={({ id }) => handlersOf.get(id)} />
    expect(renderToStaticMarkup(list)).toBe(render({ results }))
    const { globals, place, someTasks } = createTestPage()
    installTestPage({ globals })
    const root = createRoot(place as unknown as Element)
    root.render(list)
    await someTasks()
    for (const [id, handlers] of handlersOf) {
      const button = place.all().find(node => node.handlers?.['data-lab-result'] as unknown === id)
      expect(button?.handlers).toMatchObject(handlers)
    }
    root.unmount()
    await someTasks()
  })
})
