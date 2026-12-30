import { describe, expect, it } from 'vitest'
import type { ReactElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { correctionParts, EMPTY_NOTES, LabCircuitRunDetails, sameInspectorData, type LabCircuitInspectorData } from './LabCircuitRunDetails'
import type { LabReport } from './lab'

const report = {
  revision: 'a'.repeat(40), status: 'simulated', engine: 'ngspice', version: '42', settings: {}, axis: 's', x: [], traces: [], checks: [], limitations: [], events: [],
  purpose: 'diagnostic', diagnostic_suite_digest: '123456789abcdef', waveform_sha256: 'f'.repeat(64),
  coverage: { port_only: { total: 2, boundary: 1, unresolved: 1, on_probed_rails: 1, items: [] } },
} as unknown as LabReport
const base: LabCircuitInspectorData = { report, models: [{ label: 'pin map only', count: 2, missing: false }, { label: 'not modeled', count: 1, missing: true }], notes: EMPTY_NOTES, limitations: ['A limitation'], comparison: 'Comparison' }
const render = (data: LabCircuitInspectorData) => renderToStaticMarkup(<LabCircuitRunDetails {...data} />)

describe('circuit run details', () => {
  it('separates correction references from their messages', () => {
    expect(correctionParts({ code: 'LIMITATION_CORRECTION', message: 'U1: corrected', ref: 'U1' })).toEqual({ part: 'U1', text: 'corrected' })
    expect(correctionParts({ code: 'LIMITATION_CORRECTION', message: 'corrected' })).toEqual({ part: undefined, text: 'corrected' })
  })

  it('renders facts, notes, and folded limitations', () => {
    const html = render({ ...base, notes: {
      corrections: [{ code: 'LIMITATION_CORRECTION', message: 'U1: corrected', ref: 'U1' }],
      unverified: [{ code: 'UNVERIFIED', message: 'Unverified model' }],
      parameterNotes: [{ code: 'PARAMETER_RANGE', message: 'Full message', ref: 'U1', parameter: 'voltage', basis: 'no_comparable_fact' }],
      run: [],
    } })
    for (const text of ['Engine', 'ngspice 42', 'Revision', 'Suite', '123456789abc', 'Waveform', `title="${'f'.repeat(64)}"`, '2 port-only', '1 not modeled', 'id="lab-model-corrections"', 'Unverified model', 'id="lab-comparison"', 'No comparable fact (1)', 'data-diagnostic-code="PARAMETER_RANGE"', 'data-diagnostic-ref="U1"', 'data-parameter="voltage"', 'data-range-basis="no_comparable_fact"', 'Full message', '<details id="lab-limitations"']) expect(html).toContain(text)
    expect(html).not.toContain('pin map only')
    expect(html).not.toContain('aria-label="Run details"')
  })

  it('handles unavailable, pending and pre-run states', () => {
    expect(render({ ...base, report: { ...report, status: 'unavailable' } })).not.toContain('id="lab-limitations"')
    expect(render({ ...base, report: undefined, pending: true })).toContain('Loading run details…')
    const html = render({ ...base, report: undefined, notes: { ...EMPTY_NOTES, parameterNotes: [{ code: 'PARAMETER_RANGE', message: 'A note', basis: 'assumption' }] } })
    expect(html).toContain('A note')
    expect(html).not.toContain('Engine')
    expect(html).not.toContain('class="kv"')
  })

  it('renders provenance pins, shared pads and controls without empty identifiers', () => {
    const device = { model: 'efuse', version: '1', digest: 'abc', mpn: null, footprint: '', source: 'packaged', verified: false, pins: { in: '3', out: '5' }, shared_pads: { in: ['4'] }, control_pins: { en: { pad: '1', net: 'EN', external_parts: [], note: 'Enabled externally' } } }
    const html = render({ ...base, report: { ...report, device_provenance: { U1: device } } })
    for (const text of ['id="lab-device-provenance"', 'data-device-provenance="U1"', 'data-device-pins="U1"', 'data-device-pin="in"', '3, 4', 'data-device-controls="U1"', 'data-device-control="en"', 'Enabled externally']) expect(html).toContain(text)
    expect(html).not.toContain('<dt>MPN</dt>')
    expect(html).not.toContain('<dt>Footprint</dt>')
  })

  it('compares data without requiring stable array identities', () => {
    expect(sameInspectorData(null, null)).toBe(true)
    expect(sameInspectorData(base, null)).toBe(false)
    expect(sameInspectorData(base, { ...base, models: base.models.map(model => ({ ...model })), limitations: [...base.limitations], notes: { ...EMPTY_NOTES, run: [] } })).toBe(true)
    expect(sameInspectorData(base, { ...base, pending: true })).toBe(false)
    expect(sameInspectorData(base, { ...base, limitations: ['Other'] })).toBe(false)
    expect(sameInspectorData(base, { ...base, models: [{ ...base.models[0], count: 3 }, base.models[1]] })).toBe(false)
    expect(sameInspectorData(base, { ...base, notes: { ...EMPTY_NOTES, run: [{ code: 'OTHER', message: 'Changed' }] } })).toBe(false)
    expect(sameInspectorData(base, { ...base, onTouch: () => {} })).toBe(false)
  })

  it('forwards pointer and keyboard capture to the touch callback', () => {
    const onTouch = () => {}
    const element = LabCircuitRunDetails({ ...base, onTouch }) as ReactElement<{ onKeyDownCapture?: () => void; onPointerDownCapture?: () => void }>
    expect(element.props.onKeyDownCapture).toBe(onTouch)
    expect(element.props.onPointerDownCapture).toBe(onTouch)
  })
})
