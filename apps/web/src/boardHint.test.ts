import { afterEach, describe, expect, it, vi } from 'vitest'
import type { FocusEvent, PointerEvent } from 'react'
import type { FieldChannel } from './fieldApi'
import type { BoardPad } from './boardGeometry'
import type { FieldConnection, FieldData, FieldImpedance, FieldMesh, FieldPad } from './fieldData'
import type { LabBench } from './lab'
import { testPlace } from './fieldTestView'
import {
  boardHintProps, boardPadsToFieldPads, clampEdgePin, connectorGeometry, createBoardHintStore, fallbackModelLayers, hintActiveChannels, hintConnectionTriangle,
  hintForConnection, hintForDeclaredResult, hintForPin, hintForPlace, hintForResult, hintForTrace, hintPadKeys, hintTrackHalfWidthPx, isLayerFarSide, isPadFarSide,
  netHintSegments, placeResultTags, resultPlaceLabel, sideSuffix, type ResultTagRequest, type TagBox,
} from './boardHint'

const pad = (ref: string, name: string, at: [number, number], layers = ['F.Cu']): FieldPad =>
  ({ ref, pad: name, at_mm: at, layers, net: 'V5', voltage: null, current: null })
const pads = [pad('J1', '1', [0, 0]), pad('J2', '1', [2, 0], ['B.Cu'])]
const channel = (number: FieldChannel['number'], trace: string): FieldChannel => ({ number, trace, label: '', unit: '', shown: true })
const piece: FieldImpedance = { net: 'V5', layer: 'F.Cu', from_mm: [0, 0], to_mm: [2, 0], width_mm: 0.4, ohm: 50, source: 'formula', uncertainty_pct: 1 }
const header = { pads, impedance: [piece] }
const target = (matches: () => boolean = () => true) => ({ matches }) as unknown as HTMLElement
const pointer = (pointerType: string, currentTarget = target()) => ({ pointerType, currentTarget }) as unknown as PointerEvent<HTMLElement>
const focus = (matches: () => boolean, currentTarget = target(matches)) => ({ currentTarget }) as unknown as FocusEvent<HTMLElement>

afterEach(() => vi.useRealTimers())

