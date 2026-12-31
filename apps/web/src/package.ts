import type { FabricationProfile, FabricationScope, FabricationTarget, Finding, Gate, GateAction, GateBlocker, GateFailedCases, GateNativeChecks, GateSkippedGroup, GateStep, GateStepId, GateStepStatus, Job, JobTermination, PcbwayChoices, PcbwayColor, PcbwayProcess, Project, Release, ReleaseDecisionsView, ResolvedFabricationTarget } from './types'
import type { ProjectReview } from './engineeringReview'
import type { FirmwareQualification } from './firmwareLive'
import { formatRevision } from './RevisionSelect'

export const PROFILE_LABELS: Record<FabricationProfile, string> = { generic: 'Generic', jlcpcb: 'JLCPCB', pcbway: 'PCBWay', oshpark: 'OSH Park' }
export const PCBWAY_PROCESS_OPTIONS: ReadonlyArray<readonly [PcbwayProcess, string]> = [
  ['standard', 'Standard PCB'], ['advanced', 'Advanced PCB'], ['advanced_prototype', 'Advanced PCB (prototype)'],
]
export const PCBWAY_COPPER_OPTIONS = [1, 2, 3] as const
export const PCBWAY_COLOR_OPTIONS: ReadonlyArray<readonly [PcbwayColor, string]> = [
  ['green', 'Green'], ['blue', 'Blue'], ['red', 'Red'], ['purple', 'Purple'], ['black', 'Black'],
  ['white', 'White'], ['yellow', 'Yellow'], ['matte_black', 'Matte black'], ['matte_green', 'Matte green'], ['other', 'Other'],
]
export const SCOPE_LABELS: Record<FabricationScope, string> = { assembly: 'Fabrication & assembly', bare_board: 'Bare board' }
export const SCOPE_ARIA_LABELS: Record<FabricationScope, string> = { assembly: 'Fabrication and assembly', bare_board: 'Bare board' }

export function normalizedPcbwayChoices(choices: PcbwayChoices | null | undefined): Required<PcbwayChoices> {
  return { process: choices?.process ?? null, outer_copper_oz: choices?.outer_copper_oz ?? null, solder_mask_color: choices?.solder_mask_color ?? null }
}

export function undecidedPcbwayChoices(choices: PcbwayChoices | null | undefined): string[] {
  const normalized = normalizedPcbwayChoices(choices)
  return [
    !normalized.process && 'process',
    !normalized.outer_copper_oz && 'outer copper weight',
    !normalized.solder_mask_color && 'solder mask color',
  ].filter((value): value is string => Boolean(value))
}

export function pcbwaySummary(target: Pick<ResolvedFabricationTarget, 'profile' | 'pcbway'>): string[] {
  const choices = target.profile === 'pcbway' ? target.pcbway : null
  if (!choices) return []
  const process = PCBWAY_PROCESS_OPTIONS.find(([value]) => value === choices.process)?.[1]
  const color = PCBWAY_COLOR_OPTIONS.find(([value]) => value === choices.solder_mask_color)?.[1]
  return [
    ...(process ? [process] : []),
    ...(choices.outer_copper_oz ? [`${choices.outer_copper_oz} oz`] : []),
    ...(color ? [choices.solder_mask_color === 'other' ? 'Other mask color' : `${color} mask`] : []),
  ]
}

export function resolveFabricationTarget(design?: { fabrication?: FabricationTarget | null }): ResolvedFabricationTarget {
  const target = design?.fabrication
  return target
    ? { profile: target.profile, scope: target.scope, vendor: target.vendor ?? null, is_default: false, ...(target.pcbway ? { pcbway: target.pcbway } : {}) }
    : { profile: 'generic', scope: 'assembly', vendor: null, is_default: true }
}

export function sameFabricationTarget(a: Pick<ResolvedFabricationTarget, 'profile' | 'scope' | 'vendor' | 'pcbway'>, b: Pick<ResolvedFabricationTarget, 'profile' | 'scope' | 'vendor' | 'pcbway'>): boolean {
  const left = normalizedPcbwayChoices(a.pcbway)
  const right = normalizedPcbwayChoices(b.pcbway)
  return a.profile === b.profile && a.scope === b.scope && a.vendor === b.vendor && (a.profile !== 'pcbway' ||
    left.process === right.process && left.outer_copper_oz === right.outer_copper_oz && left.solder_mask_color === right.solder_mask_color)
}

/** The vendor that labels a generic target. A named profile carries its own label, so it has none. */
export function displayVendor(target: Pick<ResolvedFabricationTarget, 'profile' | 'vendor'>): string | null {
  return target.profile === 'generic' && target.vendor ? target.vendor : null
}

export function fabricationSummaryItems(target: ResolvedFabricationTarget, options?: { includeDefault?: boolean }): string[] {
  const vendor = displayVendor(target)
  return [PROFILE_LABELS[target.profile], ...(vendor ? [vendor] : []), ...pcbwaySummary(target), SCOPE_LABELS[target.scope], ...(options?.includeDefault && target.is_default ? ['Default'] : [])]
}

export function fabricationAriaSummary(target: ResolvedFabricationTarget): string {
  const vendor = displayVendor(target)
  return [PROFILE_LABELS[target.profile], ...(vendor ? [vendor] : []), ...pcbwaySummary(target), SCOPE_ARIA_LABELS[target.scope]].join(', ')
}

