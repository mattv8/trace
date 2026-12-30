import type { FocusEvent, MutableRefObject, PointerEvent } from 'react'
import type { BoardGeometry, BoardPad } from './boardGeometry'
import type { FieldChannel, FieldPin, FieldQuantity } from './fieldApi'
import type { FieldConnection, FieldData, FieldHeader, FieldLayer, FieldPad, FieldPlace, FieldPlaceEnd, FieldPlaceKind, Point } from './fieldData'
import type { FlowTrack } from './fieldPicture'
import type { LabBench, LabSettings } from './lab'
import { outlineOf } from './copperPixels'
import { placeQuantity, placeValue } from './fieldTexts'
import { differenceOf } from './labChannels'
import { isCopper } from './layoutView'

export const HINT_COLLAPSE_GAP_PX = 24
export const HINT_CONNECTOR_MIN_PX = 40
export const HINT_SEGMENT_TICK_PX = 8
export const HINT_TARGET_DOT_PX = 3
export const HINT_TARGET_RADIUS_PX = 11
export const HINT_TRACK_MIN_PX = 4.5
export const HINT_OUTLINE_GAP_PX = 1.5
export const HINT_RESULT_PLACE_MIN_RADIUS_PX = 15
export const HINT_CONNECTION_OFFSET_PX = 15
export const HINT_DIFF_MIN_PX = 20
export const HINT_DIFF_CHIP_PX = 16
export const HINT_TAG_LAYOUT = { height: 20, margin: 4, padding: 6, charWidth: 7, chip: 14, chipGap: 3, labelGap: 5, aside: 14, above: 10 } as const
const HINT_CONNECTION_TRIANGLE_PX = 5
const HINT_TAG_NARROW_WIDTH_PX = 360
const HINT_MAX_RESULT_TAGS = 6
const HINT_MAX_DECLARED_NETS = 4
const HINT_MAX_DECLARED_TAGS = 4

export const midpointOf = (a: Point, b: Point): Point => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]

export function hintTrackHalfWidthPx(widthMm: number, pixelsPerMm: number): number {
  return Math.max(HINT_TRACK_MIN_PX, widthMm * pixelsPerMm) / 2 + HINT_OUTLINE_GAP_PX
}

export type ChannelNumber = FieldChannel['number']
export interface HintEnd {
  at: Point
  pin?: FieldPin
  layer?: string | null
  heightMm?: number | null
  net?: string
  label: string
  mono?: boolean
  channel?: ChannelNumber
}
export interface ResultHintScope {
  /** Such as "pad:J1.1" or "spot:b:1,2,0.5". */
  key: string
  kind: 'pad' | 'spot'
  pin?: FieldPin
  at?: Point
  heightMm?: number
  spotKind?: 'b' | 'e'
  /** Ascending. Empty where only a difference needs this end, because its own channel is hidden. */
  channels: ChannelNumber[]
  label: string
  mono: boolean
}
export interface ResultHintDiff {
  channel: ChannelNumber
  fromKey: string
  toKey: string
}
export interface ResultHintConnection {
  id: string
  kind: string
  pins: FieldPin[]
  isGenerator: boolean
  isLoad: boolean
}
export interface ResultHintPlace {
  id: string
  kind: FieldPlaceKind
  net: string
  layer: string | null
  heightMm?: number
  at: Point
  label: string
}
export interface ResultHintDeclaredProbe {
  id: string
  kind: 'net' | 'part'
  /** The net, or the reference of the part. */
  name: string
}
export type BoardHint =
  | { kind: 'pads'; pins: FieldPin[]; label: string; channel?: ChannelNumber; connectionId?: string }
  | { kind: 'point'; at: Point; layer?: string | null; heightMm?: number | null; label: string; mono?: boolean; channel?: ChannelNumber }
  | { kind: 'span'; from: HintEnd; to: HintEnd; collapsedLabel?: string; channels?: [ChannelNumber, ChannelNumber] }
  | { kind: 'segment'; from: Point; to: Point; widthMm: number; layer: string | null; label: string }
  | { kind: 'net'; net: string; at: Point; label: string }
  | { kind: 'result'; resultId: string; scope: ResultHintScope[]; diffs: ResultHintDiff[]; connections: ResultHintConnection[]; place: ResultHintPlace | null; declared: ResultHintDeclaredProbe[] }

