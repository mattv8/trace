import { describe, expect, it } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CheckRows, coverageRows, LabDiagnostics } from './LabReview.tsx'
import type { LabCoverage } from './lab'

describe('lab review rendering', () => {
  it('renders diagnostics with their code, message and reference as text', () => {
    const html = renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics: [{ code: 'no_model', message: '<b>R1</b> has no model', ref: 'R1' }] }))
    expect(html).toContain('data-diagnostic-code="no_model"')
    expect(html).toContain('&lt;b&gt;R1&lt;/b&gt; has no model')
    expect(html).not.toContain('·')
    const withRef = renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics: [{ code: 'no_model', message: 'Model missing', ref: 'R1' }] }))
    expect(withRef).toContain('<span class="mono">R1</span>')
  })

  it('does not repeat a reference already in the message', () => {
    const html = renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics: [{ code: 'no_model', message: 'R1 has no model', ref: 'R1' }] }))
    expect(html).not.toContain('class="mono"')
  })

  it('omits diagnostics when there are none', () => {
    expect(renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics: [] }))).toBe('')
  })

  it('shows the first two in full and names the codes of the rest, this run first', () => {
    const diagnostics = ['UNVERIFIED', 'LIMITATION_CORRECTION', 'KNOWN_FAULT', 'MISSING_BINDING'].map(code => ({ code, message: `About ${code}` }))
    const codes = (html: string) => [...html.matchAll(/data-diagnostic-code="(\w+)"/g)].map(match => match[1])
    const html = renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics }))
    expect(codes(html)).toEqual(['KNOWN_FAULT', 'MISSING_BINDING'])
    expect(html).toContain('Show 2 more: LIMITATION_CORRECTION, UNVERIFIED')
    expect(codes(renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics, showsAll: true })))).toHaveLength(4)
    expect(renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics: diagnostics.slice(0, 2) }))).not.toContain('<button')
  })

  it('shortens long notes about a model, never what concerns this run', () => {
    const long = 'Refine and compare. '.repeat(20)
    const html = (code: string, showsAll = false) => renderToStaticMarkup(createElement(LabDiagnostics, { diagnostics: [{ code, message: long }], showsAll }))
    expect(html('LIMITATION_CORRECTION')).toContain('lab-diagnostic-short')
    expect(html('LIMITATION_CORRECTION')).toContain('Show in full')
    expect(html('KNOWN_FAULT')).not.toContain('lab-diagnostic-short')
    expect(html('LIMITATION_CORRECTION', true)).not.toContain('lab-diagnostic-short')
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

  it('says exploration only when a general run has no assertions', () => {
    const html = renderToStaticMarkup(createElement(CheckRows, { checks: [], general: true }))
    expect(html).toContain('Exploration only; nothing is verified.')
  })

  it('keeps garage empty checks silent', () => {
    expect(renderToStaticMarkup(createElement(CheckRows, { checks: [], general: false }))).toBe('')
  })

  it('suppresses the exploration message on an unavailable run', () => {
    expect(renderToStaticMarkup(createElement(CheckRows, { checks: [], general: true, empty: false }))).toBe('')
  })

  it('shows requirement and margin when the service sends them', () => {
    const html = renderToStaticMarkup(createElement(CheckRows, { checks: [{ name: 'rail', status: 'pass', detail: 'ok', requirement: 'REQ-1', margin: 0.2 }], general: true }))
    expect(html).toContain('REQ-1')
    expect(html).toContain('Margin 0.2.')
  })
})
