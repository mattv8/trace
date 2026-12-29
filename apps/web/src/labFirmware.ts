import type { LabCheck } from './lab'

// Field names follow what _record_view and firmware_view return in tracecad/lab_evidence.py (the endpoint passes the Python records through).

export type EvidenceMethod = 'calculation' | 'mock' | 'emulated-peripheral' | 'emulated-system'
export type InterventionKind = 'environment' | 'guest-state' | 'guest-image' | 'acceptance-profile'
export type FirmwareGateId = 'firmware-pulses' | 'firmware-faults' | 'firmware-network' | 'firmware-profile-pulses' | 'firmware-profile-faults'
export type EvidenceReproducibility = 'shape' | 'outcome'
export type PinDrive = 'high' | 'low' | 'hiz' | 'unknown'
export type PinPull = 'none' | 'up' | 'down' | 'unknown'
export type BadgeStatus = 'pass' | 'fail' | 'warning' | 'info' | 'neutral'
export type Badge = { status: BadgeStatus; word: string }

export type EvidenceIntervention = {
  id: string
  kind: InterventionKind
  description: string
  image_sha256: string | null
  count: number | null
  confirmed_by: string | null
}

export type EvidenceRule = { id: string; basis: 'documented' | 'observed-on-silicon' | 'assumed' }

export type EvidenceModel = {
  name: string
  version: string
  validation: 'self-authored' | 'silicon-correlated'
  rules: EvidenceRule[]
}

export type EvidenceScenario = {
  id: string
  title: string
  passed: boolean
  checks: LabCheck[]
  runs: number
  reproducibility: EvidenceReproducibility
  pin_trace_sha256: string | null
  pin_trace_available: boolean
  // One digest per run of the stored observation file; null outside emulated-system records.
  observations_sha256?: string[] | null
}

// GateResult.label is intentionally not sent; the view builds its words from these fields.
export type FirmwareGateView = {
  gate: FirmwareGateId
  claim: string
  passed: boolean
  blockers: string[]
  diagnostic_cases?: string[]
  steered: boolean
  reproducibility: EvidenceReproducibility | null
  // The smallest run count among the record's scenarios the gate requires, when the gate passed; null otherwise.
  runs: number | null
}

export type FaultClosure = {
  id: string
  scenario: string
  fault: string
  gpio: number
  closure_ns: number | null
  window_ns: number
}

export type EvidenceSubjectKind = 'fixture' | 'production-image' | 'profile-image' | 'test-key-image'
// The build profile's name as the build's record states it. Not a closed list: a new board is a new name.
export type EvidenceTarget = string
export const TARGET_NAME = /^[a-z0-9][a-z0-9._-]{0,63}$/

export type FirmwareEvidenceRecordView = {
  sha256: string
  method: EvidenceMethod
  acceptance_profile?: { version: 1; sha256: string }
  network_suite?: { id: string; title: string; sha256: string; driver_sha256: string; scenarios: { id: string; title: string; checks: string[] }[] }
  subject: {
    kind: EvidenceSubjectKind
    target: EvidenceTarget
    firmware_sha256: string
    source_commit: string
    source_commit_verified: boolean
    controller_sources_sha256: Record<string, string> | null
    toolchain: Record<string, string>
  }
  emulator: { base_commit: string; patch_series_sha256: string; seed: number }
  models: EvidenceModel[]
  scenarios: EvidenceScenario[]
  interventions: EvidenceIntervention[]
  not_evidence_for: string[]
  created_at: string
  gates: FirmwareGateView[]
  faults: FaultClosure[]
}

export type PhysicalDesignItem = {
  id: string
  summary: string
  status: string
  category: string
}

export type FirmwareEvidenceView = {
  revision: string
  // Always null in this version: there is no source for "the current build", so no staleness is shown.
  current_firmware: { sha256: string; source: string } | null
  // Null when no command would accept this project.
  record_command: string | null
  physical_items: PhysicalDesignItem[]
  records: FirmwareEvidenceRecordView[]
  // Files the server could not read; the server gives the reason.
  unreadable: { file: string; reason: string }[]
  // Records the server read but this version does not recognize. The digest is null when the record has no usable one.
  unrecognized: { sha256: string | null }[]
}

// Which reset domains a reset reached: a named scope, or `mask-<hex>` for any other reset mask.
export type ResetScope = 'power-on' | 'digital' | 'pro-cpu' | 'app-cpu' | 'cpus' | `mask-${string}`

