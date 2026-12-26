import { isFirmwareRun } from './lab'
import type { LabAnyRun, LabFirmwareRun, LabResultSummary, LabRun, LabSettings } from './lab'
import { resultTitle } from './labResults'
import { runTitle as firmwareTitle } from './labRuns'
import { aboutText, awaitedByText, endedRunLines, limitMinutes, minutesText } from './openRunTexts'

// What the page decides about simulations that are not a result yet, and about open runs of the emulated chip. labRunSession.ts keeps them, LabOpenRuns.tsx draws them.

const MOST_VISIBLE = 3
const ESTIMATE_RENEWAL_MS = 5000
/** The warning ends when the estimate falls below this share of the limit, so that it does not flicker around it. */
const WARNING_ENDS = 0.9
const CLOCK_TOLERANCE_S = 1.5
const MS_PER_S = 1000

export const isOpen = ({ state }: Pick<LabAnyRun, 'state'>): boolean => state === 'waiting' || state === 'running'
export const hasResult = (run: LabAnyRun): run is LabRun & { result: string } => !isFirmwareRun(run) && run.state === 'done' && run.result !== null
export const isFromThisPerson = ({ mine, source }: Pick<LabAnyRun, 'mine' | 'source'>): boolean => mine && source === 'page'
export const runTitle = (run: Pick<LabRun, 'settings'> | LabFirmwareRun): string =>
  'firmware' in run ? firmwareTitle({ kind: run.firmware.kind, scenario: { id: run.firmware.scenario, end_ns: run.firmware.end_ns } }) : resultTitle({ settings: run.settings })

type Request = { revision: string; settings: LabSettings | null }
const isAboutPoints = (key: string) => key.startsWith('gen_points')

/**
 * Whether two runs simulate the same. A list names only number and digest of a generator's points, so that a list entry and a
 * complete one can differ in them without a way to tell: "unknown".
 */
export function sameRequest(a: Request, b: Request): boolean | 'unknown' {
  if (a.revision !== b.revision || !a.settings || !b.settings) return false
  const [first, second] = [a.settings, b.settings]
  const keys = [...new Set([...Object.keys(first), ...Object.keys(second)])]
  const differs = (key: string) => String(first[key] ?? '') !== String(second[key] ?? '')
  if (keys.some(key => !isAboutPoints(key) && differs(key))) return false
  if (('gen_points' in first) !== ('gen_points' in second)) return keys.some(isAboutPoints) ? 'unknown' : true
  return !keys.some(differs)
}

/** `own` runs show everything at once, `other` ones are folded, `ended` ones left no result, a `live` view has its clock elsewhere. */
export type RunEntry = { run: LabRun; kind: 'own' | 'other' | 'ended' } | { run: LabFirmwareRun; kind: 'own' | 'other' | 'live' }

type Known = { runs: LabRun[]; results: LabResultSummary[]; dismissed: readonly string[]; canRun: boolean }

const endOf = ({ ended, created }: LabAnyRun): number => Date.parse(ended ?? created)

function isSuperseded(ended: LabRun, { runs, results }: Known): boolean {
  const end = endOf(ended)
  return runs.some(run => run.id !== ended.id && Date.parse(run.created) > Date.parse(ended.created) && sameRequest(run, ended) === true)
    || results.some(result => Date.parse(result.created) > end && sameRequest(result, ended) === true)
}

function entryKind(run: LabRun, known: Known): 'own' | 'other' | 'ended' | null {
  const isOwn = known.canRun && isFromThisPerson(run)
  if (isOpen(run)) return isOwn ? 'own' : 'other'
  return isOwn && !hasResult(run) && !known.dismissed.includes(run.id) && !isSuperseded(run, known) ? 'ended' : null
}

const isWaitingToBegin = ({ state, started }: LabAnyRun) => state === 'waiting' && started === null
const orderOf = ({ run, kind }: RunEntry): number => kind === 'own' && isWaitingToBegin(run) ? 2 : { own: 0, live: 1, ended: 3, other: 4 }[kind]
const inOrder = (entries: RunEntry[]): RunEntry[] => entries.sort((a, b) => orderOf(a) - orderOf(b) || Date.parse(b.run.created) - Date.parse(a.run.created))

/** The entries above the results: this person's own that work, that wait and that ended, then the others, each newest first. */
export function runEntries(known: Known): RunEntry[] {
  return inOrder(known.runs.flatMap(run => {
    const kind = entryKind(run, known)
    return kind ? [{ run, kind }] : []
  }))
}

