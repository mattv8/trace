import type { Finding, Gate, GateBlocker, GateStep, GateStepId, GateStepStatus, Job, Project, SignOffPoint } from './types'
import type { FirmwareQualification } from './firmwareLive'
import type { ChipsState } from './chips'
import { brokenPoints, errorPoints, firstBoardPoints, missingRisks, shortRevision } from './signOff'

const submissionFileName = 'pcbway-submission.zip'
const packageStepIds: readonly GateStepId[] = ['checks', 'simulation', 'firmware', 'pcbway_rules', 'review_package', 'submission_package']

const stepLabels: Record<GateStepId, string> = {
  checks: 'Engineering checks (ERC, DRC, parity)',
  simulation: 'Simulation',
  firmware: 'Firmware qualification',
  pcbway_rules: 'PCBWay rules',
  review_package: 'Review package',
  submission_package: 'Submission package',
}
const statusWords: Record<GateStepStatus | 'missing', string> = {
  pass: 'Pass',
  open: 'Open',
  fail: 'Fail',
  partial: 'Partial',
  unsupported: 'Unsupported',
  stale: 'Stale',
  unverified: 'Not verified',
  skipped: 'Skipped',
  queued: 'Queued',
  running: 'Running…',
  missing: 'Not reported',
}

export type PackageState = 'idle' | 'running' | 'blocked' | 'needs-sign-off' | 'signed-off' | 'stale'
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
export interface StateBadge { tone: 'pass' | 'fail' | 'warning' | 'info' | 'neutral'; word: string }
export interface RevisionFileGroup { id: FileGroupId; label: string; defaultFolded: boolean; files: RevisionFile[]; badge?: StateBadge; tag?: string }
export interface RevisionFiles { revision: string; fallback: boolean; pending: boolean; groups: RevisionFileGroup[]; failedRuns: string[] }

function withdrawnBlocker(gate: Gate): GateBlocker | undefined {
  return gate.blockers.find(item => item.code === 'stale')
}

export function jobBadge(job: Job): StateBadge {
  if (job.kind === 'manufacturing' && job.gate) {
    switch (job.gate.status) {
      case 'signed_off': return packageStateBadge(withdrawnBlocker(job.gate) ? 'stale' : 'signed-off')
      case 'needs_sign_off': return packageStateBadge(withdrawnBlocker(job.gate) ? 'stale' : 'needs-sign-off')
      case 'blocked': return packageStateBadge(withdrawnBlocker(job.gate) ? 'stale' : 'blocked')
    }
  }
  switch (job.status) {
    case 'queued': return { tone: 'neutral', word: 'Queued' }
    case 'running': return { tone: 'neutral', word: 'Running' }
    case 'ready': return { tone: 'neutral', word: 'Ready' }
    case 'partial': return { tone: 'warning', word: 'Partial' }
    case 'failed': return { tone: 'fail', word: 'Failed' }
    default: return { tone: 'fail', word: 'Failed' }
  }
}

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
    const tag = view && manufacturing.length ? manufacturing.every(job => jobTag(job, view) === 'submission') ? 'submission' : 'review only' : undefined
    const rank = (job: Job) => Object.prototype.hasOwnProperty.call(severity, job.status) ? severity[job.status] : severity.failed
    const worst = sourceJobs.reduce((a, b) => rank(b) < rank(a) ? b : a)
    const badge = jobBadge(worst)
    return { ...group, files: entries.map(({ name, job }) => ({ name, jobId: job.id })), ...(badge.word !== 'Ready' ? { badge } : {}), ...(tag ? { tag } : {}) }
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

export function packageStateBadge(state: PackageState): StateBadge {
  const badges: Record<PackageState, StateBadge> = {
    'needs-sign-off': { tone: 'warning', word: 'Needs sign-off' }, 'signed-off': { tone: 'pass', word: 'Signed off' }, blocked: { tone: 'fail', word: 'Blocked' }, stale: { tone: 'warning', word: 'Stale' }, running: { tone: 'info', word: 'Running' }, idle: { tone: 'neutral', word: 'Not run' },
  }
  return badges[state]
}
export type DisplayStepStatus = GateStepStatus | 'missing'
export type CopyState = 'idle' | 'copied' | 'failed'

export interface DisplayStep { id: GateStepId; label: string; status: DisplayStepStatus; detail: string }

export interface PackageView {
  state: PackageState
  summary: string
  jobId: string
  evidenceRevision?: string
  steps: DisplayStep[]
  points: SignOffPoint[]
  simulation?: { passed: number; cases: number }
  signOff?: { name: string | null; at: string; note: string }
  blockers: GateBlocker[] // Non-point blockers from a missing or older gate, or a stale package.
  submissionFiles: string[]
  reviewFiles: string[]
}