export function isReservedProfileVendor(vendor: string): boolean {
  return ['generic', 'jlcpcb', 'pcbway', 'oshpark', 'osh park'].includes(vendor.trim().toLowerCase())
}

const submissionFileName = 'manufacturing-submission.zip'
const firstArticleFileName = 'manufacturing-first-article.zip'
const reviewFileName = 'manufacturing-review.zip'
const packageStepIds: readonly GateStepId[] = ['checks', 'simulation', 'firmware', 'manufacturing_rules', 'review_package', 'submission_package']

const stepLabels: Record<GateStepId, string> = {
  checks: 'Checks gate',
  simulation: 'Simulation',
  firmware: 'Firmware qualification',
  manufacturing_rules: 'Manufacturing rules',
  review_package: 'Review package',
  submission_package: 'Submission package',
}
const statusWords: Record<GateStepStatus | 'missing' | 'exception', string> = {
  pass: 'Pass',
  fail: 'Fail',
  partial: 'Partial',
  unsupported: 'Unsupported',
  stale: 'Stale',
  unverified: 'Not verified',
  skipped: 'Not run',
  queued: 'Queued',
  running: 'Running…',
  missing: 'Not reported',
  exception: 'Exception',
}

export type PackageState = 'idle' | 'running' | 'blocked' | 'eligible' | 'stale'
type FileGroupId = 'design' | 'reports' | 'manufacturing' | 'layers' | 'other'
interface FileGroup { id: FileGroupId; label: string; files: string[]; defaultFolded: boolean }

export function groupJobFiles(files: string[]): FileGroup[] {
  const groups: FileGroup[] = [
    { id: 'design', label: 'Design & 3D', files: [], defaultFolded: false },
    { id: 'reports', label: 'Checks & reports', files: [], defaultFolded: false },
    { id: 'manufacturing', label: 'Manufacturing', files: [], defaultFolded: false },
    { id: 'layers', label: 'PCB layers', files: [], defaultFolded: true },
    { id: 'other', label: 'Other', files: [], defaultFolded: false },
  ]
  for (const file of files) {
    const id: FileGroupId = /^pcb-.+\.svg$/i.test(file) ? 'layers'
      : /^(schematic\.svg|pcb\.svg|board\.glb|design\.json)$/i.test(file) || /\.(kicad_pcb|kicad_pro|kicad_sch|png|webp)$/i.test(file) ? 'design'
      : /^(manifest\.json|position\.csv)$/i.test(file) || /\.(zip|step|stp|pdf|gbr|gtl|gbl|gts|gbs|gto|gbo|gtp|gbp|gm1|g1|g2|drl|pos)$/i.test(file) || /bom.*\.csv$/i.test(file) ? 'manufacturing'
      : /^(drc|erc|parity|simulation)\.json$/i.test(file) || /report/i.test(file) || /^checks/i.test(file) || /\.(html|md)$/i.test(file) ? 'reports' : 'other'
    groups.find(group => group.id === id)!.files.push(file)
  }
  return groups.filter(group => group.files.length > 0)
}

export interface RevisionFile { name: string; jobId: string }
export interface RevisionFileGroup { id: FileGroupId; label: string; defaultFolded: boolean; files: RevisionFile[]; status: Job['status'] }
export interface RevisionFiles { revision: string; fallback: boolean; pending: boolean; groups: RevisionFileGroup[]; failedRuns: string[] }

export function revisionFiles(jobs: Job[], revision: string): RevisionFiles {
  const requested = jobs.filter(job => job.revision === revision)
  const pending = requested.length > 0 && isActive(requested[0])
  const fallbackJob = requested.some(job => historyFiles(job).length) ? undefined : jobs.find(job => historyFiles(job).length)
  const sourceRevision = fallbackJob?.revision ?? revision
  const sources = jobs.filter(job => job.revision === sourceRevision)
  const byName = new Map<string, Job>()
  for (const job of sources) {
    for (const name of historyFiles(job)) if (!byName.has(name)) byName.set(name, job)
  }
  const severity: Record<Job['status'], number> = { failed: 0, partial: 1, running: 2, queued: 3, ready: 4 }
  const groups = groupJobFiles([...byName.keys()]).map(group => {
    const entries = group.files.flatMap(name => {
      const job = byName.get(name)
      return job ? [{ name, job }] : []
    })
    const sourceJobs = entries.map(entry => entry.job)
    const status = sourceJobs.reduce<Job['status']>((worst, job) => {
      const current = Object.prototype.hasOwnProperty.call(severity, job.status) ? job.status : 'failed'
      return severity[current] < severity[worst] ? current : worst
    }, 'ready')
    return { ...group, files: entries.map(({ name, job }) => ({ name, jobId: job.id })), status }
  })
  const contributingIds = new Set(groups.flatMap(group => group.files.map(file => file.jobId)))
  const seenKinds = new Set<string>()
  const failedRuns = requested.flatMap(job => {
    if (seenKinds.has(job.kind)) return []
    seenKinds.add(job.kind)
    return job.status === 'failed' && !contributingIds.has(job.id) ? [job.kind] : []
  })
  return { revision: sourceRevision, fallback: Boolean(fallbackJob), pending, groups, failedRuns }
}

