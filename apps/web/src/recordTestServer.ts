import type { FirmwareEvent, FirmwareMark } from './firmwareLive'
import type { RecordSource } from './pinRecord'

const EVENTS_PER_PAGE = 512
const EVENTS_PER_MARK = 4096

/** Answers like the server about a list of events that a test may let grow. Cursors count events from 1. */
export function recordServer(events: FirmwareEvent[]): RecordSource & { requests: string[] } {
  const requests: string[] = []
  const page = (start: number) => {
    const found = events.slice(start, start + EVENTS_PER_PAGE)
    return { events: found, next: start + found.length, more: start + found.length < events.length }
  }
  const firstAt = (ns: number) => {
    const index = events.findIndex(event => event.at_ns >= ns)
    return index < 0 ? events.length : index
  }
  const addLevel = (state: Map<string, FirmwareEvent>, event: FirmwareEvent) => {
    const key = event.kind === 'reset' ? 'reset'
      : ['gpio', 'input', 'feedback', 'analog'].includes(event.kind) ? `${event.kind}:${event.gpio ?? event.pin}` : null
    if (key !== null) { state.delete(key); state.set(key, event) }
  }
  const stateBefore = (end: number): FirmwareEvent[] => {
    const state = new Map<string, FirmwareEvent>()
    for (const event of events.slice(0, end)) addLevel(state, event)
    return [...state.values()]
  }
  const marks = (): FirmwareMark[] => {
    const result: FirmwareMark[] = []
    const state = new Map<string, FirmwareEvent>()
    for (let index = 0; index < events.length; index++) {
      const event = events[index]
      addLevel(state, event)
      const seq = index + 1
      if (seq % EVENTS_PER_MARK === 0) result.push({ seq, at_ns: event.at_ns, state: [...state.values()] })
    }
    return result
  }
  return {
    requests,
    after: async cursor => { requests.push(`after ${cursor}`); return page(cursor) },
    from: async ns => {
      requests.push(`from ${ns}`)
      const start = firstAt(ns)
      return { ...page(start), state: stateBefore(start) }
    },
    marks: async ({ fromNs, toNs }) => {
      requests.push(`marks ${fromNs} ${toNs}`)
      const all = marks()
      const first = Math.max(0, all.filter(mark => mark.at_ns <= fromNs).length - 1)
      return { marks: all.slice(first).filter(mark => mark.at_ns <= toNs), events: events.filter(event => event.at_ns >= fromNs && event.at_ns <= toNs).length }
    },
  }
}

const S = 1_000_000_000

/** A lamp that changes every few milliseconds, a relay that changes every minute, and a voltage. */
export function busyRecord(count: number, endNs: number): FirmwareEvent[] {
  const step = Math.floor(endNs / count)
  const events: FirmwareEvent[] = [{ at_ns: 0, kind: 'gpio', gpio: 25, level: 0 }, { at_ns: 0, kind: 'analog', pin: 34, mv: 100 }]
  for (let index = 2, relay = 0; index < count; index++) {
    const at_ns = index * step
    const minute = Math.floor(at_ns / (60 * S))
    if (minute > relay) {
      relay = minute
      events.push({ at_ns, kind: 'gpio', gpio: 25, level: relay % 2 })
    } else events.push({ at_ns, kind: 'gpio', gpio: 5, level: index % 2 })
  }
  return events
}
