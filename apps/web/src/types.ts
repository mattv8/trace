export type { OnboardingInfo, OnboardingTools } from './onboarding'
export interface Component { ref: string; value: string; footprint: string; mpn?: string; assembly?: 'board-only'; x: number; y: number; rotation: number; pins: Record<string, string> }
export type Point2 = [number, number]
export interface RoutedPathSegment { from_mm: Point2; to_mm: Point2; layer: string; width_mm: number; kind?: 'overlap_bridge' }
export interface RoutedPathVia { at_mm: Point2; diameter_mm: number; drill_mm: number }
export interface RoutedPathPad { ref: string; pin: string; at_mm: Point2; layer: string }
export interface RoutedPathGeometry { segments: RoutedPathSegment[]; vias: RoutedPathVia[]; pads: RoutedPathPad[] }
export type RoutedPathTarget = { plane: { net: string; layer: string } } | { pad: string }
export type RoutedPathReturn =
  | { status: 'not_requested' }
  | { status: 'unknown'; target: RoutedPathTarget; reason: string; message: string }
  | { status: 'reported'; target: { plane: { net: string; layer: string } }; access_length_mm: number; via_count: number; layer_changes: number; layers: string[]; geometry: RoutedPathGeometry }
  | { status: 'reported'; target: { pad: string }; routed_length_mm: number; via_count: number; layer_changes: number; layers: string[]; geometry: RoutedPathGeometry }
  | { status: 'reported'; target: { pad: string }; via_plane: { net: string; layer: string }; from_access_length_mm: number; to_access_length_mm: number; plane_span_mm: number; via_count: number; layer_changes: number; layers: string[]; geometry: RoutedPathGeometry }