export function filterRevisionGroups(groups: RevisionFileGroup[], query: string): RevisionFileGroup[] {
  const term = query.trim().toLowerCase()
  if (!term) return groups
  return groups.map(group => ({ ...group, files: group.files.filter(file => file.name.toLowerCase().includes(term)) })).filter(group => group.files.length > 0)
}

export type PackageStatus = 'running' | 'checking' | 'eligible' | 'locked' | 'ready'

/** The one wording of the package status for Files and Checks. */
export const packageStatusBadges: Record<PackageStatus, { tone: 'pass' | 'fail' | 'warning' | 'info'; word: string }> = {
  running: { tone: 'info', word: 'Building…' },
  checking: { tone: 'info', word: 'Checking…' },
  eligible: { tone: 'pass', word: 'Ready' },
  locked: { tone: 'fail', word: 'Locked' },
  ready: { tone: 'info', word: 'Ready to build' },
}

export interface PackageStatusInput { view: PackageView; isStarting: boolean; isLocked: boolean }

export function packageStatus({ view, isStarting, isLocked }: PackageStatusInput): PackageStatus {
  if (isStarting || view.state === 'running') return 'running'
  if (view.decisionStatus === 'error') return 'locked'
  if (view.decisionStatus === 'loading') return 'checking'
  if (view.state === 'eligible') return view.checkingFirmware ? 'checking' : 'eligible'
  if (isLocked || view.state === 'blocked') return 'locked'
  return 'ready'
}

export const PACKAGE_DISCLAIMER = 'Trace places no order. Verify the package before fabrication.'

/** The note under a package: its prototype limit, and the profile it was checked against, which the vendor never confirmed. */
export function packageDisclaimer(release: Release | undefined, target: Pick<ResolvedFabricationTarget, 'profile'>): string {
  const prototype = release === 'first_article' ? ' Prototype only — not for production.' : ''
  const checked = target.profile === 'generic' ? '' : ` Checked against Trace's ${PROFILE_LABELS[target.profile]} profile, not confirmed by ${PROFILE_LABELS[target.profile]}.`
  return `${PACKAGE_DISCLAIMER}${prototype}${checked}`
}

export type DisplayStepStatus = GateStepStatus | 'missing' | 'exception'
export type CopyState = 'idle' | 'copied' | 'failed'

export interface DisplayStep { id: GateStepId; label: string; status: DisplayStepStatus; detail: string; skipped?: GateSkippedGroup[]; failedCases?: GateFailedCases }

export interface PackageView {
  fabrication?: ResolvedFabricationTarget
  state: PackageState
  release?: 'production' | 'first_article'
  exploratory?: string[]
  excluded?: string[]
  summary: string
  jobId: string
  evidenceRevision?: string
  steps: DisplayStep[]
  blockers: GateBlocker[]
  nativeChecks?: GateNativeChecks
  actions?: GateAction[]
  missingSubmission?: boolean
  /** The package is finished, but the current firmware state has not loaded yet. */
  checkingFirmware?: boolean
  decisionStatus?: 'loading' | 'error'
  automaticGate?: boolean
  gateDecisions?: ReleaseDecisionsView
  submissionFiles: string[]
  reviewFiles: string[]
}

export interface RunGuard { enabled: boolean; reason?: string }

const olderRevisionReason = 'Viewing an older revision. Package the current revision, or restore this one (restore creates a new revision).'

export function statusWord(status: DisplayStepStatus): string {
  return statusWords[status]
}

export function stepDetail(step: DisplayStep): string {
  const detail = step.detail.trim()
  if (!detail) return ''
  if (step.status === 'skipped' && step.skipped?.length) {
    const normalized = detail.replace(/^simulation:\s*/i, '')
    if (step.skipped.some(group => {
      const cause = group.cause.trim()
      return cause === detail || cause === normalized
    })) return ''
  }
  return detail
}

export function copyLabel(state: CopyState): string {
  return { idle: 'Copy', copied: 'Copied', failed: 'Copy failed' }[state]
}

/** Gate wording for people: no machine prefix, no doubled full stop, no step name repeated. */
export function normalizeGateText(text: string): string {
  return text
    .replace(/^\s*evidence:\s*/i, '')
    .replace(/\bsimulation:\s*simulation:/gi, 'Simulation:')
    .replace(/\.\.(?=\s*(?:Limit:|Risk:)|\s*$)/g, '.')
    .trim()
}

const neededWords: Record<string, string> = {
  'built-board': 'built board', measurement: 'measurement', vendor: 'vendor answer', owner: 'owner decision',
  review: 'reviewer', design: 'design change', software: 'software change',
}

/** The words for what a disposition needs, such as "built board". */
export function needsLabel(needs: string): string {
  return neededWords[needs] ?? needs.replaceAll('-', ' ')
}

export type RetryState = 'advised' | 'not-advised' | 'unknown'
export interface RetryAdvice { state: RetryState; text: string }

/** The server repeats only a stop it marks transient, never a timeout. */
export function isRetryableTermination(termination?: JobTermination): boolean {
  return termination?.transient === true
}

