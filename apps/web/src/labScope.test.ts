import { describe, expect, it } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabScope } from './LabScope.tsx'
import type { LabReport } from './lab'
import { groupTraces, initialTraceNames, nearestIndex, tracePoints } from './labScope'

describe('scope data', () => {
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

  it('selects useful garage signals when there are many traces', () => {
    const traces = ['aux 1', 'aux 2', 'aux 3', 'aux 4', 'aux 5', 'aux 6', 'aux 7', 'aux 8',
      '3V3', 'DOOR GPIO', 'DOOR contact'].map(name => ({ name, unit: 'V', values: [0] }))
    const selected = initialTraceNames(traces)
    expect(selected.length).toBeLessThan(traces.length)
    expect(selected).toEqual(expect.arrayContaining(['3V3', 'DOOR GPIO', 'DOOR contact']))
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
