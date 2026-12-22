// Runtime checks at the API boundary. The types in labFirmware.ts describe what this client understands;
// anything else is refused here, so no render path sees an unexpected value.
import { INTERVENTION_KIND_WORDS, METHOD_COPY, SUBJECT_KIND_WORDS, TARGET_WORDS, GATE_NAMES, type EvidenceMethod, type FirmwareEvidenceRecordView, type FirmwareEvidenceView, type PinTraceView } from './labFirmware'

type Json = Record<string, unknown>

// The response is not in the shape this version reads. Callers treat it as unusable, not as a network failure.
export class UnexpectedResponse extends Error {}

const UNEXPECTED_VIEW = 'Unexpected firmware evidence response.'
const UNEXPECTED_TRACE = 'Unexpected pin trace response.'
const DIGEST = /^[0-9a-f]{64}$/
const PIN_DRIVES = ['high', 'low', 'hiz', 'unknown']
const PIN_PULLS = ['none', 'up', 'down', 'unknown']
const CHECK_STATUSES = ['pass', 'fail', 'unknown']
const REPRODUCIBILITY = ['shape', 'outcome']

const isObject = (value: unknown): value is Json => typeof value === 'object' && value !== null && !Array.isArray(value)
const isString = (value: unknown): value is string => typeof value === 'string'
const isNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const isBoolean = (value: unknown): value is boolean => typeof value === 'boolean'
const isOneOf = (values: readonly string[], value: unknown): boolean => isString(value) && values.includes(value)
const isNullable = <T>(value: unknown, guard: (item: unknown) => item is T): value is T | null => value === null || guard(value)
const isListOf = (value: unknown, guard: (item: unknown) => boolean): boolean => Array.isArray(value) && value.every(guard)
const isStringList = (value: unknown): value is string[] => isListOf(value, isString)
const isStringMap = (value: unknown): value is Record<string, string> => isObject(value) && Object.values(value).every(isString)

function isPhysicalItem(value: unknown): boolean {
  return isObject(value) && isString(value.id) && isString(value.summary) && isString(value.status) && isString(value.category)
}

function isUnreadable(value: unknown): boolean {
  return isObject(value) && isString(value.file) && isString(value.reason)
}

function isTopLevel(value: Json): boolean {
  const current = value.current_firmware
  return isString(value.revision)
    && isString(value.record_command)
    && isListOf(value.physical_items, isPhysicalItem)
    && Array.isArray(value.records)
    && isListOf(value.unreadable, isUnreadable)
    && (current === null || (isObject(current) && isString(current.sha256) && isString(current.source)))
}

function isModel(value: unknown): boolean {
  return isObject(value) && isString(value.name) && isString(value.version)
    && isOneOf(['self-authored', 'silicon-correlated'], value.validation)
    && isListOf(value.rules, (rule) => isObject(rule) && isString(rule.id) && isOneOf(['documented', 'observed-on-silicon', 'assumed'], rule.basis))
}

function isCheck(value: unknown): boolean {
  return isObject(value) && isString(value.name) && isOneOf(CHECK_STATUSES, value.status) && isString(value.detail)
}

function isScenario(value: unknown): boolean {
  return isObject(value) && isString(value.id) && isString(value.title) && isBoolean(value.passed)
    && isListOf(value.checks, isCheck) && isNumber(value.runs)
    && isOneOf(REPRODUCIBILITY, value.reproducibility)
    && isNullable(value.pin_trace_sha256, isString) && isBoolean(value.pin_trace_available)
}

function isGate(value: unknown): boolean {
  return isObject(value) && isOneOf(Object.keys(GATE_NAMES), value.gate) && isString(value.claim)
    && isBoolean(value.passed) && isStringList(value.blockers) && isBoolean(value.steered)
    && isNullable(value.reproducibility, (item): item is string => isOneOf(REPRODUCIBILITY, item))
}

function isIntervention(value: unknown): boolean {
  return isObject(value) && isString(value.id) && isOneOf(Object.keys(INTERVENTION_KIND_WORDS), value.kind)
    && isString(value.description) && isNullable(value.image_sha256, isString)
    && isNullable(value.count, isNumber) && isNullable(value.confirmed_by, isString)
}

function isFault(value: unknown): boolean {
  return isObject(value) && isString(value.id) && isString(value.scenario) && isString(value.fault)
    && isNumber(value.gpio) && isNullable(value.closure_ns, isNumber) && isNumber(value.window_ns)
}

function isSubject(value: unknown): boolean {
  return isObject(value) && isOneOf(Object.keys(SUBJECT_KIND_WORDS), value.kind) && isOneOf(Object.keys(TARGET_WORDS), value.target)
    && isString(value.firmware_sha256) && isString(value.source_commit) && isBoolean(value.source_commit_verified)
    && isNullable(value.controller_sources_sha256, isStringMap) && isStringMap(value.toolchain)
}

function isEmulator(value: unknown): boolean {
  return isObject(value) && isString(value.base_commit) && isString(value.patch_series_sha256) && isNumber(value.seed)
}

