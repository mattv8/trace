import { describe, expect, it, vi } from 'vitest'
import { eventsAt, laneKey, lastEvents } from './pinRecord'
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
    reader.want({ part: null, placeNs: 600 * S, reachedNs: END })
    await vi.waitFor(() => expect(reader.place(600 * S)).toBeDefined())
    const known = eventsAt(reader.place(600 * S)!, 600 * S)
    expect(new Map(known.map(event => [laneKey(event), event]))).toEqual(new Map(lastEvents(events.filter(event => event.at_ns <= 600 * S)).map(event => [laneKey(event), event])))
    expect(server.requests).toHaveLength(1)
    const { knownNs } = reader.place(600 * S)!
    expect(reader.place(knownNs)).toBeUndefined()
    reader.want({ part: null, placeNs: knownNs - 1, reachedNs: END })
    await vi.waitFor(() => expect(reader.place(knownNs)).toBeDefined())
  })

  it('loads every event of a part, and marks of a part with too many', async () => {
    const { events, reader } = setup()
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: END })
    await vi.waitFor(() => expect(reader.part(range(100, 200))).toBeDefined())
    const part = reader.part(range(100, 200))!
    expect('stretch' in part && part.stretch.events.filter(event => event.at_ns <= 200 * S)).toEqual(events.filter(event => event.at_ns >= 100 * S && event.at_ns <= 200 * S))
    expect(reader.place(150 * S)).toBe('stretch' in part && part.stretch)
    reader.want({ part: range(0, 600), placeNs: null, reachedNs: END })
    await vi.waitFor(() => expect(reader.part(range(0, 600))).toHaveProperty('overview'))
  })

  it('skips the places that a slider only passed', async () => {
    const { server, reader } = setup()
    for (let place = 1; place <= 50; place++) reader.want({ part: null, placeNs: place * 10 * S, reachedNs: END })
    await vi.waitFor(() => expect(reader.place(500 * S)).toBeDefined())
    expect(server.requests).toEqual([`from ${10 * S}`, `from ${500 * S}`])
  })

  it('goes on with a part when the run went on', async () => {
    const all = busyRecord(12_000, END)
    const events = all.filter(event => event.at_ns < 105 * S)
    const reader = new RecordReader(recordServer(events), () => {})
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: 105 * S })
    await vi.waitFor(() => expect(reader.part(range(100, 200))).toBeDefined())
    events.push(...all.filter(event => event.at_ns >= 105 * S && event.at_ns < 130 * S))
    reader.want({ part: range(100, 200), placeNs: null, reachedNs: 130 * S })
    await vi.waitFor(() => {
      const part = reader.part(range(100, 200))!
      expect('stretch' in part && [part.stretch.knownNs, part.stretch.events]).toEqual([130 * S, events.filter(event => event.at_ns >= 100 * S)])
    })
  })

  it('keeps a failure until something else is wanted, and asks for nothing beyond the record', async () => {
    const server = recordServer(busyRecord(20_000, END))
    let isDown = true
    const reader = new RecordReader({ ...server, from: (ns, signal) => isDown ? Promise.reject(new Error('down')) : server.from(ns, signal) }, () => {})
    reader.want({ part: null, placeNs: S, reachedNs: END })
    await vi.waitFor(() => expect(reader.problem).toEqual(new Error('down')))
    isDown = false
    reader.want({ part: null, placeNs: S, reachedNs: END })
    await vi.waitFor(() => expect(reader.place(S)).toBeDefined())
    expect(reader.problem).toBeNull()
    const asked = server.requests.length
    reader.want({ part: range(1300, 1400), placeNs: 1300 * S, reachedNs: END })
    await Promise.resolve()
    expect(server.requests).toHaveLength(asked)
  })
})
