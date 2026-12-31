import { describe, expect, it } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabScope } from './LabScope.tsx'
import type { LabReport } from './lab'
import { formatSi, groupTraces, initialTraceNames, isOperatingPointTable, nearestIndex, operatingPointTraceCount, tracePoints } from './labScope'

describe('scope data', () => {
  it('identifies only finite single-point general reports as operating-point tables', () => {
    expect(isOperatingPointTable({ x: [0] }, true)).toBe(true)
    expect(isOperatingPointTable({ x: [0] }, false)).toBe(false)
    for (const x of [[], [NaN], [Infinity], [0, 1]]) {
      expect(isOperatingPointTable({ x }, true)).toBe(false)
    }
  })

  it('counts valid operating-point traces across units', () => {
    expect(operatingPointTraceCount({ x: [0], traces: [
      { name: 'rail', unit: 'V', values: [3] },
      { name: 'current', unit: 'A', values: [1] },
      { name: 'short', unit: 'V', values: [] },
      { name: 'invalid', unit: 'A', values: [NaN] },
    ] })).toBe(2)
  })

  it('omits malformed traces and groups valid traces by unit', () => {
    const result = groupTraces([0, 1], [
      { name: 'rail', unit: 'V', values: [0, 3] },
      { name: 'short', unit: 'A', values: [1] },
      { name: 'bad', unit: 'V', values: [0, Infinity] },
      { name: 'current', unit: 'A', values: [1, 2] },
    ])
    expect(result.groups.map(group => [group.unit, group.traces.map(trace => trace.name)])).toEqual([
      ['V', ['rail']], ['A', ['current']],
    ])
    expect(result.omitted.map(item => item.name)).toEqual(['short', 'bad'])
  })

  it('finds the nearest sample even on a nonuniform axis', () => {
    expect(nearestIndex([0, 1, 10], 7)).toBe(2)
    expect(nearestIndex([], 7)).toBe(0)
  })

  it('scales flat signals without invalid coordinates', () => {
    expect(tracePoints([0, 1], [3, 3], [0, 1], [3, 3])).not.toMatch(/NaN|Infinity/)
  })

  it('ranks 3V3, GPIO and contact signals first when there are many traces', () => {
    const traces = ['aux 1', 'aux 2', 'aux 3', 'aux 4', 'aux 5', 'aux 6', 'aux 7', 'aux 8',
      '3V3', 'DOOR GPIO', 'DOOR contact'].map(name => ({ name, unit: 'V', values: [0] }))
    const selected = initialTraceNames(traces)
    expect(selected.length).toBeLessThan(traces.length)
    expect(selected).toEqual(expect.arrayContaining(['3V3', 'DOOR GPIO', 'DOOR contact']))
  })

  it('shows the featured traces that exist, in the report order', () => {
    const traces = ['3V3', 'DOOR GPIO', 'aux 1'].map(name => ({ name, unit: 'V', values: [0] }))
    expect(initialTraceNames(traces, ['DOOR GPIO', 'missing', '3V3'])).toEqual(['DOOR GPIO', '3V3'])
  })
})

it('binds waveform, readout and events while omitting invalid traces', () => {
  const report: LabReport = {
    revision: 'abc', settings: {}, status: 'partial', engine: 'test', axis: 'ms',
    x: [0, 5], traces: [
      { name: 'rail', unit: 'V', values: [0, 3.3] },
      { name: 'broken', unit: 'V', values: [1] },
    ],
    checks: [], limitations: [], events: [{ time_ms: 5, message: 'Relay closes' }],
  }
  const html = renderToStaticMarkup(createElement(LabScope, { report }))
  expect(html).toContain('data-lab-trace="rail"')
  expect(html).not.toContain('data-lab-trace="broken"')
  expect(html).toContain('sample count differs from axis')
  expect(html).toContain('data-event-time="5"')
  expect(html).toContain('Relay closes')
  expect(html).toContain('Scope, 1 traces, cursor at 0 ms')
})

describe('general scope helpers', () => {
  it('formats SI values with prefixes and a non-breaking space', () => {
    expect(formatSi(1e-7, 's')).toBe('100\u00a0ns')
    expect(formatSi(12500, 'Hz')).toBe('12.5\u00a0kHz')
    expect(formatSi(0, 's')).toBe('0\u00a0s')
    expect(formatSi(2.5e-6, 's')).toBe('2.5\u00a0µs')
    expect(formatSi(3.3, 'V')).toBe('3.3\u00a0V')
    expect(formatSi(0.25, 'W')).toBe('250\u00a0mW')
  })

  it('shows a single-sample operating point as a table', () => {
    const report: LabReport = {
      revision: 'abc', settings: { bench: 'door', corner: 'nominal' }, status: 'simulated', engine: 'ngspice', axis: 'V',
      x: [0], traces: [{ name: 'rail', unit: 'V', values: [3.3] }],
      checks: [], limitations: [], events: [],
    }
    const html = renderToStaticMarkup(createElement(LabScope, { report, general: true }))
    expect(html).toContain('id="lab-op-values"')
    expect(html).toContain('3.3\u00a0V')
    expect(html).not.toContain('id="lab-waveforms"')
  })

  it('shows the first eight general traces in probe order', () => {
    const traces = Array.from({ length: 10 }, (_, index) => ({ name: `p${index}`, unit: 'V', values: [0] }))
    expect(initialTraceNames(traces, undefined, true)).toEqual(traces.slice(0, 8).map(trace => trace.name))
  })

  it('renders SI scope ticks and maps events from seconds axis', () => {
    const report: LabReport = {
      revision: 'abc', settings: { bench: 'door', corner: 'nominal' }, status: 'simulated', engine: 'ngspice', axis: 's',
      x: [0, 1e-6], traces: [{ name: 'rail', unit: 'V', values: [0, 3.3] }],
      checks: [], limitations: [], events: [{ time_ms: 0.5, message: 'Edge' }],
    }
    const html = renderToStaticMarkup(createElement(LabScope, { report, general: true }))
    expect(html).toContain('1\u00a0µs')
    expect(html).toContain('data-event-time="0.5"')
    expect(html).not.toContain('disabled=""')
  })
})
