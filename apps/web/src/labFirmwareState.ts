import { firmwareSupportsLive, firmwareUnavailableReason, type FirmwareCapabilities, type FirmwareEndings, type FirmwareReuse, type FirmwareRun, type FirmwareTimes } from './firmwareLive'
import type { LabFirmwareRun, LabRunReasonCode } from './lab'
import { isOpen } from './labOpenRuns'
import type { RunEntry } from './labOpenRuns'
import { powerView, type PowerView } from './labPower'
import { clock, isNew, sessionEnd } from './labRuns'
import { elapsedNow, type LiveSession } from './liveSession'
import type { PinLabel } from './labPins'
import { longestChipTime } from './labRecord'
import { awaitedByText } from './openRunTexts'
import { formatRevision, type RevisionMeta } from './RevisionSelect'
import { formatFirmwarePin } from './firmwarePins'

export function devices(capabilities: FirmwareCapabilities): FirmwareCapabilities['mcus'] {
  return capabilities.mcus.filter(mcu => capabilities.devices
    ? capabilities.devices.includes(mcu.ref)
    : capabilities.targets?.includes(mcu.target))
}

/** `run` is the last one that counts for the scenario: a qualification, or an experiment if it is too long for that. */
export type ScenarioRow = { id: string; endNs: number; isTooLong: boolean; title?: string; summary?: string; run?: FirmwareRun; code?: LabRunReasonCode }

function deriveScenarioSummary(scenario: FirmwareRun['scenario'], capabilities: FirmwareCapabilities, ref: string): string | undefined {
  const labels = pinLabels(capabilities, ref)
  const target = capabilities.mcus.find(mcu => mcu.ref === ref)?.target ?? ''
  const describe = (items: { gpio: number }[], name: string) => {
    if (!items.length) return ''
    const pins = [...new Set(items.map(item => labels[String(item.gpio)]?.name || formatFirmwarePin(target, item.gpio)))]
    return `${items.length} ${name}${items.length === 1 ? '' : 's'} (${pins.join(', ')})`
  }
  const parts = [describe(scenario.inputs ?? [], 'input'), describe(scenario.analog ?? [], 'analog input')]
  if (scenario.checks?.length) parts.push(`${scenario.checks.length} check${scenario.checks.length === 1 ? '' : 's'}`)
  return parts.filter(Boolean).join('; ') || undefined
}

export function scenarioRows(capabilities: FirmwareCapabilities, ref: string): ScenarioRow[] {
  const image = capabilities.assignments?.[ref]?.image
  return Object.entries(capabilities.scenarios?.[ref] ?? {}).sort(([a], [b]) => a.localeCompare(b)).map(([id, stored]) => {
    const { end_ns: endNs } = stored.scenario
    const isTooLong = endNs > (capabilities.limits?.qualification_ns ?? Infinity)
    const kind = isTooLong ? 'experiment' : 'qualification'
    const run = image ? capabilities.runs.find(run => run.ref === ref && run.kind === kind && run.scenario.id === id && run.image === image && run.digest === stored.digest) : undefined
    const notes = capabilities.scenario_notes?.[ref]?.[id]
    return { id, endNs, isTooLong, title: notes?.title ?? undefined, summary: notes?.summary ?? deriveScenarioSummary(stored.scenario, capabilities, ref), run, code: run && capabilities.endings?.[run.id] }
  })
}

