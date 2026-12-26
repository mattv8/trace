import type { FirmwareEvent, FirmwareMark } from './firmwareLive'
import { LIVE_WINDOW_NS, type PinPicture } from './labPins'
import { everySecond, lastEvents, lastEventTime, MOST_EVENTS, type Stretch } from './pinRecord'

const EVENTS_PER_CHUNK = 512
const MOST_MARKS = 2000

/**
 * The newest part of a record that grows: every one of the latest events, and before them marks, as far back as the
 * page shows. It stays small however long the device is on.
 */
export type LiveRecord = {
  /** At least one. The last holds what was before the first chunk. */
  marks: FirmwareMark[]
  chunks: FirmwareEvent[][]
  reachedNs: number
}

export const EMPTY_LIVE_RECORD: LiveRecord = { marks: [{ seq: 0, at_ns: 0, state: [] }], chunks: [], reachedNs: 0 }

export function appendLive(record: LiveRecord, events: FirmwareEvent[], reachedNs: number): LiveRecord {
  const reached = Math.max(record.reachedNs, reachedNs, lastEventTime(events))
  const chunks = events.length ? addChunk(record.chunks, events) : record.chunks
  const marks = [...record.marks]
  let count = chunks.reduce((sum, chunk) => sum + chunk.length, 0)
  let folded = 0
  while (count > MOST_EVENTS) {
    count -= chunks[folded].length
    marks.push(markAfter(marks[marks.length - 1], chunks[folded++]))
  }
  return { marks: recentMarks(marks, reached - LIVE_WINDOW_NS), chunks: folded ? chunks.slice(folded) : chunks, reachedNs: reached }
}

/** Goes on from the last of the marks that the server has, without the events between. */
export function skipTo(record: LiveRecord, later: FirmwareMark[]): LiveRecord {
  const marks = [...record.marks]
  if (record.chunks.length) marks.push(markAfter(marks[marks.length - 1], record.chunks.flat()))
  marks.push(...later.filter(mark => mark.at_ns >= marks[marks.length - 1].at_ns))
  const reachedNs = Math.max(record.reachedNs, marks[marks.length - 1].at_ns)
  return { marks: recentMarks(marks, reachedNs - LIVE_WINDOW_NS), chunks: [], reachedNs }
}

function markAfter(before: FirmwareMark, events: FirmwareEvent[]): FirmwareMark {
  return { seq: 0, at_ns: events[events.length - 1].at_ns, state: lastEvents(events, before.state) }
}

function addChunk(chunks: FirmwareEvent[][], events: FirmwareEvent[]): FirmwareEvent[][] {
  const last = chunks[chunks.length - 1]
  if (!last || last.length + events.length > EVENTS_PER_CHUNK) return [...chunks, events]
  return [...chunks.slice(0, -1), [...last, ...events]]
}

/** The marks since a time, and the one before it. */
function recentMarks(marks: FirmwareMark[], sinceNs: number): FirmwareMark[] {
  const first = marks.findIndex((_, index) => index === marks.length - 1 || marks[index + 1].at_ns > sinceNs)
  const recent = first ? marks.slice(first) : marks
  return recent.length > MOST_MARKS ? everySecond(recent) : recent
}

export function liveStretch({ marks, chunks, reachedNs }: LiveRecord): Stretch {
  const last = marks[marks.length - 1]
  return { fromNs: last.at_ns, knownNs: reachedNs, state: last.state, events: chunks.flat(), next: 0, more: false }
}

export function livePicture(record: LiveRecord, stretch: Stretch): PinPicture {
  return { marks: record.marks, events: [...stretch.state, ...stretch.events], knownNs: record.reachedNs }
}
