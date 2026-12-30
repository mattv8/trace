import { ApiError, NetworkError } from './api'
import type { FirmwareEvent, FirmwareRun, FirmwareSerial, FirmwareSerialPage } from './firmwareLive'
import { fromBase64 } from './labSerial'
import { checkCursor, extendOverview, inOrder, lastEventTime, loadOverview, MOST_EVENTS, type Overview, type RecordSource } from './pinRecord'
import { EMPTY_TAIL, nextTail, SERIAL_PART_BYTES, type SerialTail } from './serialTail'

/** The pins of a run, up to the chip time that was reached: every event, in the order of time, or an overview and the number of events if there are too many. */
export type RunRecord = { reachedNs: number; events: FirmwareEvent[] } | { reachedNs: number; overview: Overview; count: number }
/** The text as evidence and old runs keep it, or the newest part of all of it. */
export type RunSerial = { stored: FirmwareSerial } | { tail: SerialTail; bytes: number }
export type RunData = { run: FirmwareRun; record: RunRecord; serial: RunSerial | null; complete: boolean }

type SerialSource = {
  stored(id: string): Promise<FirmwareSerial>
  page(id: string, range: { after: number; limit: number }, signal: AbortSignal): Promise<FirmwareSerialPage>
}
type LoadOptions = {
  id: string; canReadSerial: boolean; signal: AbortSignal
  status(id: string): Promise<FirmwareRun>
  source: RecordSource
  serial: SerialSource
  visible(): boolean
  onChange(data: RunData): void
  /** An answer was lost. It is asked for again. */
  onProblem(error: unknown): void
  wait(ms: number, signal: AbortSignal): Promise<void>
}

const POLL_MS = 1000
const AFTER_LOST_ANSWER_MS = 3000
const SERVER_ERROR = 500
const NS_PER_S = 1_000_000_000

export function isOpen(run: { status: string }): boolean {
  return run.status === 'queued' || run.status === 'running'
}

/** The chip time up to which the record is complete. Runs from before the time limit do not say it. */
export function reachedNs(run: FirmwareRun, events: { at_ns: number }[]): number {
  const seen = lastEventTime(events)
  const isWhole = run.kind !== 'live' && !isOpen(run) && (!run.work || run.work.state === 'done')
  if (isWhole) return run.scenario.end_ns
  return Math.max(seen, Math.round((run.work?.reached?.value ?? 0) * NS_PER_S))
}

/** Evidence and runs from before the time limit keep only the beginning of their text. */
function keepsWholeSerial(run: FirmwareRun): boolean {
  return run.kind !== 'qualification' && !!run.work
}

/** Older versions kept events in the order in which they were seen. The server has no overview of those. */
function isNotInOrder(error: unknown): boolean {
  return error instanceof ApiError && error.code === 'not-in-order'
}

function isTemporary(error: unknown): boolean {
  return error instanceof NetworkError || (error instanceof ApiError && error.status >= SERVER_ERROR)
}

/** Follows a run to its end. Once it was seen at work, a lost answer does not stop that. */
export async function loadRun({ id, canReadSerial, signal, status, source, serial, visible, onChange, onProblem, wait }: LoadOptions): Promise<void> {
  const pins = new PinLoader(source, signal)
  const text = new SerialLoader(serial, id, signal)
  let isFollowing = false

  async function look(): Promise<RunData | null> {
    const run = await status(id)
    if (signal.aborted) return null
    if (run.id !== id) throw new Error('Run does not match the selection.')
    const record = await pins.read(run)
    if (signal.aborted || !record) return null
    const output = canReadSerial ? await text.read(run) : null
    return signal.aborted ? null : { run, record, serial: output, complete: !isOpen(run) }
  }

  while (!signal.aborted) {
    const isVisible = visible()
    if (signal.aborted) return
    if (!isVisible) {
      await wait(POLL_MS, signal)
      continue
    }
    try {
      const data = await look()
      if (!data) return
      onChange(data)
      if (signal.aborted || data.complete) return
      isFollowing = true
    } catch (error) {
      if (signal.aborted || !isFollowing || !isTemporary(error)) throw error
      onProblem(error)
      await wait(AFTER_LOST_ANSWER_MS, signal)
      continue
    }
    await wait(POLL_MS, signal)
  }
}

