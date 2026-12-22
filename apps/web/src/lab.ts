import type { EvidenceMethod } from './labFirmware'

export type LabSettings = Record<string, string | number>

export type LabProfile = 'garage' | 'passive' | 'led' | 'unsupported'

export type LabModel = {
  ref: string
  model: string
  fidelity: 'behavioral' | 'analytical' | 'spice' | 'unsupported'
  source: string
}

export type LabBackend = {
  name: string
  available: boolean
  detail: string
}

export type LabInfo = {
  revision: string
  profile: LabProfile
  models: LabModel[]
  backends: LabBackend[]
  defaults: LabSettings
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
  axis: 'ms' | 'V' | 's'
  x: number[]
  traces: LabTrace[]
  checks: LabCheck[]
  limitations: string[]
  events: LabEvent[]
  stimulus?: LabStimulus
}