export interface RoutedPathResult {
  rule_id: string
  from_pad: string
  to_pad: string
  net: string | null
  status: 'pass' | 'fail' | 'unknown'
  reason: string | null
  length_mm: number | null
  via_count: number | null
  layer_changes: number | null
  layers: string[]
  limits: { max_length_mm: number; max_vias: number }
  geometry: RoutedPathGeometry | null
  return_path: RoutedPathReturn
  revision: string | null
}
export interface Finding { severity: 'error' | 'warning' | 'info'; code: string; message: string; ref?: string; evidence?: string; rule_id?: string; routed_path?: RoutedPathResult; pad_spacing?: unknown }
export type FabricationProfile = 'generic' | 'jlcpcb' | 'pcbway' | 'oshpark'
export type FabricationScope = 'assembly' | 'bare_board'
export type PcbwayProcess = 'standard' | 'advanced' | 'advanced_prototype'
export type PcbwayColor = 'green' | 'blue' | 'red' | 'purple' | 'black' | 'white' | 'yellow' | 'matte_black' | 'matte_green' | 'other'
export interface PcbwayChoices { process?: PcbwayProcess | null; outer_copper_oz?: 1 | 2 | 3 | null; solder_mask_color?: PcbwayColor | null }
export interface FabricationTarget { profile: FabricationProfile; scope: FabricationScope; vendor?: string | null; pcbway?: PcbwayChoices | null }
export interface ResolvedFabricationTarget { profile: FabricationProfile; scope: FabricationScope; vendor: string | null; is_default: boolean; pcbway?: PcbwayChoices | null }
export type GateStepId = 'checks' | 'simulation' | 'firmware' | 'manufacturing_rules' | 'review_package' | 'submission_package'
export type GateStepStatus = 'pass' | 'fail' | 'partial' | 'unsupported' | 'stale' | 'unverified' | 'skipped' | 'queued' | 'running'
export interface JobTermination { kind: 'timeout' | 'memory' | 'signal' | 'cancelled' | 'exit'; step: string; transient: boolean; signal?: number; exit_code?: number; contended?: boolean; retry_advised?: boolean; elapsed_ms?: number }
export interface GateSkippedGroup { cause: string; cases: string[] }
export type ReconciliationCaseStatus = 'missing' | 'stale' | 'matched_pass' | 'matched_fail'
export interface SimulationReconciliationCase { bench: string; corner: string; status: ReconciliationCaseStatus; result_id: string | null; passing_assertions: number; reason?: string; allowance_exceeded?: boolean }
export interface SimulationPrerequisite { id: string; cause: string; cases: string[]; case_count: number; next_actor: string; applies_to: 'both' | 'production_only' }
/** `first_article` and `production` are the server's sentences on what each release needs of this path. */
export interface SimulationReleasePath { id: string; label: string; applies_to: 'both' | 'production_only'; first_article: string; production: string; operator_policy_state?: 'missing' | 'invalid' | 'configured' }
/** Lab evidence and release prerequisites of the circuit simulation. Lab runs are exploratory and never qualify a release. */
export interface SimulationReconciliation {
  revision: string
  available: boolean
  operator_policy_state: 'missing' | 'invalid' | 'configured'
  qualification_state: 'not_run' | 'ran'
  qualification_status: 'not_run' | 'pass' | 'failed'
  qualification_skipped: number
  qualification_failed: number
  failed_cases: string[]
  release_cases_total: number
  lab_matched_pass: number
  lab_matched_fail: number
  lab_stale: number
  lab_missing: number
  unretained_results_count: number
  passing_assertions: number
  excluded_diagnostics: number
  cases: SimulationReconciliationCase[]
  changed_benches: string[]
  prerequisites: SimulationPrerequisite[]
  release_paths: SimulationReleasePath[]
}
export interface GateFailedCases { failed: number; total: number; cases: string[] }
export interface GateNativeChecks { state: 'clean' | 'findings' | 'unknown'; erc: number | null; drc: number | null; parity: number | null }
export interface GateAction { step: string; evidence_id?: string; responsible?: string; action: string; code: string; ref?: string; refs?: string[]; details?: string[]; source_kind?: 'decision' | 'kicad'; count: number; needs?: string; limit?: string; finding?: string; source?: 'disposition' | 'finding' }
export interface GateStep { id: GateStepId; label: string; status: GateStepStatus; detail: string; revision: string; job_id?: string; skipped?: GateSkippedGroup[]; failed_cases?: GateFailedCases }
export interface GateBlocker { code: string; message: string; step: string; ref?: string; refs?: string[]; details?: string[]; source_kind?: 'decision' | 'kicad'; evidence_id?: string; responsible?: string; action?: string }
export type Release = 'production' | 'first_article'
export type ReleaseDecisionKind = 'bypass' | 'risk' | 'false_positive' | 'override'
export interface ReleaseDecisionAuthor { kind: 'agent' | 'person'; client?: string | null; name?: string | null }
export interface ReleaseDecision {
  id: string
  item_id: string
  kind: ReleaseDecisionKind
  reason: string
  author: ReleaseDecisionAuthor
  created: string
  revision: string
  withdrawn?: boolean
  job_id?: string | null
  title?: string
  detail?: string
  withdrawn_by?: ReleaseDecisionAuthor | null
  withdrawn_at?: string | null
}
export type ReleaseDecisionValueOrigin =
  | { kind: 'binding' }
  | { kind: 'corner'; bench: string; corner: string }

export interface ReleaseDecisionRangePoint {
  value: number
  position: 'below' | 'inside' | 'above'
  origins: ReleaseDecisionValueOrigin[]
}

export interface ParameterRangeVisual {
  type: 'parameter_range'
  ref: string
  part_label: string
  parameter: string
  unit: string
  basis: 'fact' | 'assumption'
  low: number | null
  typical: number | null
  high: number | null
  points: ReleaseDecisionRangePoint[]
}

export interface ConverterSlopePoint {
  slope_a_per_s: number
  slope_a_per_period: number
  origins: ({ kind: 'default' } | ReleaseDecisionValueOrigin)[]
}

export interface ConverterSlopeVisual {
  type: 'converter_slope'
  ref: string
  part_label: string
  switching_frequency_hz: number
  period_s: number
  peak_limit_a: number
  valley_limit_a: number | null
  reference_slope_a_per_period: number
  model_upper_slope_a_per_period: number
  configured_slopes: ConverterSlopePoint[]
}

export interface SolverStepBenchPoint {
  bench: string
  step_s: number
  max_step_s: number | null
}

export interface SolverStepVisual {
  type: 'solver_step'
  ref: string
  part_label: string
  glitch_immunity_s: number | null
  assertion_delay_s: number
  guide_step_s: number
  benches: SolverStepBenchPoint[]
}