describe('transient board hints', () => {
  it('notifies only on changes, cancels scheduled clears and respects expected identity', () => {
    vi.useFakeTimers()
    const store = createBoardHintStore(), listener = vi.fn(), first = hintForPin(['J1', '1']), second = hintForPin(['J2', '1'])
    const unsubscribe = store.subscribe(listener)
    store.set(first)
    store.set(first)
    expect(listener).toHaveBeenCalledTimes(1)
    store.scheduleClear(first)
    store.set(second)
    vi.advanceTimersByTime(80)
    expect(store.get()).toBe(second)
    store.clear(first)
    expect(store.get()).toBe(second)
    store.scheduleClear(first)
    vi.advanceTimersByTime(80)
    expect(store.get()).toBe(second)
    store.scheduleClear()
    vi.advanceTimersByTime(40)
    store.scheduleClear(first)
    vi.advanceTimersByTime(39)
    expect(store.get()).toBe(second)
    vi.advanceTimersByTime(1)
    expect(store.get()).toBeNull()
    expect(listener).toHaveBeenCalledTimes(3)
    unsubscribe()
    store.set(first)
    expect(listener).toHaveBeenCalledTimes(3)
  })
  it('handles pointer and keyboard focus with tracked ownership', () => {
    vi.useFakeTimers()
    const store = createBoardHintStore(), first = hintForPin(['J1', '1']), other = hintForPin(['J2', '1'])
    const trackRef = { current: null as typeof first | null }
    const elementA = target(() => true), elementB = target(() => false)
    const props = boardHintProps(store, () => first, { focusable: true, trackRef })
    props.onPointerEnter(pointer('touch', elementA))
    expect(store.get()).toBeNull()
    props.onPointerEnter(pointer('pen', elementA))
    expect(trackRef.current).toBe(first)
    props.onPointerLeave(pointer('touch', elementA))
    vi.advanceTimersByTime(80)
    expect(store.get()).toBe(first)
    props.onPointerLeave(pointer('mouse', elementA))
    store.set(other)
    vi.advanceTimersByTime(80)
    props.onPointerCancel(pointer('mouse', elementA))
    expect(store.get()).toBe(other)
    props.onFocus(focus(() => false, elementB))
    expect(store.get()).toBe(other)
    props.onFocus(focus(() => true, elementA))
    expect(store.get()).toBe(first)
    props.onBlur(focus(() => true, elementA))
    vi.advanceTimersByTime(80)
    expect(store.get()).toBeNull()
    props.onFocus(focus(() => { throw Error('unsupported') }))
    expect(store.get()).toBe(first)
    boardHintProps(store, () => other, { disabled: true }).onPointerEnter(pointer('mouse', elementB))
    expect(store.get()).toBe(first)
    boardHintProps(store, () => null).onPointerEnter(pointer('mouse', elementB))
    expect(store.get()).toBeNull()
  })
  it('keeps hovered row B active when row A blurs and clears even after disabling mid-hover', () => {
    vi.useFakeTimers()
    const store = createBoardHintStore(), hintA = hintForPin(['J1', '1']), hintB = hintForPin(['J2', '1'])
    const trackRef = { current: null as typeof hintA | null }
    const buttonA = target(() => false), buttonB = target(() => false)
    const propsA = boardHintProps(store, () => hintA, { focusable: true, trackRef })
    const propsB = boardHintProps(store, () => hintB, { focusable: true, trackRef })
    propsA.onFocus(focus(() => false, buttonA))
    propsB.onPointerEnter(pointer('mouse', buttonB))
    expect(store.get()).toBe(hintB)
    propsA.onBlur(focus(() => false, buttonA))
    vi.advanceTimersByTime(100)
    expect(store.get()).toBe(hintB)
    const keyButtonA = target(() => true)
    propsA.onFocus(focus(() => true, keyButtonA))
    expect(store.get()).toBe(hintA)
    propsB.onPointerEnter(pointer('mouse', buttonB))
    propsA.onBlur(focus(() => true, keyButtonA))
    vi.advanceTimersByTime(100)
    expect(store.get()).toBe(hintB)
    const disabledPropsB = boardHintProps(store, () => hintB, { disabled: true, trackRef })
    disabledPropsB.onPointerLeave(pointer('mouse', buttonB))
    vi.advanceTimersByTime(80)
    expect(store.get()).toBeNull()
    expect(hintTrackHalfWidthPx(0.2, 10)).toBe(3.75)
    expect(hintTrackHalfWidthPx(1, 10)).toBe(6.5)
  })
})