export type PinTraceView = {
  sha256: string
  schema: 'trace.pin-trace/1'
  time_base: 'virtual_ns'
  duration_ns: number
  pins: number[]
  initial: Record<string, { drive: PinDrive; pull: PinPull }>
  events: { t_ns: number; gpio: number; drive: PinDrive; pull: PinPull; source: string; timed_by: 'peripheral' | 'cpu' }[]
  resets: { t_ns: number; cause: string; scope: ResetScope; injected_by: 'firmware' | 'circuit' | 'test' }[]
  audits: Record<string, { register_writes: number }>
  limitations: string[]
}

// The Lab's firmware request, kept apart from the run so one failure does not hide the other.
export type FirmwareLoad = { status: 'loaded'; view: FirmwareEvidenceView | null } | { status: 'error'; message: string }

// The pin trace the user opened, with the record and scenario that own it.
export type OpenTrace = { sha256: string; record: FirmwareEvidenceRecordView; scenario: EvidenceScenario }

export const NS_PER_MS = 1_000_000

export const GATE_NAMES: Record<FirmwareGateId, string> = {
  'firmware-pulses': 'Output pulses',
  'firmware-faults': 'Fault runs',
  'firmware-network': 'Network behavior',
  'firmware-profile-pulses': 'Output pulses, acceptance profile',
  'firmware-profile-faults': 'Fault runs, acceptance profile',
}

export const METHOD_COPY: Record<EvidenceMethod, { heading: string; sentence: string }> = {
  calculation: { heading: 'Calculation', sentence: 'Encoded RMT ticks captured on the host. No chip was emulated.' },
  mock: { heading: 'Mock', sentence: 'RMT calls replaced by a timer model at link time. The real driver did not run.' },
  'emulated-peripheral': { heading: 'Emulated peripheral', sentence: 'Fixture firmware with the real IDF driver on Trace\'s patched emulator, no network.' },
  'emulated-system': { heading: 'Emulated system', sentence: 'Firmware image on Trace\'s patched emulator with a simulated network.' },
}

export const PROFILE_IMAGE_SENTENCE = 'Built from the production firmware\'s source with a derived build profile, not the production one. Results apply to this profile\'s settings only.'

export const SUBJECT_KIND_WORDS: Record<EvidenceSubjectKind, string> = {
  fixture: 'Fixture image',
  'production-image': 'Production image',
  'profile-image': 'Derived-profile image',
  'test-key-image': 'Test-key image',
}

export const INTERVENTION_KIND_WORDS: Record<InterventionKind, string> = {
  environment: 'Environment',
  'guest-state': 'Guest state',
  'guest-image': 'Guest image',
  'acceptance-profile': 'Acceptance profile',
}

const INTERVENTION_CONSEQUENCES: Record<InterventionKind, string> = {
  environment: 'Emulator condition. The image ran without changes under it.',
  'guest-state': 'Written into the running image from outside. Results show the firmware after this write, not on its own.',
  'guest-image': 'This image differs from the release build. Results apply to this image only.',
  'acceptance-profile': 'This identifies the criteria used to judge this record, not a change to the firmware.',
}

export const STEERED_WORD = 'Unmodified image, steered execution'
export const STEERED_HEADER_SENTENCE = 'The image file was not changed during the run. A tool wrote to its memory or registers while it ran, so the results show steered behavior.'
export const MOCK_BLOCKER = 'A mock result cannot meet a firmware gate.'
export const NOT_RECOGNIZED_REASON = 'not recognized by this version of the app'
export const UNKNOWN_STIMULUS_SENTENCE = 'This version of the app cannot tell what drove this run.'
const REPEAT_CAVEAT = 'CPU-timed edges can differ between runs'
export const SCENARIO_REPEAT_NOTE = 'Matching pin-trace shapes over a few runs do not cover every timing. CPU-timed edges can differ between runs.'

export function isSteered(record: FirmwareEvidenceRecordView): boolean {
  return record.interventions.some((intervention) => intervention.kind === 'guest-state')
}

export function shortHash(sha256: string, length = 12): string {
  return sha256.slice(0, length)
}

// Emulator nanoseconds as milliseconds with four decimals, the precision the closure tables use.
export function milliseconds(ns: number): string {
  return (ns / NS_PER_MS).toFixed(4)
}

function runsWord(runs: number): string {
  return runs === 1 ? '1 run' : `${runs} runs`
}

export function recordHeadingLead(record: FirmwareEvidenceRecordView): string {
  return `${METHOD_COPY[record.method].heading}: ${SUBJECT_KIND_WORDS[record.subject.kind]}, build profile `
}

