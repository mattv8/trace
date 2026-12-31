import type { ChecksStage } from './checksBadge'
import { relativeTime } from './labRuns'
import { blockerCountText, packageExceptionCount, packageStatus, packageStatusBadges } from './package'
import type { PackageView } from './package'
import type { RoutedPathResult, SimulationReconciliation } from './types'

import type { JobTermination } from './types'

export type ReviewNeeds = 'measurement' | 'vendor' | 'owner' | 'review' | 'design' | 'software' | 'built-board'
export type ReviewWhy = 'reopened' | 'not_resolved' | 'missing' | 'refused' | 'finding' | null
export interface ReviewChanges { added: string[]; removed: string[]; changed: string[]; other: string[]; generated: boolean }
export interface ReviewResolution { revision: string; same_text: boolean; changes: ReviewChanges }
export interface ReviewDisposition { needs: ReviewNeeds; responsible: string; action: string; limit?: string; risk?: string }
export interface ReviewRecord { category: string; text: string; source: string | null; result?: string }
export interface ReviewFinding { severity: 'error' | 'warning' | 'info'; code: string; message: string; ref?: string; accepted: boolean; rule_id?: string; routed_path?: RoutedPathResult; benches?: string[]; pad_spacing?: unknown }
export interface ReviewItem {
  id: string; label: string; state: 'open' | 'resolved'; why: ReviewWhy; refusal: string | null
  resolution: ReviewResolution | null; history_complete: boolean; accepts: string[] | null
  limits: { max_voltage_v: number | null; max_current_a: number | null } | null; reopens: boolean; required: boolean
  project_required?: boolean; profile_required?: boolean | null; accepts_sources?: string[]
  disposition: ReviewDisposition | null; findings: ReviewFinding[]; record: ReviewRecord | null
  footprint_source?: string
}
export interface KicadViolation { severity: ReviewFinding['severity']; code: string; message: string; count: number }
export interface KicadViolations { erc: KicadViolation[]; drc: KicadViolation[]; parity: KicadViolation[] }
export interface KicadSummary {
  state: 'clean' | 'findings' | 'unknown'; erc: number | null; drc: number | null; parity: number | null
  violations?: KicadViolations | null
  problems: string[]; job_id: string | null; finished_at: string | null
  termination?: JobTermination
}
export interface ReviewPackage {
  state: 'not_run' | 'running' | 'blocked' | 'eligible' | 'unknown'; output: 'review only' | 'submission' | 'first article' | null
  firmware: string | null; steps: { id: string; label: string; status: string; detail: string }[]
  blockers: { step: string; message: string }[]; job_id: string | null; finished_at: string | null
  simulation_reconciliation?: SimulationReconciliation | null
}
export interface ProjectReview { revision: string; kicad: KicadSummary; items: ReviewItem[]; package: ReviewPackage; handoff: string; simulation_reconciliation?: SimulationReconciliation | null }
export type ReviewStatus = 'loading' | 'ready' | 'error'
export type Tone = 'pass' | 'fail' | 'warning' | 'info' | 'neutral'
export interface SummaryPart { tone: Tone; word: string; details: string[] }

const CHECKS_STAGES: ChecksStage[] = ['kicad', 'package']