describe('hint resolvers', () => {
  it('resolves all place kinds and their fallback geometry', () => {
    const ends = { from: { ref: 'J1', pad: '1', at_mm: [0, 0] as [number, number] }, to: { ref: 'J2', pad: '1', at_mm: [2, 0] as [number, number] } }
    const drop = hintForPlace(testPlace({ ...ends, layer: 'F.Cu' }), header)
    expect(drop).toMatchObject({ kind: 'span', from: { pin: ['J1', '1'], layer: 'F.Cu', label: 'from J1.1' }, to: { layer: 'B.Cu', label: 'to J2.1' } })
    expect(hintForPlace(testPlace({ ...ends, layer: 'B.Cu' }), null)).toMatchObject({ from: { layer: 'B.Cu' }, to: { layer: 'B.Cu' } })
    expect(hintForPlace(testPlace(), header)?.kind).toBe('point')
    for (const kind of ['gap', 'coupling'] as const) {
      expect(hintForPlace(testPlace({ ...ends, kind, other_net: 'GND' }), header)).toMatchObject({ kind: 'span', collapsedLabel: 'V5 to GND, 2\u00a0mm' })
      expect(hintForPlace(testPlace({ kind }), header)?.kind).toBe('point')
    }
    expect(hintForPlace(testPlace({ kind: 'impedance', at_mm: [1, 0] }), header)).toMatchObject({ kind: 'segment', from: [0, 0], to: [2, 0], widthMm: 0.4 })
    expect(hintForPlace(testPlace({ ...ends, kind: 'impedance' }), null)).toMatchObject({ kind: 'segment', widthMm: 0.25 })
    expect(hintForPlace(testPlace({ kind: 'impedance' }), header)?.kind).toBe('point')
    expect(hintForPlace(testPlace({ kind: 'loss' }), header)).toMatchObject({ kind: 'net', label: 'V5, whole net' })
    for (const kind of ['density', 'detour', 'magnetic'] as const) {
      expect(hintForPlace(testPlace({ kind, detail: '-1.5 mm above' }), header)).toMatchObject({ kind: 'point', heightMm: kind === 'magnetic' ? -1.5 : undefined })
    }
  })
  it('resolves connections, pins, probes, differential traces and report names', () => {
    expect(hintForConnection({ id: 'a', kind: 'load', pads: [] })).toBeNull()
    expect(hintForConnection({ id: 'a', kind: 'load', pads: [['J1', '1'], ['J2', '1']] })).toMatchObject({ label: 'J1.1, J2.1, load', connectionId: 'a' })
    expect(hintForPin(['J1', '1'], 'input')).toMatchObject({ label: 'input' })
    const opts = { pads, channels: [channel(1, 'v:J1.1'), channel(2, 'i:J2.1')] }
    expect(hintForTrace('v:J1.1', opts)).toMatchObject({ kind: 'pads', label: 'J1.1' })
    expect(hintForTrace('i:J2.1', { ...opts, channelNumber: 2 })).toMatchObject({ channel: 2 })
    expect(hintForTrace('v:no.pad', opts)).toBeNull()
    expect(hintForTrace('v:.pad', opts)).toBeNull()
    for (const kind of ['b', 'e']) expect(hintForTrace(`${kind}:1,-2,0.5`, opts)).toMatchObject({ kind: 'point', at: [1, -2], heightMm: 0.5 })
    expect(hintForTrace('diff:2-1', opts)).toMatchObject({ kind: 'span', channels: [1, 2], from: { label: 'from J1.1', mono: true }, to: { label: 'to J2.1', mono: true } })
    expect(hintForTrace('diff:2-1', { ...opts, channels: [channel(1, 'diff:3-2'), channel(2, 'v:J2.1')] })).toBeNull()
    expect(hintForTrace('diff:2-1', { ...opts, channels: [] })).toBeNull()
    expect(hintForTrace('report', { ...opts, reportNames: new Map([['v:J1.1', 'report']]) })).toMatchObject({ kind: 'pads' })
    expect(hintForTrace('report', { ...opts, reportNames: new Map([['v:J1.1', 'report'], ['v:J2.1', 'report']]) })).toBeNull()
    expect(hintForTrace('unlinked', opts)).toBeNull()
  })
})

