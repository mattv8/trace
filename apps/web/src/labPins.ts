import { groupVisibleEvents, type FirmwareEvent } from './firmwareLive'

export type PinEvent = FirmwareEvent & { pin?: number; mv?: number }
export type PinLevel = 0 | 1 | 'Z' | 'X'
export type PinLabel = { name: string; kind?: 'led' | 'relay' | 'button'; active?: 0 | 1 }
export type DigitalLane = { key: string; gpio: number; kind: string; events: PinEvent[] }
export type AnalogLane = { key: string; pin: number; steps: { at_ns: number; mv: number }[] }

export const LANE_WORDS: Record<string, string> = { gpio: 'Set by the chip', input: 'From outside', feedback: 'Simulated feedback' }
const DIGITAL_KINDS = new Set(['gpio', 'input', 'feedback'])

export function buildLanes(events: PinEvent[], untilNs: number): { digital: DigitalLane[]; analog: AnalogLane[] } {
  const digital = groupVisibleEvents(events.filter(event => DIGITAL_KINDS.has(event.kind)), untilNs).channels
    .map(channel => ({ ...channel, key: `${channel.gpio}-${channel.kind}` }))
    .sort((a, b) => a.gpio - b.gpio || a.kind.localeCompare(b.kind))
  const analogByPin = new Map<number, AnalogLane>()
  for (const event of [...events].sort((a, b) => a.at_ns - b.at_ns)) {
    if (event.kind !== 'analog' || event.at_ns > untilNs || event.pin === undefined || event.mv === undefined) continue
    const lane = analogByPin.get(event.pin) ?? { key: `${event.pin}-analog`, pin: event.pin, steps: [] }
    lane.steps.push({ at_ns: event.at_ns, mv: event.mv })
    analogByPin.set(event.pin, lane)
  }
  return { digital, analog: [...analogByPin.values()].sort((a, b) => a.pin - b.pin) }
}

export function analogPath(steps: { at_ns: number; mv: number }[], untilNs: number, endNs: number): string {
  const visible = steps.filter(step => step.at_ns <= untilNs).sort((a, b) => a.at_ns - b.at_ns)
  const x = (time: number) => Math.max(0, Math.min(1000, 1000 * time / Math.max(1, endNs)))
  const y = (mv: number) => 28 - 24 * Math.max(0, Math.min(3300, mv)) / 3300
  if (!visible.length) return ''
  return visible.map((step, index) => index ? `H ${x(step.at_ns)} V ${y(step.mv)}` : `M ${x(step.at_ns)} ${y(step.mv)}`).join(' ')
    + ` H ${x(untilNs)}`
}

export function levelAt(events: PinEvent[], gpio: number, atNs: number, kind: 'gpio' | 'input' = 'gpio'): PinLevel | undefined {
  const latest = events.reduce<PinEvent | undefined>((found, event) =>
    event.gpio === gpio && event.kind === kind && event.at_ns <= atNs && (!found || event.at_ns >= found.at_ns) ? event : found, undefined)
  const level = latest?.level
  return level === 0 || level === 1 || level === 'Z' || level === 'X' ? level : undefined
}

export function voltageAt(events: PinEvent[], pin: number, atNs: number): number | undefined {
  return events.reduce<PinEvent | undefined>((found, event) =>
    event.kind === 'analog' && event.pin === pin && event.mv !== undefined && event.at_ns <= atNs && (!found || event.at_ns >= found.at_ns) ? event : found, undefined)?.mv
}

export function eventTimes(events: PinEvent[], endNs: number): number[] {
  return [...new Set(events.map(event => event.at_ns).filter(time => time <= endNs))].sort((a, b) => a - b)
}

export function previousTime(times: number[], atNs: number): number {
  return times.filter(time => time < atNs).reduce((latest, time) => Math.max(latest, time), 0)
}

export function nextTime(times: number[], atNs: number, endNs: number): number {
  return times.filter(time => time > atNs).reduce((earliest, time) => Math.min(earliest, time), endNs)
}

export function seconds(ns: number): string {
  return `${(ns / 1_000_000_000).toFixed(2)} s`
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

export function ticks(endNs: number, count: number): string[] {
  return Array.from({ length: count }, (_, index) => `${Number((endNs * index / Math.max(1, count - 1) / 1_000_000_000).toFixed(2))} s`)
}
