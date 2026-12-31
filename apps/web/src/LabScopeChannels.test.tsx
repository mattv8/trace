import type { ComponentProps } from 'react'
import { flushSync } from 'react-dom'
import { createRoot, type Root } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as boardHint from './boardHint'
import { createFieldClock } from './fieldClock'
import { ScopeChannels, signalButtons } from './LabScopeChannels'
import { AddChannel } from './LabScopeAdd'
import { ScopeReadout } from './LabScopeReadout'
import { probeMetadata } from './LabCircuitPart'
import type { LabInfo } from './lab'
import { AUTOMATIC, shownSignals } from './labChannels'
import { ScopeTraceEnds } from './LabScopeTraceEnds'
import { ScopeReading } from './LabScopeReading'
import { createReadingStore } from './scopeReading'
import { scopeUnits } from './labScope'
import type { LaneFrame } from './laneFrames'
import { createTestPage } from './reactTestPage'

const page = createTestPage()
let root: Root | undefined
afterEach(async () => { root?.unmount(); root = undefined; page.place.childNodes = []; vi.useRealTimers(); await page.someTasks(); vi.restoreAllMocks(); vi.unstubAllGlobals() })
function mount(element: React.ReactNode) {
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  const document = page.globals.document as { createElement: (...args: string[]) => { style: object }; createElementNS: (...args: string[]) => { style: object } }
  for (const key of ['createElement', 'createElementNS'] as const) {
    const create = document[key]
    vi.spyOn(document, key).mockImplementation((...args) => {
      const node = create(...args)
      Object.assign(node.style, { setProperty: () => {} })
      return node
    })
  }
  root = createRoot(page.place as unknown as Element)
  flushSync(() => root!.render(element))
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function channelProps(overrides: Partial<ComponentProps<typeof ScopeChannels>>): ComponentProps<typeof ScopeChannels> {
  return {
    setup: { channels: [], settings: {}, others: [] },
    onSetup: () => {}, offersFor: () => [], others: [], onOther: () => {}, traces: [], signals: [],
    pads: null, isBesideBoard: false, stateOf: () => 'ready', onRetry: () => {}, hint: '',
    clock: createFieldClock(), whole: [0, 1], units: {} as ComponentProps<typeof ScopeChannels>['units'],
    ...overrides,
  }
}

function readoutProps(overrides: Pick<ComponentProps<typeof ScopeReadout>, 'signals' | 'traceMeta'>): ComponentProps<typeof ScopeReadout> {
  return {
    clock: createFieldClock(), cursorB: null, view: { whole: [0, 1], window: [0, 1], shortest: 1, isZoomed: false },
    units: { axis: 's', si: false, isTime: true }, hint: '', waiting: [],
    ...overrides,
  }
}

function render(shown: number, count: number) {
  const traces = Array.from({ length: count }, (_, index) => ({ name: `signal-${index}`, unit: 'V', values: [0, 1] }))
  const props = channelProps({
    setup: { channels: [], settings: {}, others: traces.slice(0, shown).map(trace => trace.name) },
    others: traces, traces, isBesideBoard: true, hint: 'Choose a pad',
  })
  return renderToStaticMarkup(<ScopeChannels {...props} />)
}

describe('scope signal visibility', () => {
  it('uses the same sparse trace marks in legend, ends, crossings and cards', () => {
    const traces = Array.from({ length: 21 }, (_, index) => ({ name: `signal-${index}`, unit: 'V', values: [0, 1] }))
    const setup = { channels: [], settings: {}, others: [traces[4].name, traces[20].name] }
    const signals = shownSignals(setup, { x: [0, 1], traces, axis: 's' })
    const props = channelProps({ setup, others: traces, traces, isBesideBoard: true })
    const frame: LaneFrame = { lane: { key: 'V', unit: 'V', signals, settings: AUTOMATIC }, isManual: false, range: [0, 1], labels: [0, 1], limits: [], lines: [] }
    const window: [number, number] = [0, 1]
    const store = createReadingStore()
    const units = scopeUnits('s', true)
    const legend = renderToStaticMarkup(<ScopeChannels {...props} />)
    const ends = renderToStaticMarkup(<svg><ScopeTraceEnds frames={[frame]} window={window} width={400} units={units} isHeld={false} store={store} /></svg>)
    const reading = renderToStaticMarkup(<ScopeReading store={store} frames={[frame]} view={{ window, whole: window, shortest: 1, isZoomed: false }} width={400} units={units} clock={createFieldClock()} cursorB={null} />)
    for (const [id, mark] of [['signal-4', 'square'], ['signal-20', 'circle-D']]) {
      expect(legend).toMatch(new RegExp(`data-signal-mark="${mark}"(?:(?!</button>)[^])*?${id}</span>`))
      for (const [html, hook] of [[ends, 'data-lab-trace-end'], [reading, 'data-lab-crossing'], [reading, 'data-reading-signal']]) {
        expect(html).toMatch(new RegExp(`${hook}="${id}"(?:(?!${hook}=)[^])*?data-signal-mark="${mark}"`))
      }
    }
  })
  it('decides which buttons and disclosure label to show', () => {
    const traces = ['a', 'b', 'c', 'd', 'e', 'f', 'g'].map(name => ({ name, unit: 'V', values: [0] }))
    for (const [shown, isOpen, names, label] of [
      [['a', 'b', 'c', 'd', 'e', 'f'], false, ['a', 'b', 'c', 'd', 'e', 'f'], '1 more signal'],
      [['a'], false, ['a'], '6 more signals'],
      [['a'], true, ['a', 'b', 'c', 'd', 'e', 'f', 'g'], 'Fewer signals'],
      [['a', 'b', 'c', 'd', 'e', 'f'], true, ['a', 'b', 'c', 'd', 'e', 'f', 'g'], 'Fewer signals'],
      [['a', 'b', 'c', 'd', 'e', 'f', 'g'], false, ['a', 'b', 'c', 'd', 'e', 'f', 'g'], null],
      [['a', 'b', 'c', 'd', 'e', 'f', 'g'], true, ['a', 'b', 'c', 'd', 'e', 'f', 'g'], null],
    ] as const) {
      const result = signalButtons(traces, [...shown], isOpen)
      expect(result.traces.map(trace => trace.name)).toEqual(names)
      expect(result.label).toBe(label)
    }
    expect(signalButtons([], [], true)).toEqual({ traces: [], label: null })
  })
  it('folds hidden signals with singular and plural counts', () => {
    expect(render(1, 2)).toContain('1 more signal')
    const html = render(1, 7)
    expect(html).toContain('6 more signals')
    expect(html).toContain('signal-0')
    expect(html).not.toContain('signal-1')
    expect(html.indexOf('id="lab-channel-add"')).toBeLessThan(html.indexOf('id="lab-more-signals"'))
    expect(html.indexOf('id="lab-more-signals"')).toBeLessThan(html.indexOf('id="lab-signal-group"'))
    expect(html.indexOf('id="lab-signal-group"')).toBeLessThan(html.indexOf('signal-0'))
    expect(html).toContain('<span class="lab-signal-name">signal-0</span>')
    expect(html).toContain('id="lab-signal-group" class="lab-signal-group">')
    expect(html).toContain('<div id="lab-channel-grid" class="lab-channel-grid"><span class="muted lab-channel-hint">Choose a pad</span></div>')
    expect(html.slice(html.indexOf('data-lab-signal-controls'))).not.toContain('lab-channel-hint')
  })
  it('does not offer a fold when every signal is on', () => {
    expect(render(2, 2)).not.toContain('id="lab-more-signals"')
  })
  it('draws a further trace with its shape and a solid line', () => {
    const html = render(1, 2)
    expect(html).toContain('data-signal-mark="circle"')
    expect(html).not.toContain('stroke-dasharray')
  })
})

it('wires channel and offer pointer and keyboard hints', () => {
  vi.useFakeTimers()
  const store = boardHint.createBoardHintStore()
  const hint = boardHint.hintForPin(['J1', '1'])
  const channel = { number: 1 as const, trace: 'v:J1.1', label: 'J1', unit: 'V', shown: true }
  const offer = { ...channel, trace: 'v:J2.1', label: 'J2' }
  const hintOf = vi.fn(() => hint)
  mount(<ScopeChannels setup={{ channels: [channel], settings: {}, others: [] }} onSetup={() => {}} offersFor={() => [offer]}
    others={[]} onOther={() => {}} traces={[]} signals={[]} pads={null} isBesideBoard stateOf={() => 'ready'} onRetry={() => {}}
    hint="" clock={createFieldClock()} whole={[0, 1]} units={{} as ComponentProps<typeof ScopeChannels>['units']} hintStore={store} hintOf={hintOf} />)
  const currentTarget = { matches: () => true }
  const pointer = (pointerType: string) => ({ pointerType, currentTarget })
  const channelRow = page.place.all().find(node => node.handlers?.['data-lab-channel'] as unknown === 1)!
  const channelButton = page.place.all().find(node => node.handlers?.['data-channel-trace'] as unknown === channel.trace)!
  const offerButton = page.place.all().find(node => node.nodeName === 'BUTTON' && node.text === 'J2V')!
  channelRow.handlers.onPointerEnter(pointer('touch'))
  expect(store.get()).toBeNull()
  channelRow.handlers.onPointerEnter(pointer('mouse'))
  expect(hintOf).toHaveBeenLastCalledWith('v:J1.1', 1)
  expect(store.get()).toBe(hint)
  channelRow.handlers.onPointerLeave(pointer('mouse'))
  vi.advanceTimersByTime(80)
  expect(store.get()).toBeNull()
  channelButton.handlers.onFocus({ currentTarget })
  expect(store.get()).toBe(hint)
  channelButton.handlers.onBlur({ currentTarget })
  vi.advanceTimersByTime(80)
  expect(store.get()).toBeNull()
  offerButton.handlers.onPointerEnter(pointer('pen'))
  expect(hintOf).toHaveBeenLastCalledWith('v:J2.1')
  expect(store.get()).toBe(hint)
})

it('clears the active offer hint when the popover closes', () => {
  const store = boardHint.createBoardHintStore()
  const hint = boardHint.hintForPin(['J2', '1'])
  const offer = { number: 1 as const, trace: 'v:J2.1', label: 'J2', unit: 'V', shown: true }
  mount(<AddChannel setup={{ channels: [], settings: {}, others: [] }} offersFor={() => [offer]} pads={null} onSetup={() => {}} hintStore={store} hintOf={() => hint} />)
  const button = page.place.all().find(node => node.nodeName === 'BUTTON' && node.text === 'J2V')!
  const popover = page.place.all().find(node => node.handlers?.id as unknown === 'lab-channel-list')!
  button.handlers.onPointerEnter({ pointerType: 'mouse', currentTarget: {} })
  expect(store.get()).toBe(hint)
  popover.handlers.onToggle({ newState: 'closed' })
  expect(store.get()).toBeNull()
})

describe('probe metadata', () => {
  it('keeps the visible channel name and describes its direction', () => {
    const props = channelProps({
      setup: { channels: [{ number: 1, label: 'VOUT', trace: 'i', shown: true, unit: 'A' }], settings: {}, others: [] },
      traceMeta: { i: { direction: 'Positive into U1' } },
    })
    const html = renderToStaticMarkup(<ScopeChannels {...props} />)
    expect(html).toMatch(/<b class="lab-channel-number" style="--channel-color:[^"]+">1<\/b>/)
    expect(html).toContain('class="lab-channel-reading"')
    expect(html).toContain('class="icon-btn lab-channel-settings"')
    expect(html).toContain('class="icon-btn lab-channel-remove"')
    const directionId = /data-channel-trace="i"[^>]*aria-describedby="([^"]+)"/.exec(html)![1]
    expect(html).toContain(`id="${directionId}" class="sr-only">Positive into U1</span>`)
    expect(html).not.toContain('aria-label="Hide VOUT')
    expect(html).toContain('class="sr-only">Positive into U1</span>')
  })

  it('includes both current reference directions in button titles and accessible names', () => {
    const traces = ['device', 'branch'].map(name => ({ name, unit: 'A', values: [0, 1] }))
    const directions = ['Positive: from the board into U1 (input)', 'Positive: reference direction through V1 (+ to − branch)']
    const info = {
      benches: [{ id: 'bench', probes: [
        { id: 'device', kind: 'device_current', ref: 'U1', observable: 'input' },
        { id: 'branch', kind: 'current', source: 'V1' },
      ] }], models: [],
    } as unknown as LabInfo
    const props = channelProps({
      setup: { channels: [], settings: {}, others: traces.map(trace => trace.name) },
      others: traces, traces,
      traceMeta: probeMetadata(info, 'bench'),
    })
    const html = renderToStaticMarkup(<ScopeChannels {...props} />)
    for (const direction of directions) {
      expect(html).toContain(`title="${traces[directions.indexOf(direction)].name}. ${direction}"`)
      const id = new RegExp(`title="${traces[directions.indexOf(direction)].name}\\. [^"]*"[^>]*aria-describedby="([^"]+)"`).exec(html)?.[1]
      expect(id).toBeTruthy()
      expect(html).toContain(`id="${id}" class="sr-only">${direction}</span>`)
    }
  })

  it('shows protected path state labels beside their codes', () => {
    const labels = ['Off', 'Slewing', 'On', 'Limiting', 'Reverse blocked', 'Fault latched', 'Retry wait']
    const info = {
      benches: [{ id: 'bench', probes: [{ id: 'state', kind: 'device_state', ref: 'U1', observable: 'state' }] }],
      models: [{ ref: 'U1', model: 'protected_path' }],
    } as unknown as LabInfo
    for (const [code, label] of labels.entries()) {
      const props = readoutProps({
        signals: [{ id: 'state', name: 'state', unit: '', x: [0, 1], values: [code, code], number: null, color: '#888', settings: AUTOMATIC }],
        traceMeta: probeMetadata(info, 'bench'),
      })
      expect(renderToStaticMarkup(<ScopeReadout {...props} />)).toContain(`${code} (${label})`)
    }
  })
})