export function pinLabels(capabilities: FirmwareCapabilities, ref: string, options?: { injectableAnalog?: ReadonlySet<number> | number[] }): Record<string, PinLabel> {
  const labels: Record<string, PinLabel> = {}
  const nets = capabilities.mcus.find(mcu => mcu.ref === ref)?.pins ?? {}
  const target = capabilities.mcus.find(mcu => mcu.ref === ref)?.target ?? ''
  const io = (capabilities.human_io ?? []).filter(part => part.mcu === ref && part.gpio !== null && part.traced)
  const analog = io.filter(part => part.kind === 'analog')
  const injectable = new Set(options?.injectableAnalog)
  const pins = new Set([...Object.keys(nets), ...io.map(part => String(part.gpio))])
  for (const gpio of pins) {
    const net = nets[gpio] ?? ''
    const parts = io.filter(part => part.gpio === Number(gpio))
    if (parts.length === 1) {
      const part = parts[0]
      const kind = part.kind === 'reset' ? undefined : part.kind
      labels[gpio] = { name: [part.ref, part.label].filter(Boolean).join(' '), order: io.indexOf(part), ...(kind && { kind }), ...(part.active !== null && { active: part.active }),
        ...(part.kind === 'analog' && { scale: part.scale, scopeIndex: ([1, 2, 3, 4] as const)[analog.indexOf(part) % 4], liveSettable: injectable.has(Number(gpio)) }) }
    } else if (parts.length) {
      const analogPart = parts.find(part => part.kind === 'analog')
      labels[gpio] = { name: parts.map(part => part.ref).join(', '), order: io.indexOf(parts[0]),
        ...(analogPart && { kind: 'analog', scale: analogPart.scale, scopeIndex: ([1, 2, 3, 4] as const)[analog.indexOf(analogPart) % 4], liveSettable: injectable.has(Number(gpio)) }) }
    }
    else if (net && net !== formatFirmwarePin(target, Number(gpio))) labels[gpio] = { name: net }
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
/** The rows in the order of the age they show: that of the end, or of the start where no end is known. */
export function newestEndFirst(ended: FirmwareRun[], times: Record<string, FirmwareTimes>): FirmwareRun[] {
  const ageOf = ({ id }: FirmwareRun) => timeOf(times[id]?.finished ?? times[id]?.started ?? times[id]?.submitted) || 0
  return [...ended].sort((a, b) => ageOf(b) - ageOf(a))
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
export function reuseNotice(answer: FirmwareReuse, from: string, revisionMeta?: RevisionMeta): string {
  const total = (answer.copied ?? answer.scenarios ?? []).length
  const source = answer.from_project || formatRevision(revisionMeta, from)
  const base = total ? `Firmware and ${total} scenario${total === 1 ? '' : 's'} copied from ${source}. Run them again to get results for this revision.`
    : `Firmware copied from ${source}.`
  const count = answer.skipped.filter(item => item.code === 'invalid').length
  const invalid = count === 1 ? ' 1 scenario no longer fits this design and was left out.'
    : count > 1 ? ` ${count} scenarios no longer fit this design and were left out.` : ''
  const mismatches = answer.skipped.filter(item => item.code === 'signal_mismatch')
  const mismatch = mismatches.length ? ` ${mismatches.length} scenario${mismatches.length === 1 ? '' : 's'} had signal mismatches and were left out: ${mismatches.map(item => item.detail ? `${item.id}: ${item.detail}` : item.id).join('; ')}.` : ''
  return base + invalid + mismatch
}
/** A run that was started here, and when that was known. */
export type StartedRun = { run: FirmwareRun; at: number }
/** The started runs that an answer cannot have yet, because it was asked for before. Any later answer knows better whether there is such a run. */
export function notYetListed(started: ReadonlyMap<string, StartedRun>, { listed, askedAt }: { listed: FirmwareRun[]; askedAt: number }): Map<string, StartedRun> {
  const names = new Set(listed.map(({ id }) => id))
  return new Map([...started].filter(([id, { at }]) => at >= askedAt && !names.has(id)))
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
  const cause = listed?.waits_for ?? null
  return `${awaitedByText({ waits_for: cause, mine: listed?.mine ?? true })}…${cause === 'emulator' && places === 1 ? ' This server has one.' : ''}`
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
  const unavailable = firmwareUnavailableReason(capabilities, mcu.target)
  if ((!own || own.phase === 'off') && !firmwareSupportsLive(capabilities, mcu.target)) {
    const status = 'No live mode. Use a scripted scenario.'
    return { label: '', action: null, disabled: true, status: unavailable ? `${status} ${unavailable}` : status, clock: '', allowS: null }
  }
  const view = powerView({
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
    available: !unavailable,
    canWrite, current, busy,
  })
  // A server that takes no chip time has a fixed limit for live views, too.
  return longestChipTime(capabilities.limits) === null ? { ...view, allowS: null } : view
}

/** Such a device has nothing in this revision that the state of its session could depend on. */
const absentDevice = (ref: string): DevicePowerInput['mcu'] => ({ ref, target: '', pins: {}, issues: [] })

/** The power of a session whose device the shown revision does not have, so that no power bar can switch it off. It lasts as long as its entry. */
export function absentDevicePower({ session, ...input }: Omit<DevicePowerInput, 'mcu'>): PowerView | null {
  if (!input.canWrite || !session || devices(input.capabilities).some(({ ref }) => ref === session.ref)) return null
  const lasting: LiveSession = session.phase === 'off' ? { ...session, phase: 'stopping' } : session
  return devicePower({ ...input, session: lasting, mcu: absentDevice(session.ref) })
}

/** So many of the last runs of a revision a server lists, besides the open ones. */
const RECENT_RUNS = 100
const MOST_ENDED = 20

/** The newest details of ended runs, and the one on display. Those that ended last are at the end of the map. */
export function newestEnded(ended: ReadonlyMap<string, FirmwareRun>, shown: string): ReadonlyMap<string, FirmwareRun> {
  if (ended.size <= MOST_ENDED) return ended
  const newest = new Set([...ended.keys()].slice(-MOST_ENDED)).add(shown)
  return new Map([...ended].filter(([id]) => newest.has(id)))
}

/** The details that a new answer still leaves needed: not those it lists as ended, nor those that it would list if the server still had them. */
export function endedBeyond(ended: ReadonlyMap<string, FirmwareRun>, { listed, revision }: { listed: FirmwareRun[]; revision: string }): ReadonlyMap<string, FirmwareRun> {
  const byId = new Map(listed.map(run => [run.id, run]))
  const ofRevision = listed.filter(run => run.revision === revision)
  // Open runs are listed however old they are, so only an ended one says how far back the list goes.
  const oldest = ofRevision.length < RECENT_RUNS ? -Infinity : Math.min(...ofRevision.filter(run => !isActive(run)).map(({ seq }) => seq ?? Infinity))
  const isCovered = (run: FirmwareRun) => run.revision === revision && (run.seq ?? 0) > oldest
  const isNeeded = (run: FirmwareRun) => {
    const other = byId.get(run.id)
    return other ? isActive(other) : !isCovered(run)
  }
  const needed = [...ended].filter(([, run]) => isNeeded(run))
  return needed.length === ended.size ? ended : new Map(needed)
}
