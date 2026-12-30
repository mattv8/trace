import { describe, expect, it } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { coverageRows, LabDiagnostics, splitDiagnostics } from './LabReview.tsx'
import { probeMetadata } from './LabCircuitPart.tsx'
import type { LabCoverage, LabInfo } from './lab'

describe('lab review rendering', () => {
  it('folds only general model corrections and unverified notes', () => {
    const diagnostics = ['LIMITATION_CORRECTION', 'UNVERIFIED', 'KNOWN_FAULT', 'FUTURE_CODE'].map(code => ({ code, message: code }))
    expect(splitDiagnostics(diagnostics)).toEqual({
      corrections: [diagnostics[0]], unverified: [diagnostics[1]], parameterNotes: [], run: [diagnostics[2], diagnostics[3]],
    })
  })
  it('separates neutral parameter notes from actionable and unknown diagnostics', () => {
    const bases = ['at_published_bound', 'typical_only', 'assumption', 'independent_characterization', 'no_comparable_fact'] as const
    const neutral = bases.map(basis => ({ code: 'PARAMETER_RANGE', message: basis, basis }))
    const run = [
      { code: 'PARAMETER_RANGE', message: 'outside', basis: 'outside_published' as const },
      { code: 'PARAMETER_RANGE', message: 'missing' },
      { code: 'PARAMETER_RANGE', message: 'unknown', basis: 'future_basis' as never },
      { code: 'FUTURE_CODE', message: 'future', basis: 'assumption' as const },
    ]
    expect(splitDiagnostics([...neutral, ...run])).toEqual({ corrections: [], unverified: [], parameterNotes: neutral, run })
  })
  it('renders diagnostics with their code, message and reference as text', () => {
    const html = renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics: [{ code: 'no_model', message: '<b>R1</b> has no model', ref: 'R1' }] }))
    expect(html).toContain('data-diagnostic-code="no_model"')
    expect(html).toContain('&lt;b&gt;R1&lt;/b&gt; has no model')
    expect(html).not.toContain('·')
    const withRef = renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics: [{ code: 'no_model', message: 'Model missing', ref: 'R1' }] }))
    expect(withRef).toContain('<span class="mono">R1</span>')
  })

  it('falls back to the code and a warning for a range basis it does not know', () => {
    const html = renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics: [{ code: 'PARAMETER_RANGE', message: 'Future note', ref: 'R1', basis: 'future_basis' as never }] }))
    expect(html).toContain('<span class="badge" data-status="warning">PARAMETER_RANGE</span>')
    expect(html).toContain('data-range-basis="future_basis"')
    expect(html).toContain('Future note')
  })

  it('does not repeat a reference already in the message', () => {
    const html = renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics: [{ code: 'no_model', message: 'R1 has no model', ref: 'R1' }] }))
    expect(html).not.toContain('class="mono"')
  })

  it('omits diagnostics when there are none', () => {
    expect(renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics: [] }))).toBe('')
  })

  it('shows every diagnostic in full without a fold', () => {
    const diagnostics = ['UNVERIFIED', 'LIMITATION_CORRECTION', 'KNOWN_FAULT', 'MISSING_BINDING'].map(code => ({ code, message: `About ${code}` }))
    const codes = (html: string) => [...html.matchAll(/data-diagnostic-code="(\w+)"/g)].map(match => match[1])
    const html = renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics }))
    expect(codes(html)).toEqual(['UNVERIFIED', 'LIMITATION_CORRECTION', 'KNOWN_FAULT', 'MISSING_BINDING'])
    expect(html).not.toContain('<button')
  })

  it('keeps a long note whole, whatever its code', () => {
    const long = 'Refine and compare. '.repeat(20).trim()
    for (const code of ['LIMITATION_CORRECTION', 'KNOWN_FAULT']) {
      const html = renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics: [{ code, message: long }] }))
      expect(html).toContain(long)
      expect(html).not.toContain('<button')
    }
  })

  it('pairs resolved with total and lists unresolved refs as counts', () => {
    const coverage: LabCoverage = { resolved: 2, total: 3, terminals: { covered: 2, total: 3 }, missing: ['R9', 'C2'], unverified: [], unlocked: ['U1'], requirements: { covered: 1, total: 2 }, ready: true, label: 'Door' }
    const rows = coverageRows(coverage)
    expect(rows.map(row => [row.label, row.value, row.warning])).toEqual([
      ['Resolved', '2 of 3', true],
      ['Terminals', '2 of 3', true],
      ['Missing', '2 (R9, C2)', true],
      ['Unverified', '0', false],
      ['Unlocked', '1 (U1)', true],
      ['Requirements with assertions', '1 of 2', true],
      ['Ready', 'Yes', false],
      ['Label', 'Door', false],
    ])
  })

  it('shows the pair text in the coverage list', () => {
    expect(coverageRows({ pins: { covered: 2, total: 3 } })[0].value).toBe('2 of 3')
  })

  it('formats port coverage and retains its diagnostic', () => {
    const port_only = { total: 2, boundary: 1, unresolved: 1, on_probed_rails: 1, items: [] }
    expect(coverageRows({ port_only })[0]).toMatchObject({ label: 'Port-only bindings', value: '2 (1 on probed rails)', warning: true })
    expect(splitDiagnostics([{ code: 'PORT_ONLY_PROBED', message: 'Pin map only' }]).run).toHaveLength(1)
  })

  it('applies state_codes only to the aggregate state observable', () => {
    const info = {
      models: [{ ref: 'U1', model: 'protected_path', fidelity: 'behavioral', state_codes: { 0: 'off', 1: 'slewing', 5: 'fault_latched' } }],
      benches: [{
        id: 'b1',
        probes: [
          { id: 'st', kind: 'device_state', ref: 'U1', observable: 'state' },
          { id: 'latched', kind: 'device_state', ref: 'U1', observable: 'fault_latched' },
        ],
      }],
    } as unknown as LabInfo
    const meta = probeMetadata(info, 'b1')
    expect(meta.st?.stateLabels).toEqual({ 0: 'Off', 1: 'Slewing', 5: 'Fault latched' })
    expect(meta.latched).toBeUndefined()
  })
})
