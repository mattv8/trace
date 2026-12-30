import { ApiError } from './api'
import type { FirmwareLiveAnswer, FirmwareMarks, FirmwareRun, SessionPhase } from './firmwareLive'
import { appendLive, EMPTY_LIVE_RECORD, skipTo, type LiveRecord } from './liveRecord'
import { lastEventTime } from './pinRecord'
import { EMPTY_TAIL, nextTail, type SerialTail } from './serialTail'

const PUBLISH_MS = 250
/** After so many full answers in a row the page is too far behind to read everything, and goes on from the last mark. */
const ANSWERS_BEFORE_CATCHING_UP = 8

export type LiveSession = {
  runId: string; ref: string; revision: string
  /** False for a session that was found again, until its first answer says what it recorded so far. */
  isRecordKnown: boolean
  phase: SessionPhase; status: string; checks: FirmwareRun['checks']
  record: LiveRecord; serial: SerialTail
  eventsNext: number; serialBytes: number
  elapsedMs: number | null; measuredAt: number; limitMs: number
  injectable: number[]; injectableAnalog: number[]; receivedAt: number; lost: boolean
}

/** A session that was just started here, so nothing is recorded yet. */
export function newSession(run: { id: string; ref: string; revision: string }): LiveSession {
  return {
    runId: run.id, ref: run.ref, revision: run.revision, isRecordKnown: true, phase: 'waiting', status: 'queued', checks: [],
    record: EMPTY_LIVE_RECORD, serial: EMPTY_TAIL, eventsNext: 0, serialBytes: 0,
    elapsedMs: null, measuredAt: 0, limitMs: 0, injectable: [], injectableAnalog: [], receivedAt: 0, lost: false,
  }
}

/** A session that was started earlier or by somebody else. */
export function foundSession(run: { id: string; ref: string; revision: string }): LiveSession {
  return { ...newSession(run), isRecordKnown: false }
}

export function goneSession(session: LiveSession): LiveSession {
  return { ...session, phase: 'off', status: 'gone' }
}

export function applyAnswer(session: LiveSession, answer: FirmwareLiveAnswer, now: number): LiveSession {
  if (answer.run.id !== session.runId) throw new Error('Answer for a different session.')
  if (answer.next < session.eventsNext || (answer.serial && answer.serial.next < session.serial.next)) throw new Error('Invalid session cursor.')
  const reached = answer.more ? lastEventTime(answer.events) : answer.session?.reached_ns ?? 0
  return {
    ...session, isRecordKnown: true,
    phase: answer.phase, status: answer.run.status, checks: answer.run.checks,
    record: appendLive(session.record, answer.events, reached),
    serial: answer.serial_allowed && answer.serial ? nextTail(session.serial, answer.serial) : session.serial,
    eventsNext: answer.next, serialBytes: answer.serial?.bytes ?? session.serialBytes,
    elapsedMs: answer.session ? answer.session.elapsed_ms : session.elapsedMs,
    measuredAt: answer.session ? now : session.measuredAt,
    limitMs: answer.session?.limit_ms ?? session.limitMs,
    injectable: answer.injectable, injectableAnalog: answer.injectable_analog ?? [], receivedAt: now, lost: false,
  }
}

/** Goes on from the last mark. The events left out are drawn as a band. */
export function catchUp(session: LiveSession, { marks }: FirmwareMarks): LiveSession {
  const last = marks[marks.length - 1]
  if (!last || last.seq <= session.eventsNext) return session
  return { ...session, record: skipTo(session.record, marks), eventsNext: last.seq }
}

/** Without marks the page reads on in sequence. An older server has none. */
async function skipAhead(session: LiveSession, marks: FollowOptions['marks'], signal: AbortSignal): Promise<LiveSession> {
  try {
    return catchUp(session, await marks(session.record.reachedNs, signal))
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) throw error
    return session
  }
}

export function elapsedNow(session: LiveSession, now: number): number | null {
  if (session.elapsedMs === null) return null
  return Math.min(session.limitMs, session.elapsedMs + (session.phase === 'on' ? Math.max(0, now - session.measuredAt) : 0))
}

export function pauseAfter(before: LiveSession, after: LiveSession, answer: FirmwareLiveAnswer, tookMs: number): number {
  if (answer.more && (after.eventsNext > before.eventsNext || after.serial.next > before.serial.next)) return 0
  if (before.phase !== after.phase || answer.events.length || after.serial.next !== before.serial.next) return 250
  return Math.max(250, 1000 - tookMs)
}

/** Whether an answer brought something new and the server has still more of it. */
function hasRest(before: LiveSession, after: LiveSession, answer: FirmwareLiveAnswer): boolean {
  return (answer.more && after.eventsNext > before.eventsNext) || (after.serial.next < after.serialBytes && after.serial.next > before.serial.next)
}

export type FollowEnd = 'ended' | 'gone' | 'aborted'
type FollowOptions = {
  session: LiveSession; signal: AbortSignal
  poll(cursor: { eventsAfter: number; serialAfter: number; phase: SessionPhase | '' }, signal: AbortSignal): Promise<FirmwareLiveAnswer>
  /** The marks of the record from a chip time on. */
  marks(fromNs: number, signal: AbortSignal): Promise<FirmwareMarks>
  onChange(session: LiveSession): void
  wait(ms: number, signal: AbortSignal): Promise<void>
  now(): number
}

export async function follow({ session, signal, poll, marks, onChange, wait, now }: FollowOptions): Promise<FollowEnd> {
  let phase: SessionPhase | '' = ''
  let failures = 0
  let fullAnswers = 0
  let published = -Infinity
  while (!signal.aborted) {
    const started = now()
    try {
      const answer = await poll({ eventsAfter: session.eventsNext, serialAfter: session.serial.next, phase }, signal)
      if (signal.aborted) return 'aborted'
      const previous = session
      session = applyAnswer(session, answer, now())
      phase = session.phase
      failures = 0
      fullAnswers = answer.more ? fullAnswers + 1 : 0
      if (fullAnswers >= ANSWERS_BEFORE_CATCHING_UP) {
        fullAnswers = 0
        session = await skipAhead(session, marks, signal)
        if (signal.aborted) return 'aborted'
      }
      const isOver = session.phase === 'off' && !hasRest(previous, session, answer)
      if (isOver || !answer.more || previous.phase !== session.phase || now() - published >= PUBLISH_MS) {
        published = now()
        onChange(session)
      }
      if (signal.aborted) return 'aborted'
      if (isOver) return 'ended'
      const pause = session.phase === 'off' ? 0 : pauseAfter(previous, session, answer, now() - started)
      if (pause) await wait(pause, signal)
    } catch (error) {
      if (signal.aborted || (error instanceof Error && error.name === 'AbortError')) return 'aborted'
      if (error instanceof ApiError && error.status === 404) return 'gone'
      if (error instanceof ApiError && error.status === 401) throw error
      if (!session.lost) {
        session = { ...session, lost: true }
        onChange(session)
      }
      if (signal.aborted) return 'aborted'
      failures++
      try {
        await wait(Math.min(failures, 3) * 1000, signal)
      } catch (waitError) {
        if (signal.aborted || (waitError instanceof Error && waitError.name === 'AbortError')) return 'aborted'
        throw waitError
      }
    }
  }
  return 'aborted'
}
