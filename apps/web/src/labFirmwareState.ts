import type { FirmwareCapabilities, FirmwareEndings, FirmwareReuse, FirmwareRun, FirmwareTimes } from './firmwareLive'
import type { LabFirmwareRun, LabRunReasonCode } from './lab'
import { isOpen } from './labOpenRuns'
import type { RunEntry } from './labOpenRuns'
import { powerView, type PowerView } from './labPower'
import { clock, isNew, sessionEnd } from './labRuns'
import { elapsedNow, type LiveSession } from './liveSession'
import type { PinLabel } from './labPins'
import { awaitedByText } from './openRunTexts'

export function devices(capabilities: FirmwareCapabilities): FirmwareCapabilities['mcus'] {
  return capabilities.mcus.filter(mcu => capabilities.devices
    ? capabilities.devices.includes(mcu.ref)
    : capabilities.targets?.includes(mcu.target))
}

/** `run` is the last one that counts for the scenario: a qualification, or an experiment if it is too long for that. */
export type ScenarioRow = { id: string; endNs: number; isTooLong: boolean; run?: FirmwareRun; code?: LabRunReasonCode }

export function scenarioRows(capabilities: FirmwareCapabilities, ref: string): ScenarioRow[] {
  const image = capabilities.assignments?.[ref]?.image
  return Object.entries(capabilities.scenarios?.[ref] ?? {}).sort(([a], [b]) => a.localeCompare(b)).map(([id, stored]) => {
    const { end_ns: endNs } = stored.scenario
    const isTooLong = endNs > (capabilities.limits?.qualification_ns ?? Infinity)
    const kind = isTooLong ? 'experiment' : 'qualification'
    const run = image ? capabilities.runs.find(run => run.ref === ref && run.kind === kind && run.scenario.id === id && run.image === image && run.digest === stored.digest) : undefined
    return { id, endNs, isTooLong, run, code: run && capabilities.endings?.[run.id] }
  })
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
const SHORTAGES: Record<string, string> = {
  storage: "the firmware storage of the project's owner is full", disk: 'the disk of the server is nearly full',
  memory: 'the emulator needed more memory than its container has', output: 'the server limits the output of a run',
}
export function lastSessionText(session: Pick<LiveSession, 'phase' | 'status' | 'elapsedMs' | 'checks'> | null): string {
  if (!session || session.phase !== 'off') return ''
  if (session.status === 'error') return 'The session ended with an error. It is in the list.'
  if (session.status === 'gone') return 'The session is no longer available.'
  const reason = session.checks.find(check => check.kind === 'session')?.detail
  const after = session.elapsedMs === null ? '' : `Off after ${clock(session.elapsedMs)}`
  if (reason === 'stopped') return after ? `${after}. The session is in the list.` : 'Switched off before it started.'
  if (reason === 'unattended') return 'Switched off because nobody was watching for 2 minutes. The session is in the list.'
  if (reason === 'limit') return `${after ? `${after}, the time limit` : 'Switched off by the time limit'}. The session is in the list.`
  if (reason && Object.hasOwn(SHORTAGES, reason)) return `${after || 'Switched off'}: ${SHORTAGES[reason]}. The session is in the list.`
  const ending = sessionEnd({ kind: 'live', checks: session.checks })
  return ending ? `${ending} The session is in the list.` : ''
}
/** What is shown if nothing was chosen: the live view, else the newest own open run, else the newest row. */
export function firstSelection(runs: FirmwareRun[], entries: RunEntry[]): string {
  const ofKind = (kind: RunEntry['kind']) => entries.filter(entry => entry.kind === kind).map(({ run }) => run as LabFirmwareRun)
  const [live] = ofKind('live')
  const [own] = ofKind('own').sort((a, b) => Date.parse(b.created) - Date.parse(a.created))
  return (live ?? own)?.firmware.run ?? activeLive(runs)?.id ?? runs[0]?.id ?? ''
}
/** The ended runs. An open one is an entry in "In progress", and stays one until the session of the page knows its end. */
export function endedRuns(runs: FirmwareRun[], open: LabFirmwareRun[]): FirmwareRun[] {
  const inProgress = new Set(open.filter(isOpen).map(({ firmware }) => firmware.run))
  return runs.filter(run => !isActive(run) && !inProgress.has(run.id))
}
/** A run of the list of open ones in the form of the others, for one that they leave out. */
function listedRun({ revision, source, firmware }: LabFirmwareRun, origin: FirmwareRun['origin']): FirmwareRun {
  return {
    id: firmware.run, revision, ref: firmware.ref, target: '', image: '', kind: firmware.kind, origin, status: firmware.status, checks: [],
    scenario: { id: firmware.scenario, end_ns: firmware.end_ns, inputs: [], feedback: [], pulls: {} },
  }
}
type RunSources = {
  /** What capabilities and history list: the newest runs, up to a number. */
  stored: FirmwareRun[]
  times: Record<string, FirmwareTimes>
  /** What the list of open runs names, some ended ones too. */
  listed: LabFirmwareRun[]
  /** The details of those that ended while the page was open. */
  ended: ReadonlyMap<string, FirmwareRun>
  origin: FirmwareRun['origin']
}
const timeOf = (iso: string | null | undefined): number => iso ? Date.parse(iso) : NaN
/** The runs that can be shown, newest first. No run is left out only because so many others came after it, nor because a list has not caught up. */
export function knownRuns({ stored, times, listed, ended, origin }: RunSources): FirmwareRun[] {
  const byId = new Map(listed.map(run => [run.firmware.run, run]))
  const known = stored.map(run => {
    const work = byId.get(run.id)
    return ended.get(run.id) ?? (work ? { ...run, status: work.firmware.status, work } : run)
  })
  const names = new Set(known.map(({ id }) => id))
  const missing = [...ended.values(), ...listed.filter(({ firmware }) => !ended.has(firmware.run)).map(run => ({ ...listedRun(run, origin), work: run }))]
    .filter(({ id }) => !names.has(id))
  const createdAt = (run: FirmwareRun) => timeOf(run.work?.created ?? times[run.id]?.submitted)
  for (const run of missing) {
    const place = known.findIndex(other => createdAt(other) < createdAt(run))
    known.splice(place < 0 ? known.length : place, 0, run)
  }
  return known
}
/** The times of runs, those from the run itself where a list has none yet. */
export function runTimes(runs: FirmwareRun[], times: Record<string, FirmwareTimes>): Record<string, FirmwareTimes> {
  const own = runs.flatMap(({ id, work }): [string, FirmwareTimes][] => work && !times[id]?.finished ? [[id, { submitted: work.created, started: work.started, finished: work.ended }]] : [])
  return { ...times, ...Object.fromEntries(own) }
}
/** How runs ended that did not end by themselves, with what the runs themselves say where a list has not caught up. */
export function runEndings(runs: FirmwareRun[], endings: FirmwareEndings): FirmwareEndings {
  return { ...Object.fromEntries(runs.flatMap(({ id, work }) => work?.reason ? [[id, work.reason.code]] : [])), ...endings }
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
export function shownRun(chosen: string, runs: FirmwareRun[], { entries, revision }: { entries: RunEntry[]; revision: string }): FirmwareRun | undefined {
  const fallback = firstSelection(runs.filter(run => run.revision === revision), entries)
  return runs.find(run => run.id === chosen) ?? runs.find(run => run.id === fallback)
}
const LIVE_WORDS: Record<LiveSession['phase'], { word: string; tone: string }> = {
  waiting: { word: 'Waiting', tone: 'neutral' }, starting: { word: 'Starting', tone: 'info' }, on: { word: 'On', tone: 'info' },
  stopping: { word: 'Switching off', tone: 'neutral' }, off: { word: 'Switching off', tone: 'neutral' },
}
/** The badge of a live view in the list. The page follows its own one more closely than the list does. */
export function liveBadge(run: LabFirmwareRun, session: Pick<LiveSession, 'runId' | 'phase'> | null): { word: string; tone: string } {
  if (session?.runId === run.firmware.run) return LIVE_WORDS[session.phase]
  return LIVE_WORDS[run.state === 'waiting' ? 'waiting' : run.reached ? 'on' : 'starting']
}

const MS_PER_S = 1000

function awaitedText(listed: LabFirmwareRun | undefined, places: number | null): string {
  // Until the worker has named another cause.
  const cause = awaitedByText({ waits_for: listed?.waits_for ?? 'emulator', mine: listed?.mine ?? true })
  return `${cause}…${places === 1 ? ' This server has one.' : ''}`
}

type DevicePowerInput = {
  mcu: FirmwareCapabilities['mcus'][number]
  capabilities: FirmwareCapabilities
  session: LiveSession | null
  /** The session in the list of open runs. */
  listed: LabFirmwareRun | undefined
  places: number | null
  busy: boolean
  canWrite: boolean
  current: boolean
  now: number
}

// A session belongs to the device with its ref, whatever its revision: one started before a design change must be possible to switch off.
export function devicePower({ mcu, capabilities, session, listed, places, busy, canWrite, current, now }: DevicePowerInput): PowerView {
  const own = session?.ref === mcu.ref ? session : null
  return powerView({
    phase: own?.phase ?? 'off',
    elapsedMs: own && elapsedNow(own, now),
    // The list hears of more time before the session does.
    limitMs: own ? Math.max(own.limitMs, (listed?.max_seconds ?? 0) * MS_PER_S) : 0,
    awaited: awaitedText(listed, places),
    isLost: !!own?.lost,
    lastSession: lastSessionText(own),
    otherOn: !own && !!session && session.phase !== 'off',
    hasFirmware: !!capabilities.assignments?.[mcu.ref],
    issues: mcu.issues,
    available: capabilities.available !== false,
    canWrite, current, busy,
  })
}
