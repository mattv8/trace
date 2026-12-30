import { groupVisibleEvents, type FirmwareEvent, type FirmwareMark } from './firmwareLive'
import type { TimeRange } from './pinDrawing'
import { laneKey } from './pinRecord'

/** Whether anything is known of what a run recorded. */
export type RecordState = 'loading' | 'failed' | 'known'
export const RECORD_WORDS = { loading: 'Loading the record…', failed: 'The record could not be loaded.' }

export type PinEvent = FirmwareEvent & { pin?: number; mv?: number }
export type PinLevel = 0 | 1 | 'Z' | 'X'
export type PinScale = { unit: string; factor: number; source_net?: string | null }
export type PinLabel = { name: string; kind?: 'led' | 'relay' | 'button' | 'analog'; active?: 0 | 1; order?: number; scale?: PinScale | null; scopeIndex?: 1 | 2 | 3 | 4; liveSettable?: boolean }

export function formatScaledVoltage(mv: number, scale?: PinScale | null): string | null {
  if (!scale) return null
  if (scale.unit === '%') return `${Math.round(mv * scale.factor)}%`
  if (scale.unit === 'V') return `${(mv * scale.factor).toFixed(2)} V${scale.source_net ? ` ${scale.source_net}` : ''}`
  return `${(mv * scale.factor).toFixed(2)} ${scale.unit}`
}
/** `isDriven`: the lane was seen at a level, or it changed where nobody can say how. */
export type DigitalLane = { key: string; gpio: number; kind: string; events: PinEvent[]; isDriven: boolean }
export type AnalogLane = { key: string; pin: number; events: PinEvent[] }
/** What the lanes are drawn from: marks first, then events one by one. */
export type PinPicture = {
  marks: FirmwareMark[]
  /** What held at the last mark, then every event after it. Empty if the marks are all there is. */
  events: PinEvent[]
  /** Nothing is known from here on. */
  knownNs: number
}

const LANE_WORDS: Record<string, string> = { gpio: 'Set by the chip', input: 'From outside', feedback: 'Simulated feedback' }
const NS_PER_S = 1_000_000_000
export const LIVE_WINDOW_NS = 60 * NS_PER_S
export const LIVE_SHORT_WINDOW_NS = 10 * NS_PER_S
export const LIVE_WINDOW_LENGTHS_NS = [LIVE_SHORT_WINDOW_NS, LIVE_WINDOW_NS]
const PART_LENGTHS_NS = [100 * NS_PER_S, 10 * NS_PER_S, NS_PER_S, NS_PER_S / 10]
const DIGITAL_KINDS = new Set(['gpio', 'input', 'feedback'])

export function laneWord(kind: string): string {
  return LANE_WORDS[kind] ?? kind
}

/** The lanes of the events, and those without any that the marks of the whole record name. */
export function buildLanes(events: PinEvent[], marks: FirmwareMark[]): { digital: DigitalLane[]; analog: AnalogLane[] } {
  const driven = drivenAtMarks(marks)
  const digital = new Map<string, DigitalLane>()
  const analog = new Map<number, AnalogLane>()
  for (const event of marks[marks.length - 1]?.state ?? []) {
    const key = laneKey(event)
    if (DIGITAL_KINDS.has(event.kind) && event.gpio !== undefined) digital.set(key, { key, gpio: event.gpio, kind: event.kind, events: [], isDriven: driven.has(key) })
    if (event.kind === 'analog' && event.pin !== undefined) analog.set(event.pin, { key, pin: event.pin, events: [] })
  }
  for (const channel of groupVisibleEvents(events.filter(event => DIGITAL_KINDS.has(event.kind)), Infinity).channels) {
    const key = `${channel.gpio}-${channel.kind}`
    digital.set(key, { ...channel, key, isDriven: driven.has(key) || channel.events.some(event => event.level === 0 || event.level === 1) })
  }
  for (const event of [...events].sort((a, b) => a.at_ns - b.at_ns)) {
    if (event.kind !== 'analog' || event.pin === undefined || event.mv === undefined) continue
    const lane = analog.get(event.pin) ?? { key: `${event.pin}-analog`, pin: event.pin, events: [] }
    lane.events.push(event)
    analog.set(event.pin, lane)
  }
  return {
    digital: [...digital.values()].sort((a, b) => a.gpio - b.gpio || a.kind.localeCompare(b.kind)),
    analog: [...analog.values()].sort((a, b) => a.pin - b.pin),
  }
}

