import type { FieldRunState } from './fieldApi'
import type { FirmwareRunKind } from './firmwareLive'
import type { EvidenceMethod } from './labFirmware'

export type LabSettings = Record<string, string | number>

// The page reads only `general` and `unsupported`; any other name is a circuit model's, and its rows come from `fields`.
export type LabProfile = 'general' | 'unsupported' | (string & {})
export type BenchPurpose = 'release' | 'diagnostic'
export type LabDiagnosticSuite = { digest: string | null; benches: LabBench[]; requirements: Record<string, string> }
export type LabControlPin = { pad: string; net: string; external_parts: string[]; note: string }
export type LabDeviceProvenance = { model: string; version: string; digest: string; mpn: string | null; footprint: string | null; pins: Record<string, string>; source: string; verified: boolean; limitations?: string[]; shared_pads?: Record<string, string[]>; control_pins?: Record<string, LabControlPin> }

export type LabModel = {
  ref: string
  model: string
  fidelity: 'behavioral' | 'analytical' | 'spice' | 'unsupported' | 'port'
  source: string
  private?: boolean
  verified?: boolean
  limitations?: string[]
  digest?: string
  mpn?: string | null
  footprint?: string | null
  pins?: Record<string, string>
  shared_pads?: Record<string, string[]>
  control_pins?: Record<string, LabControlPin>
  state_codes?: Record<string, string>
}

export type LabBackend = {
  name: string
  available: boolean
  detail: string
}

export type LabBenchSource = { id: string; net: string; value: number | null; resistance_ohm: number | null }

export interface PortOnlyItem { ref: string; nets: string[]; role: 'boundary' | 'unresolved'; probed_rails: string[] }
export interface PortOnlyCoverage { total: number; boundary: number; unresolved: number; on_probed_rails: number; items: PortOnlyItem[] }
export interface BenchElement { id: string; kind: 'load' | 'source'; net: string; summary: string }
export type LabBenchProbe = { id: string; kind: string; net?: string; source?: string; ref?: string; observable?: string }
export type TraceDisplayMeta = { direction?: string; stateLabels?: Record<number, string> }

export type LabBench = {
  id: string
  purpose?: BenchPurpose
  corners: string[]
  analysis?: string
  duration_s?: number | null
  step_s?: number | null
  sources?: LabBenchSource[]
  elements?: BenchElement[]
  probes?: LabBenchProbe[]
}

// The parts of a design's simulation_spec that the page reads.
export type LabSimulationSpec = {
  ground?: string
  testbenches?: {
    id: string
    sources?: { id: string; kind: string; return_net?: string | null }[]
    corners?: { id: string; sources?: Record<string, number>; source_resistance_ohm?: Record<string, number> }[]
    sweep?: { source?: string | null } | null
    solver?: { record_from_s?: number | null } | null
  }[]
}

export type LabGeneratorEcho = { text: string; net: string; ref: string | null; pad: string | null }

export type LabDiagnostic = {
  code: string
  message: string
  ref?: string
  source?: string
  bench?: string
  corner?: string
  parameter?: string
  requested?: number
  unit?: string
  min?: number | null
  typ?: number | null
  max?: number | null
  basis?: 'outside_published' | 'at_published_bound' | 'typical_only' | 'assumption' | 'independent_characterization' | 'no_comparable_fact'
  conditions?: string | null
}

export type LabCoverage = Record<string, number | string | boolean | string[] | { covered: number; total: number } | PortOnlyCoverage | undefined> & { port_only?: PortOnlyCoverage }

// A row is shown only while its condition holds, or while its own value is invalid.
export type LabCondition = { key: string; in: (string | number)[] } | { key: string; not_in: (string | number)[] }

type LabFieldBase = { key: string; label: string; when?: LabCondition }
export type LabNumberField = LabFieldBase & { kind: 'number'; min: number; max: number; step: number; unit: string }
export type LabSelectField = LabFieldBase & { kind: 'select'; options: [string, string][] }
export type LabNetField = LabFieldBase & { kind: 'net' }
export type LabField = LabNumberField | LabSelectField | LabNetField