export function isCheckItem(item: ReviewItem): boolean { return item.id.startsWith('finding:') }
export function formatAcceptsList(categories: string[]): string {
  const named = categories.map(category => `a ${category.replaceAll('_', ' ')}`)
  const text = named.length < 2 ? named[0] ?? '' : `${named.slice(0, -1).join(', ')} or ${named[named.length - 1]}`
  return text.charAt(0).toUpperCase() + text.slice(1)
}
export function acceptsSourceLabel(source: string): string {
  const labels: Record<string, string> = {
    project_rule: 'Project rule', circuit_model: 'Circuit model', built_in: 'Built-in rule', profile: 'Package profile',
  }
  const text = source.replaceAll('_', ' ')
  return labels[source] ?? text.charAt(0).toUpperCase() + text.slice(1)
}
export function requiredByLabel(item: ReviewItem): string {
  if (item.project_required && item.profile_required === true) return 'Project rule and package profile'
  if (item.project_required) return 'Project rule'
  if (item.profile_required === true) return 'Package profile'
  return 'Rule not specified'
}
export function httpsSource(source: string | null): string | null {
  if (!source || source.trim() !== source || /\s/.test(source) || !/^https:\/\//i.test(source)) return null
  try { return new URL(source).host ? source : null } catch { return null }
}
function unloaded(status: ReviewStatus): SummaryPart {
  return { tone: 'neutral', word: status === 'error' ? 'Unknown' : 'Loading…', details: [] }
}
export function terminationReason(term: JobTermination): string {
  if (term.kind === 'memory') return 'memory limit'
  if (term.kind === 'timeout') return 'time limit'
  if (term.kind === 'cancelled') return 'cancelled'
  if (term.kind === 'signal') return `signal ${term.signal ?? ''}`.trim()
  return `exit code ${term.exit_code ?? ''}`.trim()
}
/** Up and down work too, because the tabs stack on a narrow page. */
const STAGE_STEPS: Partial<Record<string, number>> = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }
/** The stage that a key pressed on a stage tab moves to, or null for a key that moves nowhere. */
export function stageForKey(current: ChecksStage, key: string): ChecksStage | null {
  if (key === 'Home') return CHECKS_STAGES[0]
  if (key === 'End') return CHECKS_STAGES[CHECKS_STAGES.length - 1]
  const step = STAGE_STEPS[key]
  if (!step) return null
  return CHECKS_STAGES[(CHECKS_STAGES.indexOf(current) + step + CHECKS_STAGES.length) % CHECKS_STAGES.length]
}
interface KicadState { review: ProjectReview | null; status: ReviewStatus; running: boolean; now: Date }
function nativeKicadPart({ review, status, running, now }: KicadState): SummaryPart {
  if (running) return { tone: 'info', word: 'Running…', details: [] }
  if (!review) return unloaded(status)
  const { kicad } = review
  if (kicad.state === 'unknown') {
    if (kicad.termination) return { tone: 'warning', word: 'Unknown', details: [`KiCad stopped: ${terminationReason(kicad.termination)}`, 'ERC, DRC and parity not known'] }
    if (!kicad.job_id && !kicad.problems.length) return { tone: 'neutral', word: 'Not run', details: ['Run checks to get ERC, DRC and schematic parity.'] }
    return { tone: 'warning', word: 'Unknown', details: kicad.problems.slice(0, 1) }
  }
  const counts = [kicad.erc, kicad.drc, kicad.parity]
  const details = counts.map((count, index) => `${['ERC', 'DRC', 'Parity'][index]} ${count ?? 'unknown'}`)
  const age = relativeTime(kicad.finished_at, now)
  if (age) details.push(age)
  const total = counts.reduce<number>((sum, count) => sum + (count ?? 0), 0)
  return { tone: kicad.state === 'clean' ? 'pass' : 'warning', word: kicad.state === 'clean' ? 'Clean' : `${total} ${total === 1 ? 'finding' : 'findings'}`, details }
}
/** KiCad's own results together with the design findings listed below them, so that Clean never stands above an error. */
export function kicadPart({ errorFindingCount, findingCount, ...state }: KicadState & { errorFindingCount: number; findingCount: number }): SummaryPart {
  const native = nativeKicadPart(state)
  if (!findingCount) return native
  const noun = findingCount === 1 ? 'finding' : 'findings'
  const isClean = !state.running && state.review?.kicad.state === 'clean'
  if (!isClean) return { ...native, details: [...native.details, `${findingCount} ${noun} listed`] }
  const details = [...native.details, `${findingCount} design ${noun}`]
  return errorFindingCount ? { tone: 'fail', word: `${errorFindingCount} ${errorFindingCount === 1 ? 'error' : 'errors'}`, details } : { ...native, details }
}
/** Steps that may stay out of a package without anything missing from it. */
const UNCOUNTED_WHEN_SKIPPED: ReadonlySet<string> = new Set(['firmware', 'submission_package'])
export interface PackageProgress { blockerCount: number; isStarting?: boolean }
export function packagePart(view: PackageView | null, { blockerCount, isStarting = false }: PackageProgress): SummaryPart & { output: 'submission' | 'first article' | null } {
  if (!view) return { ...unloaded('loading'), output: null }
  const firstArticle = view.release === 'first_article' || view.submissionFiles.includes('manufacturing-first-article.zip')
  const output = view.submissionFiles.length ? firstArticle ? 'first article' : 'submission' : null
  const notRun = view.state === 'running' ? 0 : view.steps.filter(step => step.status === 'skipped' && !UNCOUNTED_WHEN_SKIPPED.has(step.id)).length
  const status = packageStatus({ view, isStarting, isLocked: blockerCount > 0 })
  const exceptions = status === 'eligible' ? packageExceptionCount(view) : 0
  return { ...packageStatusBadges[status], output, details: [...(blockerCount ? [blockerCountText(blockerCount)] : []), ...(exceptions ? [`${exceptions} ${exceptions === 1 ? 'exception' : 'exceptions'}`] : []), ...(notRun ? [`${notRun} ${notRun === 1 ? 'step' : 'steps'} not run`] : [])] }
}