function timeoutRetryAdvice(retryAdvised: boolean | undefined): RetryAdvice {
  if (retryAdvised === true) return { state: 'advised', text: 'Server load was active; recheck the package in Checks once idle.' }
  if (retryAdvised === false) return { state: 'not-advised', text: 'No server load was detected; retrying unchanged inputs is unlikely to help.' }
  return { state: 'unknown', text: 'Server load was not recorded; recheck once the server is idle.' }
}

/** What to tell someone about running a stopped job again, or null when a repeat would not help. */
export function retryAdvice(termination?: JobTermination): RetryAdvice | null {
  if (termination?.kind === 'timeout') return timeoutRetryAdvice(termination.retry_advised)
  if (!isRetryableTermination(termination) || termination?.kind === 'exit') return null
  return { state: 'advised', text: 'Run it again.' }
}

// history is newest-first; history[0] is the current revision even when project.revision is an older selection.
export function currentRevision(project: Project): string {
  return project.history[0] ?? project.revision
}

function blocker(code: string, message: string, step: string): GateBlocker {
  return { code, message, step }
}

/** The ZIP that a finished package run of this release has. */
export function packageArchive(release: Release = 'production'): string {
  return release === 'first_article' ? firstArticleFileName : submissionFileName
}

function unique(files: string[]): string[] {
  return [...new Set(files)]
}

function isActive(job: Job): boolean {
  return job.status === 'queued' || job.status === 'running'
}

function isInProgress(gate: Gate): boolean {
  return gate.status === 'queued' || gate.status === 'running'
}

function stepFor(gate: Gate, id: GateStepId): GateStep | undefined {
  return gate.steps.find((item) => item.id === id)
}

function displaySteps(gate: Gate): DisplayStep[] {
  return packageStepIds.map((id) => {
    const step = stepFor(gate, id)
    const status = id === 'firmware' && step?.status === 'pass' && gate.firmware?.status === 'exception' ? 'exception' : step?.status ?? 'missing'
    return { id, label: id === 'checks' ? stepLabels[id] : step?.label || stepLabels[id], status, detail: step?.detail ?? '', skipped: step?.skipped, failedCases: step?.failed_cases }
  })
}

function reviewFilesOf(gate: Gate): string[] {
  return unique(gate.review_files.filter((file) => file !== submissionFileName && file !== firstArticleFileName && !gate.submission_files.includes(file)))
}

function hasRevisionMismatch(current: string, gate: Gate): boolean {
  return gate.revision !== current || gate.steps.some((step) => step.revision !== gate.revision)
}

function isReviewOnlyBlocked(job: Job, gate: Gate): boolean {
  return gate.status !== 'eligible' && job.status === 'partial' && gate.review_files.includes(reviewFileName) && gate.blockers.some(item => item.step !== 'submission_package')
}

/** Firmware runs are optional, so a gate that skipped them still counts as evidence. */
function isStepAccepted({ id, status }: GateStep): boolean {
  return status === 'pass' || (id === 'firmware' && status === 'skipped')
}

function evidenceIssues(job: Job, gate: Gate): GateBlocker[] {
  const issues: GateBlocker[] = []
  const reviewOnly = isReviewOnlyBlocked(job, gate)
  if (job.status !== 'ready' && !reviewOnly) issues.push(blocker('job_not_ready', `The manufacturing job finished as ${job.status}, not ready.`, 'manufacturing'))
  if (gate.job_id !== job.id) issues.push(blocker('job_mismatch', 'The package evidence belongs to another job.', 'manufacturing'))
  if (job.revision !== gate.revision) issues.push(blocker('job_revision_mismatch', 'The package evidence belongs to another revision.', 'manufacturing'))
  const release = gate.release ?? 'production'
  if ((job.release ?? 'production') !== release) issues.push(blocker('release_mismatch', 'The job and package release do not match.', 'manufacturing'))
  if (release === 'first_article') {
    const approval = gate.first_article
    if (!approval || approval.revision !== gate.revision || !approval.approved_by?.trim() || !approval.approved_at?.trim() || !approval.fingerprint?.trim()) {
      issues.push(blocker('first_article_approval', 'First-article approval is missing or invalid.', 'submission_package'))
    }
  }
  for (const id of packageStepIds) {
    const step = stepFor(gate, id)
    if (!step || !isStepAccepted(step)) {
      const reported = gate.blockers.some((item) => item.step === id)
      if (!reported && !(reviewOnly && step?.status === 'skipped')) issues.push(blocker(`step_${id}`, `${step?.label || stepLabels[id]}: ${statusWord(step?.status ?? 'missing')}.`, id))
    } else if (step.job_id !== undefined && step.job_id !== gate.job_id) {
      issues.push(blocker('step_job_mismatch', `${step.label || stepLabels[id]} was run by another job.`, id))
    }
  }
  const archive = packageArchive(release)
  if ((!gate.submission_files.includes(archive) || !job.files.includes(archive)) && !reviewOnly) {
    issues.push(blocker('submission_missing', 'The submission ZIP is missing from the job output.', 'submission_package'))
  }
  if (!gate.review_files.includes(reviewFileName)) issues.push(blocker('review_missing', 'The review ZIP is missing from the gate.', 'review_package'))
  if (gate.status === 'eligible' && (gate.blockers.length > 0 || issues.length > 0)) {
    issues.push(blocker('ui_inconsistent_gate', 'The server reported eligibility without passing evidence; submission withheld.', 'submission_package'))
  }
  if (gate.status !== 'eligible' && gate.blockers.length === 0 && issues.length === 0) {
    issues.push(blocker('gate_not_eligible', 'The package gate did not mark this revision eligible.', 'submission_package'))
  }
  return issues
}

