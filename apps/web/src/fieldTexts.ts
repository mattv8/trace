import type { FieldChannel, FieldCode, FieldQuantity, FieldRunState, FieldSummary } from './fieldApi'
import type { FieldPlace, FieldPlaceKind } from './fieldData'
import { fieldResults } from './fieldPicture'
import { formatSi } from './labScope'
import { clockText, limitName, minutesText, nextLimit } from './openRunTexts'
import type { ShownFields } from './fieldSession'
import type { FieldView } from './useFieldView'

export type StatusInput = Pick<FieldView, 'state' | 'code' | 'reason' | 'endedBy' | 'needsS' | 'elapsedS' | 'limitS' | 'projectLimitS' | 'ahead' | 'isStopping' | 'dataFailed'> & { shown: Pick<ShownFields, 'summary' | 'limitS' | 'isEarlier'> | null }

export interface Viewpoint {
  canRun: boolean
  /** The first moment after a run of this page, in which most calculations begin. */
  isStarting?: boolean
}

interface StatusPiece {
  text: string
  /** Left out where the line is narrow, so that it stays one line. */
  isExtra?: true
}

export type StatusAction =
  | { does: 'calculate' | 'load'; label: string }
  | { does: 'stop'; label: string; isPressed: boolean }
  | { does: 'raise'; label: string; limitS: number }

export interface StatusLine {
  /** With a dot in front: the fields can be seen, but they are not as good as they should be. */
  isWarning: boolean
  /** The pictures expired, and the summary is kept. */
  isRetained?: true
  /** All pieces. */
  text: string
  pieces: StatusPiece[]
  action: StatusAction | null
  isBusy: boolean
}

interface CodeLine { text: string; action?: string; forViewers?: string }

const CALCULATE = 'Calculate fields'
const TRY_AGAIN = 'Try again'
const CANNOT_START = 'Viewers cannot start them.'
const CANNOT_RESTART = 'Viewers cannot start them again.'
const MISSING_RENDERS = 'No fields: the renders for this revision are missing.'
const NOT_MEASURED = 'Calculated, not measured.'
const STOOD_STILL = 'the calculation stood still for 10 minutes.'
const EXPIRED = 'Field pictures expired.'

/** Codes whose text the page words itself. The others show the reason as the server sent it. */
const CODE_LINES: Partial<Record<FieldCode, CodeLine>> = {
  NOT_CALCULATED: { text: 'Fields not calculated for this result.', action: CALCULATE },
  STOPPED: { text: 'No fields: the calculation was stopped.', action: CALCULATE },
  NOT_ROUTED: { text: 'No fields: the board is not routed.' },
  NOT_FILLED: {
    text: `${MISSING_RENDERS} Update renders, then calculate again.`, action: CALCULATE,
    forViewers: `${MISSING_RENDERS} Viewers cannot update them.`,
  },
  NOT_REPRODUCED: { text: 'No fields: the simulation could not be repeated exactly.' },
  TOO_LARGE: { text: 'No fields: this board is too large to calculate here.' },
}

const lineOf = (pieces: StatusPiece[], action: StatusAction | null = null, isBusy = false): StatusLine =>
  ({ text: pieces.map(piece => piece.text).join(''), pieces, action, isBusy, isWarning: false })
const said = (text: string, action: StatusAction | null = null) => lineOf([{ text }], action)
const extra = (text: string): StatusPiece => ({ text, isExtra: true })

const failure = (code: string, reason: string) => code === 'TIMEOUT' ? STOOD_STILL : reason

/** The error that remains where the time or the memory limit ended the refinement, or null where something else ended it. */
export function endedAtLimit(summary: Pick<FieldSummary, 'limits'> | null): { errorPct: number | null; limitedBy: 'time' | 'memory' } | null {
  const limitedBy = summary?.limits?.mesh?.limited_by
  if (!summary || (limitedBy !== 'time' && limitedBy !== 'memory')) return null
  const { error_pct: error } = summary.limits.mesh
  return { errorPct: typeof error === 'number' ? error : null, limitedBy }
}

/** For the tag at the legend. */
export function limitedText(errorPct: number | null): string {
  return errorPct === null ? 'Accuracy unknown' : `Up to ${threeDigits(errorPct)}\u00a0% off`
}

/** Offers more time. Where the project already allows more, that number counts. */
function raise(usedS: number | null, { needsS, projectLimitS }: Pick<StatusInput, 'needsS' | 'projectLimitS'>): StatusAction {
  const limitS = Math.max(nextLimit(needsS, usedS ?? 0), projectLimitS ?? 0)
  return { does: 'raise', limitS, label: `Recalculate with ${minutesText(limitS)}` }
}