export type PathStepId = 'chips' | 'firmware' | 'run' | 'sign-off' | 'files'
export type PathStepState = 'done' | 'none' | 'attention' | 'fail' | 'running' | 'todo' | 'locked'
export interface PathStep { id: PathStepId; label: string; state: PathStepState; word: string; count?: number; open: boolean }

function blockedReason(points: SignOffPoint[], blockers: GateBlocker[]): 'check' | 'risk' {
  return brokenPoints(points).length || blockers.length || !missingRisks(points).length ? 'check' : 'risk'
}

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
          : view.state === 'signed-off'
            ? { state: 'done', word: `${firmware.qualification.blockers.length} accepted` }
            : { state: 'attention', word: firmware.qualification.blockers.length ? `${firmware.qualification.blockers.length} to sign off` : 'Blocked' }
  const reason = blockedReason(view.points, view.blockers)
  const errors = errorPoints(view.points).length
  const risks = missingRisks(view.points).length
  const runStatus: Record<PackageState, Pick<PathStep, 'state' | 'word' | 'count'>> = {
    idle: { state: 'todo', word: 'Not run' },
    running: { state: 'running', word: 'Running…' },
    blocked: reason === 'check' ? { state: 'fail', word: 'Could not run' } : errors ? { state: 'fail', word: `${errors} ${errors === 1 ? 'error' : 'errors'}` } : { state: 'done', word: 'Complete' },
    stale: { state: 'attention', word: 'Stale' },
    'needs-sign-off': errors ? { state: 'fail', word: `${errors} ${errors === 1 ? 'error' : 'errors'}` } : { state: 'done', word: 'Complete' },
    'signed-off': errors ? { state: 'fail', word: `${errors} ${errors === 1 ? 'error' : 'errors'}` } : { state: 'done', word: 'Complete' },
  }
  const signOffStatus: Record<PackageState, Pick<PathStep, 'state' | 'word' | 'count'>> = {
    idle: { state: 'todo', word: 'After a run' }, running: { state: 'todo', word: 'After a run' },
    stale: { state: 'attention', word: 'Stale' },
    blocked: reason === 'check' ? { state: 'fail', word: 'Blocked' } : { state: 'fail', word: 'Risks missing', count: risks },
    'needs-sign-off': { state: 'attention', word: 'Needs sign-off', count: view.points.length },
    'signed-off': { state: 'done', word: 'Signed off', count: view.points.length },
  }
  const fileStatus: Pick<PathStep, 'state' | 'word' | 'count'> = view.submissionFiles.length > 0
    ? { state: 'done', word: 'Ready', count: view.submissionFiles.length + view.reviewFiles.length }
    : view.reviewFiles.length > 0 ? { state: 'attention', word: 'Review only', count: view.reviewFiles.length }
      : { state: 'locked', word: 'Not built' }
  const steps: Omit<PathStep, 'open'>[] = [
    { id: 'chips', label: 'Chips without firmware', ...chipStatus },
    { id: 'firmware', label: 'Firmware qualification', ...firmwareStatus },
    { id: 'run', label: 'Checks', ...runStatus[view.state] },
    { id: 'sign-off', label: 'Sign-off', ...signOffStatus[view.state] },
    { id: 'files', label: 'Package files', ...fileStatus },
  ]
  return steps.map(step => ({ ...step, open: step.state === 'attention' || step.state === 'fail' || step.state === 'running' || (step.id === 'sign-off' && view.state === 'signed-off') || (step.id === 'files' && step.count !== undefined) }))
}

export function pathStepTone(state: PathStepState): 'pass' | 'fail' | 'warning' | 'info' | 'neutral' {
  const tones: Record<PathStepState, 'pass' | 'fail' | 'warning' | 'info' | 'neutral'> = {
    done: 'pass', none: 'neutral', attention: 'warning', fail: 'fail', running: 'info', todo: 'neutral', locked: 'neutral',
  }
  return tones[state]
}

export interface RunGuard { enabled: boolean; reason?: string }

export interface BlockerGroup { key: string; blocker: GateBlocker; count: number }

const olderRevisionReason = 'Viewing an older revision. Package the current revision, or restore this one (restore creates a new revision).'

export function statusWord(status: DisplayStepStatus): string {
  return statusWords[status]
}

export function copyLabel(state: CopyState): string {
  return { idle: 'Copy', copied: 'Copied', failed: 'Copy failed' }[state]
}

// history is newest-first; history[0] is the current revision even when project.revision is an older selection.
export function currentRevision(project: Project): string {
  return project.history[0] ?? project.revision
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
    const status = step?.status ?? 'missing'
    return { id, label: step?.label || stepLabels[id], status, detail: step?.detail ?? '' }
  })
}

