import type { LabRun, LabRunReached } from './lab'
import { resultTitle } from './labResults'

// Texts of simulations that are not a result yet, and of the time limit. The server words the same durations and places
// (tests/lab_run_texts.json holds both to one table).

const SECONDS_PER_MINUTE = 60
const MINUTES_PER_HOUR = 60
const MINUTES_PER_DAY = 1440
const LEAST_LIMIT_MINUTES = 0.2
const LIMIT_LADDER_MINUTES = [1, 2, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240, 360, 480, 720, MINUTES_PER_DAY]
/** A limit should leave this much room above the estimate. */
const LIMIT_ROOM = 1.2
const ROUNDING = 1e-9
const NUMBER_OF_MINUTES = /^\d*[.,]?\d+$|^\d+[.,]$/
/** "1,000" can mean one or a thousand. */
const THOUSANDS = /^[1-9]\d{0,2},\d{3}$/
const TIME_UNITS: [size: number, symbol: string][] = [[1, 's'], [1e-3, 'ms'], [1e-6, 'µs'], [1e-9, 'ns'], [1e-12, 'ps']]

const roundUp = (value: number, step: number) => Math.ceil(value / step * (1 - ROUNDING)) * step
const roundDown = (value: number, step: number) => Math.floor(value / step * (1 + ROUNDING)) * step
const counted = (value: number, unit: string) => `${value} ${unit}${value === 1 ? '' : 's'}`

export function clockText(seconds: number): string {
  const whole = Math.floor(seconds)
  return `${Math.floor(whole / SECONDS_PER_MINUTE)}:${String(whole % SECONDS_PER_MINUTE).padStart(2, '0')}`
}

/** A limit as a number of minutes with at most one decimal. */
export const limitMinutes = (seconds: number): number => Number((seconds / SECONDS_PER_MINUTE).toFixed(1))

export const minutesText = (seconds: number): string => counted(limitMinutes(seconds), 'minute')

/** As in "The 10 minute limit ended it". */
export const limitName = (seconds: number): string => `${limitMinutes(seconds)} minute limit`

/** The seconds that a typed number of minutes means, or null if it is none or too small. */
export function parseMinutes(text: string): number | null {
  const typed = text.trim()
  if (!NUMBER_OF_MINUTES.test(typed) || THOUSANDS.test(typed)) return null
  const minutes = Number(typed.replace(',', '.'))
  return Number.isFinite(minutes * SECONDS_PER_MINUTE) && minutes >= LEAST_LIMIT_MINUTES ? minutes * SECONDS_PER_MINUTE : null
}

/** An estimate, rounded up more coarsely the longer it is. */
export function aboutText(seconds: number): string {
  const tens = roundUp(Math.max(seconds, 1), 10)
  if (tens < SECONDS_PER_MINUTE) return `about ${tens} seconds`
  const minutes = roundUp(seconds / SECONDS_PER_MINUTE, 1)
  if (minutes <= 20) return `about ${counted(minutes, 'minute')}`
  const fives = roundUp(seconds / SECONDS_PER_MINUTE, 5)
  if (fives < 2 * MINUTES_PER_HOUR) return `about ${fives} minutes`
  return `about ${roundUp(seconds / SECONDS_PER_MINUTE / MINUTES_PER_HOUR, 0.5)} hours`
}

/** A sensible limit in seconds, for a run that needs so long, or whose length is unknown and that met the present limit. */
export function nextLimit(needsS: number | null, presentS: number): number {
  const least = (needsS === null ? 2 * presentS : LIMIT_ROOM * needsS) / SECONDS_PER_MINUTE * (1 - ROUNDING)
  return (LIMIT_LADDER_MINUTES.find(minutes => minutes >= least) ?? roundUp(least, MINUTES_PER_DAY)) * SECONDS_PER_MINUTE
}

const percentText = (share: number) => `${roundDown(share * 100, 1)} %`

/** "4.0 of 10 ms", with as many decimals as show one percent of the end, so that the text keeps its width. A sweep need not start at zero, so it shows its share. */
export function reachedText(reached: LabRunReached | null, share: number | null): string {
  if (!reached || reached.axis !== 's') return share === null ? '' : percentText(share)
  const [size, symbol] = TIME_UNITS.find(([unit]) => reached.end >= unit * (1 - ROUNDING)) ?? TIME_UNITS[TIME_UNITS.length - 1]
  const end = reached.end / size
  const decimals = Math.max(0, -Math.floor(Math.log10(end / 100) + ROUNDING))
  const value = roundDown(Math.max(0, reached.value) / size, 10 ** -decimals)
  return `${value.toFixed(decimals)} of ${Number(end.toFixed(decimals))} ${symbol}`
}

type RunNow = {
  run: LabRun
  projectLimitS: number | null
  /** The estimate on display, which is renewed less often than the run. */
  needsS: number | null
  /** The estimate does not fit into the limit. */
  isTooLong: boolean
  isOffline: boolean
  isStopping: boolean
}

export type OpenRunLines = {
  state: string
  hasClock: boolean
  hasSpinner: boolean
  /** What stands opposite the state: the place that is reached, or how many go first. */
  side: string
  bar: number | null
  note: string
  /** Takes the place of the note. */
  warning: string
  /** The limit to offer, in seconds. */
  allowS: number | null
}

function aheadText(ahead: number): string {
  if (ahead === 0) return 'starts next'
  return ahead === 1 ? '1 run goes first' : `${ahead} runs go first`
}

