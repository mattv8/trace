import { describe, expect, it } from 'vitest'
import type { FirmwareEvent } from './firmwareLive'
import { covers, eventsAt, extendOverview, extendStretch, laneKey, lastEvents, loadOverview, loadStretch, timeAfter, timeBefore } from './pinRecord'
import { busyRecord, recordServer } from './recordTestServer'

const S = 1_000_000_000
const { signal } = new AbortController()
const gpio = (at_ns: number, level: number, pin = 5): FirmwareEvent => ({ at_ns, kind: 'gpio', gpio: pin, level })

describe('a stretch of the record', () => {
  it('knows the same levels as the whole list at any place', async () => {
    const events = busyRecord(20_000, 1200 * S)
    const server = recordServer(events)
    for (let index = 0; index <= 200; index++) {
      const placeNs = Math.floor(index * 6.0001 * S) % (1200 * S)
      const stretch = await loadStretch(server, { fromNs: placeNs, toNs: placeNs, reachedNs: 1200 * S }, signal)
      expect(covers(stretch, placeNs)).toBe(true)
      const byLane = (list: FirmwareEvent[]) => new Map(list.map(event => [laneKey(event), event]))
      expect(byLane(eventsAt(stretch, placeNs))).toEqual(byLane(lastEvents(events.filter(event => event.at_ns <= placeNs))))
    }
  })

  it('reads on until every event at the place is known', async () => {
    const events = [gpio(1, 0), ...Array.from({ length: 1500 }, (_, index) => gpio(7, index % 2)), gpio(9, 1)]
    const stretch = await loadStretch(recordServer(events), { fromNs: 7, toNs: 7, reachedNs: 10 }, signal)
    expect(stretch.events.filter(event => event.at_ns === 7)).toHaveLength(1500)
    expect(eventsAt(stretch, 7)).toEqual([events[1500]])
  })

  it('covers its last time only if the server had no more events', () => {
    const stretch = { fromNs: 5, knownNs: 9, state: [], events: [], next: 0, more: true }
    expect([4, 5, 8, 9].map(ns => covers(stretch, ns))).toEqual([false, true, true, false])
    expect(covers({ ...stretch, more: false }, 9)).toBe(true)
  })

  it('goes on where it ended when the run went on', async () => {
    const events = [gpio(1, 0), gpio(5, 1)]
    const server = recordServer(events)
    const stretch = await loadStretch(server, { fromNs: 0, toNs: 9, reachedNs: 6 }, signal)
    events.push(gpio(8, 0))
    const longer = await extendStretch(server, stretch, { toNs: 9, reachedNs: 9 }, signal)
    expect(longer.events).toEqual(events)
    expect(longer.knownNs).toBe(9)
    expect(server.requests).toEqual(['from 0', 'after 2'])
  })

  it('finds the changes beside a place, also the one before its first event', () => {
    const stretch = { fromNs: 10, knownNs: 40, state: [gpio(3, 1), gpio(8, 0, 25)], events: [gpio(10, 0), gpio(10, 1), gpio(30, 0)], next: 0, more: false }
    expect([10, 11, 30, 31].map(ns => timeBefore(stretch, ns))).toEqual([8, 10, 10, 30])
    expect([10, 29, 30].map(ns => timeAfter(stretch, ns))).toEqual([30, 30, undefined])
    expect(timeBefore({ ...stretch, state: [] }, 10)).toBe(0)
  })
})

describe('an overview', () => {
  it('goes from what held at its start to what held at its end', async () => {
    const events = busyRecord(20_000, 1200 * S)
    const overview = await loadOverview(recordServer(events), { fromNs: 300 * S, toNs: 900 * S }, signal)
    expect(overview.events).toBe(events.filter(event => event.at_ns >= 300 * S && event.at_ns <= 900 * S).length)
    expect(overview.marks[0].at_ns).toBe(300 * S)
    expect(overview.marks.at(-1)?.at_ns).toBe(900 * S)
    const levels = (state: FirmwareEvent[]) => new Set(state.map(event => JSON.stringify(event)))
    expect(levels(overview.marks[0].state)).toEqual(levels(lastEvents(events.filter(event => event.at_ns < 300 * S))))
    expect(levels(overview.marks.at(-1)!.state)).toEqual(levels(lastEvents(events.filter(event => event.at_ns <= 900 * S))))
  })

  it('grows to the same as one that was loaded at the end', async () => {
    const all = busyRecord(30_000, 1200 * S)
    const events = all.slice(0, 15_000)
    const server = recordServer(events)
    let overview = await loadOverview(server, { fromNs: 0, toNs: events.at(-1)!.at_ns }, signal)
    events.push(...all.slice(15_000))
    overview = await extendOverview(server, overview, 1200 * S, signal)
    expect(overview.marks).toEqual((await loadOverview(server, { fromNs: 0, toNs: 1200 * S }, signal)).marks)
  })
})
