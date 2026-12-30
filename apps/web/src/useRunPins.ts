import { useEffect, useMemo, useReducer } from 'react'
import type { createApi } from './api'
import type { FirmwareMark, FirmwareRun } from './firmwareLive'
import { shownRange, type PinMode, type PinPicture, type RecordState } from './labPins'
import { livePicture, liveStretch } from './liveRecord'
import type { LiveSession } from './liveSession'
import type { TimeRange } from './pinDrawing'
import { covers, type Overview, type Stretch } from './pinRecord'
import { isOpen, reachedNs, type RunRecord } from './runData'
import { RecordReader, type RecordPart } from './recordReader'
import { recordSource } from './useFirmwareRun'

type Options = {
  api: ReturnType<typeof createApi>; name: string; run: FirmwareRun
  /** The loaded record, or the live session until it is loaded. */
  record: RunRecord | null
  /** Whether the record could not be loaded at all. */
  hasFailed: boolean
  session: LiveSession | null
  /** The chosen place, null for the newest, and the length of the part to show, 0 for everything. */
  position: number | null
  partNs: number
  liveWindowNs?: number
}
/** What the page shows of the pins of a run. `around` is null until the piece of the record at the place is loaded, and the next event may come later still. */
export type RunPins = {
  recordState: RecordState
  mode: PinMode; axisNs: number; reachedNs: number; placeNs: number; range: TimeRange
  liveReceivedAt?: number; isLiveOn?: boolean
  picture: PinPicture; recordMarks: FirmwareMark[]; isRevealed: boolean
  around: Stretch | null; isNextKnown: boolean; isLoading: boolean; hasProblem: boolean; isPartCut: boolean; onRetry(): void
}
type Loaded = { picture: PinPicture; recordMarks: FirmwareMark[]; stretch: Stretch }

const SHORTEST_LIVE_AXIS_NS = 1_000_000_000
const NO_MARKS: FirmwareMark[] = []

function recordStateOf({ run, record, hasFailed, session }: Pick<Options, 'run' | 'record' | 'hasFailed' | 'session'>): RecordState {
  const isKnown = record || (session ? session.isRecordKnown : run.status === 'queued')
  return isKnown ? 'known' : hasFailed ? 'failed' : 'loading'
}

function loadedAtOnce(record: RunRecord | null, session: LiveSession | null): Loaded | null {
  if (!record && session) {
    const stretch = liveStretch(session.record)
    return { picture: livePicture(session.record, stretch), recordMarks: session.record.marks, stretch }
  }
  if (record && 'overview' in record) return null
  const events = record?.events ?? []
  return {
    picture: { marks: NO_MARKS, events, knownNs: record?.reachedNs ?? 0 }, recordMarks: NO_MARKS,
    stretch: { fromNs: 0, knownNs: Infinity, state: [], events, next: 0, more: false },
  }
}

function pictureOf(overview: Overview, part: RecordPart | undefined): PinPicture {
  if (part && 'stretch' in part) return { marks: NO_MARKS, events: [...part.stretch.state, ...part.stretch.events], knownNs: part.stretch.knownNs }
  const { marks, toNs } = part?.overview ?? overview
  return { marks, events: [], knownNs: toNs }
}

export function useRunPins({ api, name, run, record, hasFailed, session, position, partNs, liveWindowNs }: Options): RunPins {
  const recordState = recordStateOf({ run, record, hasFailed, session })
  const mode: PinMode = session && session.phase !== 'off' ? 'live' : isOpen(run) ? 'open' : 'ended'
  const reached = record?.reachedNs ?? session?.record.reachedNs ?? reachedNs(run, [])
  const axisNs = mode === 'live' || run.kind === 'live' ? Math.max(SHORTEST_LIVE_AXIS_NS, reached) : mode === 'open' ? run.scenario.end_ns : reached
  const liveReceivedAt = session?.receivedAt
  const isLiveOn = mode === 'live' && session?.phase === 'on'
  const placeNs = Math.max(0, Math.min(position ?? reached, reached))
  const range = shownRange({ mode, axisNs, reachedNs: reached }, partNs, placeNs, liveWindowNs)
  const loaded = useMemo(() => loadedAtOnce(record, session), [record, session?.record])
  const overview = record && 'overview' in record ? record.overview : null
  const isWhole = range.fromNs === 0 && range.toNs === axisNs

  const [, showLoaded] = useReducer((count: number) => count + 1, 0)
  const isLong = !!overview
  const reader = useMemo(() => isLong ? new RecordReader(recordSource(api, name, run.id), showLoaded) : null, [api, name, run.id, isLong])
  useEffect(() => () => reader?.close(), [reader])
  const newest = overview?.end
  const isNewest = !!newest && covers(newest, placeNs)
  const count = record && 'overview' in record ? record.count : 0
  const request = { part: isWhole ? null : range, placeNs: isNewest ? null : placeNs, reachedNs: reached, count }
  useEffect(() => reader?.want(request), [reader, isWhole, range.fromNs, range.toNs, isNewest, placeNs, reached, count])

  const part = isWhole ? undefined : reader?.part(range)
  const pictured = useMemo(() => overview && pictureOf(overview, part), [overview, part])
  if (loaded) return {
    recordState, mode, axisNs, reachedNs: reached, placeNs, range, liveReceivedAt, isLiveOn, picture: loaded.picture, recordMarks: loaded.recordMarks,
    isRevealed: mode === 'ended' && isWhole, around: recordState !== 'loading' && covers(loaded.stretch, placeNs) ? loaded.stretch : null, isNextKnown: true,
    isLoading: recordState === 'loading', hasProblem: false, isPartCut: false, onRetry: showLoaded,
  }
  const around = isNewest ? newest : reader?.place(placeNs) ?? null
  const isPartMissing = !isWhole && !part && range.fromNs < reached
  const isNextKnown = isNewest || !!reader?.isNextKnown(placeNs)
  const isPlaceMissing = !around || !isNextKnown
  const hasPartProblem = !!reader?.partProblem(range)
  const hasProblem = (isPlaceMissing && !!reader?.placeProblem(placeNs)) || (isPartMissing && hasPartProblem)
  return {
    recordState, mode, axisNs, reachedNs: reached, placeNs, range, liveReceivedAt, isLiveOn, picture: pictured!, recordMarks: overview!.marks, isRevealed: false,
    around, isNextKnown, isLoading: !hasProblem && (!around || isPartMissing), hasProblem, isPartCut: !!part && hasPartProblem, onRetry: () => reader?.retry(),
  }
}
