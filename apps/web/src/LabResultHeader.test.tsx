import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabResultHeader, checkBadges, correctionWords, failureNames, tallyRow, type LabResultHeaderProps, type ResultLine } from './LabResultHeader'
import { EMPTY_NOTES } from './LabCircuitRunDetails'
import { splitDiagnostics } from './LabReview'
import type { LabDiagnostic, LabReport, LabResultSummary } from './lab'

const report = { revision: 'a'.repeat(40), status: 'simulated', engine: 'ngspice', version: '42', settings: {}, axis: 's', x: [], traces: [], checks: [], limitations: [], events: [] } as unknown as LabReport
const line: ResultLine = { title: 'Example run', status: { label: 'Simulated', tone: 'pass' }, exploratory: false, checks: { pass: 2, fail: 0, unknown: 0, failed: [] }, unmodeled: 0, source: 'From an agent', age: '2 h ago' }
const base: LabResultHeaderProps = { notes: EMPTY_NOTES, limitations: [], differences: [] }
const render = (props: Partial<LabResultHeaderProps> = {}) => renderToStaticMarkup(<LabResultHeader {...base} {...props} />)

describe('result summary', () => {
  it('formats check counts and failed names', () => {
    expect(tallyRow({ checks: { pass: 1, fail: 1, unknown: 0 }, check_status: { a: 'fail' } } as unknown as LabResultSummary).failed).toEqual(['a'])
    expect(failureNames(['a', 'b', 'c'])).toBe('a, b and 1 more')
    expect(checkBadges({ pass: 2, fail: 1, unknown: 1, failed: ['a'] })).toEqual([{ word: '1 fail: a', tone: 'fail' }, { word: '1 not verified', tone: 'warning' }, { word: '2 pass', tone: 'pass' }])
    expect(correctionWords(1)).toBe('1 model correction')
    expect(correctionWords(2)).toBe('2 model corrections')
  })

  it('keeps stress and port warnings in the summary', () => {
    const port_only = { total: 2, boundary: 1, unresolved: 1, on_probed_rails: 1, items: [] }
    const html = render({ line: { ...line, stress: { exceeded: 2, unverified: 1 } }, report: { ...report, coverage: { port_only } } })
    expect(html).toContain('2 stress limits exceeded')
    expect(html).not.toContain('stress limit not verified')
    expect(html).toContain('1 port without behavior')
  })

  it('keeps counts outside the live region on a plain details button', () => {
    const notes = { ...EMPTY_NOTES, corrections: [{ code: 'LIMITATION_CORRECTION', message: 'Corrected' }], parameterNotes: [{ code: 'PARAMETER_RANGE', message: 'A note', basis: 'assumption' as const }] }
    const html = render({ line, report, notes })
    const live = html.slice(html.indexOf('id="lab-run-summary"'), html.indexOf('</div>', html.indexOf('id="lab-run-summary"')))
    expect(live).toContain('2 pass')
    expect(live).not.toContain('model correction')
    expect(html).toContain('1 model correction')
    expect(html).toContain('1 parameter note')
    expect(html).not.toContain('aria-expanded')
    expect(html).not.toContain('aria-controls')
    expect(html).not.toContain('id="lab-run-details"')
  })

  it('keeps pre-run design notes visible and mounts the empty live region', () => {
    const html = render({ notes: { ...EMPTY_NOTES, parameterNotes: [{ code: 'PARAMETER_RANGE', message: 'A note', basis: 'assumption' }] } })
    expect(html).not.toMatch(/id="lab-result-header"[^>]* hidden/)
    expect(html).toContain('id="lab-run-details-toggle"')
    expect(render()).toMatch(/id="lab-result-header"[^>]* hidden=""/)
    expect(render()).toMatch(/id="lab-run-summary"[^>]* aria-live="polite"><\/div>/)
  })

  it('shows warnings and unknown diagnostics without neutral notes', () => {
    const diagnostics: LabDiagnostic[] = [
      { code: 'PARAMETER_RANGE', message: 'Outside', basis: 'outside_published' },
      { code: 'PARAMETER_RANGE', message: 'Missing' },
      { code: 'PARAMETER_RANGE', message: 'Unknown basis', basis: 'future' as never },
      { code: 'FUTURE_CODE', message: 'Unknown code' },
      { code: 'PARAMETER_RANGE', message: 'Neutral', basis: 'typical_only' },
    ]
    const html = render({ line, report, notes: splitDiagnostics(diagnostics) })
    for (const text of ['Outside', 'Missing', 'Unknown basis', 'Unknown code']) expect(html).toContain(text)
    expect(html).not.toContain('>Neutral<')
    expect(html).toContain('id="lab-diagnostics"')
  })

  it('shows limitations inline only when unavailable', () => {
    expect(render({ report: { ...report, status: 'unavailable' }, limitations: ['Limit'] })).toContain('id="lab-limitations-list"')
    expect(render({ report, limitations: ['Limit'] })).not.toContain('id="lab-limitations"')
  })

  it('keeps fault warnings before compact notices and diagnostics', () => {
    const html = render({ line: { ...line, benchPurpose: 'diagnostic' }, report, faultCase: 'A7', differences: ['duration 2 → 3'], notes: { ...EMPTY_NOTES, run: [{ code: 'KNOWN_FAULT', message: 'Fault applied' }] } })
    expect(html).toContain('class="lab-notice" data-lab-purpose-notice="diagnostic"')
    expect(html).toContain('data-lab-purpose-notice="diagnostic">Companion diagnostic suite. Does not gate manufacturing sign-off.</p>')
    expect(html).toContain('<p class="lab-notice">Server adjusted: duration 2 → 3</p>')
    expect(html).toContain('id="lab-fault-replay" class="banner" data-tone="warning"')
    expect(html.indexOf('id="lab-fault-replay"')).toBeLessThan(html.indexOf('Server adjusted'))
    expect(html.indexOf('Server adjusted')).toBeLessThan(html.indexOf('id="lab-diagnostics"'))
  })
})