describe('hint geometry', () => {
  it('collects unique pads and active channels', () => {
    const hint = hintForTrace('diff:2-1', { pads, channels: [channel(1, 'v:J1.1'), channel(2, 'i:J2.1')] })
    expect(hintPadKeys(hint)).toEqual(['J1.1', 'J2.1'])
    expect([...hintActiveChannels(hint)]).toEqual([1, 2])
    expect(hintPadKeys({ kind: 'pads', pins: [['J1', '1'], ['J1', '1']], label: '' })).toEqual(['J1.1'])
  })
  it('accounts for visible layers, through pads and side suffixes', () => {
    expect(isPadFarSide({ layers: ['*.Cu'] }, 'F.Cu', [])).toBe(false)
    expect(isPadFarSide(pads[0], 'F.Cu', ['B.Cu'])).toBe(true)
    expect(isPadFarSide(pads[1], 'F.Cu')).toBe(true)
    expect(isLayerFarSide(null, 'F.Cu')).toBe(false)
    expect(isLayerFarSide('F.Cu', 'F.Cu', [])).toBe(true)
    expect(sideSuffix('B.Cu', true)).toBe(', bottom')
    expect(sideSuffix('F.Cu', true)).toBe(', top')
    expect(sideSuffix('In1.Cu', true)).toBe(', In1.Cu')
    expect(sideSuffix('B.Cu', false)).toBe('')
  })
  it('places connectors and off-canvas pins in screen space', () => {
    expect(connectorGeometry([0, 0], [39, 0], 4)).toBeNull()
    expect(connectorGeometry([0, 0], [40, 0], 4)).toEqual({ start: [6, 0], end: [28, 0], arrowPath: 'M34 0 L28 4 L28 -4 Z' })
    expect(clampEdgePin([50, 50], { width: 100, height: 100 })).toBeNull()
    expect(clampEdgePin([200, 50], { width: 100, height: 100 })).toMatchObject({ at: [92, 50], angleRad: 0 })
    expect(clampEdgePin([200, 50], { width: 10, height: 10 })).toBeNull()
  })
  it('prefers tracks, then impedance, then mesh outlines', () => {
    const mesh = { form: 'mesh', net: 'V5', layer: 'F.Cu', positions: new Float32Array([0, 0, 1, 0, 0, 1]), triangles: new Uint32Array([0, 1, 2]) } as FieldMesh
    const data = { header: { impedance: [piece] }, copper: [mesh] } as FieldData
    const track = { net: 'V5', from: [0, 0] as [number, number], to: [4, 0] as [number, number], layer: 'B.Cu', widthMm: 1 }
    expect(netHintSegments('V5', [track], data)).toEqual([track])
    expect(netHintSegments('V5', [], data)).toEqual([{ from: [0, 0], to: [2, 0], layer: 'F.Cu', widthMm: 0.4 }])
    const edges = netHintSegments('V5', [], { ...data, header: { ...data.header, impedance: [] } })
    expect(edges).toHaveLength(3)
    expect(edges).toEqual(expect.arrayContaining([
      { from: [0, 0], to: [1, 0], layer: 'F.Cu', widthMm: 0 },
      { from: [1, 0], to: [0, 1], layer: 'F.Cu', widthMm: 0 },
      { from: [0, 1], to: [0, 0], layer: 'F.Cu', widthMm: 0 },
    ]))
    expect(netHintSegments('missing', [], data)).toEqual([])
  })
})