export interface BoardHintStore {
  get(): BoardHint | null
  set(hint: BoardHint | null): void
  clear(expected?: BoardHint | null): void
  scheduleClear(expected?: BoardHint | null): void
  subscribe(listener: () => void): () => void
}

export function createBoardHintStore(clearDelayMs = 80): BoardHintStore {
  let current: BoardHint | null = null
  let timer: ReturnType<typeof setTimeout> | undefined
  const listeners = new Set<() => void>()
  const cancel = () => { clearTimeout(timer); timer = undefined }
  const notify = () => listeners.forEach(listener => listener())
  const clear = (expected?: BoardHint | null) => {
    cancel()
    if ((expected !== undefined && current !== expected) || current === null) return
    current = null
    notify()
  }
  return {
    get: () => current,
    set: hint => {
      cancel()
      if (hint === current) return
      current = hint
      notify()
    },
    clear,
    scheduleClear: expected => {
      if (expected !== undefined && current !== expected) return
      cancel()
      timer = setTimeout(() => clear(expected), clearDelayMs)
    },
    subscribe: listener => { listeners.add(listener); return () => { listeners.delete(listener) } },
  }
}

export function isFocusVisible(element: Element): boolean {
  try { return element.matches(':focus-visible') } catch { return true }
}

const pointerShown = new WeakMap<object, BoardHint>()
const focusShown = new WeakMap<object, BoardHint>()

type HintPointerHandlers = {
  onPointerEnter: (event: PointerEvent<HTMLElement>) => void
  onPointerLeave: (event: PointerEvent<HTMLElement>) => void
  onPointerCancel: (event: PointerEvent<HTMLElement>) => void
}
export type HintFocusHandlers = HintPointerHandlers & {
  onFocus: (event: FocusEvent<HTMLElement>) => void
  onBlur: (event: FocusEvent<HTMLElement>) => void
}
interface HintPropsOptions {
  focusable?: boolean
  disabled?: boolean
  trackRef?: MutableRefObject<BoardHint | null>
}

export function boardHintProps(store: BoardHintStore | null | undefined, resolve: () => BoardHint | null, options: HintPropsOptions & { focusable: true }): HintFocusHandlers
export function boardHintProps(store: BoardHintStore | null | undefined, resolve: () => BoardHint | null, options?: HintPropsOptions & { focusable?: false }): HintPointerHandlers
export function boardHintProps(store: BoardHintStore | null | undefined, resolve: () => BoardHint | null, options?: HintPropsOptions): HintPointerHandlers | HintFocusHandlers
export function boardHintProps(store: BoardHintStore | null | undefined, resolve: () => BoardHint | null, options?: HintPropsOptions): HintPointerHandlers | HintFocusHandlers {
  const show = (target: object, bucket: WeakMap<object, BoardHint>) => {
    if (!store || options?.disabled) return
    const hint = resolve()
    if (options?.trackRef) options.trackRef.current = hint
    if (hint) {
      bucket.set(target, hint)
      store.set(hint)
    } else {
      bucket.delete(target)
      store.clear()
    }
  }
  const leave = (target: object, bucket: WeakMap<object, BoardHint>, immediate: boolean) => {
    if (!store) return
    const owned = bucket.get(target)
    bucket.delete(target)
    if (!owned) return
    if (immediate) store.clear(owned)
    else store.scheduleClear(owned)
  }
  const pointer: HintPointerHandlers = {
    onPointerEnter: event => { if (event.pointerType !== 'touch') show(event.currentTarget, pointerShown) },
    onPointerLeave: event => { if (event.pointerType !== 'touch') leave(event.currentTarget, pointerShown, false) },
    onPointerCancel: event => leave(event.currentTarget, pointerShown, true),
  }
  return options?.focusable ? {
    ...pointer,
    onFocus: event => { if (isFocusVisible(event.currentTarget)) show(event.currentTarget, focusShown) },
    onBlur: event => leave(event.currentTarget, focusShown, false),
  } : pointer
}

