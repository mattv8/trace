import type { TimeRange } from './pinDrawing'
import { covers, extendStretch, loadOverview, loadPlace, loadStretch, MOST_EVENTS, timeAfter, type Overview, type RecordSource, type Stretch } from './pinRecord'

const MOST_PLACES = 24
const MOST_PARTS = 8

/** What the page shows of a long record, how far the record is complete, and how many events it has. */
export type RecordRequest = { part: TimeRange | null; placeNs: number | null; reachedNs: number; count: number }
export type RecordPart = { range: TimeRange } & ({ stretch: Stretch } | { overview: Overview })
type Lane = 'place' | 'part'
/** `key` says what is loaded, whatever the record has reached meanwhile. */
type Task = { key: string; load(): Promise<void> }
/** What was loaded when the record had so many events and had reached this time. */
type Dated<Piece> = { piece: Piece; reachedNs: number; count: number }

function isSameRange(one: TimeRange, other: TimeRange): boolean {
  return one.fromNs === other.fromNs && one.toNs === other.toNs
}

function placeKey(ns: number): string {
  return `place ${ns}`
}

function partKey({ fromNs, toNs }: TimeRange): string {
  return `part ${fromNs} ${toNs}`
}

/**
 * Loads the pieces of a long record that the page shows, and keeps the latest. One request of each kind is under way at
 * a time, and what was asked for meanwhile is skipped unless it is still wanted: a slider moves faster than answers come.
 */
export class RecordReader {
  private places: Dated<Stretch>[] = []
  private parts: Dated<RecordPart>[] = []
  private wanted: RecordRequest = { part: null, placeNs: null, reachedNs: 0, count: 0 }
  private readonly busy = new Set<Lane>()
  private readonly failed = new Map<Lane, { key: string; error: unknown }>()
  private readonly abort = new AbortController()

  constructor(private readonly source: RecordSource, private readonly onChange: () => void) {}

  /** The piece that knows what holds at a time, if it is loaded, and if possible one that knows the next event too. */
  place(ns: number): Stretch | undefined {
    const known = this.known(ns)
    return (known.find(dated => this.knowsNext(dated, ns)) ?? known[0])?.piece
  }

  /** Whether the next event after a time is loaded, or known not to be there yet. */
  isNextKnown(ns: number): boolean {
    return this.known(ns).some(dated => this.knowsNext(dated, ns))
  }

  part(range: TimeRange): RecordPart | undefined {
    return this.datedPart(range)?.piece
  }

  /** Why the piece at a place could not be loaded. A piece that is fetched ahead has another place. */
  placeProblem(ns: number): unknown {
    return this.failureOf('place', placeKey(ns))
  }

  /** Why a part could not be loaded, or not be loaded any further. */
  partProblem(range: TimeRange): unknown {
    return this.failureOf('part', partKey(range))
  }

  want(request: RecordRequest): void {
    this.wanted = request
    void this.work('place')
    void this.work('part')
  }

  retry(): void {
    this.failed.clear()
    this.onChange()
    this.want(this.wanted)
  }

  close(): void {
    this.abort.abort()
  }

  private failureOf(lane: Lane, key: string): unknown {
    const failure = this.failed.get(lane)
    return failure?.key === key ? failure.error : null
  }

  private known(ns: number): Dated<Stretch>[] {
    const ofParts = this.parts.flatMap(({ piece, ...date }) => 'stretch' in piece ? [{ ...date, piece: piece.stretch }] : [])
    return [...ofParts, ...this.places].filter(({ piece }) => covers(piece, ns))
  }

  private knowsNext({ piece, count }: Dated<Stretch>, ns: number): boolean {
    return timeAfter(piece, ns) !== undefined || count === this.wanted.count
  }

  private datedPart(range: TimeRange): Dated<RecordPart> | undefined {
    return this.parts.find(({ piece }) => isSameRange(piece.range, range))
  }

  private async work(lane: Lane): Promise<void> {
    if (this.busy.has(lane)) return
    this.busy.add(lane)
    for (let task = this.next(lane); task && !this.abort.signal.aborted; task = this.next(lane)) {
      const { key } = task
      try {
        await task.load()
        this.failed.delete(lane)
      } catch (error) {
        this.failed.set(lane, { key, error })
      }
      if (this.abort.signal.aborted) break
      this.onChange()
      if (this.failed.has(lane) && this.next(lane)?.key === key) break
    }
    this.busy.delete(lane)
  }

  private next(lane: Lane): Task | null {
    return lane === 'place' ? this.nextPlace() : this.nextPart()
  }

  private nextPlace(): Task | null {
    const { placeNs, reachedNs } = this.wanted
    if (placeNs === null || placeNs > reachedNs) return null
    const shown = this.place(placeNs)
    if (!shown || !this.isNextKnown(placeNs)) return this.placeTask(placeNs)
    const isLeaving = shown.more && placeNs > (shown.fromNs + shown.knownNs) / 2
    return isLeaving && !this.place(shown.knownNs) ? this.placeTask(shown.knownNs) : null
  }

  private placeTask(ns: number): Task {
    return { key: placeKey(ns), load: async () => {
      const { reachedNs, count } = this.wanted
      const piece = await loadPlace(this.source, ns, reachedNs, this.abort.signal)
      this.places = [{ piece, reachedNs, count }, ...this.places.filter(other => other.piece.fromNs !== ns)].slice(0, MOST_PLACES)
    } }
  }

  private nextPart(): Task | null {
    const { part: range, reachedNs } = this.wanted
    if (!range || range.fromNs >= reachedNs) return null
    const loaded = this.datedPart(range)
    if (loaded && !this.canGrow(loaded)) return null
    return { key: partKey(range), load: async () => {
      const { reachedNs: reached, count } = this.wanted
      const piece = await this.loadPart(range, reached, loaded?.piece)
      this.parts = [{ piece, reachedNs: reached, count }, ...this.parts.filter(other => !isSameRange(other.piece.range, range))].slice(0, MOST_PARTS)
    } }
  }

  /** Whether the record went on in a part since it was loaded. Events may still come at the time that was reached then. */
  private canGrow({ piece, reachedNs, count }: Dated<RecordPart>): boolean {
    const { toNs } = piece.range
    return reachedNs <= toNs && (count !== this.wanted.count || (reachedNs < toNs && reachedNs < this.wanted.reachedNs))
  }

  private async loadPart(range: TimeRange, reachedNs: number, loaded: RecordPart | undefined): Promise<RecordPart> {
    const { signal } = this.abort
    const bounds = { fromNs: range.fromNs, toNs: Math.min(range.toNs, reachedNs), reachedNs }
    if (loaded && 'stretch' in loaded) {
      const longer = await extendStretch(this.source, loaded.stretch, bounds, signal, MOST_EVENTS)
      if (longer) return { range, stretch: longer }
    }
    const overview = await loadOverview(this.source, bounds, signal)
    const stretch = overview.events > MOST_EVENTS ? null : await loadStretch(this.source, bounds, signal, MOST_EVENTS)
    return stretch ? { range, stretch } : { range, overview }
  }
}