function reviewFilesOf(gate: Gate): string[] {
  return unique(gate.review_files.filter((file) => file !== submissionFileName && !gate.submission_files.includes(file)))
}

function hasRevisionMismatch(current: string, gate: Gate): boolean {
  return gate.revision !== current || gate.steps.some((step) => step.revision !== gate.revision)
}

function errorBlockers(findings: Finding[]): GateBlocker[] {
  return findings
    .filter((finding) => finding.severity === 'error')
    .map((finding) => ({ code: finding.code, message: finding.message, step: 'checks', ...(finding.ref ? { ref: finding.ref } : {}) }))
}

function emptyView(state: PackageState, summary: string): PackageView {
  return { state, summary, jobId: '', steps: [], points: [], blockers: [], submissionFiles: [], reviewFiles: [] }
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
    points: gate.points ?? [],
    simulation: gate.simulation,
    signOff: gate.sign_off ?? undefined,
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
  if (!historical && (gate ? isInProgress(gate) : isActive(job))) {
    return { ...emptyView('running', 'Running…'), jobId: gate?.job_id ?? '', steps: gate ? displaySteps(gate) : [], evidenceRevision: gate?.revision }
  }
  if (!gate) return historical ? notRunView(current, older) : jobWithoutGateView(job, current, older)
  if (older || hasRevisionMismatch(current, gate)) return staleView(gate, current, older)

  const points = gate.points ?? []
  const base = { jobId: gate.job_id, evidenceRevision: gate.revision, steps: displaySteps(gate), reviewFiles: reviewFilesOf(gate),
    points, simulation: gate.simulation, signOff: gate.sign_off ?? undefined, submissionFiles: [] as string[], blockers: [] as GateBlocker[] }
  const withdrawn = withdrawnBlocker(gate)
  if (withdrawn) return { ...base, state: 'stale', summary: withdrawn.message, blockers: [withdrawn] }
  if (!gate.points) return { ...base, state: 'blocked', summary: 'This package has no sign-off list. Run again.', blockers: gate.blockers.length ? gate.blockers : [blocker('old_gate', 'This package has no sign-off list. Run again.', 'manufacturing')] }
  if (gate.status === 'needs_sign_off') {
    const errors = errorPoints(points).length
    const summary = points.length ? `${points.length} ${points.length === 1 ? 'point' : 'points'} to sign off at revision ${shortRevision(gate.revision)}. ${errors ? `${errors} of them ${errors === 1 ? 'is an error' : 'are errors'}.` : 'No check failed.'}` : `Nothing is open at revision ${shortRevision(gate.revision)}. Sign off to get the files.`
    return { ...base, state: 'needs-sign-off', summary }
  }
  if (gate.status === 'signed_off') {
    const board = firstBoardPoints(points).length
    const summary = `Signed off${gate.sign_off?.name ? ` by ${gate.sign_off.name}` : ''} at revision ${shortRevision(gate.revision)}.${board ? ` Measure ${board} ${board === 1 ? 'point' : 'points'} on the first board.` : ''}`
    return { ...base, state: 'signed-off', summary, submissionFiles: unique(gate.submission_files) }
  }
  const risks = missingRisks(points).length
  const summary = blockedReason(points, base.blockers) === 'check' ? 'Blocked: a check could not run. Run again.' : `Blocked: ${risks} ${risks === 1 ? 'point has' : 'points have'} no written risk yet.`
  return { ...base, state: 'blocked', summary }
}

export function revalidatePackageView(project: Project, view: PackageView, qualification: FirmwareQualification | null): PackageView {
  if (!qualification || (view.state !== 'needs-sign-off' && view.state !== 'signed-off')) return view
  const gate = attemptFor(project)?.gate
  if (gate?.firmware?.status === qualification.status && gate.firmware.fingerprint === qualification.fingerprint) return view
  const message = 'The firmware tests changed. Run again.'
  return { ...view, state: 'stale', summary: message, submissionFiles: [],
    steps: view.steps.map(step => step.id === 'firmware' ? { ...step, status: 'stale', detail: message } : step),
    blockers: [...view.blockers, blocker('stale', message, 'firmware')] }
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
  const hidden = new Set([submissionFileName, ...(job.gate?.submission_files ?? [])])
  return unique(job.files).filter((file) => !hidden.has(file))
}

export function jobTag(job: Job, view: PackageView): string | undefined {
  if (job.kind !== 'manufacturing') return undefined
  return view.state === 'signed-off' && view.jobId === job.id ? 'submission' : 'review only'
}