export function padLookup(pads: readonly FieldPad[] | undefined, pin: FieldPin): FieldPad | undefined {
  return pads?.find(pad => pad.ref === pin[0] && pad.pad === pin[1])
}

export function hintForPlace(place: FieldPlace, header: Pick<FieldHeader, 'pads' | 'impedance'> | null | undefined): BoardHint | null {
  const point = (): BoardHint => ({ kind: 'point', at: place.at_mm, layer: place.layer, label: placeValue(place) })
  if (place.kind === 'drop') {
    if (!place.from || !place.to) return point()
    const end = (value: FieldPlaceEnd, prefix: string): HintEnd => {
      const pin: FieldPin | undefined = value.ref && value.pad ? [value.ref, value.pad] : undefined
      return { at: value.at_mm, pin, layer: (pin ? padLookup(header?.pads, pin)?.layers[0] : undefined) ?? place.layer, label: pin ? `${prefix} ${pin.join('.')}` : prefix, mono: true }
    }
    return { kind: 'span', from: end(place.from, 'from'), to: end(place.to, 'to') }
  }
  if (place.kind === 'gap' || place.kind === 'coupling') {
    if (!place.from || !place.to) return point()
    const from = place.from.at_mm, to = place.to.at_mm
    const distance = Math.hypot(to[0] - from[0], to[1] - from[1])
    return {
      kind: 'span',
      from: { at: from, label: `from ${place.net}`, mono: true, layer: place.layer, net: place.net },
      to: { at: to, label: place.other_net ? `to ${place.other_net}` : 'to', mono: true, layer: place.layer, net: place.other_net ?? undefined },
      collapsedLabel: `${place.net}${place.other_net ? ` to ${place.other_net}` : ''}, ${distance >= 0.005 ? `${Number(distance.toPrecision(2))}\u00a0mm` : placeValue(place)}`,
    }
  }
  if (place.kind === 'impedance') {
    const piece = header?.impedance.find(item => item.net === place.net && item.layer === place.layer &&
      Math.hypot((item.from_mm[0] + item.to_mm[0]) / 2 - place.at_mm[0], (item.from_mm[1] + item.to_mm[1]) / 2 - place.at_mm[1]) <= 0.05)
    const from = place.from?.at_mm ?? piece?.from_mm, to = place.to?.at_mm ?? piece?.to_mm
    return from && to ? { kind: 'segment', from, to, widthMm: piece?.width_mm ?? 0.25, layer: place.layer, label: `${placeValue(place)}${place.layer ? `, ${place.layer}` : ''}` } : point()
  }
  if (place.kind === 'loss') return { kind: 'net', net: place.net, at: place.at_mm, label: `${place.net}, whole net` }
  const height = place.kind === 'magnetic' ? /^(-?\d+(?:\.\d+)?)\s*mm\b/.exec(place.detail) : null
  return { kind: 'point', at: place.at_mm, layer: place.layer, heightMm: height ? Number(height[1]) : undefined, label: placeValue(place) }
}

export function hintForConnection(row: Pick<FieldConnection, 'id' | 'kind' | 'pads'>): BoardHint | null {
  if (!row.pads.length) return null
  return { kind: 'pads', pins: row.pads, label: `${row.pads.map(([ref, pad]) => `${ref}.${pad}`).join(', ')}, ${row.kind}`, connectionId: row.id }
}

export function hintForPin(pin: FieldPin, label?: string): BoardHint {
  return { kind: 'pads', pins: [pin], label: label ?? `${pin[0]}.${pin[1]}` }
}

function pinOfTrace(traceId: string): FieldPin | null {
  const match = /^[vi]:([^.]+)\.(.+)$/.exec(traceId)
  return match && [match[1], match[2]]
}

function spotOfTrace(traceId: string): { spotKind: 'b' | 'e'; at: Point; heightMm: number; label: string } | null {
  const match = /^([be]):([-\d.]+),([-\d.]+),([-\d.]+)$/.exec(traceId)
  if (!match) return null
  const [x, y, heightMm] = match.slice(2).map(Number)
  if (![x, y, heightMm].every(Number.isFinite)) return null
  return { spotKind: match[1] as 'b' | 'e', at: [x, y], heightMm, label: `${match[1].toUpperCase()} field, ${heightMm}\u00a0mm` }
}