/** Reads what is new of the pins at every call. */
class PinLoader {
  private cursor = 0
  private events: FirmwareEvent[] = []
  private overview: Overview | null = null
  private count = 0
  private unordered = false

  constructor(private readonly source: RecordSource, private readonly signal: AbortSignal) {}

  async read(run: FirmwareRun): Promise<RunRecord | null> {
    const most = run.work && !this.unordered ? MOST_EVENTS : Infinity
    const isLong = (run.work?.firmware.events ?? 0) > most
    if (!this.overview && !isLong) await this.readEvents(most)
    if (this.signal.aborted) return null
    if (!this.overview && !isLong && this.events.length <= most) return { reachedNs: reachedNs(run, this.events), events: this.events }
    const count = Math.max(run.work?.firmware.events ?? 0, this.events.length)
    const toNs = Math.max(reachedNs(run, this.events), this.overview?.toNs ?? 0)
    let overview: Overview
    try {
      overview = await this.readOverview({ toNs, hasChanged: count !== this.count })
    } catch (error) {
      if (!isNotInOrder(error)) throw error
      this.unordered = true
      await this.readEvents(Infinity)
      return this.signal.aborted ? null : { reachedNs: reachedNs(run, this.events), events: this.events }
    }
    this.events = []
    this.count = count
    return this.signal.aborted ? null : { reachedNs: overview.toNs, overview, count }
  }

  private async readEvents(most: number): Promise<void> {
    const pages: FirmwareEvent[][] = []
    let count = this.events.length
    let cursor = this.cursor
    let more: boolean
    do {
      const page = await this.source.after(cursor, this.signal)
      if (this.signal.aborted) return
      checkCursor(page, cursor)
      cursor = page.next
      more = page.more
      count += page.events.length
      if (page.events.length) pages.push(page.events)
    } while (more && count <= most)
    this.cursor = cursor
    if (pages.length) this.events = inOrder(this.events.concat(...pages))
  }

  /** More events may come at a time that was reached already, so the time alone does not say whether anything is new. */
  private async readOverview({ toNs, hasChanged }: { toNs: number; hasChanged: boolean }): Promise<Overview> {
    if (!this.overview) this.overview = await loadOverview(this.source, { fromNs: 0, toNs }, this.signal)
    else if (hasChanged || toNs > this.overview.toNs) this.overview = await extendOverview(this.source, this.overview, toNs, this.signal)
    return this.overview
  }
}

/** Reads what is new of the text at every call, as far as it went when the call began: it may grow faster than it is read. */
class SerialLoader {
  private tail: SerialTail = EMPTY_TAIL

  constructor(private readonly serial: SerialSource, private readonly id: string, private readonly signal: AbortSignal) {}

  async read(run: FirmwareRun): Promise<RunSerial | null> {
    if (!keepsWholeSerial(run)) {
      const hasNoText = isOpen(run) || (!run.work && run.status === 'error')
      return hasNoText ? null : { stored: await this.serial.stored(this.id) }
    }
    if (run.status === 'queued') return null
    let cursor = this.tail.next
    let page = await this.readPage()
    const { bytes } = page
    while (this.tail.next < bytes && this.tail.next > cursor) {
      cursor = this.tail.next
      page = await this.readPage()
    }
    if (this.signal.aborted) return null
    return { tail: this.tail, bytes: page.bytes }
  }

  private async readPage(): Promise<FirmwareSerialPage> {
    const page = await this.serial.page(this.id, { after: this.tail.next, limit: SERIAL_PART_BYTES }, this.signal)
    if (!this.signal.aborted) this.tail = nextTail(this.tail, page)
    return page
  }
}
