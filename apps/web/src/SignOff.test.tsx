import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { SignOff } from './SignOff.tsx'
import type { SignOffProps } from './SignOff.tsx'
import type { CheckPoint, Project, RecordPoint } from './types'

const revision = '123456789abcde'
const project: Project = {
  name: 'Board', revision, history: [revision], findings: [], jobs: [],
  design: { name: 'Board', width: 10, height: 10, layers: 2, components: [], evidence: [
    { id: 'r1', text: 'Full record text.', status: 'open', source: 'datasheet' },
    { id: 'done', text: 'First sentence. More detail.', status: 'resolved', source: 'drawing' },
  ] },
}
const record: RecordPoint = { kind: 'record', record: 'r1', title: 'Power', risk: null, action: 'Measure', responsible: 'Owner', limit: null, findings: [], signable: false }
const error: CheckPoint = { kind: 'error', code: 'simulation', message: 'Failed case', names: ['hot'], ref: 'U3', count: 2, signable: true }
const view: SignOffProps['view'] = { state: 'needs-sign-off', summary: '', jobId: 'job', evidenceRevision: revision, steps: [], points: [record, error], blockers: [], submissionFiles: [], reviewFiles: [], simulation: { passed: 1, cases: 2 } }
const props: SignOffProps = { project, view, canSign: true, onSign: vi.fn(), onSelectRef: vi.fn() }
const render = (overrides: Partial<SignOffProps> = {}) => renderToStaticMarkup(<SignOff {...props} {...overrides} />)

describe('SignOff', () => {
  it('distinguishes the rule identifier from the check code', () => {
    const html = render({ view: { ...view, points: [{ ...error, code: 'routed_path', rule_id: 'path-a' }] } })
    expect(html).toContain('<span class="mono">routed_path</span><span class="mono muted">path-a</span>')
  })
  it('renders risks, grouped points, settled records and the owner form without nested disclosures', () => {
    const html = render()
    expect(html).toContain('id="package-signoff-writeup"')
    expect(html).toContain('No risk written yet.')
    expect(html).toContain('<span class="mono">r1</span><span class="muted">Power</span>')
    expect(html).toMatch(/class="signoff-row-heading"><div class="signoff-row-title">[\s\S]*?<\/div><button[^>]*aria-label="Details for Power"/)
    expect(html).toMatch(/data-signoff-settled="done"><div class="signoff-row-heading"><div class="signoff-row-title">[\s\S]*?<\/div><button[^>]*aria-label="Details for done"/)
    expect(html).not.toContain('Copy prompt for your agent<span class="sr-only"> prompt for your agent')
    expect(html).toContain('data-signoff-kind="error"')
    expect(html).toContain('aria-label="Details for Power"')
    expect(html).toContain('aria-label="Details for Failed case"')
    expect(html.indexOf('Show U3 on PCB')).toBeLessThan(html.indexOf('aria-label="Details for Failed case"'))
    expect(html).toMatch(/id="package-signoff-prompt"[^>]*aria-hidden="true"/)
    expect(html).toContain('Failed case')
    expect(html).toContain('× 2')
    expect(html).toContain('Show U3 on PCB')
    expect(html).toContain('1 of 2 cases pass.')
    expect(html).toContain('data-signoff-settled="done"')
    expect(html).toContain('id="package-signoff-form"')
    expect(html).toContain('maxLength="500"')
    expect(html).not.toContain('<details')
  })

  it('shows the owner restriction and withholds stale record text and PCB links', () => {
    const html = render({ canSign: false, ownerName: 'Matt', view: { ...view, state: 'stale', evidenceRevision: 'old' } })
    expect(html).not.toContain('Full record text.')
    expect(html).not.toContain('Show U3 on PCB')
    expect(html).not.toContain('data-signoff-settled=')
    const restricted = render({ canSign: false, ownerName: 'Matt' })
    expect(restricted).toContain('Only the project owner, Matt, can sign off.')
    expect(restricted.indexOf('id="package-signoff-who"')).toBeLessThan(restricted.indexOf('id="package-signoff-list"'))
    expect(restricted).not.toContain('id="package-signoff-form"')
  })

  it('shows signed record and first-board points while folding the rest', () => {
    const board: RecordPoint = { ...record, kind: 'built_board', record: 'board', risk: 'May overheat', limit: 'No contact closes.', signable: true }
    const html = render({ view: { ...view, state: 'signed-off', points: [board, error], signOff: { name: 'Matt', at: '2026-12-28', note: 'Proceed' } } })
    expect(html).toContain('id="package-signoff-record"')
    expect(html).toContain('Proceed')
    expect(html).toContain('<time dateTime="2026-12-28">')
    expect(html).toContain('123456789abc')
    expect(html).not.toContain('123456789abcde')
    expect(html).toContain('id="package-signoff-first-board"')
    expect(html).toContain('May overheat')
    expect(html).toContain('Limit: No contact closes.')
    expect(html).not.toContain('<dt>Limit</dt>')
    expect(html).not.toContain('Failed case')
    expect(html).toContain('Show the list you signed (2)')
  })

  it('does not show a zero badge for a simulation summary without points', () => {
    const html = render({ view: { ...view, points: [], simulation: { passed: 2, cases: 2 } } })
    expect(html).toContain('2 of 2 cases pass.')
    expect(html).not.toContain('data-variant="count">0</span>')
  })

  it('shows a withdrawn sign-off as invalid with the entire list and no first-board banner', () => {
    const board: RecordPoint = { ...record, kind: 'built_board', risk: 'May overheat', signable: true }
    const html = render({ view: { ...view, state: 'stale', points: [board, error], signOff: { name: null, at: '2026-12-28', note: '' } } })
    expect(html).toContain('This sign-off no longer counts. Run again, then sign off again.')
    expect(html).toContain('Failed case')
    expect(html).toContain('May overheat')
    expect(html).not.toContain('id="package-signoff-first-board"')
    expect(html).not.toContain('Show the list you signed')
    expect(html).not.toContain('A design change or a new run ends this sign-off.')
  })

  it('omits a details control when a record has nothing to expand', () => {
    const bare = { ...record, action: null, responsible: null }
    const html = render({ project: { ...project, design: { ...project.design, evidence: [] } }, view: { ...view, points: [bare] } })
    expect(html).not.toContain('aria-label="Details for Power"')
  })

  it('shows broken checks before the missing-risk banner', () => {
    const broken: CheckPoint = { ...error, kind: 'broken', signable: false }
    const html = render({ view: { ...view, state: 'blocked', points: [broken, record] } })
    expect(html.indexOf('A check could not run')).toBeLessThan(html.indexOf('id="package-signoff-writeup"'))
    expect(html).not.toContain('id="package-signoff-form"')
  })
})
