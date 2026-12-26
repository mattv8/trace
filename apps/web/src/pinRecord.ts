import type { FirmwareEvent, FirmwareMark, FirmwareMarks, FirmwareTrace } from './firmwareLive'

/** So many events are loaded and drawn one by one. A longer record is drawn from marks. */
export const MOST_EVENTS = 10_000
const MOST_MARKS = 4000

/** A piece of the record: the last events of every pin before it, then every event in it. */
export type Stretch = {
  fromNs: number
  /** Every event before this time is known. */
  knownNs: number
  state: FirmwareEvent[]
  events: FirmwareEvent[]
  /** The cursor of the next page. */
  next: number
  /** Whether the server had more events than these. */
  more: boolean
}

/** A piece of the record with too many events to draw one by one, from what held at its start to what held at its end. */
export type Overview = {
  fromNs: number; toNs: number; marks: FirmwareMark[]; events: number
  /** The end as a piece of the record of no length. */
  end: Stretch
}

/** Reads the record of one run. */
export type RecordSource = {
  after(cursor: number, signal: AbortSignal): Promise<FirmwareTrace>
  from(ns: number, signal: AbortSignal): Promise<FirmwareTrace>
  marks(range: { fromNs: number; toNs: number }, signal: AbortSignal): Promise<FirmwareMarks>
}

export function laneKey(event: FirmwareEvent): string {
  return `${event.gpio ?? event.pin}-${event.kind}`
}

/** The last event of every lane, and the last of every other kind. The events are in order. */
export function lastEvents(events: FirmwareEvent[], before: FirmwareEvent[] = []): FirmwareEvent[] {
  const last = new Map(before.map(event => [laneKey(event), event]))
  for (const event of events) last.set(laneKey(event), event)
  return [...last.values()]
}

export function lastEventTime(events: { at_ns: number }[]): number {
  return events.reduce((latest, event) => Math.max(latest, event.at_ns), 0)
}

/** How many of the events, which are in order, lie at or before a time. */
export function countUntil(events: { at_ns: number }[], ns: number): number {
  let low = 0
  let high = events.length
  while (low < high) {
    const middle = (low + high) >>> 1
    if (events[middle].at_ns <= ns) low = middle + 1
    else high = middle
  }
  return low
}

/** The events by their time. Evidence and old runs keep them as they were seen: first those of the chip, then those from outside. */
export function inOrder(events: FirmwareEvent[]): FirmwareEvent[] {
  const isSorted = events.every((event, index) => !index || events[index - 1].at_ns <= event.at_ns)
  return isSorted ? events : [...events].sort((a, b) => a.at_ns - b.at_ns)
}

export function covers(stretch: Stretch, ns: number): boolean {
  return stretch.fromNs <= ns && (ns < stretch.knownNs || (!stretch.more && ns === stretch.knownNs))
}

/** The events that hold at a place, one of every lane. */
export function eventsAt(stretch: Stretch, ns: number): FirmwareEvent[] {
  return lastEvents(stretch.events.slice(0, countUntil(stretch.events, ns)), stretch.state)
}

/** 0 if nothing comes before. */
export function timeBefore(stretch: Stretch, ns: number): number {
  for (let index = countUntil(stretch.events, ns) - 1; index >= 0; index--) {
    if (stretch.events[index].at_ns < ns) return stretch.events[index].at_ns
  }
  return lastEventTime(stretch.state.filter(event => event.at_ns < ns))
}

export function timeAfter(stretch: Stretch, ns: number): number | undefined {
  return stretch.events[countUntil(stretch.events, ns)]?.at_ns
}

export function checkCursor(page: FirmwareTrace, cursor: number): void {
  if (page.next < cursor || (page.more && page.next === cursor)) throw new Error('Invalid trace cursor.')
}

function knownUntil(page: FirmwareTrace, reachedNs: number): number {
  return page.more ? lastEventTime(page.events) : reachedNs
}

/** `reachedNs` is how far the record was complete before the request. */
type LoadRange = { fromNs: number; toNs: number; reachedNs: number }

/** All events from one time up to and including another, or up to the time the record has reached. Null if there are more than `most`. */
export async function loadStretch(source: RecordSource, { fromNs, toNs, reachedNs }: LoadRange, signal: AbortSignal, most: number): Promise<Stretch | null> {
  const page = await source.from(fromNs, signal)
  const first: Stretch = { fromNs, knownNs: knownUntil(page, reachedNs), state: page.state ?? [], events: page.events, next: page.next, more: page.more }
  return first.more && first.knownNs <= toNs ? extendStretch(source, first, { toNs, reachedNs }, signal, most) : first
}

