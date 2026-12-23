import { ApiError } from './api'
import type { FirmwareEvent, FirmwareLiveAnswer, FirmwareRun, SessionPhase } from './firmwareLive'
import { fromBase64 } from './labSerial'

export type LiveSession = {
  runId: string; ref: string; revision: string
  phase: SessionPhase; status: string; checks: FirmwareRun['checks']
  events: FirmwareEvent[]; pieces: Uint8Array[]
  eventsNext: number; serialNext: number
  serialBytes: number; serialTruncated: boolean
  elapsedMs: number | null; measuredAt: number; limitMs: number
  injectable: number[]; lost: boolean
}

export function newSession(run: { id: string; ref: string; revision: string }): LiveSession {
  return {
    runId: run.id, ref: run.ref, revision: run.revision, phase: 'waiting', status: 'queued', checks: [],
    events: [], pieces: [], eventsNext: 0, serialNext: 0, serialBytes: 0, serialTruncated: false,
    elapsedMs: null, measuredAt: 0, limitMs: 60000, injectable: [], lost: false,
  }
}

export function goneSession(session: LiveSession): LiveSession {
  return { ...session, phase: 'off', status: 'gone' }
}

export function applyAnswer(session: LiveSession, answer: FirmwareLiveAnswer, now: number): LiveSession {
  if (answer.run.id !== session.runId) throw new Error('Answer for a different session.')
  if (answer.next < session.eventsNext || (answer.serial && answer.serial.next < session.serialNext)) throw new Error('Invalid session cursor.')
  const bytes = answer.serial_allowed && answer.serial?.data ? fromBase64(answer.serial.data) : null
  return {
    ...session,
    phase: answer.phase, status: answer.run.status, checks: answer.run.checks,
    events: answer.events.length ? [...session.events, ...answer.events].slice(-10000) : session.events,
    pieces: bytes?.length ? [...session.pieces, bytes] : session.pieces,
    eventsNext: answer.next, serialNext: answer.serial?.next ?? session.serialNext,
    serialBytes: answer.serial?.bytes ?? session.serialBytes,
    serialTruncated: answer.serial?.truncated ?? session.serialTruncated,
    elapsedMs: answer.session ? answer.session.elapsed_ms : session.elapsedMs,
    measuredAt: answer.session ? now : session.measuredAt,
    limitMs: answer.session?.limit_ms ?? session.limitMs,
    injectable: answer.injectable, lost: false,
  }
}

export function elapsedNow(session: LiveSession, now: number): number | null {
  if (session.elapsedMs === null) return null
  return Math.min(session.limitMs, session.elapsedMs + (session.phase === 'on' ? Math.max(0, now - session.measuredAt) : 0))
}

export function pauseAfter(before: LiveSession, after: LiveSession, answer: FirmwareLiveAnswer, tookMs: number): number {
  if (answer.more && (after.eventsNext > before.eventsNext || after.serialNext > before.serialNext)) return 0
  if (before.phase !== after.phase || answer.events.length || after.serialNext !== before.serialNext) return 250
  return Math.max(250, 1000 - tookMs)
}

export type FollowEnd = 'ended' | 'gone' | 'aborted'
type FollowOptions = {
  session: LiveSession; signal: AbortSignal
  poll(cursor: { eventsAfter: number; serialAfter: number; phase: SessionPhase | '' }, signal: AbortSignal): Promise<FirmwareLiveAnswer>
  onChange(session: LiveSession): void
  wait(ms: number, signal: AbortSignal): Promise<void>
  now(): number
}

export async function follow({ session, signal, poll, onChange, wait, now }: FollowOptions): Promise<FollowEnd> {
  let phase: SessionPhase | '' = ''
  let failures = 0
  while (!signal.aborted) {
    const started = now()
    try {
      const answer = await poll({ eventsAfter: session.eventsNext, serialAfter: session.serialNext, phase }, signal)
      if (signal.aborted) return 'aborted'
      const previous = session
      session = applyAnswer(session, answer, now())
      phase = session.phase
      failures = 0
      onChange(session)
      if (signal.aborted) return 'aborted'
      if (session.phase === 'off') return 'ended'
      const pause = pauseAfter(previous, session, answer, now() - started)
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