function waitingPieces({ code, reason, ahead }: StatusInput): StatusPiece[] {
  if (code === 'INTERRUPTED') return [{ text: `Fields: ${reason}` }]
  const turn = ahead === null ? 'waiting for their turn' : ahead === 0 ? 'starting next' : ahead === 1 ? '1 calculation goes first' : `${ahead} calculations go first`
  return [{ text: `Fields: ${turn}.` }, extra(' The time limit has not started.')]
}

function workingPieces({ state, elapsedS, limitS }: StatusInput): StatusPiece[] {
  const clock = clockText(elapsedS)
  const limit = limitS === null ? [] : [extra(`, limit ${minutesText(limitS)}`)]
  if (state === 'recording') return [{ text: 'Fields: simulating' }, extra(' again for the current of every pad'), { text: `… ${clock}` }, ...limit]
  const isLate = limitS !== null && elapsedS > limitS
  return [{ text: `Fields: ${isLate ? 'finishing' : 'calculating'}… ${clock}` }, ...limit]
}

/** Accuracy of fields that memory cut short: the server's error, or an unknown one. */
const memoryAccuracy = (errorPct: number | null) => errorPct === null ? 'accuracy unknown' : `up to ${threeDigits(errorPct)}\u00a0% error`

/** Fields that are shown, and what became of a later calculation. */
function readyLine(input: StatusInput, canRun: boolean): StatusLine {
  const { code, reason, shown, limitS, projectLimitS, endedBy } = input
  const limited = endedAtLimit(shown?.summary ?? null)
  const isMemory = limited?.limitedBy === 'memory'
  const wasStopped = code === 'STOPPED', wasReplaced = code === 'REPLACED'
  const hasFailed = !!code && !wasStopped && !wasReplaced
  const limit = limitName(shown?.limitS ?? limitS ?? 0)
  const accuracy = limited && (limited.errorPct === null ? 'accuracy unknown' : `up to ${threeDigits(limited.errorPct)}\u00a0% off`)
  const sentences = [
    hasFailed ? `Fields ready. The last recalculation failed: ${failure(code, reason)}${limited ? ` These were cut short by the ${limit}, ${accuracy}.` : ''}`
      : limited && isMemory ? `Fields ready, ${memoryAccuracy(limited.errorPct)} (memory).`
        : limited ? `Fields cut short by the ${limit}, ${accuracy}.`
          : wasStopped ? 'Fields ready. The last recalculation was stopped.'
            : wasReplaced ? 'Fields ready. The last recalculation did not run, because a newer request took its place.' : 'Fields ready.',
    NOT_MEASURED,
  ]
  const neededMore = hasFailed && endedBy === 'LIMIT'
  // More time does not help where memory ended the refinement: the other fields are offered in Validity instead.
  const offersMore = (!!limited && !isMemory) || neededMore
  const action = offersMore ? raise(neededMore ? projectLimitS : limitS, input) : null
  if (action && !canRun) sentences.push('Viewers cannot recalculate the fields.')
  const pieces: StatusPiece[] = [{ text: sentences.join(' ') }]
  if (shown?.summary?.limits.availability?.electric_field?.state === 'omitted') pieces.push(extra(' Electric stress omitted.'))
  return { ...lineOf(pieces, canRun ? action : null), isWarning: !!limited }
}

/** The pictures expired, but the summary stays readable: writers may calculate them again. */
function expiredLine(canRun: boolean): StatusLine {
  if (!canRun) return { ...said(`${EXPIRED} Viewers cannot calculate them.`), isRetained: true }
  return { ...said(`${EXPIRED} Summary kept.`, { does: 'calculate', label: CALCULATE }), isRetained: true }
}

function failedLine(input: StatusInput, canRun: boolean): StatusLine {
  const text = `Fields failed: ${failure(input.code, input.reason)}`
  if (!canRun) return said(`${text} ${CANNOT_RESTART}`)
  return said(text, input.endedBy === 'LIMIT' ? raise(input.limitS, input) : { does: 'calculate', label: TRY_AGAIN })
}

function endedLine(input: StatusInput, canRun: boolean): StatusLine {
  const { state, code, reason, endedBy } = input
  const known = endedBy === 'LIMIT' ? undefined : CODE_LINES[code as FieldCode]
  if (state === 'failed' && !known) return failedLine(input, canRun)
  const canStartByHand = state === 'none' || code === 'NOT_RECORDED'
  const { text, action, forViewers = `${text} ${CANNOT_START}` }: CodeLine = known
    ?? (reason ? { text: `No fields: ${reason}`, action: canStartByHand ? CALCULATE : undefined } : CODE_LINES.NOT_CALCULATED!)
  if (!action) return said(text)
  return canRun ? said(text, { does: 'calculate', label: action }) : said(forViewers)
}

