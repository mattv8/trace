export type LabSettings = Record<string, string | number>

export type LabProfile = 'garage' | 'passive' | 'led' | 'general' | 'unsupported'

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

export type LabBench = {
  id: string
  corners: string[]
}

export type LabDiagnostic = {
  code: string
  message: string
  ref?: string
}

export type LabCoverage = Record<string, number | string | boolean | string[] | { covered: number; total: number }>

export type LabInfo = {
  revision: string
  profile: LabProfile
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

export type LabReport = {
  revision: string
  settings: LabSettings
  status: 'partial' | 'simulated' | 'unavailable'
  engine: string
  version?: string
  waveform_sha256?: string
  axis: 'ms' | 's' | 'V' | 'A' | 'Hz'
  x: number[]
  traces: LabTrace[]
  checks: LabCheck[]
  limitations: string[]
  events: LabEvent[]
  diagnostics?: LabDiagnostic[]
  coverage?: LabCoverage
}
