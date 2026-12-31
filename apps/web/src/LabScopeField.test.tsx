import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'
import { flushSync } from 'react-dom'
import { createRoot, type Root } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import * as boardHint from './boardHint'
import { createFieldClock } from './fieldClock'
import { testView } from './fieldTestView'
import type { LabReport } from './lab'
import { LabScope } from './LabScope.tsx'
import { clockInUnit, isFieldOf, scopeRecord } from './LabScopeField'
import { channelOf, initialSetup, shownSignals } from './labChannels'
import { ScopeMeasurements, ScopeReadout } from './LabScopeReadout'
import { ScopeSpectrum } from './LabScopeSpectrum'
import { scopeUnits } from './labScope'
import { createTestPage } from './reactTestPage'

const page = createTestPage()
let root: Root | undefined
function mount(element: ReactNode) {
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  vi.stubGlobal('document', { ...page.globals.document, removeEventListener: () => {} })
  const document = page.globals.document as { createElement: (...args: string[]) => { style: object; all(): { nodeName: string }[] }; createElementNS: (...args: string[]) => { style: object; all(): { nodeName: string }[] } }
  for (const key of ['createElement', 'createElementNS'] as const) {
    const create = document[key]
    vi.spyOn(document, key).mockImplementation((...args) => {
      const node = create(...args)
      Object.assign(node.style, { setProperty: () => {} })
      if (args[0] === 'select') Object.defineProperty(node, 'options', { get: () => node.all().filter(child => child.nodeName === 'OPTION') })
      return node
    })
  }
  root = createRoot(page.place as unknown as Element)
  flushSync(() => root!.render(element))
}
afterEach(async () => { root?.unmount(); root = undefined; page.place.childNodes = []; await page.someTasks(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('connects readout, measurements and spectrum rows to their signal hints', () => {
  const channel = channelOf({ name: 'v:J1.1', unit: 'V', values: [0, 1, 0] }, 1)
  const signals = shownSignals({ ...initialSetup([], []), channels: [channel] }, {
    x: [0, 1, 2], traces: [{ name: channel.trace, unit: 'V', values: [0, 1, 0] }], axis: 's',
  })
  const store = boardHint.createBoardHintStore()
  const hint = boardHint.hintForPin(['J1', '1'])
  const hintOf = vi.fn(() => hint)
  const units = scopeUnits('s', true)
  const view = { window: [0, 2] as [number, number], whole: [0, 2] as [number, number], shortest: 1, isZoomed: false }
  const common = { signals, hintStore: store, hintOf, units }
  const readout = { ...common, clock: createFieldClock(), view, hint: '', waiting: [] }
  mount(<><ScopeReadout {...readout} cursorB={null} /><ScopeReadout {...readout} cursorB={1} />
    <ScopeMeasurements {...common} window={[0, 2]} /><ScopeSpectrum {...common} window={[0, 2]} width={800} /></>)
  const rows = page.place.all().filter(node => node.text.includes('v:J1.1') && !!node.handlers?.onPointerEnter && ['DIV', 'TR'].includes(node.nodeName))
  expect(rows).toHaveLength(4)
  for (const row of rows) {
    const currentTarget = {}
    row.handlers.onPointerEnter({ pointerType: 'touch', currentTarget })
    expect(store.get()).toBeNull()
    row.handlers.onPointerEnter({ pointerType: 'pen', currentTarget })
    expect(store.get()).toBe(hint)
    expect(hintOf).toHaveBeenLastCalledWith('v:J1.1', 1)
    row.handlers.onPointerCancel({ currentTarget })
    expect(store.get()).toBeNull()
  }
})

it('marks only linked readout rows, including waiting rows', () => {
  const channels = [
    channelOf({ name: 'v:J1.1', unit: 'V', values: [0, 1] }, 1),
    channelOf({ name: 'inner', unit: 'V', values: [0, 1] }, 2),
  ]
  const signals = shownSignals({ ...initialSetup([], []), channels }, {
    x: [0, 1], traces: channels.map(channel => ({ name: channel.trace, unit: 'V', values: [0, 1] })), axis: 's',
  })
  const props = { signals, clock: createFieldClock(), cursorB: null, view: { window: [0, 1] as [number, number], whole: [0, 1] as [number, number], shortest: 1, isZoomed: false }, units: scopeUnits('s', true), hint: '', waiting: [
    { ...channels[0], number: 3 as const, trace: 'v:J2.1' },
    { ...channels[1], number: 4 as const, trace: 'unlinked' },
  ], hintOf: (id: string) => id.startsWith('v:') ? boardHint.hintForPin(['J1', '1']) : null }
  const linked = renderToStaticMarkup(<ScopeReadout {...props} hintStore={boardHint.createBoardHintStore()} />)
  for (const id of ['v:J1.1', 'v:J2.1']) expect(linked).toContain(`data-lab-signal="${id}" data-board-linked="true"`)
  for (const id of ['inner', 'unlinked']) expect(linked).not.toContain(`data-lab-signal="${id}" data-board-linked=`)
  expect(renderToStaticMarkup(<ScopeReadout {...props} />)).not.toContain('data-board-linked')
})

const report: LabReport = {
  revision: 'v1', settings: { bench: 'load-step' }, status: 'simulated', engine: 'ngspice', axis: 's', x: [0, 1e-6, 4e-6],
  traces: [{ name: 'load', unit: 'V', values: [4.99, 4.79, 4.98] }, { name: 'inner', unit: 'V', values: [1, 2, 3] }], checks: [], limitations: [], events: [],
}
const trace = (id: string, report_name: string | null) => ({ id, label: `V5 at ${id.slice(2)}`, unit: 'V', net: 'V5', ref: id.slice(2, 4), pad: '1', report_name, default: null, points: 3, complex: false })
const plain = (html: string) => html.replaceAll('\u00a0', ' ')

it('links operating point rows by unique report name, leaving unlinked traces alone', () => {
  const base = testView({ traces: [trace('v:J2.1', 'load')], channels: [] })
  const field = { ...base, result: { ...base.result!, axis: { unit: 's', from: 0, to: 0 } } }
  const op = { ...report, x: [0], traces: report.traces.map(item => ({ ...item, values: [item.values[0]] })) }
  mount(<LabScope report={op} field={field} general />)
  const rows = page.place.all().filter(node => node.nodeName === 'TR' && node.handlers?.onPointerEnter)
  const event = { pointerType: 'mouse', currentTarget: {} }
  const linked = rows.find(row => row.text.includes('load'))!
  const unlinked = rows.find(row => row.text.includes('inner'))!
  linked.handlers.onPointerEnter(event)
  expect(field.hint.get()).toMatchObject({ kind: 'pads', pins: [['J2', '1']] })
  field.hint.clear()
  unlinked.handlers.onPointerEnter(event)
  expect(field.hint.get()).toBeNull()
})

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
  let html: string
  beforeEach(() => { html = renderToStaticMarkup(<LabScope report={report} field={field} general />) })

  it('shows the moment, the channels and the limit of the field view, and the coarse trace at once', () => {
    expect(plain(html)).toContain('cursor at 1 µs')
    expect(html).toContain('data-lab-trace="V5 at J2.1"')
    expect(html).not.toContain('data-lab-trace="V5 at J1.1"')
    expect(html).toContain('Loading V5 at J1.1')
    expect(plain(html)).toContain('limit 4.75 V')
    expect(html).toContain('Click a pad on the board to add a channel')
    expect(html).toContain('class="lab-cursor-row" data-lab-signal="v:J2.1"')
    expect(html).toContain('class="lab-cursor-row" data-lab-signal="v:J1.1"')
    expect(html).toContain('<dt>Position</dt><dd class="num">')
  })

  it('keeps traces of the report that no pad shows', () => {
    expect(html).toContain('1 more signal')
    expect(html).not.toMatch(/<\/svg>(?:<span[^>]*>)?load</)
    mount(<LabScope report={report} field={field} general />)
    const more = page.place.all().find(node => node.handlers?.id as unknown === 'lab-more-signals')!
    flushSync(() => more.handlers.onClick())
    expect(page.place.text).toContain('inner')
    expect(page.place.all().some(node => node.handlers?.['data-channel-trace'] as unknown === 'load')).toBe(false)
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