/** The entries above the ended runs of the chip. An ended one is a row there, so it has no entry. */
export function firmwareEntries(runs: LabFirmwareRun[], canRun: boolean): RunEntry[] {
  return inOrder(runs.filter(isOpen).map(run => ({ run, kind: run.firmware.kind === 'live' ? 'live' : canRun && isFromThisPerson(run) ? 'own' : 'other' })))
}

const timeOfDay = (iso: string, parts: Intl.DateTimeFormatOptions) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', ...parts })

/** The name of each entry by the id of its run. Equal names get the time of their start, to the second if the minute is the same too. */
export function entryTitles(entries: RunEntry[], formatTime = timeOfDay): Map<string, string> {
  const tellApart = (named: [LabAnyRun, string][], next: (run: LabAnyRun, title: string) => string): [LabAnyRun, string][] =>
    named.map(([run, title]) => [run, named.filter(([, other]) => other === title).length > 1 ? next(run, title) : title])
  const plain = entries.map(({ run }): [LabAnyRun, string] => [run, runTitle(run)])
  const byMinute = tellApart(plain, (run, title) => `${title}, ${formatTime(run.created, {})}`)
  const bySecond = tellApart(byMinute, run => `${runTitle(run)}, ${formatTime(run.created, { second: '2-digit' })}`)
  return new Map(bySecond.map(([run, title]) => [run.id, title]))
}

/** A few entries in their order: runs that work before those that ended, except the one that ended last, which somebody may have waited for. */
export function visibleEntries(entries: RunEntry[], showsAll: boolean): RunEntry[] {
  if (showsAll || entries.length <= MOST_VISIBLE) return entries
  const ofKind = (kind: RunEntry['kind']) => entries.filter(entry => entry.kind === kind)
  const [endedLast, ...endedEarlier] = ofKind('ended').sort((a, b) => endOf(b.run) - endOf(a.run))
  const byWeight = [...ofKind('own'), ...ofKind('live'), ...(endedLast ? [endedLast] : []), ...ofKind('other'), ...endedEarlier]
  const chosen = new Set(byWeight.slice(0, MOST_VISIBLE))
  return entries.filter(entry => chosen.has(entry))
}

export type Arrival = {
  /** Run was pressed in this page, and nothing was pressed after it. */
  isLastPressed: boolean
  /** Something in the shown result was used since then, or another one was chosen. */
  isTouched: boolean
  /** Lab and its Circuit part are open. */
  isVisible: boolean
  isViewedRevision: boolean
  hasShownResult: boolean
}

/** What happens when a run ends with a result: it is shown, it only joins the list, or this is decided on coming back to Lab. */
export function onArrival({ isLastPressed, isTouched, isVisible, isViewedRevision, hasShownResult }: Arrival): 'show' | 'list' | 'later' {
  if (!isViewedRevision) return 'list'
  if (hasShownResult && (!isLastPressed || isTouched)) return 'list'
  return isVisible ? 'show' : 'later'
}

/** The estimate on display. */
export type Estimate = { needsS: number | null; at: number; limitS: number | null; isTooLong: boolean }

export function nextEstimate(previous: Estimate | undefined, { needs_seconds, max_seconds: limitS }: LabAnyRun, now: number): Estimate {
  const isSameLimit = previous?.limitS === limitS
  if (previous && isSameLimit && previous.needsS !== null && (needs_seconds === null || now - previous.at < ESTIMATE_RENEWAL_MS)) return previous
  const least = limitS === null ? Infinity : isSameLimit && previous?.isTooLong ? WARNING_ENDS * limitS : limitS
  return { needsS: needs_seconds, at: now, limitS, isTooLong: needs_seconds !== null && needs_seconds > least }
}

/** The seconds a run has worked, counted on in the page between two answers. */
export type RunClock = { seconds: number; at: number; isTicking: boolean }

export const clockSeconds = ({ seconds, at, isTicking }: RunClock, now: number): number => isTicking ? seconds + (now - at) / MS_PER_S : seconds

/** Goes on from what is on display unless the server knows better by more than the way of an answer explains. */
export function nextClock(previous: RunClock | undefined, { state, seconds }: LabAnyRun, now: number): RunClock {
  const isTicking = state === 'running'
  if (isTicking && previous?.isTicking && Math.abs(clockSeconds(previous, now) - seconds) < CLOCK_TOLERANCE_S) return previous
  return { seconds, at: now, isTicking }
}

export const stoppedClock = (clock: RunClock, now: number): RunClock => ({ seconds: clockSeconds(clock, now), at: now, isTicking: false })

/** With a small first letter, unless the first word is an abbreviation. */
const inSentence = (text: string) => /^[A-Z](?![A-Z])/.test(text) ? text[0].toLowerCase() + text.slice(1) : text