/** The limit, until there is an estimate to say. After that only one that is not the project's. */
function limitNote({ max_seconds }: LabRun, needsS: number | null, projectLimitS: number | null): string {
  if (max_seconds === null) return ''
  const limit = `Limit ${minutesText(max_seconds)}.`
  if (needsS === null) return limit
  const about = aboutText(needsS)
  return `${about[0].toUpperCase()}${about.slice(1)} in all.${max_seconds === projectLimitS ? '' : ` ${limit}`}`
}

/** What the entry of an open run says. */
export function openRunLines({ run, projectLimitS, needsS, isTooLong, isOffline, isStopping }: RunNow): OpenRunLines {
  const { max_seconds: maxS, progress } = run
  const isChecking = progress === 1
  const warns = isTooLong && !isChecking && needsS !== null && maxS !== null
  const lines: OpenRunLines = {
    state: isChecking ? 'Checking the result…' : 'Simulating…', hasClock: true, hasSpinner: progress === null,
    side: reachedText(run.reached, progress), bar: progress, note: warns ? '' : limitNote(run, needsS, projectLimitS),
    warning: warns ? `Needs ${aboutText(needsS)}, limit ${minutesText(maxS)}.` : '', allowS: warns ? nextLimit(needsS, maxS) : null,
  }
  const standing = { hasClock: false, hasSpinner: false }
  if (isOffline) return { ...lines, ...standing, state: 'No connection', note: 'The run goes on without this page.', warning: '', allowS: null }
  if (isStopping) return { ...lines, ...standing, state: 'Stopping…' }
  if (run.state !== 'waiting') return lines
  if (run.started === null) {
    return { ...lines, ...standing, state: 'Waiting for its turn', side: aheadText(run.ahead), bar: null, note: 'The time limit has not started.', warning: '', allowS: null }
  }
  return { ...lines, ...standing, state: 'Paused, another run goes first', note: warns ? '' : 'The time limit stands still.' }
}

type EndedRunLines = {
  badge: { word: string; tone: 'neutral' | 'warning' }
  text: string
  action: { label: string; does: 'show' } | { label: string; does: 'again'; limitS: number | null } | null
}

const ENDED_BADGES: Partial<Record<LabRun['state'], EndedRunLines['badge']>> = {
  stopped: { word: 'Stopped', tone: 'neutral' },
  limit: { word: 'Time limit', tone: 'warning' },
  memory: { word: 'Out of memory', tone: 'warning' },
  failed: { word: 'Failed', tone: 'warning' },
  interrupted: { word: 'Interrupted', tone: 'warning' },
  done: { word: 'Done', tone: 'neutral' },
}
const DISK_BADGE: EndedRunLines['badge'] = { word: 'Disk full', tone: 'warning' }
const OTHER_REVISION = 'Lab runs only on the current revision.'

/** One line, because the person did it on purpose. */
function stoppedText({ stopped_by: by, started, reached, progress, seconds }: LabRun): string {
  const stopped = by ? `Stopped by ${by}` : 'Stopped'
  if (started === null) return `${stopped} before it started`
  const place = reachedText(reached, progress)
  return `${stopped} ${place ? `at ${place}` : `after ${clockText(seconds)}`}`
}

/** The same settings end the same way after these. */
const canRunAgain = ({ state, reason }: LabRun) => ['stopped', 'limit', 'interrupted'].includes(state) || (state === 'failed' && reason?.code === 'CRASHED')

type EndedNow = { run: LabRun; projectLimitS: number | null; isCurrentRevision: boolean; formatTime?: (iso: string) => string }

const localTime = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

/** What the entry of a run says that ended without a stored result. */
export function endedRunLines({ run, projectLimitS, isCurrentRevision, formatTime = localTime }: EndedNow): EndedRunLines {
  const badge = run.reason?.code === 'DISK' ? DISK_BADGE : ENDED_BADGES[run.state] ?? { word: run.state, tone: 'neutral' as const }
  const text = run.state === 'stopped' ? stoppedText(run) : run.reason?.text ?? ''
  if (run.state === 'done') {
    if (!run.report_until) return { badge, text, action: null }
    return { badge, text: `${text} It can be opened until ${formatTime(run.report_until)}.`.trim(), action: { label: 'Show', does: 'show' } }
  }
  if (!canRunAgain(run)) return { badge, text, action: null }
  if (!isCurrentRevision) return { badge, text: `${text.replace(/\.?$/, '.')} ${OTHER_REVISION}`, action: null }
  const wantedS = run.state === 'limit' && run.max_seconds !== null ? nextLimit(run.needs_seconds, run.max_seconds) : null
  const raisesLimit = wantedS !== null && (projectLimitS === null || projectLimitS < wantedS)
  return { badge, text, action: { does: 'again', label: raisesLimit ? `Run again with ${minutesText(wantedS)}` : 'Run again', limitS: raisesLimit ? wantedS : null } }
}

/** Who started a run that is not this person's own from the page. */
export function originText({ source, by }: Pick<LabRun, 'source' | 'by'>): string {
  if (source === 'page') return by ? `From ${by}` : 'From the page'
  const from = source === 'agent' ? 'From an agent' : 'From the command line'
  return by ? `${from}, ${by}` : from
}

/** In place of a result while the first one is on its way. */
export function awaitedText(run: LabRun): string {
  const title = resultTitle(run)
  return `${title} ${run.state === 'waiting' && run.started === null ? 'waits for its turn' : 'is being simulated'}. Its result appears here.`
}
