import type { LabRunReasonCode } from './lab'
import type { FieldAnalysis, FieldConnection, FieldImpedance, FieldLimits, FieldNetState, FieldPlace } from './fieldData'

export const fieldQuantities = ['voltage-drop', 'current-density', 'return-path', 'impedance', 'magnetic-field', 'electric-stress'] as const
export type FieldQuantity = typeof fieldQuantities[number]
export const fieldScales = ['linear', 'log', 'auto'] as const
export type FieldScale = typeof fieldScales[number]
export type FieldTab = 'PCB' | '3D' | 'Lab'

export interface FieldChannel {
  number: 1 | 2 | 3 | 4
  /** An id of the trace list, or made by the page: "b:x,y,h", "e:x,y,h", "diff:2-1". */
  trace: string
  label: string
  unit: string
  shown: boolean
}

export type FieldRunState = 'none' | 'waiting' | 'recording' | 'calculating' | 'ready' | 'evicted' | 'failed' | 'refused'

export type FieldQualityState = 'full' | 'reduced' | 'omitted' | 'scoped'
export type FieldQualityKey = 'voltage_drop' | 'current_density' | 'return_path' | 'magnetic_field' | 'electric_field'
export type FieldMeshState = 'converged' | 'bounded' | 'unknown'

export interface FieldQuality {
  state: FieldQualityState
  reason?: string
  note?: string
}

export interface FieldRecoveryOption {
  id: string
  label: string
  target_place?: string | null
  options: FieldOptions
  estimated_mib: number
  budget_mib: number
  estimated_s: number
  fits_memory: boolean
  omits: string[]
}

export interface FieldScope {
  nets: string[] | null
  omitted_nets: string[]
  time_window_s: [number, number] | null
  full_span_s: [number, number] | null
}

/** field_store.Code. */
export type FieldCode =
  | 'NOT_CALCULATED' | 'REPLACED' | 'EVICTED' | 'OUTDATED' | 'QUEUED' | 'INTERRUPTED'
  | 'BUILT_IN_MODEL' | 'PRIVATE_MODEL' | 'NO_WAVEFORM' | 'FIRMWARE_LOOP' | 'DIGITAL_BENCH' | 'NOT_ROUTED'
  | 'NOT_FILLED' | 'NOT_REPRODUCED' | 'NOT_CALCULABLE' | 'TOO_LARGE' | 'TIMEOUT' | 'CRASHED' | 'STOPPED_TWICE' | 'STOPPED' | 'RECORDING' | 'NOT_RECORDED' | 'TOO_MANY_SAMPLES'

export type FieldPin = [ref: string, pad: string]

/** The layer stack as the options take it: depth and thickness of every copper layer, in mm. */
export interface FieldStackOption {
  layers: Record<string, [depth: number, thickness: number]>
  resistivity_ohm_m: number
  temperature_c: number
  via_plating_mm: number
  relative_uncertainty: number
  permittivity?: number[] | null
  solder_mask?: [thickness: number, permittivity: number] | null
}

export type FieldRefinement = { mesh_mm: number } & ({ net: string } | { ref: string } | { box_mm: [number, number, number, number] })

export interface FieldOptions {
  detail?: 'standard' | 'fine'
  mesh_mm?: number
  refine?: FieldRefinement[]
  max_seconds?: number
  /** Empty: the automatic stack. */
  stack?: FieldStackOption | Record<string, never>
  /** Connection id to the chosen pad. Empty: the automatic choice. */
  placement?: Record<string, FieldPin>
  heights_mm?: number[]
  /** Only these nets get their fields calculated. */
  nets?: string[]
  /** Only this span of the run gets its fields calculated, in seconds. */
  time_window_s?: [number, number]
  /** Which of the options named here the project keeps; true keeps both. The server never sends this back. */
  remember?: boolean | ('placement' | 'stack')[]
}

