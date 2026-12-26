import type { SessionPhase } from './firmwareLive'
import { isNearLimit } from './labOpenRuns'
import { clock } from './labRuns'
import { nextLimit } from './openRunTexts'

export type PowerInput = {
  phase: SessionPhase
  elapsedMs: number | null
  limitMs: number
  /** What a session that has no emulator yet waits for, after "Waiting". */
  awaited: string
  /** The server did not answer. */
  isLost: boolean
  lastSession: string
  otherOn: boolean
  hasFirmware: boolean
  issues: string[]
  available: boolean
  canWrite: boolean
  current: boolean
  busy: boolean
}
export type PowerView = {
  label: '' | 'Power on' | 'Power off' | 'Cancel'
  action: 'on' | 'off' | null
  disabled: boolean
  status: string
  clock: string
  /** The limit in seconds to offer when the present one is near, else null. */
  allowS: number | null
}

const MS_PER_S = 1000

/** Why the device can neither be switched on nor record, or null. An empty reason stands beside the device. */
export function blockedReason({ issues, current, available, hasFirmware }: Pick<PowerInput, 'issues' | 'current' | 'available' | 'hasFirmware'>): string | null {
  if (issues.length) return ''
  if (!current) return 'Power on works on the latest revision.'
  if (!available) return 'Firmware runs are not available on this server. Uploads still work.'
  return hasFirmware ? null : 'Upload firmware first.'
}

export function powerView(input: PowerInput): PowerView {
  const view = (label: PowerView['label'], disabled: boolean, action: PowerView['action'], status: string): PowerView =>
    ({ label, disabled, action, status, clock: '', allowS: null })
  if (!input.canWrite) return view('', true, null, 'Only owners and editors can power the device on.')
  if (input.phase === 'waiting') return view('Cancel', input.busy, 'off', `Waiting ${input.awaited}`)
  if (input.phase === 'starting') return view('Power off', input.busy, 'off', 'Starting…')
  if (input.phase === 'on') return input.isLost
    ? view('Power off', input.busy, 'off', 'No connection. The device stays on for 2 minutes without this page.')
    : { ...view('Power off', input.busy, 'off', 'On'), ...runningClock(input) }
  if (input.phase === 'stopping') return view('Power off', true, null, 'Switching off…')
  const reason = blockedReason(input)
  if (reason !== null) return view('Power on', true, null, reason)
  if (input.otherOn) return view('Power on', true, null, 'Another device of this project is on. Switch it off first.')
  return view('Power on', input.busy, 'on', input.lastSession || 'Starts fresh from the uploaded firmware. Saved settings are not kept.')
}

function runningClock({ elapsedMs, limitMs }: PowerInput): Pick<PowerView, 'clock' | 'allowS'> {
  const elapsed = Math.max(0, Math.min(elapsedMs ?? 0, limitMs))
  const limitS = limitMs / MS_PER_S
  return { clock: `${clock(elapsed)} of ${clock(limitMs)}`, allowS: limitS > 0 && isNearLimit(elapsed / MS_PER_S, limitS) ? nextLimit(null, limitS) : null }
}