interface TraceOptions {
  pads: readonly FieldPad[]
  channels: readonly FieldChannel[]
  channelNumber?: ChannelNumber
  reportNames?: ReadonlyMap<string, string | null>
}

export function hintForTrace(traceId: string, opts: TraceOptions): BoardHint | null {
  const diff = differenceOf(traceId)
  if (diff) {
    const end = (number: ChannelNumber): HintEnd | null => {
      const channel = opts.channels.find(item => item.number === number)
      if (!channel || channel.trace.startsWith('diff:')) return null
      const hint = hintForTrace(channel.trace, { ...opts, reportNames: undefined, channelNumber: number })
      if (hint?.kind === 'point') return { at: hint.at, layer: hint.layer, heightMm: hint.heightMm, label: hint.label }
      if (hint?.kind !== 'pads') return null
      const pad = padLookup(opts.pads, hint.pins[0])
      return pad ? { at: pad.at_mm, pin: hint.pins[0], layer: pad.layers[0], label: hint.label, mono: true } : null
    }
    const [first, second] = diff
    const from = end(second), to = end(first)
    return from && to ? { kind: 'span', from: { ...from, label: `from ${from.label}`, channel: second }, to: { ...to, label: `to ${to.label}`, channel: first }, channels: [second, first] } : null
  }
  if (/^[vi]:/.test(traceId)) {
    const pin = pinOfTrace(traceId)
    if (!pin || (opts.pads.length > 0 && !padLookup(opts.pads, pin))) return null
    return { kind: 'pads', pins: [pin], label: pin.join('.'), channel: opts.channelNumber }
  }
  const spot = spotOfTrace(traceId)
  if (spot) return { kind: 'point', at: spot.at, layer: null, heightMm: spot.heightMm, label: spot.label, channel: opts.channelNumber }
  const matches = [...(opts.reportNames ?? [])].filter(([, name]) => name === traceId)
  return matches.length === 1 ? hintForTrace(matches[0][0], { ...opts, reportNames: undefined }) : null
}

const PLACE_LABELS: Record<FieldPlaceKind, string> = {
  drop: 'Drop', density: 'Density', loss: 'Loss', detour: 'Detour', impedance: 'Impedance', gap: 'Gap', magnetic: 'B field', coupling: 'Coupling',
}

const placeKindLabel = (kind: FieldPlaceKind): string => PLACE_LABELS[kind]

export function resultPlaceLabel(place: FieldPlace): string {
  return `${placeKindLabel(place.kind)}${place.net ? `, ${place.net}` : ''} (${placeValue(place)})`
}

function scopeOfTrace(traceId: string): ResultHintScope | null {
  const pin = pinOfTrace(traceId)
  if (pin) return { key: `pad:${pin.join('.')}`, kind: 'pad', pin, channels: [], label: pin.join('.'), mono: true }
  const spot = spotOfTrace(traceId)
  return spot && { key: `spot:${spot.spotKind}:${spot.at.join()},${spot.heightMm}`, kind: 'spot', ...spot, channels: [], mono: false }
}

function scopeOfChannels(channels: readonly FieldChannel[]): { scope: ResultHintScope[]; diffs: ResultHintDiff[] } {
  const byKey = new Map<string, ResultHintScope>()
  const diffs: ResultHintDiff[] = []
  const shown = channels.filter(channel => channel.shown)
  for (const { trace, number } of shown) {
    const found = scopeOfTrace(trace)
    if (!found) continue
    const { channels: merged } = byKey.get(found.key) ?? found
    byKey.set(found.key, { ...found, channels: [...new Set([...merged, number])].sort((a, b) => a - b) })
  }
  const endOf = (number: ChannelNumber) => {
    const channel = channels.find(item => item.number === number)
    return channel ? scopeOfTrace(channel.trace) : null
  }
  for (const { trace, number } of shown) {
    const difference = differenceOf(trace)
    if (!difference) continue
    const [to, from] = difference.map(endOf)
    if (!from || !to) continue
    for (const end of [from, to]) if (!byKey.has(end.key)) byKey.set(end.key, end)
    diffs.push({ channel: number, fromKey: from.key, toKey: to.key })
  }
  return { scope: [...byKey.values()], diffs }
}

