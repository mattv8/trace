export type { OnboardingInfo, OnboardingTools } from './onboarding'
export interface Component { ref: string; value: string; footprint: string; mpn?: string; x: number; y: number; rotation: number; pins: Record<string, string> }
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
export interface Finding { severity: 'error' | 'warning' | 'info'; code: string; message: string; ref?: string; rule_id?: string; routed_path?: RoutedPathResult }
export type GateStepId = 'checks' | 'simulation' | 'firmware' | 'pcbway_rules' | 'review_package' | 'submission_package'
export type GateStepStatus = 'pass' | 'open' | 'fail' | 'partial' | 'unsupported' | 'stale' | 'unverified' | 'skipped' | 'queued' | 'running'
export interface GateStep { id: GateStepId; label: string; status: GateStepStatus; detail: string; revision: string; job_id?: string }
export interface GateBlocker { code: string; message: string; step: string; ref?: string }
export interface RecordPoint { kind: 'record' | 'built_board'; record: string; title: string; risk: string | null; action: string | null; responsible: string | null; limit: string | null; findings: string[]; signable: boolean; benches?: string[] }
export interface CheckPoint { kind: 'broken' | 'error' | 'simulation' | 'firmware' | 'warning'; code: string; message: string; names: string[]; ref: string | null; count: number; signable: boolean; rule_id?: string; benches?: string[] }
export type SignOffPoint = RecordPoint | CheckPoint
export interface EvidenceRecord { id: string; text: string; status: string; source?: string | null; disposition?: { needs: string; risk?: string | null; limit?: string | null; action?: string | null; responsible?: string | null } | null }
export interface Gate {
  revision: string
  status: 'queued' | 'running' | 'blocked' | 'needs_sign_off' | 'signed_off'
  steps: GateStep[]
  blockers: GateBlocker[]
  review_files: string[]
  submission_files: string[]
  job_id: string
  firmware?: { status: string; fingerprint?: string }
  points?: SignOffPoint[]
  simulation?: { passed: number; cases: number }
  sign_off?: { name: string | null; at: string; note: string } | null
}
export interface Job { id: string; revision: string; kind: string; status: 'queued' | 'running' | 'ready' | 'partial' | 'failed'; created_at?: string; findings: Finding[]; files: string[]; gate?: Gate; routed_paths?: { revision: string | null; board_sha256: string; rules: RoutedPathResult[] } }
export interface NoteWriter { kind: 'agent' | 'person'; client: string | null; name: string | null; mine: boolean }
export type SystemNotesWriter = Pick<NoteWriter, 'kind' | 'client'>
export interface SystemNotesVersion { version: number; saved: string; writer: SystemNotesWriter }
export interface SystemNotesText extends SystemNotesVersion { text: string }
export interface SystemNotesTopic { id: string; title: string; hint: string }
export interface SystemNotesGuide { topics: SystemNotesTopic[]; setup_prompt: string; add_parts_prompt: string }
export interface SystemNotes { version: number; saved: string | null; writer: SystemNotesWriter | null; text: string; versions: SystemNotesVersion[]; guide: SystemNotesGuide }
export interface ProjectNote { id: string; text: string; revision: string; version: number; created: string; edited: string | null; author: NoteWriter; editor: NoteWriter | null }
export interface NotesSummary { count: number; change: number }
export interface Project { name: string; revision: string; design: { name: string; width: number; height: number; layers: number; components: Component[]; evidence?: EvidenceRecord[]; constraints?: Record<string, unknown>; notes?: string[] }; findings: Finding[]; history: string[]; jobs: Job[]; project_notes?: NotesSummary }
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
