import { describe, expect, it } from 'vitest'
import type { FirmwareEvent } from './firmwareLive'
import { covers, eventsAt, extendOverview, extendStretch, inOrder, laneKey, lastEvents, loadOverview, loadPlace, loadStretch, MOST_EVENTS, timeAfter, timeBefore, type Stretch } from './pinRecord'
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
      const stretch = await loadPlace(server, placeNs, 1200 * S, signal)
      expect(covers(stretch, placeNs)).toBe(true)
      const byLane = (list: FirmwareEvent[]) => new Map(list.map(event => [laneKey(event), event]))
      expect(byLane(eventsAt(stretch, placeNs))).toEqual(byLane(lastEvents(events.filter(event => event.at_ns <= placeNs))))
    }
  })

  it('reads on past every event at the place, and keeps the last of them', async () => {
    const events = [gpio(1, 0), ...Array.from({ length: 1500 }, (_, index) => gpio(7, index % 2)), gpio(9, 1)]
    const stretch = await loadPlace(recordServer(events), 7, 10, signal)
    expect(stretch.events.filter(event => event.at_ns === 7)).toEqual([events[1500]])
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
    const stretch = await loadStretch(server, { fromNs: 0, toNs: 9, reachedNs: 6 }, signal, MOST_EVENTS) as Stretch
    events.push(gpio(8, 0))
    const longer = await extendStretch(server, stretch, { toNs: 9, reachedNs: 9 }, signal, MOST_EVENTS) as Stretch
    expect(longer.events).toEqual(events)
    expect(longer.knownNs).toBe(9)
    expect(server.requests).toEqual(['from 0', 'after 2'])
  })

  it('gives up at once when there are too many events', async () => {
    const events = busyRecord(50_000, 1200 * S)
    const server = recordServer(events)
    expect(await loadStretch(server, { fromNs: 0, toNs: 1200 * S, reachedNs: 1200 * S }, signal, 10_000)).toBeNull()
    expect(server.requests).toHaveLength(20)
  })

  it('asks for nothing more once it is not wanted', async () => {
    const abort = new AbortController()
    const server = recordServer(busyRecord(50_000, 1200 * S))
    const after = async (cursor: number) => { abort.abort(); return server.after(cursor, signal) }
    await expect(loadStretch({ ...server, after }, { fromNs: 0, toNs: 1200 * S, reachedNs: 1200 * S }, abort.signal, Infinity)).rejects.toThrow()
    expect(server.requests).toEqual(['from 0', 'after 512'])
  })

  it('takes events that were kept as they were seen in the order of time', () => {
    const [low, high, input, note] = [gpio(0, 0), gpio(9, 1), { ...gpio(2, 0, 4), kind: 'input' }, { at_ns: 9, kind: 'uart' }]
    const stored = [low, high, input, note]
    const events = inOrder(stored)
    expect(events).toEqual([low, input, high, note])
    expect(stored).toEqual([low, high, input, note])
    const stretch = { fromNs: 0, knownNs: Infinity, state: [], events, next: 0, more: false }
    for (const ns of [3, 5]) expect(eventsAt(stretch, ns)).toEqual([low, input])
    expect([timeAfter(stretch, 0), timeAfter(stretch, 2), timeBefore(stretch, 9)]).toEqual([2, 9, 2])
    expect(inOrder(events)).toBe(events)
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

  it('ends with the last of all events at its very end', async () => {
    const ties = Array.from({ length: 1300 }, (_, index) => gpio(9, index === 1299 ? 1 : 0))
    const overview = await loadOverview(recordServer([gpio(1, 1), ...ties]), { fromNs: 0, toNs: 9 }, signal)
    expect(overview.marks.at(-1)?.state).toEqual([gpio(9, 1)])
    const other = gpio(9, 1, 25)
    ties[600] = other
    const both = await loadOverview(recordServer([gpio(1, 1), ...ties]), { fromNs: 0, toNs: 9 }, signal)
    expect(both.marks.at(-1)?.state).toEqual(expect.arrayContaining([other, gpio(9, 1)]))
  })

  it('knows the change before its end, although the same pin changes at the very end', async () => {
    const events = [gpio(1, 1, 25), gpio(5, 0), gpio(7, 1), gpio(9, 0), gpio(9, 1), gpio(9, 0)]
    const overview = await loadOverview(recordServer(events), { fromNs: 0, toNs: 9 }, signal)
    expect([timeBefore(overview.end, 9), timeAfter(overview.end, 9)]).toEqual([7, undefined])
    expect(eventsAt(overview.end, 9)).toEqual(expect.arrayContaining([events[0], events[5]]))
    expect(covers(overview.end, 9)).toBe(true)
    events.push(gpio(12, 1), gpio(20, 0))
    const longer = await extendOverview(recordServer(events), overview, 12, signal)
    expect([timeBefore(longer.end, 12), timeAfter(longer.end, 12)]).toEqual([9, undefined])
  })

  it('takes in events that came at the time where it had ended', async () => {
    const events = [gpio(1, 1), gpio(9, 0)]
    const server = recordServer(events)
    const overview = await loadOverview(server, { fromNs: 0, toNs: 9 }, signal)
    events.push(gpio(9, 1))
    expect((await extendOverview(server, overview, 9, signal)).marks.at(-1)?.state).toEqual([gpio(9, 1)])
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