interface ResultHintInput {
  resultId: string
  channels: readonly FieldChannel[]
  connections: readonly FieldConnection[]
  places: readonly FieldPlace[]
  quantity: FieldQuantity
  selectedPlaceId?: string | null
}

export function hintForResult({ resultId, channels, connections: rows, places, quantity, selectedPlaceId }: ResultHintInput): BoardHint | null {
  const { scope, diffs } = scopeOfChannels(channels)
  const connections = rows.filter(({ pads }) => pads.length).map(({ id, kind, pads }): ResultHintConnection =>
    ({ id, kind, pins: pads, isGenerator: kind === 'generator', isLoad: kind === 'load' }))
  const found = places.find(place => selectedPlaceId != null ? place.id === selectedPlaceId : placeQuantity(place.kind) === quantity)
  const height = found?.kind === 'magnetic' ? /^(-?\d+(?:\.\d+)?)\s*mm\b/.exec(found.detail) : null
  const place = found ? { id: found.id, kind: found.kind, net: found.net, layer: found.layer, heightMm: height ? Number(height[1]) : undefined, at: found.at_mm, label: resultPlaceLabel(found) } : null
  if (!scope.length && !connections.length && !place) return null
  return { kind: 'result', resultId, scope, diffs, connections, place, declared: [] }
}

function declaredProbes(bench: LabBench, groundNet?: string): ResultHintDeclaredProbe[] {
  const declared: ResultHintDeclaredProbe[] = []
  const isGround = (net: string) => net === groundNet || /^[ADP]?GND/i.test(net)
  const add = (kind: ResultHintDeclaredProbe['kind'], name: string | undefined) => {
    const id = `${kind}:${name}`
    if (!name || declared.length >= HINT_MAX_DECLARED_TAGS || declared.some(probe => probe.id === id)) return
    if (kind === 'net' && (isGround(name) || declared.filter(probe => probe.kind === 'net').length >= HINT_MAX_DECLARED_NETS)) return
    declared.push({ id, kind, name })
  }
  for (const { ref, net, source } of bench.probes ?? []) {
    add('part', ref)
    add('net', net)
    if (source) add('net', bench.sources?.find(item => item.id === source)?.net ?? bench.elements?.find(item => item.id === source)?.net)
  }
  return declared
}

function declaredGenerator(settings: LabSettings | null | undefined): ResultHintConnection[] {
  const { gen_ref: ref, gen_pad: pad } = settings ?? {}
  if (typeof ref !== 'string' || typeof pad !== 'string' || !ref || !pad) return []
  return [{ id: 'generator', kind: 'generator', pins: [[ref, pad]], isGenerator: true, isLoad: false }]
}

interface DeclaredResultHintInput {
  resultId: string
  bench: LabBench | null | undefined
  settings: LabSettings | null | undefined
  groundNet?: string
}

/** What the bench of a result names, for a result without calculated fields. */
export function hintForDeclaredResult({ resultId, bench, settings, groundNet }: DeclaredResultHintInput): BoardHint | null {
  const declared = bench ? declaredProbes(bench, groundNet) : []
  const connections = declaredGenerator(settings)
  if (!declared.length && !connections.length) return null
  return { kind: 'result', resultId, scope: [], diffs: [], connections, place: null, declared }
}

/** The pads of "result" hints are left out, since every ring would crowd a dense board. */
export function hintPadKeys(hint: BoardHint | null): string[] {
  if (hint?.kind === 'result') return []
  const pins = hint?.kind === 'pads' ? hint.pins : hint?.kind === 'span' ? [hint.from.pin, hint.to.pin].filter((pin): pin is FieldPin => !!pin) : []
  return [...new Set(pins.map(pin => pin.join('.')))]
}

export function hintActiveChannels(hint: BoardHint | null): Set<ChannelNumber> {
  if (hint?.kind === 'result') return new Set()
  const channels = hint?.kind === 'span' ? hint.channels ?? [] : hint?.kind === 'pads' || hint?.kind === 'point' ? hint.channel === undefined ? [] : [hint.channel] : []
  return new Set(channels)
}