function errorBlockers(findings: Finding[]): GateBlocker[] {
  return findings
    .filter((finding) => finding.severity === 'error')
    .map((finding) => ({ code: finding.code, message: finding.message, step: 'checks', ...(finding.ref ? { ref: finding.ref } : {}) }))
}

function emptyView(state: PackageState, summary: string): PackageView {
  return { state, summary, jobId: '', steps: [], blockers: [], submissionFiles: [], reviewFiles: [] }
}

function notRunView(project: Project, current: string, older: boolean): PackageView {
  const summary = older ? `Viewing an older revision. Current is ${formatRevision(project, current)}.` : 'Not run for this revision'
  return emptyView('idle', summary)
}

function jobWithoutGateView(project: Project, job: Job, current: string, older: boolean): PackageView {
  if (job.status === 'ready') return notRunView(project, current, older)
  const blockers = [blocker('job_not_ready', `The manufacturing job finished as ${job.status}, not ready.`, 'manufacturing'), ...errorBlockers(job.findings)]
  return { ...emptyView('blocked', 'Blocked'), jobId: job.id, blockers }
}

function staleView(project: Project, gate: Gate, current: string, older: boolean): PackageView {
  const summary = older
    ? `Viewing ${formatRevision(project, gate.revision)}. Current is ${formatRevision(project, current)}.`
    : `Results are for ${formatRevision(project, gate.revision)} — current is ${formatRevision(project, current)}. Run again.`
  return {
    state: 'stale',
    summary,
    jobId: gate.job_id,
    evidenceRevision: gate.revision,
    fabrication: gate.fabrication,
    steps: displaySteps(gate),
    blockers: gate.blockers,
    submissionFiles: [],
    reviewFiles: reviewFilesOf(gate),
  }
}

function blockerActions(blockers: GateBlocker[]): GateAction[] {
  return blockers.filter(item => item.code !== 'submission_withheld').map(item => ({ ...item, action: item.action ?? item.message, count: 1 }))
}

function actionRefs({ ref, refs = [] }: GateAction): string[] {
  return [...(ref ? [ref] : []), ...refs]
}

function mergeActions(items: GateAction[]): GateAction[] {
  const merged = new Map<string, GateAction>()
  for (const item of items) {
    const key = JSON.stringify([item.evidence_id || item.code, item.responsible || '', item.step])
    const existing = merged.get(key)
    merged.set(key, !existing ? item : {
      ...existing,
      needs: existing.needs ?? item.needs,
      limit: existing.limit ?? item.limit,
      finding: existing.finding ?? item.finding,
      source: existing.source ?? item.source,
      refs: unique([...actionRefs(existing), ...actionRefs(item)]),
      details: unique([...(existing.details ?? []), ...(item.action === existing.action ? [] : [item.action]), ...(item.details ?? [])]),
    })
  }
  return [...merged.values()]
}

/** What is left to do for a blocked package, from the blockers when the gate named no actions. */
export function packageActions(view: PackageView): GateAction[] {
  return view.actions?.length ? view.actions : mergeActions(blockerActions(view.blockers))
}

// Latest attempt for the displayed revision; otherwise the newest historical attempt that is not in progress,
// so an unrelated running job never reaches the view.
function attemptFor(project: Project): Job | undefined {
  const manufacturing = project.jobs.filter((item) => item.kind === 'manufacturing')
  return manufacturing.find((item) => item.revision === project.revision)
    ?? manufacturing.find((item) => !isActive(item) && !(item.gate && isInProgress(item.gate)))
}

/** The stop of the latest manufacturing attempt when it failed and left no gate. */
export function failedRunTermination(project: Project): JobTermination | undefined {
  const job = attemptFor(project)
  return job?.status === 'failed' && !job.gate ? job.termination : undefined
}

