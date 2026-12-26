import type { FirmwareRun } from './firmwareLive'
import type { LabRunReasonCode } from './lab'

type Tone = 'pass' | 'fail' | 'warning' | 'info' | 'neutral'

const SECONDS_PER_MINUTE = 60
const MINUTES_PER_HOUR = 60
const HOURS_PER_DAY = 24
const MS_PER_SECOND = 1000
const MS_PER_MINUTE = SECONDS_PER_MINUTE * MS_PER_SECOND
const MS_PER_HOUR = MINUTES_PER_HOUR * MS_PER_MINUTE
const MS_PER_DAY = HOURS_PER_DAY * MS_PER_HOUR
const SESSION_RESULT = 'session'

/** What the summary of an ended run needs to say how it ended and to offer a new start. */
export type RunEnding = {
  /** Undefined for a run that ended by itself, or before endings were kept. */
  code: LabRunReasonCode | undefined
  /** The time limit of the project in seconds, null until it is known. */
  limitS: number | null
  canRun: boolean
  isCurrentRevision: boolean
  isStarting: boolean
  /** The limit in seconds that the project gets before the new start, null to leave it. */
  onAgain(run: FirmwareRun, limitS: number | null): void
}

const SESSION_ENDINGS: Record<string, (duration: string) => string> = {
  stopped: (duration) => (duration ? `Switched off after ${duration}.` : 'Switched off before it started.'),
  limit: () => 'Switched off after 1:00, the longest a session runs.',
  unattended: () => 'Switched off because the page was closed.',
  'pin-limit': () => 'Switched off: the firmware did more than the Lab can record.',
  'output-limit': () => 'Switched off: the firmware printed more than 1 MiB.',
}

export function runTitle(run: { kind: string; scenario: { id: string } }): string {
  if (run.kind === 'start') return 'Recorded start, 10 s'
  if (run.kind === 'live') return 'Power-on session'
  if (run.kind === 'experiment') return `Experiment, ${run.scenario.id}`
  return run.scenario.id
}

export function runBadge(run: { kind: string; status: string }): { word: string; tone: Tone } {
  const isSession = run.kind === 'start' || run.kind === 'live'
  switch (run.status) {
    case 'queued':
      return { word: 'Waiting', tone: 'neutral' }
    case 'running':
      return { word: run.kind === 'live' ? 'On' : 'Running', tone: 'info' }
    case 'pass':
      return { word: 'Pass', tone: 'pass' }
    case 'fail':
      return { word: 'Failed', tone: 'fail' }
    case 'error':
      return { word: 'Error', tone: 'fail' }
    case 'unknown':
      return isSession ? { word: 'Finished', tone: 'neutral' } : { word: 'Not verified', tone: 'warning' }
    default:
      return { word: run.status, tone: 'neutral' }
  }
}

export function evidenceLine(kind: string): string {
  if (kind === 'qualification') return 'Qualification run'
  if (kind === 'experiment') return 'Experiment. Ineligible for qualification.'
  return 'Not evidence. Does not count toward manufacturing.'
}

export function clock(ms: number): string {
  const totalSeconds = Math.floor(ms / MS_PER_SECOND)
  const minutes = Math.floor(totalSeconds / SECONDS_PER_MINUTE)
  const seconds = String(totalSeconds % SECONDS_PER_MINUTE).padStart(2, '0')
  return `${minutes}:${seconds}`
}

export function sessionEnd(run: { kind: string; checks: { kind?: string; detail: string; elapsed_ms?: number | null }[] }): string {
  if (run.kind !== 'live') return ''
  const session = run.checks.find((check) => check.kind === SESSION_RESULT)
  const ending = session ? SESSION_ENDINGS[session.detail] : undefined
  if (!ending) return ''
  return ending(session?.elapsed_ms != null && Number.isFinite(session.elapsed_ms) ? clock(session.elapsed_ms) : '')
}

export function isNew(finished: string | null | undefined, seen: string | undefined, startedHere: boolean): boolean {
  if (startedHere || !finished) return false
  if (!seen) return true
  return Date.parse(finished) > Date.parse(seen)
}

export function relativeTime(iso: string | null | undefined, now: Date): string {
  const time = iso ? Date.parse(iso) : NaN
  if (!Number.isFinite(time)) return ''
  const elapsed = now.getTime() - time
  if (elapsed < MS_PER_MINUTE) return 'just now'
  if (elapsed < MS_PER_HOUR) return `${Math.floor(elapsed / MS_PER_MINUTE)} min ago`
  if (elapsed < MS_PER_DAY) return `${Math.floor(elapsed / MS_PER_HOUR)} h ago`
  if (isCalendarDayBefore(new Date(time), now)) return 'Yesterday'
  return new Date(time).toLocaleDateString()
}

function isCalendarDayBefore(day: Date, now: Date): boolean {
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const startOfDay = new Date(day.getFullYear(), day.getMonth(), day.getDate())
  const yesterday = new Date(startOfToday.getFullYear(), startOfToday.getMonth(), startOfToday.getDate() - 1)
  return startOfDay.getTime() === yesterday.getTime()
}
