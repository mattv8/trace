import { afterEach, describe, expect, it, vi } from 'vitest'
import type { FocusEvent, PointerEvent } from 'react'
import type { FieldChannel } from './fieldApi'
import type { FieldData, FieldImpedance, FieldMesh, FieldPad } from './fieldData'
import { testPlace } from './fieldTestView'
import {
  boardHintProps, clampEdgePin, connectorGeometry, createBoardHintStore, hintActiveChannels, hintForConnection,
  hintForPin, hintForPlace, hintForTrace, hintPadKeys, hintTrackHalfWidthPx, isLayerFarSide, isPadFarSide, netHintSegments, sideSuffix,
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
    vi.advanceTimersByTime(79)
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
    expect(netHintSegments('V5', [], data)).toMatchObject([{ widthMm: 0.4 }])
    expect(netHintSegments('V5', [], { ...data, header: { ...data.header, impedance: [] } })).toHaveLength(3)
    expect(netHintSegments('missing', [], data)).toEqual([])
  })
})