function drivenAtMarks(marks: FirmwareMark[]): Set<string> {
  const driven = new Set<string>()
  const changedAt = new Map<string, number>()
  for (const event of marks.flatMap(mark => mark.state)) {
    const key = laneKey(event)
    if (event.level === 0 || event.level === 1 || (changedAt.get(key) ?? event.at_ns) !== event.at_ns) driven.add(key)
    changedAt.set(key, event.at_ns)
  }
  return driven
}

const ANALOG_BOTTOM = 50
const ANALOG_SPAN = 44
const ANALOG_MAX_MV = 3300

export function analogY56(mv: number): number {
  return ANALOG_BOTTOM - ANALOG_SPAN * Math.max(0, Math.min(ANALOG_MAX_MV, mv)) / ANALOG_MAX_MV
}

export function analogPath56(steps: { at_ns: number; mv: number }[], untilNs: number, endNs: number): string {
  const visible = steps.filter(step => step.at_ns <= untilNs).sort((a, b) => a.at_ns - b.at_ns)
  const x = (time: number) => Math.max(0, Math.min(1000, 1000 * time / Math.max(1, endNs)))
  if (!visible.length) return ''
  return visible.map((step, index) => index ? `H ${x(step.at_ns)} V ${analogY56(step.mv)}` : `M ${x(step.at_ns)} ${analogY56(step.mv)}`).join(' ')
    + ` H ${x(untilNs)}`
}

export function levelAt(events: PinEvent[], gpio: number, atNs: number, kind = 'gpio'): PinLevel | undefined {
  const latest = events.reduce<PinEvent | undefined>((found, event) =>
    event.gpio === gpio && event.kind === kind && event.at_ns <= atNs && (!found || event.at_ns >= found.at_ns) ? event : found, undefined)
  const level = latest?.level
  return level === 0 || level === 1 || level === 'Z' || level === 'X' ? level : undefined
}

export function voltageAt(events: PinEvent[], pin: number, atNs: number): number | undefined {
  return events.reduce<PinEvent | undefined>((found, event) =>
    event.kind === 'analog' && event.pin === pin && event.mv !== undefined && event.at_ns <= atNs && (!found || event.at_ns >= found.at_ns) ? event : found, undefined)?.mv
}

export function seconds(ns: number, digits = 2): string {
  return `${(ns / NS_PER_S).toFixed(digits)} s`
}

export function levelWord(level: PinLevel | undefined, label?: PinLabel, kind?: string): string {
  if (level === 'Z') return 'Not driven'
  if (level !== 0 && level !== 1) return 'Not known'
  if (label?.active !== undefined) {
    const active = level === label.active
    if (label.kind === 'led') return active ? 'On' : 'Off'
    if (label.kind === 'relay') return active ? 'Closed' : 'Open'
    if (label.kind === 'button' && kind === 'input') return active ? 'Pressed' : 'Released'
  }
  return level === 1 ? 'High' : 'Low'
}

export function ticks({ fromNs, toNs }: { fromNs: number; toNs: number }, count: number): string[] {
  const digits = toNs - fromNs < NS_PER_S ? 3 : 2
  return Array.from({ length: count }, (_, index) => `${Number(((fromNs + (toNs - fromNs) * index / Math.max(1, count - 1)) / NS_PER_S).toFixed(digits))} s`)
}

export type PinMode = 'live' | 'open' | 'ended'
type Extent = { mode: PinMode; axisNs: number; reachedNs: number }

/** The lengths of a part to choose from, those that are shorter than the record. */
export function partLengths(axisNs: number): number[] {
  return PART_LENGTHS_NS.filter(length => length < axisNs)
}

/** The stretch of chip time that the lanes show: the part with the place in it, or everything if no length was chosen. */
export function shownRange({ mode, axisNs, reachedNs }: Extent, partNs: number, placeNs: number, liveWindowNs?: number): TimeRange {
  if (mode === 'live') return { fromNs: Math.max(0, (liveWindowNs === undefined ? reachedNs : axisNs) - (liveWindowNs ?? LIVE_WINDOW_NS)), toNs: axisNs }
  if (!partNs || partNs >= axisNs) return { fromNs: 0, toNs: axisNs }
  const fromNs = Math.min(Math.floor(placeNs / partNs) * partNs, axisNs - partNs)
  return { fromNs, toNs: fromNs + partNs }
}

export function partWord(partNs: number): string {
  return `${partNs / NS_PER_S} s`
}