export function packageView(project: Project): PackageView {
  const current = currentRevision(project)
  const older = project.revision !== current
  const job = attemptFor(project)
  if (!job) return notRunView(project, current, older)
  const gate = job.gate
  const historical = job.revision !== project.revision
  if (!historical && (isActive(job) || (gate && isInProgress(gate)))) {
    return { ...emptyView('running', 'Running…'), jobId: gate?.job_id ?? '', steps: gate ? displaySteps(gate) : [], evidenceRevision: gate?.revision, fabrication: gate?.fabrication }
  }
  if (!gate) return historical ? notRunView(project, current, older) : jobWithoutGateView(project, job, current, older)
  if (older || hasRevisionMismatch(current, gate)) return staleView(project, gate, current, older)

  const issues = evidenceIssues(job, gate)
  const release = gate.release ?? 'production'
  const missingSubmission = gate.status === 'eligible' && issues.some(item => item.code === 'submission_missing')
  const base = { jobId: gate.job_id, evidenceRevision: gate.revision, steps: displaySteps(gate), reviewFiles: reviewFilesOf(gate), release, exploratory: gate.exploratory, excluded: gate.excluded, nativeChecks: gate.native_checks, missingSubmission, automaticGate: !!gate.release_decisions, gateDecisions: gate.release_decisions, fabrication: gate.fabrication }
  if (gate.status === 'eligible' && gate.blockers.length === 0 && issues.length === 0) {
    return {
      ...base, state: 'eligible', summary: `${release === 'first_article' ? 'First article package' : 'Package'} ready${gate.firmware?.status === 'exception' ? ' with firmware exceptions' : ''} at ${formatRevision(project, gate.revision)}`,
      blockers: [], submissionFiles: unique(gate.submission_files.filter(file => file !== (release === 'first_article' ? submissionFileName : firstArticleFileName))),
    }
  }
  const blockers = [...gate.blockers, ...issues]
  const actions = mergeActions(gate.actions ?? blockerActions(blockers))
  return { ...base, state: 'blocked', summary: 'Blocked', blockers, actions, submissionFiles: [] }
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`
  if (value && typeof value === 'object') {
    return `{${Object.entries(value).sort(([a], [b]) => a.localeCompare(b)).map(([key, item]) => `${JSON.stringify(key)}:${canonical(item)}`).join(',')}}`
  }
  return JSON.stringify(value)
}

type FirmwareCheck = { qualification: FirmwareQualification | null; error: string }

/** Withholds the downloads until the current firmware is known to match the evidence of the package. */
export function revalidatePackageView(project: Project, view: PackageView, { qualification, error }: FirmwareCheck, decisions?: ReleaseDecisionsView | null): PackageView {
  if (view.state !== 'eligible') return view
  const withheld = (message: string): PackageView => ({
    ...view, summary: message, submissionFiles: [],
    steps: view.steps.map(step => step.id === 'firmware' ? { ...step, status: 'stale', detail: message } : step),
  })
  if (!qualification && !error) return { ...withheld('Checking current firmware qualification.'), checkingFirmware: true }
  if (view.gateDecisions && decisions !== undefined) {
    if (!decisions) return { ...withheld('Checking current release decisions.'), checkingFirmware: true }
    const snapshot = view.gateDecisions
    // A consumed bypass changes the live item, but its history must still match the build.
    const valid = snapshot.revision === decisions.revision && snapshot.items.length === decisions.items.length
      && canonical(snapshot.history) === canonical(decisions.history)
      && snapshot.items.every(item => {
        const liveItem = decisions.items.find(candidate => candidate.id === item.id)
        if (!liveItem || liveItem.kind !== item.kind || (item.kind === 'firmware'
          ? !item.ref || !item.scenario || !item.image || item.ref !== liveItem.ref || item.scenario !== liveItem.scenario || item.image !== liveItem.image
          : liveItem.title !== item.title || liveItem.detail !== item.detail)) return false
        const decision = item.decision
        if (!decision) return false
        if (decision.kind === 'bypass') return decision.job_id === view.jobId
          && decisions.history.some(record => record.id === decision.id && record.kind === 'bypass' && record.revision === snapshot.revision && record.item_id === item.id && record.job_id === view.jobId && !record.withdrawn)
        const current = liveItem.decision
        return current?.id === decision.id && !current.withdrawn
      })
    if (!valid) {
      const message = 'Release decisions changed. Run the package again.'
      return { ...withheld(message), state: 'blocked', blockers: [...view.blockers, blocker('decisions_changed', message, 'submission_package')] }
    }
  }
  if (qualification) {
    const { can_review: _canReview, ...evaluation } = qualification
    const evidence = attemptFor(project)?.gate?.firmware
    if (evidence && canonical(evidence) === canonical(evaluation)) return view
  }
  const message = qualification ? 'Firmware qualification changed. Run the package again.' : 'Could not check the current firmware qualification.'
  return { ...withheld(message), state: 'blocked', blockers: [...view.blockers, blocker('firmware_changed', message, 'firmware')] }
}

export function packageRunGuard(project: Project, requestedRevision: string, busy: boolean, view: PackageView): RunGuard {
  if (requestedRevision !== project.revision || project.revision !== currentRevision(project)) return { enabled: false, reason: olderRevisionReason }
  return { enabled: !busy && view.state !== 'running' }
}

export function historyFiles(job: Job): string[] {
  const hidden = new Set([submissionFileName, firstArticleFileName, reviewFileName, ...(job.gate?.submission_files ?? [])])
  return unique(job.files).filter((file) => !hidden.has(file))
}

/** Counts every failed run, including failures of firmware that is no longer assigned. */
export function hasFailedFirmware(qualification: FirmwareQualification | null): boolean {
  return qualification?.rows.some(row => row.status === 'fail') ?? false
}

export type GroupedFindings = { finding: Finding; count: number }[]

export function errorFindingCount(groupedFindings: GroupedFindings): number {
  return groupedFindings.filter(({ finding }) => finding.severity === 'error').length
}

function uncoveredFirmwareRows(firmware: FirmwareQualification | null, decisions?: ReleaseDecisionsView | null): FirmwareQualification['rows'] {
  return firmware?.rows.filter(row => {
    if (row.status !== 'fail') return false
    const item = decisions?.items.find(candidate => firmwareItemMatchesRow(candidate, row))
    return !item?.decision || item.decision.kind !== 'override' || Boolean(item.decision.withdrawn)
  }) ?? []
}

export function firmwareItemMatchesRow(item: ReleaseDecisionsView['items'][number], row: FirmwareQualification['rows'][number]): boolean {
  return item.kind === 'firmware' && item.ref === row.ref && item.scenario === row.scenario && item.image === row.image
}

export function hasLivePreBuildBlockers({ review, firmware, groupedFindings, decisions }: { review: ProjectReview | null; firmware: FirmwareQualification | null; groupedFindings: GroupedFindings; decisions?: ReleaseDecisionsView | null }): boolean {
  return errorFindingCount(groupedFindings) > 0
    || review?.kicad.state === 'findings'
    || uncoveredFirmwareRows(firmware, decisions).length > 0
    || Boolean(decisions?.items.some(item => !item.decision))
}

export function canDisclosePackageBuild({ review = null, firmware, groupedFindings = [], decisions }: { view: PackageView; review?: ProjectReview | null; firmware: FirmwareQualification | null; groupedFindings?: GroupedFindings; decisions?: ReleaseDecisionsView | null }): boolean {
  return !hasLivePreBuildBlockers({ review, firmware, groupedFindings, decisions })
}

export type BlockerGroupId = 'kicad' | 'review' | 'simulation' | 'manufacturing' | 'firmware' | 'run'

interface PackageChecks {
  view: PackageView
  review: ProjectReview | null
  firmware: FirmwareQualification | null
  groupedFindings: GroupedFindings
  decisions?: ReleaseDecisionsView | null
}

/** KiCad results from the loaded review, or from the last package run while there is no review. */
export function kicadResults(view: PackageView, review: ProjectReview | null): GateNativeChecks | undefined {
  return review?.kicad ?? view.nativeChecks
}

function isKicadBlocking({ view, review, groupedFindings }: PackageChecks): boolean {
  const state = kicadResults(view, review)?.state
  return errorFindingCount(groupedFindings) > 0 || state === 'findings' || (state === 'unknown' && view.state !== 'running')
}

/** Results of the last package run count only while they block the package, not while a new run replaces them. */
function gateBlockerGroups({ view }: PackageChecks): BlockerGroupId[] {
  if (view.state !== 'blocked') return []
  const statusOf = (id: GateStepId) => view.steps.find(step => step.id === id)?.status ?? 'pass'
  const onlyLegacyEvidence = (id: GateStepId) => {
    const actions = packageActions(view).filter(action => action.step === id)
    return view.automaticGate === false && actions.length > 0 && actions.every(action => action.source_kind === 'decision' || Boolean(action.evidence_id))
  }
  const simulationBlockers = view.blockers.filter(item => item.step === 'simulation')
  const onlyDecisions = simulationBlockers.length > 0 && simulationBlockers.every(blocker =>
    view.gateDecisions?.items.some(item => item.kind === 'simulation' && blocker.message === `simulation: ${item.title}`))
  return [
    ...(statusOf('simulation') === 'pass' || onlyLegacyEvidence('simulation') || onlyDecisions || legacyApprovalOnly(view) ? [] : ['simulation' as const]),
    ...(['pass', 'skipped'].includes(statusOf('manufacturing_rules')) || onlyLegacyEvidence('manufacturing_rules') ? [] : ['manufacturing' as const]),
  ]
}

export function legacyApprovalCause(text: string): boolean {
  return /^(Approval missing|Operator approval|Operator setup|Operator policy|No operator approval|No single operator approval|The engineering review is missing|Packaged models without an independent characterization)/i.test(text.replace(/^simulation:\s*/i, ''))
}

function legacyApprovalOnly(view: PackageView): boolean {
  if (view.automaticGate !== false) return false
  const step = view.steps.find(item => item.id === 'simulation')
  if (step?.status !== 'skipped' || step.failedCases?.failed || !step.skipped?.length) return false
  const causes = step.skipped.map(group => group.cause.replace(/^simulation: /, ''))
  if (!causes.every(legacyApprovalCause)) return false
  const consequences = ['qualification did not run', 'not passed or original blockers present', 'open or skipped cases present']
  return view.blockers.filter(item => item.step === 'simulation').every(item => {
    const text = item.message.replace(/^simulation: /, '')
    return item.code === 'release_coverage' || causes.includes(text) || consequences.includes(text)
  })
}

export function hasSimulationGateBlocker(checks: PackageChecks): boolean {
  return gateBlockerGroups(checks).includes('simulation')
}

function groupsOfAction({ step, source_kind }: GateAction): BlockerGroupId[] {
  switch (step) {
    case 'checks': return source_kind === 'decision' ? [] : ['kicad']
    case 'simulation': return ['simulation']
    case 'manufacturing_rules': return ['manufacturing']
    case 'firmware': return ['firmware']
    default: return []
  }
}

function isFirmwareDecisionReason(message: string, firmware: FirmwareQualification | null, decisions?: ReleaseDecisionsView | null): boolean {
  return Boolean(firmware?.rows.some(row => row.status === 'fail'
    && message === `firmware: ${row.ref}: ${row.scenario}: ${row.detail}`
    && decisions?.items.some(item => firmwareItemMatchesRow(item, row))))
}

/** The groups that block the package, and the actions of the last run that belong to none of them. */
export function packageBlockers(checks: PackageChecks): { groups: BlockerGroupId[]; otherActions: GateAction[] } {
  const { view, decisions } = checks
  const active = new Set<BlockerGroupId>([
    ...(isKicadBlocking(checks) ? ['kicad' as const] : []),
    ...gateBlockerGroups(checks),
    ...(uncoveredFirmwareRows(checks.firmware, decisions).length || decisions?.items.some(item => item.kind === 'firmware' && !item.decision) ? ['firmware' as const] : []),
    ...(decisions?.items.some(item => item.kind === 'simulation' && !item.decision) ? ['simulation' as const] : []),
  ])
  const missingSubmissionCodes = view.missingSubmission ? ['submission_missing', 'ui_inconsistent_gate'] : []
  const firmwareBlockers = view.blockers.filter(item => item.step === 'firmware')
  const simulationBlockers = view.blockers.filter(item => item.step === 'simulation')
  const actions = [
    ...packageActions(view).filter(action => !(action.step === 'firmware' && firmwareBlockers.length) && !(action.step === 'simulation' && simulationBlockers.length)),
    ...blockerActions(firmwareBlockers),
    ...blockerActions(simulationBlockers),
  ]
  const skippedForApproval = legacyApprovalOnly(view)
  const otherActions = view.state !== 'blocked' ? [] : actions.filter(action => {
    if (action.source_kind === 'decision' || (view.automaticGate === false && action.evidence_id)) return false
    if (action.step === 'firmware') return !isFirmwareDecisionReason(action.action, checks.firmware, decisions)
    if (action.step === 'simulation' && (skippedForApproval || view.gateDecisions?.items.some(
      item => item.kind === 'simulation' && action.action === `simulation: ${item.title}`))) return false
    return !missingSubmissionCodes.includes(action.code) && !groupsOfAction(action).some(group => active.has(group))
  })
  return { groups: [...active, ...(otherActions.length ? ['run' as const] : [])], otherActions }
}

/** The one count of release blockers for Files and Checks: one for each card that Release package shows. */
export function releaseBlockerCount(checks: PackageChecks): number {
  const { view, decisions } = checks
  const decisionOnly = view.blockers.length > 0 && view.blockers.every(blocker =>
    (blocker.step === 'firmware' && isFirmwareDecisionReason(blocker.message, checks.firmware, decisions))
    || (blocker.step === 'simulation' && view.gateDecisions?.items.some(item => item.kind === 'simulation' && blocker.message === `simulation: ${item.title}`)))
  const currentChecks = view.state === 'eligible' && view.submissionFiles.length && view.gateDecisions
    ? { ...checks, decisions: view.gateDecisions } : checks
  const pending = currentChecks.decisions?.items.filter(item => !item.decision || item.decision.withdrawn) ?? []
  const groups = packageBlockers(currentChecks).groups.filter(group => {
    if (group === 'simulation') return hasSimulationGateBlocker(currentChecks)
    if (group === 'firmware') return uncoveredFirmwareRows(currentChecks.firmware, currentChecks.decisions)
      .some(row => !pending.some(item => firmwareItemMatchesRow(item, row)))
    return true
  }).length
  if (groups || pending.length) return groups + pending.length
  if (view.state === 'eligible') return 0
  if (decisionOnly && decisions && decisions.items.every(item => item.decision)) return 0
  // A blocked package without a card has one other reason, such as a missing ZIP.
  return view.state === 'blocked' && (view.missingSubmission || view.automaticGate !== false) ? 1 : 0
}

export function blockerCountText(count: number): string {
  return `${count} ${count === 1 ? 'blocker' : 'blockers'}`
}

export function packageExceptionCount(view: PackageView): number {
  return view.gateDecisions?.items.filter(item => item.decision && !item.decision.withdrawn).length ?? 0
}

const passedStepWords: Partial<Record<GateStepId, Partial<Record<DisplayStepStatus, string>>>> = {
  simulation: { pass: 'Simulation passed' },
  manufacturing_rules: { pass: 'Manufacturing rules passed' },
  firmware: { pass: 'Firmware runs passed, emulated', exception: 'Firmware has recorded exceptions', skipped: 'Firmware not run (optional)' },
}

/** What already passed, in a few words each. Results of another revision do not count. */
export function passedChecks(checks: PackageChecks): string[] {
  const { view, review } = checks
  const kicad = kicadResults(view, review)?.state === 'clean' && !isKicadBlocking(checks) ? ['KiCad checks clean'] : []
  if (view.state !== 'blocked' && view.state !== 'eligible') return kicad
  const steps = view.steps.flatMap(({ id, status }) => {
    if (id === 'firmware' && ((!checks.firmware && status === 'pass') || hasFailedFirmware(checks.firmware) || view.gateDecisions?.items.some(item => item.kind === 'firmware'))) return []
    if (id === 'simulation' && status === 'pass' && view.gateDecisions?.items.some(item => item.kind === 'simulation' && item.decision)) return ['Simulation passed with accepted warnings']
    return passedStepWords[id]?.[status] ?? []
  })
  return [...kicad, ...steps]
}