export function isPadFarSide(pad: Pick<FieldPad, 'layers'>, facing: 'F.Cu' | 'B.Cu', visibleLayers?: readonly string[]): boolean {
  if (visibleLayers && !pad.layers.some(layer => layer === '*.Cu' || visibleLayers.includes(layer))) return true
  return !pad.layers.includes('*.Cu') && !pad.layers.includes(facing)
}
export function isLayerFarSide(layer: string | null | undefined, facing: 'F.Cu' | 'B.Cu', visibleLayers?: readonly string[]): boolean {
  return !!layer && (!!visibleLayers && !visibleLayers.includes(layer) || layer !== facing)
}
export function sideSuffix(layer: string | null | undefined, farSide: boolean): string {
  return !farSide || !layer ? '' : `, ${layer === 'B.Cu' ? 'bottom' : layer === 'F.Cu' ? 'top' : layer}`
}

export function connectorGeometry(from: Point, to: Point, radius: number): { start: Point; end: Point; arrowPath: string } | null {
  const distance = Math.hypot(to[0] - from[0], to[1] - from[1])
  if (distance < HINT_CONNECTOR_MIN_PX) return null
  const ux = (to[0] - from[0]) / distance, uy = (to[1] - from[1]) / distance
  const start: Point = [from[0] + ux * (radius + 2), from[1] + uy * (radius + 2)]
  const tip: Point = [to[0] - ux * (radius + 2), to[1] - uy * (radius + 2)]
  const end: Point = [to[0] - ux * (radius + 8), to[1] - uy * (radius + 8)]
  return { start, end, arrowPath: `M${tip[0]} ${tip[1]} L${end[0] - uy * 4} ${end[1] + ux * 4} L${end[0] + uy * 4} ${end[1] - ux * 4} Z` }
}

export function clampEdgePin(point: Point, size: { width: number; height: number }, margin = 8): { at: Point; angleRad: number; arrowPath: string } | null {
  if (point[0] >= 0 && point[0] <= size.width && point[1] >= 0 && point[1] <= size.height) return null
  if (size.width <= margin * 2 || size.height <= margin * 2) return null
  const center: Point = [size.width / 2, size.height / 2]
  const dx = point[0] - center[0], dy = point[1] - center[1]
  const scale = Math.min(dx ? (size.width / 2 - margin) / Math.abs(dx) : Infinity, dy ? (size.height / 2 - margin) / Math.abs(dy) : Infinity)
  const at: Point = [center[0] + dx * scale, center[1] + dy * scale]
  const angleRad = Math.atan2(dy, dx), ux = Math.cos(angleRad), uy = Math.sin(angleRad)
  const tip: Point = [at[0] + ux * 5, at[1] + uy * 5]
  const base: Point = [at[0] - ux * 4, at[1] - uy * 4]
  return { at, angleRad, arrowPath: `M${tip[0]} ${tip[1]} L${base[0] - uy * 3} ${base[1] + ux * 3} L${base[0] + uy * 3} ${base[1] - ux * 3} Z` }
}

export interface NetHintSegment { from: Point; to: Point; layer: string; widthMm: number }
export function netHintSegments(net: string, tracks: readonly FlowTrack[], data: FieldData | null): NetHintSegment[] {
  const found = tracks.filter(track => track.net === net)
  if (found.length) return found
  const pieces = data?.header.impedance.filter(piece => piece.net === net).map(piece => ({ from: piece.from_mm, to: piece.to_mm, layer: piece.layer, widthMm: piece.width_mm })) ?? []
  if (pieces.length) return pieces
  return data?.copper.flatMap(item => {
    if (item.form !== 'mesh' || item.net !== net) return []
    const edges = outlineOf(item), segments: NetHintSegment[] = []
    for (let i = 0; i < edges.length; i += 2) {
      const a = edges[i] * 2, b = edges[i + 1] * 2
      segments.push({ from: [item.positions[a], item.positions[a + 1]], to: [item.positions[b], item.positions[b + 1]], layer: item.layer, widthMm: 0 })
    }
    return segments
  }) ?? []
}