export interface FieldSummary {
  analysis: FieldAnalysis
  places: FieldPlace[]
  nets: Record<string, FieldNetState>
  limits: FieldLimits & {
    voltage_error_v?: number
    availability?: Partial<Record<FieldQualityKey, FieldQuality>> & { mesh_convergence?: { state: FieldMeshState; error_pct: number | null; limited_by?: string } }
    scope?: FieldScope | null
    recovery_options?: FieldRecoveryOption[]
  }
  stack: FieldStackOption & { assumed: boolean }
  connections: FieldConnection[]
  impedance: FieldImpedance[]
  bytes: number
}

export interface FieldAnswer {
  state: FieldRunState
  /** Beside `ready`: what ended a later calculation, after which these earlier fields came back. */
  code: FieldCode | null
  reason: string | null
  /** With RECORDING: what ended the repeated simulation, and how long the whole of it would take. */
  ended_by: LabRunReasonCode | null
  needs_seconds: number | null
  elapsed_s: number | null
  progress: number
  /** The limit of this calculation. */
  limit_s: number | null
  project_limit_s: number
  /** How many calculations go first, while it waits. */
  ahead: number | null
  options: FieldOptions
  summary: FieldSummary | null
  /** Names the published data while `ready`. Another calculation has another one, and earlier fields come back with theirs. */
  data_id: string | null
  /** While a calculation waits or runs: the fields of this result from before it, which stay readable until the new ones are published. */
  earlier?: EarlierFields | null
}

export type EarlierFields = { data_id: string | null } & Pick<FieldAnswer, 'options' | 'summary' | 'limit_s'>

export interface FieldTrace {
  id: string
  label: string
  unit: string
  net: string
  ref: string
  pad: string
  report_name: string | null
  default: 1 | 2 | 3 | 4 | null
  points: number
  complex: boolean
}

export interface FieldMoment {
  check: string
  trace: string
  at: number
  limit: number
  bound: 'minimum' | 'maximum'
}

export interface FieldTraceList {
  traces: FieldTrace[]
  moments: FieldMoment[]
  /** Why traces are missing. */
  reason?: string | null
}

export interface FieldSamples {
  x: Float64Array
  values: Float32Array
  /** Only in an ac trace, where `values` is the real part. */
  imaginary: Float32Array | null
}

export interface ImpedancePair {
  with: string
  differential_ohm: number
  common_ohm: number
  uncertainty_pct: number
  differential_range_ohm: [number, number]
  common_range_ohm: [number, number]
  coupled_mm: number
  skew_ps: number | null
}

export interface ImpedanceNeighbour { net: string; near_pct: number; far_pct: number; parallel_mm: number; gap_mm: number; edge_ps?: number }

export interface ImpedanceVia {
  from: string
  to: string
  drill_mm: number
  ohm: number
  differential: boolean
  stub_mm: number
  return_path: string
  uncertainty_pct: number
}

export interface ImpedanceAnswer {
  state: 'ready' | 'waiting' | 'calculating' | 'unavailable' | 'failed'
  reason: string | null
  net: string
  precise: boolean
  segments: FieldImpedance[]
  pairs: ImpedancePair[]
  crosstalk: ImpedanceNeighbour[]
  vias: ImpedanceVia[]
  elapsed_s: number | null
}

const AXIS_BYTES = Float64Array.BYTES_PER_ELEMENT
const VALUE_BYTES = Float32Array.BYTES_PER_ELEMENT

/** The axis as f8, then the values as f4; real and imaginary parts alternate in a complex trace. */
export function decodeTrace(buffer: ArrayBuffer, { points, complex }: Pick<FieldTrace, 'points' | 'complex'>): FieldSamples {
  const parts = complex ? 2 : 1
  if (buffer.byteLength !== points * (AXIS_BYTES + parts * VALUE_BYTES)) throw new Error('The trace is incomplete.')
  const x = new Float64Array(buffer, 0, points)
  const raw = new Float32Array(buffer, points * AXIS_BYTES, points * parts)
  if (!complex) return { x, values: raw, imaginary: null }
  return { x, values: raw.filter((_, index) => index % 2 === 0), imaginary: raw.filter((_, index) => index % 2 === 1) }
}