export async function extendStretch(source: RecordSource, stretch: Stretch, { toNs, reachedNs }: Omit<LoadRange, 'fromNs'>, signal: AbortSignal, most: number): Promise<Stretch | null> {
  const pages = [stretch.events]
  let count = stretch.events.length
  let last: FirmwareTrace | undefined
  for await (const page of pagesUntil(source, stretch.next, toNs, signal)) {
    pages.push(page.events)
    count += page.events.length
    if (count > most) return null
    last = page
  }
  return last ? { ...stretch, events: pages.flat(), knownNs: knownUntil(last, reachedNs), next: last.next, more: last.more } : stretch
}

/** What holds at a time and what comes next. Of the events at the very time, which may be very many, only the last of every lane are kept. */
export async function loadPlace(source: RecordSource, ns: number, reachedNs: number, signal: AbortSignal): Promise<Stretch> {
  const first = await source.from(ns, signal)
  let { events } = first
  let last = first
  if (first.more && lastEventTime(events) <= ns) {
    for await (const page of pagesUntil(source, first.next, ns, signal)) {
      const count = countUntil(page.events, ns)
      events = [...lastEvents(page.events.slice(0, count), events), ...page.events.slice(count)]
      last = page
    }
  }
  return { fromNs: ns, knownNs: knownUntil(last, reachedNs), state: first.state ?? [], events, next: last.next, more: last.more }
}

/** Pages behind a cursor, until every event at or before a time was read. */
async function* pagesUntil(source: RecordSource, cursor: number, toNs: number, signal: AbortSignal): AsyncGenerator<FirmwareTrace> {
  let page: FirmwareTrace
  do {
    page = await source.after(cursor, signal)
    signal.throwIfAborted()
    checkCursor(page, cursor)
    cursor = page.next
    yield page
  } while (page.more && lastEventTime(page.events) <= toNs)
}

async function loadEnd(source: RecordSource, ns: number, signal: AbortSignal): Promise<Stretch> {
  const { state, events } = await loadPlace(source, ns, ns, signal)
  return { fromNs: ns, knownNs: ns, state, events: events.slice(0, countUntil(events, ns)), next: 0, more: false }
}

function markAtEnd(end: Stretch): FirmwareMark {
  return { seq: Infinity, at_ns: end.fromNs, state: eventsAt(end, end.fromNs) }
}

async function openingMark(source: RecordSource, ns: number, signal: AbortSignal): Promise<FirmwareMark> {
  return { seq: 0, at_ns: ns, state: ns ? (await source.from(ns, signal)).state ?? [] : [] }
}

/** The marks between two times, closed by what held at the first and at the last. */
export async function loadOverview(source: RecordSource, range: { fromNs: number; toNs: number }, signal: AbortSignal): Promise<Overview> {
  const [answer, first, end] = await Promise.all([
    source.marks(range, signal), openingMark(source, range.fromNs, signal), loadEnd(source, range.toNs, signal),
  ])
  return { ...range, marks: [first, ...marksInside(answer.marks, range), markAtEnd(end)], events: answer.events, end }
}

/** Reads on where an overview ended, for a run that goes on. Events may also have come at the time where it ended. */
export async function extendOverview(source: RecordSource, overview: Overview, toNs: number, signal: AbortSignal): Promise<Overview> {
  const kept = overview.marks.slice(0, -1)
  const range = { fromNs: kept[kept.length - 1].at_ns, toNs }
  const [answer, end] = await Promise.all([source.marks(range, signal), loadEnd(source, toNs, signal)])
  const marks = [...kept, ...marksInside(answer.marks, range), markAtEnd(end)]
  return { ...overview, toNs, end, marks: marks.length > MOST_MARKS ? everySecond(marks) : marks }
}

function marksInside(marks: FirmwareMark[], { fromNs, toNs }: { fromNs: number; toNs: number }): FirmwareMark[] {
  return marks.filter(mark => mark.at_ns > fromNs && mark.at_ns < toNs)
}

/** Keeps the first and the last. */
export function everySecond(marks: FirmwareMark[]): FirmwareMark[] {
  return marks.filter((_, index) => index % 2 === 0 || index === marks.length - 1)
}
