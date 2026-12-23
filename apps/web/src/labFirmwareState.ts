import type { FirmwareCapabilities, FirmwareReuse, FirmwareRun, FirmwareTimes } from './firmwareLive'
import { powerView, type PowerView } from './labPower'
import { clock, isNew, sessionEnd } from './labRuns'
import { elapsedNow, type LiveSession } from './liveSession'
import type { PinLabel } from './labPins'

export function devices(capabilities: FirmwareCapabilities): FirmwareCapabilities['mcus'] {
  return capabilities.mcus.filter(mcu => capabilities.devices
    ? capabilities.devices.includes(mcu.ref)
    : capabilities.targets?.includes(mcu.target))
}

export function scenarioRows(capabilities: FirmwareCapabilities, ref: string): { id: string; run?: FirmwareRun }[] {
  const image = capabilities.assignments?.[ref]?.image
  return Object.entries(capabilities.scenarios?.[ref] ?? {}).sort(([a], [b]) => a.localeCompare(b)).map(([id, stored]) => ({
    id,
    run: image ? capabilities.runs.find(run => run.ref === ref && run.kind === 'qualification' && run.scenario.id === id && run.image === image && run.digest === stored.digest) : undefined,
  }))
}

export function pinLabels(capabilities: FirmwareCapabilities, ref: string): Record<string, PinLabel> {
  const labels: Record<string, PinLabel> = {}
  const nets = capabilities.mcus.find(mcu => mcu.ref === ref)?.pins ?? {}
  const io = (capabilities.human_io ?? []).filter(part => part.mcu === ref && part.gpio !== null && part.traced)
  const pins = new Set([...Object.keys(nets), ...io.map(part => String(part.gpio))])
  for (const gpio of pins) {
    const net = nets[gpio] ?? ''
    const parts = io.filter(part => part.gpio === Number(gpio))
    if (parts.length === 1) {
      const part = parts[0]
      const kind = part.kind === 'reset' ? undefined : part.kind
      labels[gpio] = { name: [part.ref, part.label].filter(Boolean).join(' '), ...(kind && { kind }), ...(part.active !== null && { active: part.active }) }
    } else if (parts.length) labels[gpio] = { name: parts.map(part => part.ref).join(', ') }
    else if (net && net !== `GPIO${gpio}`) labels[gpio] = { name: net }
  }
  return labels
}

export function isActive(run: FirmwareRun): boolean {
  return run.status === 'queued' || run.status === 'running'
}
export function activeLive(runs: FirmwareRun[]): FirmwareRun | undefined {
  return runs.find(run => run.kind === 'live' && isActive(run))
}
export function isRecording(runs: FirmwareRun[], ref: string): boolean {
  return runs.some(run => run.ref === ref && run.kind === 'start' && isActive(run))
}
export function lastSessionText(session: Pick<LiveSession, 'phase' | 'status' | 'elapsedMs' | 'checks'> | null): string {
  if (!session || session.phase !== 'off') return ''
  if (session.status === 'error') return 'The session ended with an error. It is in the list.'
  if (session.status === 'gone') return 'The session is no longer available.'
  const reason = session.checks.find(check => check.kind === 'session')?.detail
  if (reason === 'stopped') return session.elapsedMs === null ? 'Switched off before it started.' : `Off after ${clock(session.elapsedMs)}. The session is in the list.`
  if (reason === 'limit') return 'Off after 1:00, the longest a session runs. The session is in the list.'
  const ending = sessionEnd({ kind: 'live', checks: session.checks })
  return ending ? `${ending} The session is in the list.` : ''
}
export function firstSelection(runs: FirmwareRun[]): string {
  return activeLive(runs)?.id ?? runs[0]?.id ?? ''
}
export function freshRunIds(runs: FirmwareRun[], times: Record<string, FirmwareTimes>, seen: string | undefined, started: ReadonlySet<string>): Set<string> {
  return new Set(runs.filter(run => isNew(times[run.id]?.finished, seen, started.has(run.id))).map(run => run.id))
}
export function reuseNotice(answer: FirmwareReuse, from: string): string {
  const total = answer.scenarios.length
  const base = total ? `Firmware and ${total} scenario${total === 1 ? '' : 's'} copied from ${from.slice(0, 12)}. Run them again to get results for this revision.`
    : `Firmware copied from ${from.slice(0, 12)}.`
  const count = answer.skipped.filter(item => item.code === 'invalid').length
  return count === 1 ? `${base} 1 scenario no longer fits this design and was left out.`
    : count > 1 ? `${base} ${count} scenarios no longer fit this design and were left out.` : base
}
export function withRun(runs: FirmwareRun[], run: FirmwareRun): FirmwareRun[] {
  return runs.some(item => item.id === run.id) ? runs.map(item => item.id === run.id ? run : item) : [run, ...runs]
}
export function shownRun(chosen: string, runs: FirmwareRun[], older: FirmwareRun[]): FirmwareRun | undefined {
  const fallback = firstSelection(runs)
  return [...runs, ...older].find(run => run.id === chosen) ?? runs.find(run => run.id === fallback)
}

type DevicePowerInput = {
  mcu: FirmwareCapabilities['mcus'][number]
  capabilities: FirmwareCapabilities
  session: LiveSession | null
  busy: boolean
  canWrite: boolean
  current: boolean
  now: number
}

// A session belongs to the device with its ref, whatever its revision: one started before a design change must be possible to switch off.
export function devicePower({ mcu, capabilities, session, busy, canWrite, current, now }: DevicePowerInput): PowerView {
  const own = session?.ref === mcu.ref ? session : null
  return powerView({
    phase: own?.phase ?? 'off',
    elapsedMs: own && elapsedNow(own, now),
    limitMs: own?.limitMs ?? 0,
    lastSession: lastSessionText(own),
    recording: isRecording(capabilities.runs, mcu.ref),
    otherOn: !own && !!session && session.phase !== 'off',
    hasFirmware: !!capabilities.assignments?.[mcu.ref],
    issues: mcu.issues,
    available: capabilities.available !== false,
    canWrite, current, busy,
  })
}