// A gate is met only when it passed with no blockers and the method is not a mock.
function gateMet(gate: FirmwareGateView, method: EvidenceMethod): boolean {
  return gate.passed && gate.blockers.length === 0 && method !== 'mock'
}

// The one reason a gate that the server marked passed still reads as blocked.
export function mockPassReason(gate: FirmwareGateView, method: EvidenceMethod): string | null {
  return gate.passed && method === 'mock' ? MOCK_BLOCKER : null
}

// A gate that passed is "met in emulation", or "met by calculation" for the host capture. The
// faults gate never reads as met: it records observations.
export function isFaultGate(id: FirmwareGateId): boolean {
  return id === 'firmware-faults' || id === 'firmware-profile-faults'
}

export function gateBadge(gate: FirmwareGateView, method: EvidenceMethod): Badge {
  if (isFaultGate(gate.gate)) {
    return gate.passed ? { status: 'neutral', word: 'Recorded' } : { status: 'warning', word: 'Incomplete' }
  }
  if (!gateMet(gate, method)) return { status: 'warning', word: 'Blocked' }
  return method === 'calculation' ? { status: 'info', word: 'Met by calculation' } : { status: 'info', word: 'Met in emulation' }
}

export function scenarioBadge(scenario: EvidenceScenario): Badge {
  if (!scenario.passed || scenario.checks.some((check) => check.status === 'fail')) return { status: 'fail', word: 'Fail' }
  if (scenario.checks.length === 0 || scenario.checks.some((check) => check.status === 'unknown')) return { status: 'warning', word: 'Not verified' }
  return { status: 'info', word: 'Pass' }
}

export function checkBadge(check: LabCheck): Badge {
  if (check.status === 'fail') return { status: 'fail', word: 'Fail' }
  if (check.status === 'unknown') return { status: 'warning', word: 'Not verified' }
  return { status: 'info', word: 'Pass' }
}

// Only a resolved measurement may take the success tone (design section 2.2).
export function physicalBadge(item: PhysicalDesignItem): Badge {
  if (item.status === 'open') return { status: 'neutral', word: 'Open' }
  if (item.status !== 'resolved') return { status: 'neutral', word: 'Unknown status' }
  if (item.category === 'measurement') return { status: 'pass', word: 'Measured' }
  return { status: 'warning', word: 'Resolved without a measurement' }
}

// Repeatability describes what passed. It is never shown beside a gate that did not pass, which names no run count.
export function gateReproducibilityLine(gate: FirmwareGateView, method: EvidenceMethod): string | null {
  const runs = gate.runs
  if (!gateMet(gate, method) || !gate.reproducibility || runs === null) return null
  if (gate.reproducibility === 'outcome') return `Same outcome over ${runsWord(runs)}.`
  return `Same pin-trace shape and peripheral-timed widths over ${runsWord(runs)}. ${REPEAT_CAVEAT}, and ${runs === 1 ? 'one run does' : `${runs} runs do`} not cover every timing.`
}

export function scenarioRunsLine(scenario: EvidenceScenario): string {
  return scenario.reproducibility === 'shape'
    ? `${runsWord(scenario.runs)}, same pin-trace shape`
    : `${runsWord(scenario.runs)}, same outcome`
}

export function interventionConsequence(kind: InterventionKind): string {
  return INTERVENTION_CONSEQUENCES[kind]
}

// The guest-state sentence, built from parts so a missing value is said plainly.
export function guestStateSentence(intervention: EvidenceIntervention): string {
  const count = intervention.count === null ? 'Write count not recorded'
    : intervention.count === 1 ? 'Written once'
      : `Written ${intervention.count} times`
  const image = intervention.image_sha256 === null ? ', image not recorded' : ` into image ${shortHash(intervention.image_sha256)}`
  const confirmation = intervention.confirmed_by === null || intervention.confirmed_by === ''
    ? 'No independent confirmation recorded.'
    : `Confirmed by ${intervention.confirmed_by}.`
  return `${count}${image}. ${confirmation}`
}

export function unreadableSentence(count: number): string {
  return count === 1
    ? '1 record file could not be read and is not shown.'
    : `${count} record files could not be read and are not shown.`
}

export function unrecognizedSentence(count: number): string {
  return count === 1
    ? '1 record uses values this version of the app does not recognize and is not shown.'
    : `${count} records use values this version of the app does not recognize and are not shown.`
}

export function findStimulusScenario(view: FirmwareEvidenceView, sha256: string): OpenTrace | null {
  for (const record of view.records) {
    const scenario = record.scenarios.find((item) => item.pin_trace_sha256 === sha256)
    if (scenario) return { sha256, record, scenario }
  }
  return null
}
