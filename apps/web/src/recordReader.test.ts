import { describe, expect, it, vi } from 'vitest'
import { eventsAt, laneKey, lastEvents, timeAfter, timeBefore } from './pinRecord'
import { RecordReader } from './recordReader'
import { busyRecord, recordServer } from './recordTestServer'

const S = 1_000_000_000
const END = 1200 * S
const range = (from: number, to: number) => ({ fromNs: from * S, toNs: to * S })

function setup(count = 60_000) {
  const events = busyRecord(count, END)
  const server = recordServer(events)
  const reader = new RecordReader(server, () => {})
  return { events, server, reader }
}

describe('reading a long record', () => {
  it('loads what holds at a place, and what comes next when the place is about to leave it', async () => {
    const { events, server, reader } = setup()
    reader.want({ part: null, placeNs: 600 * S, reachedNs: END, count: 0 })
    await vi.waitFor(() => expect(reader.place(600 * S)).toBeDefined())
    const known = eventsAt(reader.place(600 * S)!, 600 * S)
    expect(new Map(known.map(event => [laneKey(event), event]))).toEqual(new Map(lastEvents(events.filter(event => event.at_ns <= 600 * S)).map(event => [laneKey(event), event])))
    expect(server.requests).toHaveLength(1)
    const { knownNs } = reader.place(600 * S)!
    expect(reader.place(knownNs)).toBeUndefined()
    reader.want({ part: null, placeNs: knownNs - 1, reachedNs: END, count: 0 })
    await vi.waitFor(() => expect(reader.place(knownNs)).toBeDefined())
  })

  it('loads every event of a part, and marks of a part with too many', async () => {
    const { events, reader } = setup()
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: END, count: 0 })
    await vi.waitFor(() => expect(reader.part(range(100, 200))).toBeDefined())
    const part = reader.part(range(100, 200))!
    expect('stretch' in part && part.stretch.events.filter(event => event.at_ns <= 200 * S)).toEqual(events.filter(event => event.at_ns >= 100 * S && event.at_ns <= 200 * S))
    expect(reader.place(150 * S)).toBe('stretch' in part && part.stretch)
    reader.want({ part: range(0, 600), placeNs: null, reachedNs: END, count: 0 })
    await vi.waitFor(() => expect(reader.part(range(0, 600))).toHaveProperty('overview'))
  })

  it('skips the places that a slider only passed', async () => {
    const { server, reader } = setup()
    for (let place = 1; place <= 50; place++) reader.want({ part: null, placeNs: place * 10 * S, reachedNs: END, count: 0 })
    await vi.waitFor(() => expect(reader.place(500 * S)).toBeDefined())
    expect(server.requests).toEqual([`from ${10 * S}`, `from ${500 * S}`])
  })

  it('goes on with a part when the run went on', async () => {
    const all = busyRecord(12_000, END)
    const events = all.filter(event => event.at_ns < 105 * S)
    const reader = new RecordReader(recordServer(events), () => {})
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: 105 * S, count: 1 })
    await vi.waitFor(() => expect(reader.part(range(100, 200))).toBeDefined())
    events.push(...all.filter(event => event.at_ns >= 105 * S && event.at_ns < 130 * S))
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: 130 * S, count: 2 })
    await vi.waitFor(() => {
      const part = reader.part(range(100, 200))!
      expect('stretch' in part && [part.stretch.knownNs, part.stretch.events]).toEqual([130 * S, events.filter(event => event.at_ns >= 100 * S)])
    })
  })

  it('turns to marks as soon as a part has too many events', async () => {
    const all = busyRecord(100_000, 100 * S).map(event => ({ ...event, at_ns: event.at_ns + 100 * S }))
    const events = all.filter(event => event.at_ns < 101 * S)
    const server = recordServer(events)
    const reader = new RecordReader(server, () => {})
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: 101 * S, count: 1 })
    await vi.waitFor(() => expect(reader.part(range(100, 200))).toHaveProperty('stretch'))
    events.push(...all.filter(event => event.at_ns >= 101 * S && event.at_ns < 199 * S))
    const before = server.requests.length
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: 199 * S, count: 2 })
    await vi.waitFor(() => expect(reader.part(range(100, 200))).toHaveProperty('overview'))
    expect(server.requests.length - before).toBeLessThan(25)
  })

  it('goes on to what is wanted now when an older request fails, and does not name that failure', async () => {
    const server = recordServer(busyRecord(20_000, END))
    let fail!: (error: Error) => void
    const from = vi.fn((ns: number, signal: AbortSignal) => ns === 5 * S ? new Promise<never>((_, reject) => { fail = reject }) : server.from(ns, signal))
    const reader = new RecordReader({ ...server, from }, () => {})
    reader.want({ part: null, placeNs: 5 * S, reachedNs: END, count: 0 })
    reader.want({ part: null, placeNs: 900 * S, reachedNs: END, count: 0 })
    fail(new Error('old'))
    await vi.waitFor(() => expect(reader.place(900 * S)).toBeDefined())
    expect(reader.placeProblem(900 * S)).toBeNull()
  })

  it('names a failure of what is wanted now until it is tried again', async () => {
    const server = recordServer(busyRecord(20_000, END))
    let isDown = true
    const reader = new RecordReader({ ...server, from: (ns, signal) => isDown ? Promise.reject(new Error('down')) : server.from(ns, signal) }, () => {})
    reader.want({ part: range(100, 200), placeNs: S, reachedNs: END, count: 0 })
    await vi.waitFor(() => { expect(reader.placeProblem(S)).toEqual(new Error('down')); expect(reader.partProblem(range(100, 200))).toEqual(new Error('down')) })
    isDown = false
    reader.retry()
    expect([reader.placeProblem(S), reader.partProblem(range(100, 200))]).toEqual([null, null])
    await vi.waitFor(() => { expect(reader.place(S)).toBeDefined(); expect(reader.part(range(100, 200))).toBeDefined() })
    expect([reader.placeProblem(S), reader.partProblem(range(100, 200))]).toEqual([null, null])
  })

  it('looks again for the next event when the record went on', async () => {
    const change = (at_ns: number, level: number) => ({ at_ns, kind: 'gpio', gpio: 5, level })
    const events = [change(1, 1)]
    const server = recordServer(events)
    const reader = new RecordReader(server, () => {})
    const request = { part: null, placeNs: 2, reachedNs: 5, count: 1 }
    reader.want(request)
    await vi.waitFor(() => expect(reader.isNextKnown(2)).toBe(true))
    reader.want({ ...request, reachedNs: 7 })
    expect(server.requests).toHaveLength(1)
    events.push(change(6, 0))
    reader.want({ ...request, reachedNs: 10, count: 2 })
    expect(reader.isNextKnown(2)).toBe(false)
    expect(reader.place(2)).toBeDefined()
    await vi.waitFor(() => expect(reader.isNextKnown(2)).toBe(true))
    expect(timeAfter(reader.place(2)!, 2)).toBe(6)
  })

  it.each([105, 200])('takes in events that came at %i s, the time that was reached when a part was loaded', async reached => {
    const change = (level: number) => ({ at_ns: reached * S, kind: 'gpio', gpio: 5, level })
    const events = [change(0)]
    const reader = new RecordReader(recordServer(events), () => {})
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: reached * S, count: 1 })
    await vi.waitFor(() => expect(reader.part(range(100, 200))).toBeDefined())
    events.push(change(1))
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: reached * S, count: 2 })
    await vi.waitFor(() => expect(reader.part(range(100, 200))).toMatchObject({ stretch: { events } }))
  })

  it('knows the next event beyond a part, although the part was loaded before it came', async () => {
    const change = (seconds: number, level: number) => ({ at_ns: seconds * S, kind: 'gpio', gpio: 5, level })
    const events = [change(150, 1)]
    const server = recordServer(events)
    const reader = new RecordReader(server, () => {})
    reader.want({ part: range(100, 200), placeNs: 160 * S, reachedNs: 210 * S, count: 1 })
    await vi.waitFor(() => expect(reader.isNextKnown(160 * S)).toBe(true))
    events.push(change(230, 0))
    reader.want({ part: null, placeNs: 160 * S, reachedNs: 240 * S, count: 2 })
    await vi.waitFor(() => expect(reader.isNextKnown(160 * S)).toBe(true))
    expect(timeAfter(reader.place(160 * S)!, 160 * S)).toBe(230 * S)
  })

  it('goes on with a part in which nothing changes, and leaves one that is complete', async () => {
    const all = busyRecord(12_000, END)
    const events = all.filter(event => event.at_ns < 105 * S)
    const server = recordServer(events)
    const reader = new RecordReader(server, () => {})
    const known = () => { const part = reader.part(range(100, 200)); return part && 'stretch' in part ? part.stretch.knownNs : 0 }
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: 105 * S, count: 1 })
    await vi.waitFor(() => expect(known()).toBe(105 * S))
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: 120 * S, count: 1 })
    await vi.waitFor(() => expect(known()).toBe(120 * S))
    events.push(...all.filter(event => event.at_ns >= 120 * S))
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: 900 * S, count: 2 })
    await vi.waitFor(() => expect(known()).toBeGreaterThan(200 * S))
    const asked = server.requests.length
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: END, count: 3 })
    reader.want({ part: range(300, 301), placeNs: null, reachedNs: END, count: 3 })
    await vi.waitFor(() => expect(reader.part(range(300, 301))).toBeDefined())
    expect(server.requests.slice(asked)).toContain(`from ${300 * S}`)
    expect(server.requests.slice(asked).every(request =>
      request === `from ${300 * S}` || request === `from ${301 * S}` || request === `marks ${300 * S} ${301 * S}`,
    )).toBe(true)
  })

  it('goes on with a part although the server was ahead of what the run had said', async () => {
    const all = busyRecord(60_000, END)
    const events = all.filter(event => event.at_ns < 150 * S)
    const reader = new RecordReader(recordServer(events), () => {})
    const known = () => { const part = reader.part(range(100, 200)); return part && 'stretch' in part ? part.stretch.knownNs : 0 }
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: 105 * S, count: 1 })
    await vi.waitFor(() => expect(known()).toBeGreaterThan(105 * S))
    expect(known()).toBeLessThan(150 * S)
    events.push(...all.filter(event => event.at_ns >= 150 * S && event.at_ns < 300 * S))
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: 300 * S, count: 2 })
    await vi.waitFor(() => expect(known()).toBeGreaterThan(200 * S))
  })

  it('keeps little of a place where very many events came at once, and knows what is before, at and after it', async () => {
    const change = (at_ns: number, index: number) => ({ at_ns, kind: 'gpio', gpio: index % 5, level: index % 2 })
    const ties = Array.from({ length: 30_000 }, (_, index) => change(50 * S, index))
    const events = [change(20 * S, 7), ...ties, change(70 * S, 0)]
    const reader = new RecordReader(recordServer(events), () => {})
    reader.want({ part: null, placeNs: 50 * S, reachedNs: END, count: events.length })
    await vi.waitFor(() => expect(reader.place(50 * S)).toBeDefined())
    const place = reader.place(50 * S)!
    expect(place.events.length).toBeLessThan(1000)
    expect(eventsAt(place, 50 * S)).toEqual(expect.arrayContaining(ties.slice(-5)))
    expect(eventsAt(place, 50 * S)).toHaveLength(5)
    expect(timeBefore(place, 50 * S)).toBe(20 * S)
    expect(timeAfter(place, 50 * S)).toBe(70 * S)
  })

  it('does not name the failure of another place', async () => {
    const server = recordServer(busyRecord(20_000, END))
    const reader = new RecordReader({ ...server, from: (ns, signal) => ns === S ? Promise.reject(new Error('down')) : server.from(ns, signal) }, () => {})
    reader.want({ part: null, placeNs: S, reachedNs: END, count: 0 })
    await vi.waitFor(() => expect(reader.placeProblem(S)).toEqual(new Error('down')))
    reader.want({ part: null, placeNs: 900 * S, reachedNs: END, count: 0 })
    expect(reader.placeProblem(900 * S)).toBeNull()
  })

  it('asks for nothing beyond the record', () => {
    const { server, reader } = setup()
    reader.want({ part: range(1300, 1400), placeNs: 1300 * S, reachedNs: END, count: 0 })
    expect(server.requests).toEqual([])
  })
})
