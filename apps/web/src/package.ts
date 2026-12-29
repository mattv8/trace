import type { Finding, Gate, GateAction, GateBlocker, GateFailedCases, GateNativeChecks, GateSkippedGroup, GateStep, GateStepId, GateStepStatus, Job, PackageConsequence, Project } from './types'
import type { FirmwareQualification } from './firmwareLive'
import type { ChipsState } from './chips'

const submissionFileName = 'pcbway-submission.zip'
const firstArticleFileName = 'pcbway-first-article.zip'
const reviewFileName = 'pcbway-review.zip'
const packageStepIds: readonly GateStepId[] = ['checks', 'simulation', 'firmware', 'pcbway_rules', 'review_package', 'submission_package']

const stepLabels: Record<GateStepId, string> = {
  checks: 'Checks gate',
  simulation: 'Simulation',
  firmware: 'Firmware qualification',
  pcbway_rules: 'PCBWay rules',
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
export interface RevisionFileGroup { id: FileGroupId; label: string; defaultFolded: boolean; files: RevisionFile[]; status: Job['status']; tag?: string }
export interface RevisionFiles { revision: string; fallback: boolean; pending: boolean; groups: RevisionFileGroup[]; failedRuns: string[] }

export function revisionFiles(jobs: Job[], revision: string, view: PackageView | null): RevisionFiles {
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
    const manufacturing = sourceJobs.filter(job => job.kind === 'manufacturing')
    const tags = view ? manufacturing.map(job => jobTag(job, view)) : []
    const tag = view && tags.length ? tags.every(value => value === tags[0]) ? tags[0] : 'review only' : undefined
    const status = sourceJobs.reduce<Job['status']>((worst, job) => {
      const current = Object.prototype.hasOwnProperty.call(severity, job.status) ? job.status : 'failed'
      return severity[current] < severity[worst] ? current : worst
    }, 'ready')
    return { ...group, files: entries.map(({ name, job }) => ({ name, jobId: job.id })), status, ...(tag ? { tag } : {}) }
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

export function packageStateBadge(state: PackageState): { tone: 'pass' | 'fail' | 'warning' | 'info' | 'neutral'; word: string } {
  const badges: Record<PackageState, { tone: 'pass' | 'fail' | 'warning' | 'info' | 'neutral'; word: string }> = {
    eligible: { tone: 'pass', word: 'Eligible' }, blocked: { tone: 'fail', word: 'Blocked' }, stale: { tone: 'warning', word: 'Stale' }, running: { tone: 'info', word: 'Running' }, idle: { tone: 'neutral', word: 'Not run' },
  }
  return badges[state]
}
export type DisplayStepStatus = GateStepStatus | 'missing' | 'exception'
export type CopyState = 'idle' | 'copied' | 'failed'

export interface DisplayStep { id: GateStepId; label: string; status: DisplayStepStatus; detail: string; skipped?: GateSkippedGroup[]; failedCases?: GateFailedCases }

export interface PackageView {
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
  consequences?: PackageConsequence[]
  missingSubmission?: boolean
  submissionFiles: string[]
  reviewFiles: string[]
}

export type PathStepId = 'chips' | 'firmware' | 'run' | 'files'
export type PathStepState = 'done' | 'none' | 'attention' | 'fail' | 'running' | 'todo' | 'locked'
export interface PathStep { id: PathStepId; label: string; state: PathStepState; word: string; count?: number; open: boolean }

export function packagePath(view: PackageView, firmware: { qualification: FirmwareQualification | null; error: string }, chips: Pick<ChipsState, 'load' | 'answer'>): PathStep[] {
  const answer = chips.answer
  const accepted = answer ? answer.accepted.length + answer.stated.length : 0
  const chipStatus: Pick<PathStep, 'state' | 'word' | 'count'> = chips.load === 'error' ? { state: 'fail', word: 'Error' }
    : chips.load === 'loading' || !answer ? { state: 'todo', word: 'Checking…' }
      : answer.open.length > 0 ? { state: 'attention', word: `${answer.open.length} open` }
        : accepted > 0 ? { state: 'done', word: `${accepted} accepted` } : { state: 'none', word: 'None' }
  const status = firmware.qualification?.status
  const firmwareStatus: Pick<PathStep, 'state' | 'word'> = firmware.error ? { state: 'fail', word: 'Error' }
    : !firmware.qualification ? { state: 'todo', word: 'Loading…' }
      : status === 'pass' ? { state: 'done', word: 'Pass' }
        : status === 'not-applicable' ? { state: 'none', word: 'Not applicable' }
          : status === 'exception' ? { state: 'attention', word: 'Eligible with exceptions' } : { state: 'attention', word: 'Blocked' }
  const runStatus: Record<PackageState, Pick<PathStep, 'state' | 'word' | 'count'>> = {
    idle: { state: 'todo', word: 'Not run' },
    running: { state: 'running', word: 'Running…' },
    blocked: { state: 'fail', word: 'Blocked', ...((view.actions?.length ?? view.blockers.length) > 0 ? { count: view.actions?.length ?? view.blockers.length } : {}) },
    stale: { state: 'attention', word: 'Stale' },
    eligible: { state: 'done', word: view.release === 'first_article' ? 'First article' : 'Pass' },
  }
  const fileStatus: Pick<PathStep, 'state' | 'word' | 'count'> = view.missingSubmission ? { state: 'fail', word: 'Missing' } : view.submissionFiles.length > 0
    ? { state: 'done', word: view.release === 'first_article' ? 'First article' : 'Ready', count: view.submissionFiles.length + view.reviewFiles.length }
    : view.reviewFiles.length > 0 ? { state: 'attention', word: 'Review only', count: view.reviewFiles.length }
      : { state: 'locked', word: 'Not built' }
  const steps: Omit<PathStep, 'open'>[] = [
    { id: 'chips', label: 'Chips without firmware', ...chipStatus },
    { id: 'firmware', label: 'Firmware qualification', ...firmwareStatus },
    { id: 'run', label: 'Checks', ...runStatus[view.state] },
    { id: 'files', label: 'Package files', ...fileStatus },
  ]
  return steps.map(step => ({ ...step, open: step.state === 'attention' || step.state === 'fail' || step.state === 'running' || (step.id === 'files' && step.count !== undefined) }))
}

export function pathStepTone(state: PathStepState): 'pass' | 'fail' | 'warning' | 'info' | 'neutral' {
  const tones: Record<PathStepState, 'pass' | 'fail' | 'warning' | 'info' | 'neutral'> = {
    done: 'pass', none: 'neutral', attention: 'warning', fail: 'fail', running: 'info', todo: 'neutral', locked: 'neutral',
  }
  return tones[state]
}

export interface RunGuard { enabled: boolean; reason?: string }

export interface BlockerGroup { key: string; blocker: GateBlocker; count: number }

export function engineeringDecisionCount(actions: GateAction[]): number {
  return actions.filter(action => action.step === 'checks' && action.source_kind === 'decision').length
}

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

// history is newest-first; history[0] is the current revision even when project.revision is an older selection.
export function currentRevision(project: Project): string {
  return project.history[0] ?? project.revision
}

function shortRevision(revision: string): string {
  return revision.slice(0, 12)
}

function issueCount(count: number): string {
  return `${count} ${count === 1 ? 'issue' : 'issues'}`
}

function blockedSummary(count: number): string {
  return count > 0 ? `Blocked by ${issueCount(count)}` : 'Blocked'
}

function blocker(code: string, message: string, step: string): GateBlocker {
  return { code, message, step }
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
    if (!step || step.status !== 'pass') {
      const reported = gate.blockers.some((item) => item.step === id)
      if (!reported && !(reviewOnly && step?.status === 'skipped')) issues.push(blocker(`step_${id}`, `${step?.label || stepLabels[id]}: ${statusWord(step?.status ?? 'missing')}.`, id))
    } else if (step.job_id !== undefined && step.job_id !== gate.job_id) {
      issues.push(blocker('step_job_mismatch', `${step.label || stepLabels[id]} was run by another job.`, id))
    }
  }
  const archive = release === 'first_article' ? firstArticleFileName : submissionFileName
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

function notRunView(current: string, older: boolean): PackageView {
  const summary = older ? `Viewing an older revision. Current is ${shortRevision(current)}.` : 'Not run for this revision'
  return emptyView('idle', summary)
}

function jobWithoutGateView(job: Job, current: string, older: boolean): PackageView {
  if (job.status === 'ready') return notRunView(current, older)
  const blockers = [blocker('job_not_ready', `The manufacturing job finished as ${job.status}, not ready.`, 'manufacturing'), ...errorBlockers(job.findings)]
  return { ...emptyView('blocked', blockedSummary(blockers.length)), jobId: job.id, blockers }
}

function staleView(gate: Gate, current: string, older: boolean): PackageView {
  const summary = older
    ? `Viewing revision ${shortRevision(gate.revision)}. Current is ${shortRevision(current)}.`
    : `Results are for ${shortRevision(gate.revision)} — current is ${shortRevision(current)}. Run again.`
  return {
    state: 'stale',
    summary,
    jobId: gate.job_id,
    evidenceRevision: gate.revision,
    steps: displaySteps(gate),
    blockers: gate.blockers,
    submissionFiles: [],
    reviewFiles: reviewFilesOf(gate),
  }
}

// Latest attempt for the displayed revision; otherwise the newest historical attempt that is not in progress,
// so an unrelated running job never reaches the view.
function attemptFor(project: Project): Job | undefined {
  const manufacturing = project.jobs.filter((item) => item.kind === 'manufacturing')
  return manufacturing.find((item) => item.revision === project.revision)
    ?? manufacturing.find((item) => !isActive(item) && !(item.gate && isInProgress(item.gate)))
}

export function packageView(project: Project): PackageView {
  const current = currentRevision(project)
  const older = project.revision !== current
  const job = attemptFor(project)
  if (!job) return notRunView(current, older)
  const gate = job.gate
  const historical = job.revision !== project.revision
  if (!historical && (isActive(job) || (gate && isInProgress(gate)))) {
    return { ...emptyView('running', 'Running…'), jobId: gate?.job_id ?? '', steps: gate ? displaySteps(gate) : [], evidenceRevision: gate?.revision }
  }
  if (!gate) return historical ? notRunView(current, older) : jobWithoutGateView(job, current, older)
  if (older || hasRevisionMismatch(current, gate)) return staleView(gate, current, older)

  const issues = evidenceIssues(job, gate)
  const release = gate.release ?? 'production'
  const missingSubmission = gate.status === 'eligible' && issues.some(item => item.code === 'submission_missing')
  const reviewOnly = isReviewOnlyBlocked(job, gate)
  const consequences: PackageConsequence[] = reviewOnly ? [{ code: 'submission_withheld', message: 'No submission ZIP while the checks are blocked. pcbway-review.zip was built for review.' }] : []
  const base = { jobId: gate.job_id, evidenceRevision: gate.revision, steps: displaySteps(gate), reviewFiles: reviewFilesOf(gate), release, exploratory: gate.exploratory, excluded: gate.excluded, nativeChecks: gate.native_checks, consequences, missingSubmission }
  if (gate.status === 'eligible' && gate.blockers.length === 0 && issues.length === 0) {
    return {
      ...base, state: 'eligible', summary: `Ready for ${release === 'first_article' ? 'first article' : 'operator'} review${gate.firmware?.status === 'exception' ? ' with firmware exceptions' : ''} at revision ${shortRevision(gate.revision)}`,
      blockers: [], submissionFiles: unique(gate.submission_files.filter(file => file !== (release === 'first_article' ? submissionFileName : firstArticleFileName))),
    }
  }
  const blockers = [...gate.blockers, ...issues]
  const actions = new Map<string, GateAction>()
  for (const item of gate.actions ?? blockers.filter(item => item.code !== 'submission_withheld').map(item => ({ ...item, action: item.action ?? item.message, count: 1 }))) {
    const key = JSON.stringify([item.evidence_id || item.code, item.responsible || '', item.step])
    const existing = actions.get(key)
    if (!existing) actions.set(key, item)
    else actions.set(key, { ...existing, refs: unique([...(existing.refs ?? []), ...(existing.ref ? [existing.ref] : []), ...(item.refs ?? []), ...(item.ref ? [item.ref] : [])]), details: unique([...(existing.details ?? []), ...(item.details ?? [])]) })
  }
  return { ...base, state: 'blocked', summary: blockedSummary(blockers.length), blockers, actions: [...actions.values()], submissionFiles: [] }
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`
  if (value && typeof value === 'object') {
    return `{${Object.entries(value).sort(([a], [b]) => a.localeCompare(b)).map(([key, item]) => `${JSON.stringify(key)}:${canonical(item)}`).join(',')}}`
  }
  return JSON.stringify(value)
}

export function revalidatePackageView(project: Project, view: PackageView, qualification: FirmwareQualification | null): PackageView {
  if (view.state !== 'eligible') return view
  const gate = attemptFor(project)?.gate
  const { can_review: _canReview, ...evaluation } = qualification ?? { can_review: false }
  if (qualification && gate?.firmware && canonical(gate.firmware) === canonical(evaluation)) return view
  const message = qualification ? 'Firmware qualification changed. Run the package again.' : 'Checking current firmware qualification.'
  return { ...view, state: 'blocked', summary: message, submissionFiles: [],
    steps: view.steps.map(step => step.id === 'firmware' ? { ...step, status: 'stale', detail: message } : step),
    blockers: [...view.blockers, blocker('firmware_changed', message, 'firmware')] }
}

export function packageRunGuard(project: Project, requestedRevision: string, busy: boolean, view: PackageView): RunGuard {
  if (requestedRevision !== project.revision || project.revision !== currentRevision(project)) return { enabled: false, reason: olderRevisionReason }
  return { enabled: !busy && view.state !== 'running' }
}

export function groupBlockers(blockers: GateBlocker[]): BlockerGroup[] {
  const groups = new Map<string, BlockerGroup>()
  for (const item of blockers) {
    const key = JSON.stringify([item.code, item.step, item.message, item.ref ?? ''])
    const group = groups.get(key)
    if (group) group.count++
    else groups.set(key, { key, blocker: item, count: 1 })
  }
  return [...groups.values()]
}

export function historyFiles(job: Job): string[] {
  const hidden = new Set([submissionFileName, firstArticleFileName, ...(job.gate?.submission_files ?? [])])
  return unique(job.files).filter((file) => !hidden.has(file))
}

export function jobTag(job: Job, view: PackageView): string | undefined {
  if (job.kind !== 'manufacturing') return undefined
  return view.state === 'eligible' && view.jobId === job.id ? view.release === 'first_article' ? 'first article' : 'submission' : 'review only'
}