/** A triangle beside a pad, on its side away from the middle: towards the pad where current enters the board, away from it at a load. */
export function hintConnectionTriangle(at: Point, middle: number, isLoad: boolean, offsetPx = HINT_CONNECTION_OFFSET_PX): string {
  const outward = at[0] > middle ? 1 : -1
  const near = at[0] + outward * offsetPx, far = near + outward * HINT_CONNECTION_TRIANGLE_PX * 1.6
  const [tip, base] = isLoad ? [far, near] : [near, far]
  return `M${tip} ${at[1]}L${base} ${at[1] - HINT_CONNECTION_TRIANGLE_PX}L${base} ${at[1] + HINT_CONNECTION_TRIANGLE_PX}Z`
}

/** Pads with copper, the first of each name. Wildcards such as "*.Cu" stay as they are; "F&B.Cu" expands to both outer layers. */
export function boardPadsToFieldPads(pads: readonly BoardPad[]): FieldPad[] {
  const byName = new Map<string, FieldPad>()
  for (const { ref, number, net, x, y, layers } of pads) {
    const copper = [...new Set(layers.flatMap(layer => layer === 'F&B.Cu' ? ['F.Cu', 'B.Cu'] : layer.endsWith('.Cu') ? [layer] : []))]
    const name = `${ref}.${number}`
    if (copper.length && !byName.has(name)) byName.set(name, { ref, pad: number, net, at_mm: [x, y], layers: copper, voltage: null, current: null })
  }
  return [...byName.values()]
}

// As in tracecad/fields/picture.py: KiCad's 3D model of a board without a stack.
const FACE_MM = 1.545
const MODEL_COPPER_MM = 0.035

function stackRank(layer: string): number {
  return layer === 'F.Cu' ? 0 : layer === 'B.Cu' ? Infinity : Number(layer.slice('In'.length, -'.Cu'.length))
}

/** The copper layers of a board without field data, at the heights that the field data would give them. */
export function fallbackModelLayers(board: Pick<BoardGeometry, 'tracks' | 'pads' | 'zones'> | undefined): FieldLayer[] {
  const raw = board ? [...board.tracks.map(track => track.layer), ...board.pads.flatMap(pad => pad.layers), ...board.zones.map(zone => zone.layer)] : []
  const used = raw.flatMap(layer => layer === '*.Cu' || layer === 'F&B.Cu' ? ['F.Cu', 'B.Cu'] : [layer])
  const found = [...new Set(used.filter(isCopper))].sort((a, b) => stackRank(a) - stackRank(b))
  const names = found.length ? found : ['F.Cu', 'B.Cu']
  const last = names.length - 1, step = FACE_MM / Math.max(last, 1)
  return names.map((name, index) => {
    const bottom = index === last ? 0 : step * (last - index) - MODEL_COPPER_MM
    return { name, depth_mm: 0, thickness_mm: MODEL_COPPER_MM, model_z_mm: Number((bottom + MODEL_COPPER_MM / 2).toFixed(4)) }
  })
}

export interface TagBox { x: number; y: number; width: number; height: number }
export interface ResultTagRequest { id: string; kind: 'scope' | 'generator' | 'place' | 'probe'; at: Point; label: string; channels?: ChannelNumber[]; mono?: boolean; aside?: number }
export interface PlacedResultTag extends TagBox { id: string; kind: ResultTagRequest['kind']; channels: ChannelNumber[]; label: string; mono: boolean }
type TagBounds = Pick<TagBox, 'width' | 'height'>

const TAG_PRIORITY: Record<ResultTagRequest['kind'], number> = { scope: 0, probe: 0, generator: 1, place: 2 }
const TAG_CLEARANCE_PX = 2

function tagFixedWidth(chips: number, hasLabel: boolean): number {
  const chipsWidth = chips ? chips * (HINT_TAG_LAYOUT.chip + HINT_TAG_LAYOUT.chipGap) - HINT_TAG_LAYOUT.chipGap : 0
  return HINT_TAG_LAYOUT.padding * 2 + chipsWidth + (chips && hasLabel ? HINT_TAG_LAYOUT.labelGap : 0)
}