describe('result hints', () => {
  const nothing = { resultId: 'r1', channels: [], connections: [], places: [], quantity: 'voltage-drop' as const }
  const connection = (id: string, kind: FieldConnection['kind'], pins: [string, string][] = [['J1', '1']]): FieldConnection =>
    ({ id, kind, net: 'V5', pads: pins, return_pads: [], chosen: 'automatic', candidates: [] })
  const scoped = (...channels: FieldChannel[]) => hintForResult({ ...nothing, channels })
  const hidden = (number: FieldChannel['number'], trace: string) => ({ ...channel(number, trace), shown: false })

  it('merges the channels of one pad or spot in ascending order', () => {
    expect(scoped(channel(2, 'i:J1.1'), channel(1, 'v:J1.1'), channel(3, 'v:U1.A.1'))).toEqual({
      kind: 'result', resultId: 'r1', diffs: [], connections: [], place: null, declared: [],
      scope: [
        { key: 'pad:J1.1', kind: 'pad', pin: ['J1', '1'], channels: [1, 2], label: 'J1.1', mono: true },
        { key: 'pad:U1.A.1', kind: 'pad', pin: ['U1', 'A.1'], channels: [3], label: 'U1.A.1', mono: true },
      ],
    })
    expect(scoped(channel(4, 'b:1,-2,0.50'), channel(2, 'b:1,-2,0.5'), channel(3, 'e:1,-2,0.5'))).toMatchObject({ scope: [
      { key: 'spot:b:1,-2,0.5', kind: 'spot', spotKind: 'b', at: [1, -2], heightMm: 0.5, channels: [2, 4], label: 'B field, 0.5\u00a0mm', mono: false },
      { key: 'spot:e:1,-2,0.5', spotKind: 'e', channels: [3], label: 'E field, 0.5\u00a0mm' },
    ] })
  })
  it('leaves out hidden and malformed channels', () => {
    expect(scoped(hidden(1, 'v:J1.1'), channel(2, 'v:J1'), channel(3, 'v:.1'), channel(4, 'b:1,-,2'))).toBeNull()
    expect(scoped(channel(1, 'i:J1.'), channel(2, 'report'))).toBeNull()
  })
  it('links both ends of a difference, also where their channels are hidden', () => {
    expect(scoped(channel(3, 'diff:2-1'), channel(1, 'v:J1.1'), channel(2, 'v:J2.1'))).toMatchObject({
      scope: [{ key: 'pad:J1.1', channels: [1] }, { key: 'pad:J2.1', channels: [2] }],
      diffs: [{ channel: 3, fromKey: 'pad:J1.1', toKey: 'pad:J2.1' }],
    })
    expect(scoped(channel(3, 'diff:2-1'), hidden(1, 'v:J1.1'), channel(2, 'v:J2.1'))).toMatchObject({
      scope: [{ key: 'pad:J2.1', channels: [2] }, { key: 'pad:J1.1', channels: [] }],
      diffs: [{ channel: 3, fromKey: 'pad:J1.1', toKey: 'pad:J2.1' }],
    })
    expect(scoped(hidden(3, 'diff:2-1'), channel(1, 'v:J1.1'), channel(2, 'v:J2.1'))).toMatchObject({ diffs: [] })
    expect(scoped(channel(3, 'diff:2-1'), hidden(2, 'v:J2.1'))).toBeNull()
    expect(scoped(channel(3, 'diff:2-1'), channel(1, 'diff:4-2'), hidden(2, 'v:J2.1'))).toBeNull()
  })
  it('keeps every connection that has pads', () => {
    const connections = [connection('s', 'source'), connection('l', 'load', [['J2', '1'], ['J2', '2']]), connection('g', 'generator'), connection('d', 'driver'), connection('none', 'load', [])]
    expect(hintForResult({ ...nothing, connections })).toMatchObject({ connections: [
      { id: 's', kind: 'source', isGenerator: false, isLoad: false },
      { id: 'l', pins: [['J2', '1'], ['J2', '2']], isGenerator: false, isLoad: true },
      { id: 'g', isGenerator: true, isLoad: false },
      { id: 'd', isGenerator: false, isLoad: false },
    ] })
    expect(hintForResult({ ...nothing, connections: [connections[4]] })).toBeNull()
  })
  it('takes the selected place, or else the first of the quantity', () => {
    const places = [testPlace({ id: 'density', kind: 'density' }), testPlace({ id: 'first' }), testPlace({ id: 'second' })]
    const chosen = (selectedPlaceId?: string | null) => hintForResult({ ...nothing, places, selectedPlaceId })
    expect(chosen()).toMatchObject({ place: { id: 'first', kind: 'drop', net: 'V5', layer: 'F.Cu', at: [44, 10], label: 'Drop, V5 (203\u00a0mV)' } })
    expect(chosen(null)).toMatchObject({ place: { id: 'first' } })
    expect(chosen('density')).toMatchObject({ place: { id: 'density' } })
    expect(chosen('gone')).toBeNull()
    expect(hintForResult({ ...nothing, places: [testPlace({ id: 'mag', kind: 'magnetic', layer: null, detail: '0.5 mm above' })], quantity: 'magnetic-field' })).toMatchObject({ place: { id: 'mag', heightMm: 0.5 } })
    expect(hintForResult({ ...nothing, places, quantity: 'impedance' })).toBeNull()
    expect(hintForResult(nothing)).toBeNull()
  })
  it('names places without calling them measured', () => {
    const kinds = ['drop', 'density', 'loss', 'detour', 'impedance', 'gap', 'magnetic', 'coupling'] as const
    const names = kinds.map(kind => resultPlaceLabel(testPlace({ kind, net: '' })).split(' (')[0])
    expect(names).toEqual(['Drop', 'Density', 'Loss', 'Detour', 'Impedance', 'Gap', 'B field', 'Coupling'])
    expect(resultPlaceLabel(testPlace({ net: '' }))).toBe('Drop (203\u00a0mV)')
  })
  it('adds neither rings nor active channels', () => {
    const hint = hintForResult({ ...nothing, channels: [channel(1, 'v:J1.1')], connections: [connection('s', 'source')] })
    expect(hintPadKeys(hint)).toEqual([])
    expect(hintActiveChannels(hint)).toEqual(new Set())
  })
})

