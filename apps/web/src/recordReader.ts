import { covers, extendStretch, loadOverview, loadStretch, MOST_EVENTS, type Overview, type RecordSource, type Stretch } from './pinRecord'
import type { TimeRange } from './pinDrawing'

const MOST_PLACES = 24
const MOST_PARTS = 8

/** What the page shows of a long record. `reachedNs` is how far the record is complete. */
export type RecordRequest = { part: TimeRange | null; placeNs: number | null; reachedNs: number }
export type RecordPart = { range: TimeRange; stretch: Stretch } | { range: TimeRange; overview: Overview }
type Lane = 'place' | 'part'

function isSameRange(one: TimeRange, other: TimeRange): boolean {
  return one.fromNs === other.fromNs && one.toNs === other.toNs
}

/**
 * Loads the pieces of a long record that the page shows, and keeps the latest. One request of each kind is under way at
 * a time, and what was asked for meanwhile is skipped unless it is still wanted: a slider moves faster than answers come.
 */
export class RecordReader {
  private places: Stretch[] = []
  private parts: RecordPart[] = []
  private wanted: RecordRequest = { part: null, placeNs: null, reachedNs: 0 }
  private readonly busy = new Set<Lane>()
  private readonly abort = new AbortController()
  problem: unknown = null

  constructor(private readonly source: RecordSource, private readonly onChange: () => void) {}

  /** The piece that knows what holds at a time, if it is loaded. */
  place(ns: number): Stretch | undefined {
    return this.parts.flatMap(part => 'stretch' in part ? [part.stretch] : []).find(stretch => covers(stretch, ns))
      ?? this.places.find(stretch => covers(stretch, ns))
  }

  part(range: TimeRange): RecordPart | undefined {
    return this.parts.find(part => isSameRange(part.range, range))
  }

  want(request: RecordRequest): void {
    this.wanted = request
    this.problem = null
    void this.work('place')
    void this.work('part')
  }

  close(): void {
    this.abort.abort()
  }

  private async work(lane: Lane): Promise<void> {
    if (this.busy.has(lane)) return
    this.busy.add(lane)
    try {
      for (let load = this.next(lane); load && !this.abort.signal.aborted; load = this.next(lane)) {
        await load()
        if (!this.abort.signal.aborted) this.onChange()
      }
    } catch (error) {
      if (this.abort.signal.aborted) return
      this.problem = error
      this.onChange()
    } finally {
      this.busy.delete(lane)
    }
  }

  private next(lane: Lane): (() => Promise<void>) | null {
    return lane === 'place' ? this.nextPlace() : this.nextPart()
  }

  private nextPlace(): (() => Promise<void>) | null {
    const { placeNs, reachedNs } = this.wanted
    if (placeNs === null || placeNs > reachedNs) return null
    const shown = this.place(placeNs)
    if (!shown) return () => this.loadPlace(placeNs, reachedNs)
    const isLeaving = shown.more && placeNs > (shown.fromNs + shown.knownNs) / 2
    return isLeaving && !this.place(shown.knownNs) ? () => this.loadPlace(shown.knownNs, reachedNs) : null
  }

  private async loadPlace(ns: number, reachedNs: number): Promise<void> {
    const stretch = await loadStretch(this.source, { fromNs: ns, toNs: ns, reachedNs }, this.abort.signal)
    this.places = [stretch, ...this.places].slice(0, MOST_PLACES)
  }

  private nextPart(): (() => Promise<void>) | null {
    const { part: range, reachedNs } = this.wanted
    if (!range || range.fromNs >= reachedNs) return null
    const toNs = Math.min(range.toNs, reachedNs)
    const loaded = this.part(range)
    if (!loaded) return async () => this.keep(await this.loadPart(range, toNs, reachedNs))
    if ('stretch' in loaded) {
      if (loaded.stretch.knownNs >= toNs) return null
      return async () => this.keep(await this.extendPart(loaded, toNs, reachedNs))
    }
    return loaded.overview.toNs >= toNs ? null : async () => this.keep(await this.loadPart(range, toNs, reachedNs))
  }

  private keep(part: RecordPart): void {
    this.parts = [part, ...this.parts.filter(other => !isSameRange(other.range, part.range))].slice(0, MOST_PARTS)
  }

  private async loadPart(range: TimeRange, toNs: number, reachedNs: number): Promise<RecordPart> {
    const { signal } = this.abort
    const overview = await loadOverview(this.source, { fromNs: range.fromNs, toNs }, signal)
    if (overview.events > MOST_EVENTS) return { range, overview }
    return { range, stretch: await loadStretch(this.source, { fromNs: range.fromNs, toNs, reachedNs }, signal) }
  }

  private async extendPart({ range, stretch }: { range: TimeRange; stretch: Stretch }, toNs: number, reachedNs: number): Promise<RecordPart> {
    if (stretch.events.length > MOST_EVENTS) return this.loadPart(range, toNs, reachedNs)
    return { range, stretch: await extendStretch(this.source, stretch, { toNs, reachedNs }, this.abort.signal) }
  }
}
