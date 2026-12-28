import { describe, expect, it, vi } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createFieldClock } from './fieldClock'
import { testView } from './fieldTestView'
import type { LabReport } from './lab'
import { LabScope } from './LabScope.tsx'
import { clockInUnit, isFieldOf, scopeRecord } from './LabScopeField'
import { channelOf, initialSetup, shownSignals } from './labChannels'
import { signalButtons } from './LabScopeChannels'

let scopeChannels: Parameters<typeof import('./LabScopeChannels').ScopeChannels>[0]
vi.mock('./LabScopeChannels', async importOriginal => {
  const actual = await importOriginal<typeof import('./LabScopeChannels')>()
  return { ...actual, ScopeChannels: (props: typeof scopeChannels) => {
    scopeChannels = props
    return createElement(actual.ScopeChannels, props)
  } }
})

const report: LabReport = {
  revision: 'v1', settings: { bench: 'load-step' }, status: 'simulated', engine: 'ngspice', axis: 's', x: [0, 1e-6, 4e-6],
  traces: [{ name: 'load', unit: 'V', values: [4.99, 4.79, 4.98] }, { name: 'inner', unit: 'V', values: [1, 2, 3] }], checks: [], limitations: [], events: [],
}
const trace = (id: string, report_name: string | null) => ({ id, label: `V5 at ${id.slice(2)}`, unit: 'V', net: 'V5', ref: id.slice(2, 4), pad: '1', report_name, default: null, points: 3, complex: false })
const plain = (html: string) => html.replaceAll('\u00a0', ' ')

describe('the shared clock', () => {
  it('is the same clock in s, and counts in ms for a report in ms', () => {
    const clock = createFieldClock()
    expect(clockInUnit(clock, 1)).toBe(clock)
    const inMs = clockInUnit(clock, 1000)
    let moves = 0
    inMs.subscribe(() => moves++)
    inMs.set(2.5)
    expect(clock.get().value).toBe(0.0025)
    clock.set(0.004)
    expect(inMs.get().value).toBe(4)
    expect(moves).toBe(2)
  })
})

it('belongs to a report with the same revision and axis', () => {
  const result = testView().result!
  expect(isFieldOf({ result }, report, [0, 4e-6], 1)).toBe(true)
  expect(isFieldOf({ result }, report, [0, 5e-6], 1)).toBe(false)
  expect(isFieldOf({ result: { ...result, revision: 'v0' } }, report, [0, 4e-6], 1)).toBe(false)
  expect(isFieldOf({ result: null }, report, [0, 4e-6], 1)).toBe(false)
  expect(isFieldOf({ result: { ...result, axis: { unit: 's', from: 0.0028, to: 0 } } }, report, [0, 2.8], 1000)).toBe(true)
})

it('turns ac samples into magnitudes and a falling axis round', () => {
  const ac = scopeRecord({ x: Float64Array.of(1, 10), values: Float32Array.of(3, 0), imaginary: Float32Array.of(4, -2) }, 1)
  expect([...Array.from(ac.values)]).toEqual([5, 2])
  const samples = { x: Float64Array.of(5, 0), values: Float32Array.of(1, 2), imaginary: null }
  const falling = scopeRecord(samples, 1)
  expect([Array.from(falling.x), Array.from(falling.values)]).toEqual([[0, 5], [2, 1]])
  expect([...samples.x]).toEqual([5, 0])
})

it('subtracts a coarse record from a full one along its drawn line', () => {
  const records = { a: { x: [0, 1, 2, 3, 4], values: [0, 1, 5, 3, 4] }, b: { x: [0, 4], values: [0, 4] } }
  const setup = { ...initialSetup([], []), channels: [channelOf({ name: 'a', unit: 'V', values: [] }, 1), channelOf({ name: 'b', unit: 'V', values: [] }, 2), { number: 3 as const, trace: 'diff:1-2', label: 'd', unit: 'V', shown: true }] }
  const signal = shownSignals(setup, { x: [], traces: [], axis: 's', recordOf: id => records[id as 'a' | 'b'] }).find(item => item.number === 3)!
  expect([Array.from(signal.x), Array.from(signal.values)]).toEqual([[0, 1, 2, 3, 4], [0, 0, 3, 0, 0]])
})

describe('LabScope beside a board', () => {
  const channels = [{ number: 1 as const, trace: 'v:J2.1', label: 'V5 at J2.1', unit: 'V', shown: true }, { number: 2 as const, trace: 'v:J1.1', label: 'V5 at J1.1', unit: 'V', shown: true }]
  const field = testView({ traces: [trace('v:J2.1', 'load'), trace('v:J1.1', null)], channels, moments: [{ check: 'dip', trace: 'v:J2.1', at: 1e-6, limit: 4.75, bound: 'minimum' }] })
  field.clock.set(1e-6)
  const html = renderToStaticMarkup(<LabScope report={report} field={field} general />)

  it('shows the moment, the channels and the limit of the field view, and the coarse trace at once', () => {
    expect(plain(html)).toContain('cursor at 1 µs')
    expect(html).toContain('data-lab-trace="V5 at J2.1"')
    expect(html).not.toContain('data-lab-trace="V5 at J1.1"')
    expect(html).toContain('Loading V5 at J1.1')
    expect(plain(html)).toContain('limit 4.75 V')
    expect(html).toContain('Click a pad on the board to add a channel')
  })

  it('keeps traces of the report that no pad shows', () => {
    expect(html).toContain('1 more signal')
    expect(signalButtons(scopeChannels.others, scopeChannels.setup.others, true).traces.map(item => item.name)).toEqual(['inner'])
    expect(html).not.toMatch(/<\/svg>load</)
  })

  it('shows the visible part of the field view', () => {
    const zoomed = renderToStaticMarkup(<LabScope report={report} field={{ ...field, window: [0, 2e-6] }} general />)
    expect(plain(zoomed)).toContain('200 ns/div')
  })

  it('offers differences in a sweep only for pads, whose phase is known', () => {
    const sweep: LabReport = { ...report, axis: 'Hz' }
    const ac = (complex: boolean) => renderToStaticMarkup(<LabScope report={sweep} general
      field={{ ...field, result: { ...field.result!, axis: { unit: 'Hz', from: 0, to: 4e-6 } }, traces: field.traces.map(item => ({ ...item, complex })) }} />)
    expect(ac(true).match(/Channel 1 − Channel 2/g)).toHaveLength(1)
    expect(ac(false)).not.toContain('Channel 1 − Channel 2')
    expect(renderToStaticMarkup(<LabScope report={sweep} general />)).not.toContain('Channel 1 −')
    expect(renderToStaticMarkup(<LabScope report={report} general />).match(/Channel 1 − Channel 2/g)).toHaveLength(1)
  })

  it('works alone while the fields belong to another result', () => {
    const other = renderToStaticMarkup(<LabScope report={{ ...report, revision: 'v2' }} field={field} general />)
    expect(plain(other)).toContain('cursor at 0 s')
    expect(other).toContain('data-lab-trace="load"')
    expect(other).not.toContain('Click a pad')
  })
})
