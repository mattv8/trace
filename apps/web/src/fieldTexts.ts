import type { FieldChannel, FieldCode, FieldQuantity, FieldRunState } from './fieldApi'
import type { FieldPlace, FieldPlaceKind } from './fieldData'
import { fieldResults } from './fieldPicture'
import { formatSi } from './labScope'

export interface StatusInput {
  state: FieldRunState | null
  code: string
  reason: string
  elapsedS: number
  dataFailed: boolean
}

export interface StatusLine {
  text: string
  action: { label: string; does: 'calculate' | 'load' } | null
  isBusy: boolean
}

interface CodeLine { text: string; action?: string; forViewers?: string }

const CALCULATE = 'Calculate fields'
const TRY_AGAIN = 'Try again'
const CANNOT_START = 'Viewers cannot start them.'
const MISSING_RENDERS = 'No fields: the renders for this revision are missing.'

/** Codes whose text the page words itself. The others show the reason as the server sent it. */
const CODE_LINES: Partial<Record<FieldCode, CodeLine>> = {
  NOT_CALCULATED: { text: 'Fields not calculated for this result.', action: CALCULATE },
  QUEUED: { text: 'Fields: waiting for their turn. Previews, checks and manufacturing files go first.' },
  NOT_ROUTED: { text: 'No fields: the board is not routed.' },
  NOT_FILLED: {
    text: `${MISSING_RENDERS} Update renders, then calculate again.`, action: CALCULATE,
    forViewers: `${MISSING_RENDERS} Viewers cannot update them.`,
  },
  NOT_REPRODUCED: { text: 'No fields: the simulation could not be repeated exactly.' },
  TOO_LARGE: { text: 'No fields: this board is too large to calculate here.' },
}

export function clockText(seconds: number): string {
  const whole = Math.floor(seconds)
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`
}

function stateLine(state: FieldRunState, reason: string): CodeLine {
  switch (state) {
    case 'none': return reason ? { text: `No fields: ${reason}`, action: CALCULATE } : CODE_LINES.NOT_CALCULATED!
    case 'waiting': return reason ? { text: `Fields: ${reason}` } : CODE_LINES.QUEUED!
    case 'refused': return { text: `No fields: ${reason}` }
    case 'failed': return { text: `Fields failed: ${reason}`, action: TRY_AGAIN, forViewers: `Fields failed: ${reason} Viewers cannot start them again.` }
    default: return { text: 'Fields ready. Calculated, not measured.' }
  }
}

export function statusLine({ state, code, reason, elapsedS, dataFailed }: StatusInput, canRun: boolean): StatusLine {
  const passive = (text: string, isBusy = false): StatusLine => ({ text, action: null, isBusy })
  if (state === null) return passive('Checking for fields…')
  if (state === 'recording') return passive(`Fields: reading every pad's voltage and current… ${clockText(elapsedS)}`, true)
  if (state === 'calculating') return passive(`Fields: calculating… ${clockText(elapsedS)}`, true)
  if (state === 'ready' && dataFailed) return { text: 'Could not load the fields.', action: { label: TRY_AGAIN, does: 'load' }, isBusy: false }
  const { text, action, forViewers = `${text} ${CANNOT_START}` } = CODE_LINES[code as FieldCode] ?? stateLine(state, reason)
  if (!action) return passive(text)
  return canRun ? { text, action: { label: action, does: 'calculate' }, isBusy: false } : passive(forViewers)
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