export function statusLine(input: StatusInput, { canRun, isStarting = false }: Viewpoint): StatusLine {
  const { state } = input
  if (isStarting && (state === null || state === 'waiting')) return lineOf([{ text: 'Fields: starting…' }], null, true)
  if (state === null) return said('Checking for fields…')
  if (state === 'ready') return input.dataFailed ? said('Could not load the fields.', { does: 'load', label: TRY_AGAIN })
    : isComing(input) ? lineOf([{ text: 'Fields: loading…' }], null, true) : readyLine(input, canRun)
  if (state === 'evicted' && input.shown?.summary) return expiredLine(canRun)
  if (state !== 'waiting' && state !== 'recording' && state !== 'calculating') return endedLine(input, canRun)
  const stop: StatusAction | null = canRun ? { does: 'stop', label: 'Stop', isPressed: input.isStopping } : null
  if (input.isStopping) return lineOf([{ text: 'Fields: stopping…' }], stop, true)
  return state === 'waiting' ? lineOf(waitingPieces(input), stop) : lineOf(workingPieces(input), stop, true)
}

/** Whether the new fields are finished, but the page still shows those from before them. */
export function isComing({ state, shown, dataFailed }: Pick<StatusInput, 'state' | 'shown' | 'dataFailed'>): boolean {
  return state === 'ready' && !!shown?.isEarlier && !dataFailed
}

/** 0 to 1 while a bar has something to show. */
export function shownProgress({ state, progress, isStopping }: Pick<FieldView, 'state' | 'progress' | 'isStopping'>): number | null {
  const isWorking = (state === 'recording' || state === 'calculating') && !isStopping
  return isWorking && progress > 0 ? progress : null
}

/** So long after a press the button may already mean something else, and a second press was not meant for that. */
const REPEATED_PRESS_MS = 500

/** The second click of a double click, or a second press right after the first one. */
export function isRepeatedPress({ clicks, sinceLastMs }: { clicks: number; sinceLastMs: number }): boolean {
  return clicks > 1 || sinceLastMs < REPEATED_PRESS_MS
}

const PLACE_QUANTITIES: Record<FieldPlaceKind, FieldQuantity> = {
  drop: 'voltage-drop', density: 'current-density', loss: 'current-density', detour: 'return-path', impedance: 'impedance',
  gap: 'electric-stress', magnetic: 'magnetic-field', coupling: 'magnetic-field',
}
/** Kinds that have a legend. They take its unit, so that legend and list show the same number. */
const LEGEND_KINDS: readonly FieldPlaceKind[] = ['drop', 'density', 'impedance', 'gap', 'magnetic']

export const placeQuantity = (kind: FieldPlaceKind): FieldQuantity => PLACE_QUANTITIES[kind]

export const threeDigits = (value: number): number => Number(value.toPrecision(3))

export function placeValue({ kind, value, unit }: FieldPlace): string {
  if (LEGEND_KINDS.includes(kind)) {
    const { gain, unit: shown } = fieldResults[placeQuantity(kind)]
    return `${threeDigits(value * gain)}\u00a0${shown}`
  }
  return unit === '%' ? `${threeDigits(value)}\u00a0%` : formatSi(threeDigits(value), unit)
}

/** What the announcer compares: everything a person who does not see the page has to hear about. */
export interface Heard {
  result: string
  state: FieldRunState | null
  status: string
  dataFailed: boolean
  /** The chosen result, such as "Voltage drop". */
  name: string
  place: string | null
  channels: FieldChannel[]
  tracesReady: boolean
  playing: boolean
  time: string
}

const isActive = (state: FieldRunState | null) => state === 'waiting' || state === 'recording' || state === 'calculating'

function newProbe(before: Heard, now: Heard): FieldChannel | null {
  if (!before.tracesReady) return null
  const placed = now.channels.filter(channel => !before.channels.some(old => old.number === channel.number && old.trace === channel.trace))
  return placed.length === 1 ? placed[0] : null
}

/** The next content of a live region. Only another content is spoken, so a repeated sentence differs by a space at its end. */
export function spokenNext(last: string, text: string): string {
  return last === text ? `${text}\u00a0` : text
}

/** The one sentence to speak after a change, or null. Never while playing. */
export function announcement(before: Heard, now: Heard): string | null {
  if (now.playing || before.result !== now.result) return null
  const hasEnded = isActive(before.state) && !isActive(now.state)
  if (hasEnded || (now.dataFailed && !before.dataFailed)) return now.status
  if (now.place && now.place !== before.place) return now.place
  if (now.name !== before.name) return now.name
  const probe = newProbe(before, now)
  if (probe) return `Channel ${probe.number}: ${probe.label}`
  return before.playing ? now.time : null
}
