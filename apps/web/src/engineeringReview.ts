import { relativeTime } from './labRuns'
import { packageStateBadge } from './package'
import type { PackageView } from './package'
import type { RoutedPathResult } from './types'

import type { JobTermination } from './types'

export type ReviewNeeds = 'measurement' | 'vendor' | 'owner' | 'review' | 'design' | 'software' | 'built-board'
export type ReviewWhy = 'reopened' | 'not_resolved' | 'missing' | 'refused' | 'finding' | null
export interface ReviewChanges { added: string[]; removed: string[]; changed: string[]; other: string[]; generated: boolean }
export interface ReviewResolution { revision: string; same_text: boolean; changes: ReviewChanges }
export interface ReviewDisposition { needs: ReviewNeeds; responsible: string; action: string; limit?: string; risk?: string }
export interface ReviewRecord { category: string; text: string; source: string | null; result?: string }
export interface ReviewFinding { severity: 'error' | 'warning' | 'info'; code: string; message: string; ref?: string; accepted: boolean; rule_id?: string; routed_path?: RoutedPathResult; benches?: string[] }
export interface ReviewItem {
  id: string; label: string; state: 'open' | 'resolved'; why: ReviewWhy; refusal: string | null
  resolution: ReviewResolution | null; history_complete: boolean; accepts: string[] | null
  limits: { max_voltage_v: number | null; max_current_a: number | null } | null; reopens: boolean; required: boolean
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
}
export interface ProjectReview { revision: string; kicad: KicadSummary; items: ReviewItem[]; package: ReviewPackage; handoff: string }
export type ReviewStatus = 'loading' | 'ready' | 'error'
export type Tone = 'pass' | 'fail' | 'warning' | 'info' | 'neutral'
export interface Tag { tone: Tone; word: string }
export type ReviewGroupId = ReviewNeeds | 'unassigned' | 'resolved'
export interface ReviewGroup { id: ReviewGroupId; heading: string; items: ReviewItem[] }
export interface SummaryPart { tone: Tone; word: string; details: string[]; showsFindings: boolean }
export interface Sentence { before: string; revision: string; after: string }
export interface ChangeLine { label: 'Added' | 'Removed' | 'Changed' | 'Also'; refs: string[]; more: number; isOnBoard: boolean; text: string }

export const SEPARATE_RESULTS = 'These are three separate results. Clean KiCad checks do not complete the engineering review, and the review does not release the package.'
export const STILL_REQUIRED = 'Independent engineering review is still required.'

const headings: Record<ReviewGroupId, string> = {
  'built-board': 'Needs the built board',
  measurement: 'Needs a measurement', vendor: 'Needs a vendor answer', owner: 'Needs the project owner',
  review: 'Needs a reviewer', design: 'Needs a design change', software: 'Needs a software change',
  unassigned: 'Not assigned', resolved: 'Resolved',
}
const groupOrder: ReviewGroupId[] = ['built-board', 'measurement', 'vendor', 'owner', 'review', 'design', 'software', 'unassigned', 'resolved']