describe('declared result hints', () => {
  const bench = (more: Partial<LabBench>): LabBench => ({ id: 'b', corners: [], ...more })
  const declared = (more: Partial<LabBench>, groundNet?: string) => {
    const hint = hintForDeclaredResult({ resultId: 'r1', bench: bench(more), settings: null, groundNet })
    return hint?.kind === 'result' ? hint.declared.map(probe => probe.id) : null
  }
  const netProbe = (net: string) => ({ id: net, kind: 'voltage', net })

  it('resolves parts, nets and sources once each', () => {
    const probes = [
      { id: 'a', kind: 'device', ref: 'U1' }, { id: 'b', kind: 'device', ref: 'U1' }, netProbe('V5'),
      { id: 'c', kind: 'current', source: 'supply' }, { id: 'd', kind: 'current', source: 'load' }, { id: 'e', kind: 'current', source: 'gone' },
    ]
    const sources = [{ id: 'supply', net: 'V5', value: 5, resistance_ohm: null }]
    const elements = [{ id: 'load', kind: 'load' as const, net: 'OUT', summary: '' }]
    expect(hintForDeclaredResult({ resultId: 'r1', bench: bench({ probes, sources, elements }), settings: {} })).toEqual({
      kind: 'result', resultId: 'r1', scope: [], diffs: [], connections: [], place: null,
      declared: [{ id: 'part:U1', kind: 'part', name: 'U1' }, { id: 'net:V5', kind: 'net', name: 'V5' }, { id: 'net:OUT', kind: 'net', name: 'OUT' }],
    })
  })
  it('leaves out grounds, also those reached through a source', () => {
    const probes = [...['GND', 'AGND', 'dgnd', 'PGND', '', 'RETURN', 'V5'].map(netProbe), { id: 'i', kind: 'current', source: 's' }]
    const sources = [{ id: 's', net: 'GND', value: 0, resistance_ohm: null }]
    expect(declared({ probes, sources }, 'RETURN')).toEqual(['net:V5'])
    expect(declared({ probes, sources })).toEqual(['net:RETURN', 'net:V5'])
  })
  it('keeps the first four', () => {
    const nets = ['A', 'B', 'C', 'D', 'E'].map(netProbe)
    expect(declared({ probes: nets })).toEqual(['net:A', 'net:B', 'net:C', 'net:D'])
    expect(declared({ probes: [{ id: 'u', kind: 'device', ref: 'U1' }, ...nets] })).toEqual(['part:U1', 'net:A', 'net:B', 'net:C'])
  })
  it('takes the generator only from a named pad', () => {
    const generator = (settings: Record<string, string | number> | null) => hintForDeclaredResult({ resultId: 'r1', bench: null, settings })
    expect(generator({ gen_ref: 'J1', gen_pad: '2' })).toMatchObject({ declared: [], connections: [{ id: 'generator', kind: 'generator', pins: [['J1', '2']], isGenerator: true, isLoad: false }] })
    const incomplete: (Record<string, string | number> | null)[] = [null, {}, { gen_ref: 'J1' }, { gen_ref: '', gen_pad: '2' }, { gen_ref: 'J1', gen_pad: 2 }]
    for (const settings of incomplete) expect(generator(settings)).toBeNull()
    expect(hintForDeclaredResult({ resultId: 'r1', bench: undefined, settings: undefined })).toBeNull()
  })
})