export type LabInfo = {
  revision: string
  profile: LabProfile
  label: string
  fields: LabField[]
  models: LabModel[]
  backends: LabBackend[]
  defaults: LabSettings
  benches?: LabBench[]
  diagnostic_suite?: LabDiagnosticSuite
  diagnostics?: LabDiagnostic[]
  coverage?: LabCoverage
  bench_elements?: BenchElement[]
  bench_elements_note?: string
}

export type LabTrace = {
  name: string
  unit: string
  values: number[]
}

export type LabCheck = {
  name: string
  status: 'pass' | 'fail' | 'unknown'
  detail: string
  requirement?: string
  requirement_text?: string
  assumed?: boolean
  margin?: number
  value?: number
  unit?: string | null
  minimum?: number | null
  maximum?: number | null
  window_s?: [number, number]
  sign_convention?: string
  threshold?: number
  metric?: string
  probe?: string
  reference?: string | null
  direction?: 'rising' | 'falling'
  reference_direction?: 'rising' | 'falling'
  threshold_unit?: string
  reference_threshold?: number | null
  reference_threshold_unit?: string
  reference_threshold_inherited?: boolean
}

export type DeviceLoadingAdvisory = {
  ref: string
  model: string
  version?: string | null
  mpn?: string | null
  observable: string
  quantity: string
  steady_value: number | null
  peak_value: number | null
  unit: string
  rating: { min: number | null; max: number | null; unit: string } | null
  conditions?: string | null
  source?: string | null
  regime: 'above_continuous' | 'within_continuous' | 'transient_only' | 'insufficient_data'
  transient_duration_s?: number | null
  message: string
}

export type LabStressOmittedPart = { ref: string; value?: string; net: string }
export type LabStressStatus = 'exceeded' | 'insufficient_data' | 'within_limit'
export type LabStressAdvisory = {
  id: string
  ref: string
  mpn: string
  kind: 'capacitor' | 'resistor'
  quantity: string
  terminals: [string, string]
  corner: string
  source: string
  status: LabStressStatus
  peak?: number
  unit?: string
  peak_at_s?: number
  duration_s?: number
  energy_j?: number
  peak_diff_v?: number
  peak_current_a?: number
  pulse_count?: number
  allowed?: number
  allowed_text?: string
  envelope_notes?: string[]
  margin?: number
  detail?: string
  omitted_protection?: LabStressOmittedPart[]
  basis?: string
}

export type LabEvent = {
  time_ms: number
  message: string
}

// The input a run used, as lab._analyze sends it. An accepted pin trace names its method. A refused
// trace carries its digest (or null) and no method, in a run whose status is unavailable.
export type LabStimulus =
  | { kind: 'capture'; method: 'calculation'; sha256: string }
  | { kind: 'pin-trace'; method: EvidenceMethod; sha256: string; steered: boolean }
  | { kind: 'pin-trace'; sha256: string | null }

export type LabReport = {
  revision: string
  purpose?: BenchPurpose
  diagnostic_suite_digest?: string | null
  device_provenance?: Record<string, LabDeviceProvenance>
  settings: LabSettings
  status: 'partial' | 'simulated' | 'unavailable'
  engine: string
  version?: string
  waveform_sha256?: string
  fault_case?: string
  axis: 'ms' | 's' | 'V' | 'A' | 'Hz'
  x: number[]
  traces: LabTrace[]
  checks: LabCheck[]
  stress_advisories?: LabStressAdvisory[]
  limitations: string[]
  events: LabEvent[]
  featured?: string[]
  stimulus?: LabStimulus
  generator?: LabGeneratorEcho
  diagnostics?: LabDiagnostic[]
  device_loading?: DeviceLoadingAdvisory[]
  coverage?: LabCoverage
  bench_elements?: BenchElement[]
  bench_elements_note?: string
}

