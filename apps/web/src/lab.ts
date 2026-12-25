import type { FieldRunState } from './fieldApi'
import type { EvidenceMethod } from './labFirmware'

export type LabSettings = Record<string, string | number>

// The page reads only `general` and `unsupported`; any other name is a circuit model's, and its rows come from `fields`.
export type LabProfile = 'general' | 'unsupported' | (string & {})

export type LabModel = {
  ref: string
  model: string
  fidelity: 'behavioral' | 'analytical' | 'spice' | 'unsupported'
  source: string
  private?: boolean
  verified?: boolean
  limitations?: string[]
}

export type LabBackend = {
  name: string
  available: boolean
  detail: string
}

export type LabBenchSource = { id: string; net: string; value: number | null; resistance_ohm: number | null }

export type LabBench = {
  id: string
  corners: string[]
  analysis?: string
  duration_s?: number | null
  step_s?: number | null
  sources?: LabBenchSource[]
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
}

export type LabCoverage = Record<string, number | string | boolean | string[] | { covered: number; total: number }>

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
  diagnostics?: LabDiagnostic[]
  coverage?: LabCoverage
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
  margin?: number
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
  limitations: string[]
  events: LabEvent[]
  featured?: string[]
  stimulus?: LabStimulus
  generator?: LabGeneratorEcho
  diagnostics?: LabDiagnostic[]
  coverage?: LabCoverage
}

export type LabResultSummary = { id: string; revision: string; created: string; source: 'page' | 'agent' | 'cli'; status: LabReport['status'] | null; engine: string | null; axis: string | null; settings: LabSettings | null; checks: { pass: number; fail: number; unknown: number }; check_status: Record<string, 'pass' | 'fail' | 'unknown'>; traces: string[]; points: number; waveform_sha256: string | null; fault_case?: string; stimulus_sha256?: string | null; fields?: FieldRunState }
export type LabStoredResult = { id: string; revision: string; created: string; source: LabResultSummary['source']; report: LabReport; additional_diagnostics?: LabDiagnostic[] }