describe('result geometry', () => {
  it('points connection triangles at the pad, or away from it for loads', () => {
    expect(hintConnectionTriangle([100, 50], 80, false)).toBe('M115 50L123 45L123 55Z')
    expect(hintConnectionTriangle([100, 50], 80, true)).toBe('M123 50L115 45L115 55Z')
    expect(hintConnectionTriangle([100, 50], 100, false)).toBe('M85 50L77 45L77 55Z')
    expect(hintConnectionTriangle([100, 50], 120, true, 10)).toBe('M82 50L90 45L90 55Z')
  })
  const boardPad = (number: string, layers: string[], x = 0): BoardPad => ({ net: 'V5', ref: 'J1', number, layers, x, y: 2, d: '' })
  it('keeps the copper of board pads and the first of each name', () => {
    const converted = boardPadsToFieldPads([
      boardPad('1', ['F.Paste'], 9), boardPad('1', ['F.Cu', 'F.Mask'], 1), boardPad('1', ['B.Cu'], 5), boardPad('2', ['*.Cu', '*.Mask']), boardPad('3', ['F&B.Cu']), boardPad('4', ['F.Mask']),
    ])
    expect(converted[0]).toEqual({ ref: 'J1', pad: '1', net: 'V5', at_mm: [1, 2], layers: ['F.Cu'], voltage: null, current: null })
    expect(converted.map(item => [item.pad, item.layers])).toEqual([['1', ['F.Cu']], ['2', ['*.Cu']], ['3', ['F.Cu', 'B.Cu']]])
  })
  it('stacks the copper layers at the heights of the field data', () => {
    const heights = (board: Parameters<typeof fallbackModelLayers>[0]) => fallbackModelLayers(board).map(layer => [layer.name, layer.model_z_mm])
    const twoLayers = [['F.Cu', 1.5275], ['B.Cu', 0.0175]]
    expect(heights(undefined)).toEqual(twoLayers)
    expect(heights({ tracks: [], zones: [], pads: [boardPad('1', ['*.Cu', 'F&B.Cu', 'F.Mask'])] })).toEqual(twoLayers)
    const track = (layer: string) => ({ net: '', layer, width: 1, d: '' })
    const board = { tracks: [track('B.Cu'), track('In2.Cu')], pads: [boardPad('1', ['F.Cu'])], zones: [track('In1.Cu'), track('B.Cu')] }
    expect(heights(board)).toEqual([['F.Cu', 1.5275], ['In1.Cu', 1.0125], ['In2.Cu', 0.4975], ['B.Cu', 0.0175]])
    expect(heights({ ...board, tracks: ['In10.Cu', 'In2.Cu'].map(track) }).map(([name]) => name)).toEqual(['F.Cu', 'In1.Cu', 'In2.Cu', 'In10.Cu', 'B.Cu'])
    expect(heights({ tracks: [track('F.Cu')], pads: [], zones: [] })).toEqual([['F.Cu', 0.0175]])
    expect(heights({ tracks: [track('F.Cu')], pads: [boardPad('1', ['*.Cu'])], zones: [] })).toEqual(twoLayers)
    expect(fallbackModelLayers(undefined)[0]).toMatchObject({ depth_mm: 0, thickness_mm: 0.035 })
  })
})