/** What there is to say aloud about one of this person's own runs now. Each key is said once. */
export function runNews(run: LabAnyRun, estimate: Estimate | undefined): { key: string; text: string }[] {
  if (isFirmwareRun(run)) return firmwareNews(run, estimate)
  const title = runTitle(run)
  if (!isOpen(run)) return hasResult(run) ? [] : [{ key: 'ended', text: `${title}: ${inSentence(endedRunLines({ run, projectLimitS: null, isCurrentRevision: true }).text)}` }]
  if (run.state === 'waiting') return isWaitingToBegin(run) ? [{ key: 'waits', text: `${title} waits for its turn.` }] : []
  return [{ key: 'runs', text: `${title} is being simulated.` }, ...warningNews(title, run, estimate)]
}

function warningNews(subject: string, run: LabAnyRun, estimate: Estimate | undefined) {
  if (!estimate?.isTooLong || estimate.needsS === null || run.max_seconds === null || run.progress === 1) return []
  return [{ key: `warns:${run.max_seconds}`, text: `${subject} needs ${aboutText(estimate.needsS)}. The limit is ${minutesText(run.max_seconds)}.` }]
}

/** As the subject of a sentence, after a name that has a comma in it. */
export function runSubject(run: LabFirmwareRun): string {
  const title = runTitle(run)
  return title.includes(',') ? `${title},` : title
}

const NEAR_END_S = 120
const NEAR_END_SHARE = 0.2

/** Whether a live view is about to meet its time limit. */
export const isNearLimit = (seconds: number, limitS: number): boolean => limitS - seconds < Math.min(NEAR_END_S, NEAR_END_SHARE * limitS)

function firmwareNews(run: LabFirmwareRun, estimate: Estimate | undefined): { key: string; text: string }[] {
  const { firmware: { kind, ref }, max_seconds: limitS } = run
  if (kind === 'live') {
    if (run.state !== 'running' || limitS === null || !isNearLimit(run.seconds, limitS)) return []
    return [{ key: `near:${limitS}`, text: `${ref} switches off in less than 2 minutes. The limit is ${minutesText(limitS)}.` }]
  }
  const subject = runSubject(run)
  if (!isOpen(run)) return [{ key: 'ended', text: run.state === 'done' || !run.reason ? `${subject} is done.` : `${runTitle(run)}: ${inSentence(run.reason.text)}` }]
  if (run.state === 'waiting') return isWaitingToBegin(run) && run.waits_for ? [{ key: 'waits', text: `${subject} waits ${awaitedByText(run)}.` }] : []
  return [{ key: 'runs', text: `${subject} is being emulated.` }, ...warningNews(subject, run, estimate)]
}

export type FocusTarget = { kind: 'entry' | 'result'; id: string } | { kind: 'action'; id: string; action: string } | { kind: 'title' | 'results' }

type FocusLoss = {
  /** The entry that held the focus, and what in it. Null for a button of the whole list. */
  id: string | null
  action: string | null
  /** That control is still there: its entry has only moved. */
  hasAction: boolean
  before: string[]
  after: string[]
  /** Runs that have become a result, or were started again, by the id of the run. */
  results: ReadonlyMap<string, string>
  successors: ReadonlyMap<string, string>
}

/** Where the focus goes when the control that had it is gone. Never onto something that a second press would start. */
export function focusAfter({ id, action, hasAction, before, after, results, successors }: FocusLoss): FocusTarget {
  if (id === null) return { kind: after.length ? 'title' : 'results' }
  if (after.includes(id)) {
    const next = action !== null && hasAction ? action : action === 'raise' ? 'stop' : null
    return next === null ? { kind: 'entry', id } : { kind: 'action', id, action: next }
  }
  const successor = successors.get(id)
  if (successor && after.includes(successor)) return { kind: 'entry', id: successor }
  const result = results.get(successor ?? id)
  if (result) return { kind: 'result', id: result }
  const next = before.slice(before.indexOf(id) + 1).find(other => after.includes(other))
  if (next) return { kind: 'entry', id: next }
  return { kind: after.length ? 'title' : 'results' }
}

/** Whether Save has something to send. A limit that nobody typed is not saved in its rounded form, unless another one holds by now. */
export const isLimitChanged = ({ text, openedS, presentS }: { text: string; openedS: number; presentS: number }): boolean =>
  presentS !== openedS || text !== String(limitMinutes(openedS))

/** 32 hex digits. `randomUUID` exists only on pages served over HTTPS. */
export function newRunId(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('')
}
