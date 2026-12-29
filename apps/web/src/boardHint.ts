import type { FocusEvent, MutableRefObject, PointerEvent } from 'react'
import type { FieldChannel, FieldPin } from './fieldApi'
import type { FieldConnection, FieldData, FieldHeader, FieldPad, FieldPlace, FieldPlaceEnd, Point } from './fieldData'
import type { FlowTrack } from './fieldPicture'
import { outlineOf } from './copperPixels'
import { placeValue } from './fieldTexts'
import { differenceOf } from './labChannels'

export const HINT_COLLAPSE_GAP_PX = 24
export const HINT_CONNECTOR_MIN_PX = 40
export const HINT_SEGMENT_TICK_PX = 8
export const HINT_TARGET_DOT_PX = 3
export const HINT_TARGET_RADIUS_PX = 11
export const HINT_TRACK_MIN_PX = 4.5
export const HINT_OUTLINE_GAP_PX = 1.5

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
export type BoardHint =
  | { kind: 'pads'; pins: FieldPin[]; label: string; channel?: ChannelNumber; connectionId?: string }
  | { kind: 'point'; at: Point; layer?: string | null; heightMm?: number | null; label: string; mono?: boolean; channel?: ChannelNumber }
  | { kind: 'span'; from: HintEnd; to: HintEnd; collapsedLabel?: string; channels?: [ChannelNumber, ChannelNumber] }
  | { kind: 'segment'; from: Point; to: Point; widthMm: number; layer: string | null; label: string }
  | { kind: 'net'; net: string; at: Point; label: string }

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
      cancel()
      timer = setTimeout(() => clear(expected), clearDelayMs)
    },
    subscribe: listener => { listeners.add(listener); return () => { listeners.delete(listener) } },
  }
}

function isFocusVisible(element: Element): boolean {
  try { return element.matches(':focus-visible') } catch { return true }
}

const pointerShown = new WeakMap<object, BoardHint>()
const focusShown = new WeakMap<object, BoardHint>()

type HintPointerHandlers = {
  onPointerEnter: (event: PointerEvent<HTMLElement>) => void
  onPointerLeave: (event: PointerEvent<HTMLElement>) => void
  onPointerCancel: (event: PointerEvent<HTMLElement>) => void
}
type HintFocusHandlers = HintPointerHandlers & {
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
    const name = traceId.slice(2), dot = name.indexOf('.')
    const ref = name.slice(0, dot), pad = name.slice(dot + 1)
    if (dot < 0 || !ref || !pad || (opts.pads.length > 0 && !padLookup(opts.pads, [ref, pad]))) return null
    return { kind: 'pads', pins: [[ref, pad]], label: `${ref}.${pad}`, channel: opts.channelNumber }
  }
  const match = /^([be]):([-\d.]+),([-\d.]+),([-\d.]+)$/.exec(traceId)
  if (match) {
    const [, kind, x, y, height] = match
    const values = [Number(x), Number(y), Number(height)]
    if (values.some(value => !Number.isFinite(value))) return null
    return { kind: 'point', at: [values[0], values[1]], layer: null, heightMm: values[2], label: `${kind.toUpperCase()} field, ${values[2]}\u00a0mm`, channel: opts.channelNumber }
  }
  const matches = [...(opts.reportNames ?? [])].filter(([, name]) => name === traceId)
  return matches.length === 1 ? hintForTrace(matches[0][0], { ...opts, reportNames: undefined }) : null
}

export function hintPadKeys(hint: BoardHint | null): string[] {
  const pins = hint?.kind === 'pads' ? hint.pins : hint?.kind === 'span' ? [hint.from.pin, hint.to.pin].filter((pin): pin is FieldPin => !!pin) : []
  return [...new Set(pins.map(pin => pin.join('.')))]
}

export function hintActiveChannels(hint: BoardHint | null): Set<ChannelNumber> {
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
