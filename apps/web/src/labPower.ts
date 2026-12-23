import type { SessionPhase } from './firmwareLive'
import { clock } from './labRuns'

export type PowerInput = {
  phase: SessionPhase
  elapsedMs: number | null
  limitMs: number
  lastSession: string
  recording: boolean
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
  canRecord: boolean
}

export function powerView(input: PowerInput): PowerView {
  const view = (label: PowerView['label'], disabled: boolean, action: PowerView['action'], status: string, time = '', canRecord = false): PowerView =>
    ({ label, disabled, action, status, clock: time, canRecord })
  if (!input.canWrite) return view('', true, null, 'Only owners and editors can power the device on.')
  if (input.phase === 'waiting') return view('Cancel', input.busy, 'off', 'Waiting for the emulator…')
  if (input.phase === 'starting') return view('Power off', input.busy, 'off', 'Starting…')
  if (input.phase === 'on') return view('Power off', input.busy, 'off', 'On', `${clock(Math.max(0, Math.min(input.elapsedMs ?? 0, input.limitMs)))} of ${clock(input.limitMs)}`)
  if (input.phase === 'stopping') return view('Power off', true, null, 'Switching off…')
  if (input.issues.length) return view('Power on', true, null, '')
  if (!input.current) return view('Power on', true, null, 'Power on works on the latest revision.')
  if (!input.available) return view('Power on', true, null, 'Firmware runs are not available on this server. Uploads still work.')
  if (!input.hasFirmware) return view('Power on', true, null, 'Upload firmware first.')
  if (input.otherOn) return view('Power on', true, null, 'Another device of this project is on. Switch it off first.')
  if (input.recording) return view('Power on', true, null, 'Recording 10 s of device time…')
  return view('Power on', input.busy, 'on', input.lastSession || 'Starts fresh from the uploaded firmware. Saved settings are not kept.', '', !input.busy)
}