function resultTagWidth(label: string, chips: number): number {
  return tagFixedWidth(chips, label.length > 0) + label.length * HINT_TAG_LAYOUT.charWidth
}

function fitTagLabel(label: string, chips: number, maxWidth: number): string {
  if (!label || resultTagWidth(label, chips) <= maxWidth) return label
  const chars = Math.max(0, Math.floor((maxWidth - tagFixedWidth(chips, true)) / HINT_TAG_LAYOUT.charWidth) - 1)
  return chars > 0 ? `${label.slice(0, chars)}…` : ''
}

/** The shared area, where a box also covers a small clearance around it. */
function overlapArea(box: TagBox, taken: TagBox): number {
  const width = Math.min(box.x + box.width, taken.x + taken.width + TAG_CLEARANCE_PX) - Math.max(box.x, taken.x - TAG_CLEARANCE_PX)
  const height = Math.min(box.y + box.height, taken.y + taken.height + TAG_CLEARANCE_PX) - Math.max(box.y, taken.y - TAG_CLEARANCE_PX)
  return Math.max(0, width) * Math.max(0, height)
}

/** The first of the four places around the point that is free, or else the one that covers the least. */
function bestTagFit({ id, kind, at, label, channels = [], mono = false, aside }: ResultTagRequest, taken: readonly TagBox[], bounds: TagBounds): { tag: PlacedResultTag; overlap: number } {
  const maxWidth = bounds.width - HINT_TAG_LAYOUT.margin * 2
  const shownLabel = fitTagLabel(label, channels.length, maxWidth)
  const width = Math.min(resultTagWidth(shownLabel, channels.length), maxWidth), height = HINT_TAG_LAYOUT.height
  const offsetAside = Math.max(HINT_TAG_LAYOUT.aside, aside ?? 0)
  const offsetAbove = Math.max(HINT_TAG_LAYOUT.above, aside ?? 0)
  const right = at[0] + offsetAside, left = at[0] - width - offsetAside
  const below = at[1] + offsetAbove, above = at[1] - height - offsetAbove
  const fits = [[right, below], [right, above], [left, below], [left, above]].map(([wantedX, wantedY]) => {
    const x = Math.max(HINT_TAG_LAYOUT.margin, Math.min(wantedX, bounds.width - width - HINT_TAG_LAYOUT.margin))
    const y = Math.max(HINT_TAG_LAYOUT.margin, Math.min(wantedY, bounds.height - height - HINT_TAG_LAYOUT.margin))
    const tag = { id, kind, x, y, width, height, channels, label: shownLabel, mono }
    return { tag, overlap: taken.reduce((area, box) => area + overlapArea(tag, box), 0) }
  })
  return fits.reduce((best, fit) => fit.overlap < best.overlap ? fit : best)
}

function placeResultTag(request: ResultTagRequest, taken: readonly TagBox[], bounds: TagBounds): PlacedResultTag | null {
  const { tag, overlap } = bestTagFit(request, taken, bounds)
  if (!overlap) return tag
  if (request.kind !== 'scope') return null
  return request.channels?.length ? bestTagFit({ ...request, label: '' }, taken, bounds).tag : tag
}

/** Places tags by importance. Where there is no room, scope tags shrink to their channel numbers and all others are left out. */
export function placeResultTags(requests: readonly ResultTagRequest[], obstacles: readonly TagBox[], bounds: TagBounds): PlacedResultTag[] {
  if (bounds.width <= HINT_TAG_LAYOUT.margin * 2 || bounds.height < HINT_TAG_LAYOUT.height + HINT_TAG_LAYOUT.margin * 2) return []
  const isNarrow = bounds.width < HINT_TAG_NARROW_WIDTH_PX
  const ordered = requests.filter(({ kind }) => !isNarrow || kind !== 'place').sort((a, b) => TAG_PRIORITY[a.kind] - TAG_PRIORITY[b.kind])
  const placed: PlacedResultTag[] = []
  for (const request of ordered) {
    if (placed.length === HINT_MAX_RESULT_TAGS) break
    const tag = placeResultTag(request, [...obstacles, ...placed], bounds)
    if (tag) placed.push(tag)
  }
  return placed
}