// A record this version cannot show in full is refused whole, never rendered in part.
export function understoodRecord(value: unknown): value is FirmwareEvidenceRecordView {
  return isObject(value) && isString(value.sha256) && isOneOf(Object.keys(METHOD_COPY), value.method)
    && isSubject(value.subject) && isEmulator(value.emulator)
    && isListOf(value.models, isModel) && isListOf(value.scenarios, isScenario)
    && isListOf(value.interventions, isIntervention) && isStringList(value.not_evidence_for)
    && isString(value.created_at) && isListOf(value.gates, isGate) && isListOf(value.faults, isFault)
}

// The digest a hidden record is stored under, when it has one this version can name.
function usableDigest(value: unknown): string | null {
  return isObject(value) && isString(value.sha256) && DIGEST.test(value.sha256) ? value.sha256 : null
}

// The firmware response at the boundary: null, or a view whose records this version understands.
export function parseFirmwareEvidence(value: unknown): FirmwareEvidenceView | null {
  if (value === null) return null
  if (!isObject(value) || !isTopLevel(value)) throw new UnexpectedResponse(UNEXPECTED_VIEW)
  const records = value.records as unknown[]
  return {
    revision: value.revision as string,
    current_firmware: value.current_firmware as FirmwareEvidenceView['current_firmware'],
    record_command: value.record_command as string,
    physical_items: value.physical_items as FirmwareEvidenceView['physical_items'],
    records: records.filter(understoodRecord),
    unreadable: value.unreadable as FirmwareEvidenceView['unreadable'],
    unrecognized: records.filter((record) => !understoodRecord(record)).map((record) => ({ sha256: usableDigest(record) })),
  }
}

function isStatePair(value: unknown): boolean {
  return isObject(value) && isOneOf(PIN_DRIVES, value.drive) && isOneOf(PIN_PULLS, value.pull)
}

function isPinEvent(value: unknown): boolean {
  return isObject(value) && isNumber(value.t_ns) && isNumber(value.gpio) && isOneOf(PIN_DRIVES, value.drive)
    && isOneOf(PIN_PULLS, value.pull) && isString(value.source) && isOneOf(['peripheral', 'cpu'], value.timed_by)
}

const RESET_SCOPES = ['power-on', 'digital', 'pro-cpu', 'app-cpu', 'cpus']
const MASK_SCOPE = /^mask-[0-9a-f]+$/

function isResetScope(value: unknown): boolean {
  return isOneOf(RESET_SCOPES, value) || (isString(value) && MASK_SCOPE.test(value))
}

function isReset(value: unknown): boolean {
  return isObject(value) && isNumber(value.t_ns) && isString(value.cause) && isResetScope(value.scope)
    && isOneOf(['firmware', 'circuit', 'test'], value.injected_by)
}

function isAudit(value: unknown): boolean {
  return isObject(value) && isNumber(value.register_writes)
}

export function parsePinTrace(value: unknown): PinTraceView {
  if (!isObject(value) || !isString(value.sha256) || value.schema !== 'trace.pin-trace/1' || value.time_base !== 'virtual_ns'
    || !isNumber(value.duration_ns) || !isListOf(value.pins, isNumber) || !isObject(value.initial)
    || !Object.values(value.initial).every(isStatePair) || !isListOf(value.events, isPinEvent)
    || !isListOf(value.resets, isReset) || !isObject(value.audits) || !Object.values(value.audits).every(isAudit)
    || !isStringList(value.limitations)) {
    throw new UnexpectedResponse(UNEXPECTED_TRACE)
  }
  return value as unknown as PinTraceView
}

export type StimulusView =
  | { kind: 'calculation'; sha256: string }
  | { kind: 'pin-trace'; sha256: string; method: EvidenceMethod; steered: boolean }
  | { kind: 'refused'; sha256: string | null }
  | { kind: 'unknown' }

const METHODS = Object.keys(METHOD_COPY) as EvidenceMethod[]

// The stimulus of a run. A refused trace is sent with its digest and no method, in a run whose status is
// unavailable: it is not the stimulus that drove the run, and it is never offered as one.
export function classifyStimulus(value: unknown, status: unknown): StimulusView | null {
  if (value === undefined || value === null) return null
  if (!isObject(value)) return { kind: 'unknown' }
  if (value.kind === 'capture') {
    return isString(value.sha256) && value.method === 'calculation' ? { kind: 'calculation', sha256: value.sha256 } : { kind: 'unknown' }
  }
  if (value.kind !== 'pin-trace') return { kind: 'unknown' }
  const sha256 = isString(value.sha256) ? value.sha256 : null
  if (status === 'unavailable' || value.method === undefined || sha256 === null) return { kind: 'refused', sha256 }
  if (!METHODS.includes(value.method as EvidenceMethod) || !isBoolean(value.steered)) return { kind: 'unknown' }
  return { kind: 'pin-trace', sha256, method: value.method as EvidenceMethod, steered: value.steered }
}