export interface FirmwareCheckVisualRow {
  kind: 'pulse' | 'quiet' | 'level' | 'serial'
  status: 'pass' | 'fail' | 'unknown'
  detail: string
  gpio: number | null
  observe_from_ns: number
  after_ns: number | null
  min_ns: number | null
  max_ns: number | null
  serial_match: { mode: 'contains' | 'excludes'; text: string } | null
}

export interface FirmwareChecksVisual {
  type: 'firmware_checks'
  ref: string
  scenario: string
  target?: string
  end_ns: number
  observe_from_ns: number
  checks: FirmwareCheckVisualRow[]
}

export type ReleaseDecisionVisual =
  | ParameterRangeVisual
  | ConverterSlopeVisual
  | SolverStepVisual
  | FirmwareChecksVisual

export interface ReleaseDecisionsView {
  revision: string
  fingerprint: string
  items: { id: string; kind: 'firmware' | 'simulation'; title: string; detail: string; ref?: string; scenario?: string; image?: string; decision: ReleaseDecision | null }[]
  history: ReleaseDecision[]
  visuals?: Record<string, ReleaseDecisionVisual>
}
export interface FirstArticle {
  revision: string
  fingerprint: string
  can_approve: boolean
  requires_first_article?: boolean
  exploratory?: string[]
  deferred: { id: string; responsible: string; action: string; limit: string; risk?: string }[]
  approved_by: string | null
  approved_at: string | null
}
export interface Gate {
  release_decisions?: ReleaseDecisionsView
  fabrication?: ResolvedFabricationTarget
  sign_off?: { name: string | null; at: string; note: string } | null
  release?: Release
  first_article?: Omit<FirstArticle, 'can_approve'>
  exploratory?: string[]
  excluded?: string[]
  revision: string
  status: 'queued' | 'running' | 'eligible' | 'blocked'
  steps: GateStep[]
  blockers: GateBlocker[]
  native_checks?: GateNativeChecks
  actions?: GateAction[]
  review_files: string[]
  submission_files: string[]
  job_id: string
  firmware?: { status: string }
}
export interface Job { id: string; revision: string; kind: string; release?: Release; status: 'queued' | 'running' | 'ready' | 'partial' | 'failed'; created_at?: string; findings: Finding[]; files: string[]; gate?: Gate; termination?: JobTermination; pad_spacing_checked?: boolean; routed_paths?: { revision: string | null; board_sha256: string; rules: RoutedPathResult[] } }
export interface NoteWriter { kind: 'agent' | 'person'; client: string | null; name: string | null; mine: boolean }
export type SystemNotesWriter = Pick<NoteWriter, 'kind' | 'client'>
export interface SystemNotesVersion { version: number; saved: string; writer: SystemNotesWriter }
export interface SystemNotesText extends SystemNotesVersion { text: string }
export interface SystemNotesTopic { id: string; title: string; hint: string }
export interface SystemNotesGuide { topics: SystemNotesTopic[]; setup_prompt: string; add_parts_prompt: string }
export interface SystemNotes { version: number; saved: string | null; writer: SystemNotesWriter | null; text: string; versions: SystemNotesVersion[]; guide: SystemNotesGuide }
export interface ProjectNote { id: string; text: string; revision: string; version: number; created: string; edited: string | null; author: NoteWriter; editor: NoteWriter | null }
export interface NotesSummary { count: number; change: number }
export interface Project { name: string; revision: string; design: { name: string; width: number; height: number; layers: number; components: Component[]; constraints?: Record<string, unknown>; notes?: string[]; fabrication?: FabricationTarget }; findings: Finding[]; history: string[]; revision_created_at?: Record<string, string | null>; jobs: Job[]; project_notes?: NotesSummary }
export interface ProjectPreview {
  job_id: string | null
  revision: string | null
  file: 'iso.png' | 'schematic.svg' | null
  state: 'current' | 'outdated' | 'rendering' | 'failed' | 'missing'
}
export type GeneralAccess = 'private' | 'viewer' | 'editor'
export type AccessSource = 'owner' | 'direct' | 'workspace'
export interface ProjectSummary {
  name: string
  revision: string
  role?: 'owner' | 'editor' | 'viewer'
  direct_role?: 'editor' | 'viewer' | null
  access_source?: AccessSource
  general_access?: GeneralAccess
  owner_name?: string
  member_count?: number | null
  modified_at?: string | null
  preview?: ProjectPreview
}
