import { describe, expect, it } from 'vitest'
import type { FirmwareEvent } from './firmwareLive'
import { appendLive, EMPTY_LIVE_RECORD, liveStretch, skipTo } from './liveRecord'
import { eventsAt } from './pinRecord'
import { recordServer } from './recordTestServer'

const MS = 1_000_000
const S = 1000 * MS
const change = (at_ns: number, level: number, gpio = 5): FirmwareEvent => ({ at_ns, kind: 'gpio', gpio, level })

/** A pin that changes every millisecond, in answers of 250. */
function dense(seconds: number) {
  let record = appendLive(EMPTY_LIVE_RECORD, [change(0, 1, 25)], 0)
  for (let start = 1; start < seconds * 1000; start += 250) {
    record = appendLive(record, Array.from({ length: 250 }, (_, index) => change((start + index) * MS, (start + index) % 2)), 0)
  }
  return record
}

describe('the record of a device that is on', () => {
  it('holds every event of a quiet chip, and what it has reached', () => {
    const record = appendLive(appendLive(EMPTY_LIVE_RECORD, [change(1, 0)], 5), [change(9, 1)], 12)
    expect(liveStretch(record)).toMatchObject({ fromNs: 0, knownNs: 12, events: [change(1, 0), change(9, 1)] })
    expect(record.chunks).toHaveLength(1)
    expect(appendLive(record, [], 3).reachedNs).toBe(12)
  })

  it('stays small and still knows the pins of long ago', () => {
    const record = dense(300)
    expect(liveStretch(record).events.length).toBeLessThanOrEqual(10_000)
    expect(record.marks.length).toBeLessThan(200)
    expect(record.marks[0].at_ns).toBeLessThanOrEqual(record.reachedNs - 60 * S)
    expect(record.marks[1].at_ns).toBeGreaterThan(record.reachedNs - 60 * S)
    expect(eventsAt(liveStretch(record), record.reachedNs)).toEqual(expect.arrayContaining([change(0, 1, 25)]))
  })

  it('goes on from a mark of the server and keeps what it has drawn', async () => {
    const events = Array.from({ length: 50_000 }, (_, index) => change(index * MS, index % 2))
    const { marks } = await recordServer(events).marks({ fromNs: 20 * S, toNs: 60 * S }, new AbortController().signal)
    const before = dense(20)
    const record = skipTo(before, marks)
    expect(record.reachedNs).toBe(marks[marks.length - 1].at_ns)
    expect(record.marks.slice(0, before.marks.length)).toEqual(before.marks)
    expect(record.marks[before.marks.length].at_ns).toBe(before.chunks.at(-1)?.at(-1)?.at_ns)
    expect(record.marks.map(mark => mark.at_ns)).toEqual([...record.marks].map(mark => mark.at_ns).sort((a, b) => a - b))
    expect(liveStretch(record).events).toEqual([])
  })
})