export type LabResultSummary = { id: string; revision: string; created: string; source: 'page' | 'agent' | 'cli'; status: LabReport['status'] | null; engine: string | null; axis: string | null; settings: LabSettings | null; checks: { pass: number; fail: number; unknown: number }; check_status: Record<string, 'pass' | 'fail' | 'unknown'>; traces: string[]; points: number; waveform_sha256: string | null; fault_case?: string; stimulus_sha256?: string | null; fields?: FieldRunState; fields_code?: string | null; run_seconds?: number; purpose?: BenchPurpose; diagnostic_suite_digest?: string | null }
export type LabStoredResult = { id: string; revision: string; created: string; source: LabResultSummary['source']; report: LabReport; additional_diagnostics?: LabDiagnostic[] }

export type LabRunState = 'waiting' | 'running' | 'done' | 'stopped' | 'limit' | 'memory' | 'failed' | 'interrupted'
export type LabRunReasonCode = 'STOPPED' | 'LIMIT' | 'MEMORY' | 'DISK' | 'INVALID' | 'CRASHED' | 'INTERRUPTED' | 'NOT_STORED' | 'UNATTENDED' | 'STORAGE' | 'OUTPUT'

/** How far a run is on its axis. The unit is that of the axis, seconds for a transient. */
export type LabRunReached = { axis: string; value: number; end: number }

/** What every run says of itself (lab_runs.py). Seconds count only while it works. */
type LabRunBase = {
  id: string
  revision: string
  source: LabResultSummary['source']
  mine: boolean
  /** Another member's name. */
  by: string | null
  stopped_by: string | null
  state: LabRunState
  ahead: number
  created: string
  /** Null until its turn came for the first time. A paused run is `waiting` and has started. */
  started: string | null
  ended: string | null
  seconds: number
  /** Null for a built-in circuit and a qualification, which keep their own limits. */
  max_seconds: number | null
  own_limit: boolean
  /** Null while unknown, 1 only when the solver has ended. */
  progress: number | null
  needs_seconds: number | null
  reason: { code: LabRunReasonCode; text: string } | null
}

/** A simulation. */
export type LabRun = LabRunBase & {
  /** Shortened in the list of runs, complete in the answer for one run. */
  settings: LabSettings
  profile: LabProfile
  reached: LabRunReached | null
  /** The id of the stored result. */
  result: string | null
  report_until: string | null
}

/** What must end, or make room, before a run begins or goes on. `turn` means a processor. */
export type LabRunWaitsFor = 'emulator' | 'member' | 'live' | 'qualification' | 'impedance' | 'turn'

/** A run of the emulated chip (firmware/runs.py). Its id is `fw-` and the id that the firmware routes take. */
export type LabFirmwareRun = LabRunBase & {
  /** The chip time in seconds up to which the record is complete. A live view has no end. */
  reached: { axis: string; value: number; end: number | null } | null
  waits_for: LabRunWaitsFor | null
  firmware: { run: string; ref: string; kind: FirmwareRunKind; scenario: string; end_ns: number; status: string; events: number }
}

export type LabAnyRun = LabRun | LabFirmwareRun
export const isFirmwareRun = (run: LabAnyRun): run is LabFirmwareRun => 'firmware' in run

export type LabRunRequest = { id: string; revision: string; settings: LabSettings; max_seconds?: number }
/** The report if the run ended with one while the request waited, else the run. */
export type LabRunAnswer = { report: LabReport; run?: undefined } | { run: LabRun; report?: undefined }
export type LabRunList = {
  runs: LabRun[]
  max_seconds: number
  default_seconds: number
  /** Open ones, and the last that did not end by themselves. */
  firmware?: LabFirmwareRun[]
  /** So many emulators the server has. */
  places?: number
}
/** `report` only for a run whose result could not be stored, until `report_until`. */
export type LabRunDetail = { run: LabAnyRun; report?: LabReport }
