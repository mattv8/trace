import type { FirmwareEvent, FirmwareRun, FirmwareSerial, FirmwareSerialPage } from './firmwareLive'
import { fromBase64 } from './labSerial'
import { checkCursor, extendOverview, inOrder, lastEventTime, loadOverview, MOST_EVENTS, type Overview, type RecordSource } from './pinRecord'
import { EMPTY_TAIL, nextTail, SERIAL_PART_BYTES, type SerialTail } from './serialTail'

/** The pins of a run, up to the chip time that was reached: every event, or an overview and the number of events if there are too many. */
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
  wait(ms: number, signal: AbortSignal): Promise<void>
}

const POLL_MS = 1000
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

export async function loadRun({ id, canReadSerial, signal, status, source, serial, visible, onChange, wait }: LoadOptions): Promise<void> {
  const pins = new PinLoader(source, signal)
  const text = new SerialLoader(serial, id, signal)
  while (!signal.aborted) {
    const isVisible = visible()
    if (signal.aborted) return
    if (!isVisible) {
      await wait(POLL_MS, signal)
      continue
    }
    const run = await status(id)
    if (signal.aborted) return
    if (run.id !== id) throw new Error('Run does not match the selection.')
    const record = await pins.read(run)
    if (signal.aborted || !record) return
    const output = canReadSerial ? await text.read(run) : null
    if (signal.aborted) return
    const complete = !isOpen(run)
    onChange({ run, record, serial: output, complete })
    if (signal.aborted || complete) return
    await wait(POLL_MS, signal)
  }
}

/** Reads what is new of the pins at every call. */
class PinLoader {
  private cursor = 0
  private events: FirmwareEvent[] = []
  private overview: Overview | null = null
  private count = 0

  constructor(private readonly source: RecordSource, private readonly signal: AbortSignal) {}

  async read(run: FirmwareRun): Promise<RunRecord | null> {
    const isLong = (run.work?.firmware.events ?? 0) > MOST_EVENTS
    if (!this.overview && !isLong) await this.readEvents()
    if (this.signal.aborted) return null
    if (!this.overview && !isLong && this.events.length <= MOST_EVENTS) return { reachedNs: reachedNs(run, this.events), events: this.events }
    const count = Math.max(run.work?.firmware.events ?? 0, this.events.length)
    const toNs = Math.max(reachedNs(run, this.events), this.overview?.toNs ?? 0)
    this.events = []
    const overview = await this.readOverview({ toNs, hasChanged: count !== this.count || !isOpen(run) })
    this.count = count
    return this.signal.aborted ? null : { reachedNs: overview.toNs, overview, count }
  }

  private async readEvents(): Promise<void> {
    const pages: FirmwareEvent[][] = []
    let count = this.events.length
    let more: boolean
    do {
      const page = await this.source.after(this.cursor, this.signal)
      if (this.signal.aborted) return
      checkCursor(page, this.cursor)
      this.cursor = page.next
      more = page.more
      count += page.events.length
      if (page.events.length) pages.push(page.events)
    } while (more && count <= MOST_EVENTS)
    if (pages.length) this.events = inOrder(this.events.concat(...pages))
  }

  /** More events may come at a time that was reached already, so the time alone does not say whether anything is new. */
  private async readOverview({ toNs, hasChanged }: { toNs: number; hasChanged: boolean }): Promise<Overview> {
    if (!this.overview) this.overview = await loadOverview(this.source, { fromNs: 0, toNs }, this.signal)
    else if (hasChanged || toNs > this.overview.toNs) this.overview = await extendOverview(this.source, this.overview, toNs, this.signal)
    return this.overview
  }
}

/** Reads what is new of the text at every call. */
class SerialLoader {
  private tail: SerialTail = EMPTY_TAIL

  constructor(private readonly serial: SerialSource, private readonly id: string, private readonly signal: AbortSignal) {}

  async read(run: FirmwareRun): Promise<RunSerial | null> {
    if (run.kind === 'qualification' || !run.work) {
      return isOpen(run) || run.status === 'error' ? null : { stored: await this.serial.stored(this.id) }
    }
    if (run.status === 'queued') return null
    let page: FirmwareSerialPage
    do {
      page = await this.serial.page(this.id, { after: this.tail.next, limit: SERIAL_PART_BYTES }, this.signal)
      if (this.signal.aborted) return null
      this.tail = nextTail(this.tail, page)
    } while (this.tail.next < page.bytes && page.more)
    return { tail: this.tail, bytes: page.bytes }
  }
}