export function isCheckItem(item: ReviewItem): boolean { return item.id.startsWith('finding:') }
export function itemName(item: ReviewItem): string { return isCheckItem(item) ? item.id.slice('finding:'.length) : item.id }
export function groupOf(item: ReviewItem): ReviewGroupId {
  return item.state === 'resolved' ? 'resolved' : isCheckItem(item) ? 'design' : item.disposition?.needs ?? 'unassigned'
}
export function groupHeading(id: ReviewGroupId): string { return headings[id] }
export function reviewGroups(items: ReviewItem[]): ReviewGroup[] {
  return groupOrder.map(id => ({
    id, heading: groupHeading(id),
    items: items.filter(item => groupOf(item) === id).sort((a, b) =>
      Number(b.findings.some(finding => finding.severity === 'error')) - Number(a.findings.some(finding => finding.severity === 'error'))),
  })).filter(group => group.items.length)
}
export function itemHeadline(item: ReviewItem): string {
  if (item.state === 'resolved') return item.label
  if (item.disposition?.action) return item.disposition.action
  if (item.record?.text.trim()) return item.record.text.trim().split(/(?<=[.!?])\s/)[0]
  return (isCheckItem(item) && item.findings[0]?.message) || item.label
}
function hasChanges(changes: ReviewChanges): boolean {
  return Boolean(changes.added.length || changes.removed.length || changes.changed.length || changes.other.length)
}
export function itemTag(item: ReviewItem): Tag | null {
  if (item.why === 'reopened') return { tone: 'info', word: 'Reopened' }
  if (item.why === 'refused') return { tone: 'warning', word: 'Not accepted' }
  if (item.why === 'missing') return { tone: 'neutral', word: 'No record' }
  if (item.state === 'resolved' && item.resolution && hasChanges(item.resolution.changes)) return { tone: 'warning', word: 'Changed since' }
  return null
}
export function shownItem(items: ReviewItem[], chosen: string | null): ReviewItem | null {
  const ordered = reviewGroups(items).flatMap(group => group.items)
  return ordered.find(item => item.id === chosen) ?? ordered.find(item => item.state === 'open') ?? ordered[0] ?? null
}
export function whySentence(item: ReviewItem): Sentence {
  const plain = (before: string): Sentence => ({ before, revision: '', after: '' })
  if (item.state === 'resolved') return item.resolution
    ? { before: 'Resolved in ', revision: item.resolution.revision.slice(0, 12), after: '.' }
    : plain('')
  switch (item.why) {
    case 'reopened': return item.resolution
      ? { before: 'Last resolved in ', revision: item.resolution.revision.slice(0, 12), after: item.resolution.same_text ? ' with the same text and source.' : ' with another text or source.' }
      : plain('')
    case 'not_resolved': return plain(item.history_complete ? 'Recorded, never resolved.' : 'Recorded. Part of the history could not be read, so an earlier resolution may be missing here.')
    case 'missing': return plain('No record yet. The checks ask for one.')
    case 'refused': return plain(`The record is resolved, but it does not count: ${item.refusal}.`)
    case 'finding': return plain('Raised by a check on the design.')
    default: return plain('')
  }
}
const otherNames: Record<string, string> = {
  routing: 'routing', simulation_spec: 'simulation', simulation: 'simulation', width: 'board size', height: 'board size',
  layers: 'layers', constraints: 'constraints', rules: 'rules', schematic_groups: 'schematic groups', autoroute: 'automatic routing',
  non_programmable: 'chips without firmware',
}
export function changeLines(item: ReviewItem): ChangeLine[] {
  const changes = item.resolution?.changes
  if (!changes) return []
  const lines: ChangeLine[] = []
  for (const [key, label] of [['added', 'Added'], ['removed', 'Removed'], ['changed', 'Changed']] as const) {
    const refs = changes[key]
    if (refs.length) lines.push({ label, refs: refs.slice(0, 12), more: Math.max(0, refs.length - 12), isOnBoard: key !== 'removed', text: '' })
  }
  const other = [...new Set(changes.other.map(key => otherNames[key] ?? key.replaceAll('_', ' ')))]
  if (!other.length && !lines.length && changes.generated) other.push('generated KiCad files')
  if (other.length) {
    const text = other.join(', ')
    lines.push({ label: 'Also', refs: [], more: 0, isOnBoard: false, text: text[0].toUpperCase() + text.slice(1) })
  }
  return lines
}
export function changesLead(item: ReviewItem): string {
  if (!item.resolution || (item.state !== 'resolved' && item.why !== 'reopened')) return ''
  if (changeLines(item).length) return 'Changed since then:'
  return item.why === 'reopened' ? 'The design has not changed since then.' : ''
}
function categoryList(categories: string[]): string {
  const named = categories.map(category => `a ${category}`)
  return named.length < 2 ? named[0] ?? '' : `${named.slice(0, -1).join(', ')} or ${named[named.length - 1]}`
}
export function closing(item: ReviewItem): { isUnruled: boolean; text: string } | null {
  if (item.state === 'resolved') return null
  const physical = item.disposition?.needs === 'built-board' || item.record?.result === 'fail'
  if (physical) {
    let text = 'A sourced physical measurement with explicit pass/fail and a passing result is required.'
    if (item.record?.result === 'fail') text += ' Use a new source after the failure.'
    if (item.accepts?.length === 0) text += ' No record can close this. Change the design, then run the checks again.'
    else if (item.accepts && !item.accepts.includes('measurement')) text += ` The rule also requires ${categoryList(item.accepts)}.`
    const limits = item.limits ? [item.limits.max_voltage_v != null ? `${item.limits.max_voltage_v} V` : '', item.limits.max_current_a != null ? `${item.limits.max_current_a} A` : ''].filter(Boolean) : []
    if (limits.length) text += ` It must be within ${limits.join(' and ')}.`
    if (item.required) text += ' The package requires it.'
    if (item.reopens) text += ' Trace reopens it when the design changes.'
    return { isUnruled: false, text }
  }
  if (item.accepts?.length === 0) return { isUnruled: false, text: 'No record can close this. Change the design, then run the checks again.' }
  const isUnruled = item.accepts === null && !item.required && !item.reopens
  if (isUnruled) return { isUnruled, text: 'Any kind of evidence. No rule limits this record, and Trace does not reopen it when the design changes.' }
  let text: string
  if (item.accepts === null) text = item.required ? 'A sourced record. The package requires it.' : 'A sourced record of any kind.'
  else {
    const limits = item.limits ? [item.limits.max_voltage_v != null ? `${item.limits.max_voltage_v} V` : '', item.limits.max_current_a != null ? `${item.limits.max_current_a} A` : ''].filter(Boolean) : []
    text = `Only ${categoryList(item.accepts)}${limits.length ? `, within ${limits.join(' and ')}` : ''}.`
    if (item.required) text += ' The package requires it.'
  }
  if (item.reopens) text += ' Trace reopens it when the design changes.'
  return { isUnruled: false, text }
}
export function findingText(item: ReviewItem, finding: ReviewFinding): string {
  return item.record && finding.message === item.record.text ? 'The record below is open.' : finding.message
}
export function httpsSource(source: string | null): string | null {
  if (!source || source.trim() !== source || /\s/.test(source)) return null
  try { return new URL(source).protocol === 'https:' ? source : null } catch { return null }
}
function unloaded(status: ReviewStatus): SummaryPart {
  return { tone: 'neutral', word: status === 'error' ? 'Unknown' : 'Loading…', details: [], showsFindings: false }
}
export function terminationReason(term: JobTermination): string {
  if (term.kind === 'memory') return 'memory limit'
  if (term.kind === 'timeout') return 'time limit'
  if (term.kind === 'cancelled') return 'cancelled'
  if (term.kind === 'signal') return `signal ${term.signal ?? ''}`.trim()
  return `exit code ${term.exit_code ?? ''}`.trim()
}
export function kicadPart({ review, status, running, now }: { review: ProjectReview | null; status: ReviewStatus; running: boolean; now: Date }): SummaryPart {
  if (running) return { tone: 'info', word: 'Running…', details: [], showsFindings: false }
  if (!review) return unloaded(status)
  const { kicad } = review
  if (kicad.state === 'unknown') {
    if (kicad.termination) return { tone: 'warning', word: 'Unknown', details: [`KiCad stopped: ${terminationReason(kicad.termination)}`, 'ERC, DRC and parity not known'], showsFindings: false }
    if (!kicad.job_id && !kicad.problems.length) return { tone: 'neutral', word: 'Not run', details: ['Run checks to get ERC, DRC and schematic parity.'], showsFindings: false }
    return { tone: 'warning', word: 'Unknown', details: kicad.problems.slice(0, 1), showsFindings: true }
  }
  const counts = [kicad.erc, kicad.drc, kicad.parity]
  const details = counts.map((count, index) => `${['ERC', 'DRC', 'Parity'][index]} ${count ?? 'unknown'}`)
  const age = relativeTime(kicad.finished_at, now)
  if (age) details.push(age)
  const total = counts.reduce<number>((sum, count) => sum + (count ?? 0), 0)
  return { tone: kicad.state === 'clean' ? 'pass' : 'warning', word: kicad.state === 'clean' ? 'Clean' : `${total} ${total === 1 ? 'finding' : 'findings'}`, details, showsFindings: kicad.state === 'findings' || kicad.problems.length > 0 }
}
export function reviewPart(review: ProjectReview | null, status: ReviewStatus): SummaryPart {
  if (!review) return unloaded(status)
  const open = review.items.filter(item => item.state === 'open')
  const resolved = review.items.length - open.length
  if (!open.length) return { tone: resolved ? 'pass' : 'neutral', word: resolved ? 'All resolved' : 'Nothing to review', details: [STILL_REQUIRED], showsFindings: false }
  const unassigned = open.filter(item => !item.disposition && !isCheckItem(item)).length
  return { tone: 'warning', word: `${open.length} open`, details: [`${resolved} resolved`, unassigned ? `${unassigned} not assigned` : 'All assigned'], showsFindings: false }
}
export function packagePart(view: PackageView | null): SummaryPart & { output: 'submission' | 'first article' | 'review only' | null } {
  if (!view) return { ...unloaded('loading'), output: null }
  const firstArticle = view.release === 'first_article' || view.submissionFiles.includes('pcbway-first-article.zip')
  const output = view.submissionFiles.length ? firstArticle ? 'first article' : 'submission' : view.reviewFiles.length ? 'review only' : null
  const notRun = view.state === 'running' ? 0 : view.steps.filter(step => step.status === 'skipped').length
  const actions = view.actions?.length ?? view.blockers.length
  return { ...packageStateBadge(view.state), output, details: [...(actions ? [`${actions} ${actions === 1 ? 'action' : 'actions'}`] : []), ...(notRun ? [`${notRun} not run`] : [])], showsFindings: false }
}
