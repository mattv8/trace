import type { FirmwareRun, FirmwareTimes } from './firmwareLive'
import type { LabFirmwareRun, LabRunReasonCode } from './lab'
import { againWithTime, OTHER_REVISION } from './openRunTexts'

type Tone = 'pass' | 'fail' | 'warning' | 'info' | 'neutral'

const SECONDS_PER_MINUTE = 60
const MINUTES_PER_HOUR = 60
const HOURS_PER_DAY = 24
const MS_PER_SECOND = 1000
const MS_PER_MINUTE = SECONDS_PER_MINUTE * MS_PER_SECOND
const MS_PER_HOUR = MINUTES_PER_HOUR * MS_PER_MINUTE
const MS_PER_DAY = HOURS_PER_DAY * MS_PER_HOUR
const SESSION_RESULT = 'session'
const YESTERDAY = 'Yesterday'

/** What the summary of an ended run needs to say how it ended and to offer a new start. */
export type RunEnding = {
  /** Undefined for a run that ended by itself, or before endings were kept. */
  code: LabRunReasonCode | undefined
  /** The time limit of the project in seconds, null until it is known. */
  limitS: number | null
  canRun: boolean
  isCurrentRevision: boolean
  isStarting: boolean
  /** Why the new start was refused. */
  problem: string
  /** The limit in seconds that the project gets before the new start, null to leave it. */
  onAgain(run: FirmwareRun, limitS: number | null): void
}

const SESSION_ENDINGS: Record<string, (duration: string) => string> = {
  stopped: (duration) => (duration ? `Switched off after ${duration}.` : 'Switched off before it started.'),
  limit: (duration) => `Switched off after ${duration || '1:00'} by the time limit.`,
  unattended: () => 'Switched off because the page was closed.',
  'pin-limit': () => 'Switched off: the firmware did more than the Lab can record.',
  'output-limit': () => 'Switched off: the firmware printed more than 1 MiB.',
}

const NS_PER_SECOND = 1e9

/** A chip time, always in seconds as on the time axis. */
export const chipSecondsText = (ns: number): string => `${Number((ns / NS_PER_SECOND).toFixed(3))} s`

export function runTitle(run: { kind: string; scenario: { id: string; end_ns: number } }): string {
  if (run.kind === 'start') return `Recorded start, ${chipSecondsText(run.scenario.end_ns)}`
  if (run.kind === 'live') return 'Power-on session'
  if (run.kind === 'experiment') return `Experiment, ${run.scenario.id}`
  return run.scenario.id
}

type Badge = { word: string; tone: Tone }

const ENDING_BADGES: Partial<Record<LabRunReasonCode, Badge>> = {
  STOPPED: { word: 'Stopped', tone: 'neutral' },
  LIMIT: { word: 'Time limit', tone: 'warning' },
  STORAGE: { word: 'Storage full', tone: 'warning' },
  DISK: { word: 'Disk full', tone: 'warning' },
  MEMORY: { word: 'Out of memory', tone: 'warning' },
  OUTPUT: { word: 'Output limit', tone: 'warning' },
  INTERRUPTED: { word: 'Interrupted', tone: 'warning' },
  CRASHED: { word: 'Error', tone: 'fail' },
}

type BadgedRun = { kind: string; status: string }

/** Of a run that has ended. The code says how, if it did not end by itself. */
export function endedBadge(run: BadgedRun, code: LabRunReasonCode | undefined): Badge {
  const switchedOff = run.kind === 'live' && (code === 'STOPPED' || code === 'UNATTENDED')
  return (!switchedOff && code && ENDING_BADGES[code]) || runBadge(run)
}

/** Of a run in the list of open ones. */
export function openBadge({ state, started, firmware }: LabFirmwareRun): Badge {
  if (state === 'waiting') return { word: started === null ? 'Waiting' : 'Paused', tone: 'neutral' }
  return runBadge({ kind: firmware.kind, status: 'running' })
}

export function runBadge(run: BadgedRun): Badge {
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
  if (kind === 'experiment') return 'Experiment. Not used for package checks.'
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

/** Another start may end otherwise after these. A live view starts with Power on. */
const REPEATABLE: LabRunReasonCode[] = ['STOPPED', 'LIMIT', 'INTERRUPTED', 'CRASHED']

export type RunEnd = { text: string; isError: boolean; action: { label: string; limitS: number | null } | null }

/** How a run ended, and what can be done about it. Null while it is open and for one that simply ended by itself. */
export function runEnd(run: FirmwareRun, { code, limitS, canRun, isCurrentRevision }: Pick<RunEnding, 'code' | 'limitS' | 'canRun' | 'isCurrentRevision'>): RunEnd | null {
  const { work, kind } = run
  const text = (code && work?.reason?.text) || sessionEnd(run)
  if (!text) return null
  const isError = code === 'CRASHED'
  if (kind === 'live' || run.scenario.coupled || run.scenario.network || !canRun || !code || !REPEATABLE.includes(code)) return { text, isError, action: null }
  if (!isCurrentRevision) return { text: `${text} ${OTHER_REVISION}`, isError, action: null }
  return { text, isError, action: againWithTime(work?.needs_seconds ?? null, code === 'LIMIT' ? work?.max_seconds ?? null : null, limitS) }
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
  if (isCalendarDayBefore(new Date(time), now)) return YESTERDAY
  return new Date(time).toLocaleDateString()
}

/** What a run did last, and how long ago: "Ended 4 min ago". Null while no time is known. */
export function lastStep(times: FirmwareTimes | undefined, now: Date): { date: string; text: string } | null {
  const [word, date] = times?.finished ? ['Ended', times.finished] : times?.started ? ['Started', times.started] : ['Added', times?.submitted]
  const age = relativeTime(date, now)
  return date && age ? { date, text: `${word} ${age === YESTERDAY ? age.toLowerCase() : age}` } : null
}

function isCalendarDayBefore(day: Date, now: Date): boolean {
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const startOfDay = new Date(day.getFullYear(), day.getMonth(), day.getDate())
  const yesterday = new Date(startOfToday.getFullYear(), startOfToday.getMonth(), startOfToday.getDate() - 1)
  return startOfDay.getTime() === yesterday.getTime()
}