describe('result tags', () => {
  const bounds = { width: 600, height: 400 }
  const everywhere: TagBox = { x: 0, y: 0, ...bounds }
  const request = (kind: ResultTagRequest['kind'], id: string = kind, more: Partial<ResultTagRequest> = {}): ResultTagRequest => ({ id, kind, at: [300, 200], label: 'J1.1', ...more })
  const spread = (kind: ResultTagRequest['kind'], count: number) => Array.from({ length: count }, (_, index) => request(kind, `${kind}${index}`, { at: [300, 30 + index * 50] }))
  const ids = (tags: { id: string }[]) => tags.map(tag => tag.id)

  it('sizes tags by their chips and label', () => {
    const [tag] = placeResultTags([request('scope', 'a', { channels: [1, 2], mono: true })], [], bounds)
    expect(tag).toEqual({ id: 'a', kind: 'scope', x: 314, y: 210, width: 76, height: 20, channels: [1, 2], label: 'J1.1', mono: true })
    expect(placeResultTags([request('place')], [], bounds)[0]).toMatchObject({ width: 40, channels: [], mono: false })
  })
  it('goes by importance and stops at six', () => {
    expect(ids(placeResultTags([request('place'), request('generator'), request('scope')], [], bounds))).toEqual(['scope', 'generator', 'place'])
    expect(ids(placeResultTags([request('place'), request('generator'), request('probe')], [], bounds))).toEqual(['probe', 'generator', 'place'])
    expect(ids(placeResultTags([request('place', 'late', { at: [100, 100] }), ...spread('generator', 4), ...spread('scope', 3)], [], bounds)))
      .toEqual(['scope0', 'scope1', 'scope2', 'generator0', 'generator1', 'generator2'])
  })
  it('leaves out the place on narrow boards', () => {
    const requests = [request('scope'), request('place')]
    expect(ids(placeResultTags(requests, [], { width: 359, height: 400 }))).toEqual(['scope'])
    expect(ids(placeResultTags(requests, [], { width: 360, height: 400 }))).toEqual(['scope', 'place'])
  })
  it('tries the four sides of the point in turn', () => {
    const quadrants = Array.from({ length: 5 }, (_, index) => request('generator', String(index)))
    expect(placeResultTags(quadrants, [], bounds).map(({ x, y }) => [x, y])).toEqual([[314, 210], [314, 170], [246, 210], [246, 170]])
  })
  it('keeps two pixels between tags and obstacles', () => {
    const beside = (gap: number): TagBox => ({ x: 314 + 40 + gap, y: 210, width: 10, height: 20 })
    expect(placeResultTags([request('place')], [beside(2)], bounds)[0]).toMatchObject({ y: 210 })
    expect(placeResultTags([request('place')], [beside(1)], bounds)[0]).toMatchObject({ y: 170 })
  })
  it('drops all but scope tags where there is no room', () => {
    const requests = [request('place'), request('generator'), request('probe'), request('scope', 'a', { channels: [1] }), request('scope', 'b', { channels: [2] }), request('scope', 'end')]
    expect(placeResultTags(requests, [everywhere], bounds)).toMatchObject([{ id: 'a', label: '', width: 26 }, { id: 'b', label: '', channels: [2] }, { id: 'end', label: 'J1.1' }])
  })
  it('drops the place before the generator', () => {
    const taken: TagBox[] = [{ x: 0, y: 0, width: 600, height: 195 }, { x: 0, y: 200, width: 290, height: 200 }]
    expect(ids(placeResultTags([request('place'), request('generator')], taken, bounds))).toEqual(['generator'])
  })
  it('shrinks a scope tag into a gap, or else covers the least', () => {
    const gap: TagBox[] = [{ x: 342, y: 0, width: 258, height: 400 }, { x: 0, y: 0, width: 300, height: 400 }]
    expect(placeResultTags([request('scope', 'a', { channels: [1] })], gap, bounds)[0]).toMatchObject({ x: 314, y: 210, width: 26, label: '' })
    const leastAboveLeft: TagBox[] = [{ x: 300, y: 0, width: 300, height: 400 }, { x: 0, y: 200, width: 300, height: 200 }, { x: 246, y: 170, width: 16, height: 5 }]
    expect(placeResultTags([request('scope', 'a', { channels: [1] })], [...leastAboveLeft, { x: 260, y: 160, width: 4, height: 40 }], bounds)[0]).toMatchObject({ x: 260, y: 170, label: '' })
  })
  it('stays inside the bounds', () => {
    const corners: [number, number][] = [[-50, -50], [650, -50], [-50, 450], [650, 450]]
    for (const at of corners) {
      const [tag] = placeResultTags([request('scope', 'a', { at })], [], bounds)
      expect(tag.x).toBeGreaterThanOrEqual(4)
      expect(tag.y).toBeGreaterThanOrEqual(4)
      expect(tag.x + tag.width).toBeLessThanOrEqual(596)
      expect(tag.y + tag.height).toBeLessThanOrEqual(396)
    }
    expect(placeResultTags([request('scope', 'a', { label: 'x'.repeat(100) })], [], { width: 100, height: 28 })[0]).toMatchObject({ x: 7, y: 4, width: 89, label: 'xxxxxxxxxx…' })
    expect(placeResultTags([request('place', 'p', { at: [300, 200], aside: 28 })], [], bounds)[0]).toMatchObject({ x: 328, y: 228 })
    const shortened = placeResultTags([request('scope', 's', { label: 'LONG_NET_NAME_THAT_EXCEEDS_WIDTH' })], [], { width: 200, height: 100 })[0]
    expect(shortened.width).toBeLessThanOrEqual(192)
    expect(shortened.label.endsWith('…')).toBe(true)
    expect(placeResultTags([request('scope')], [], { width: 8, height: 400 })).toEqual([])
    expect(placeResultTags([request('scope')], [], { width: 400, height: 8 })).toEqual([])
  })
})
