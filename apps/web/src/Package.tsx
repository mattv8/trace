import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { AgentPrompt } from './AgentPrompt'
import { buildPcbwayPrompt, buildSimulationPrompt } from './checkPrompts'
import { FirmwareExceptions, isLatestRevision, useFirmwareQualification } from './FirmwareExceptions'
import { FirstArticle } from './FirstArticle'
import type { FirstArticleState } from './FirstArticle'
import { InfoTip } from './InfoTip'
import { MetaRow } from './MetaRow'
import { PACKAGE_DISCLAIMER, blockerCountText, canDisclosePackageBuild, copyLabel, errorFindingCount, hasLivePreBuildBlockers, kicadResults, openRequiredReviewItems, packageActions, packageArchive, packageBlockers, packageRunGuard, packageStatus, packageStatusBadges, passedChecks, releaseBlockerCount, statusWord, stepDetail } from './package'
import type { BlockerGroupId, CopyState, DisplayStep, GroupedFindings, PackageStatus, PackageView } from './package'
import type { createApi } from './api'
import type { ProjectReview } from './engineeringReview'
import type { GateAction, GateStepId, Project, Release } from './types'
import './Package.css'

type PackageProps = {
  project: Project
  api: ReturnType<typeof createApi>
  firmware: ReturnType<typeof useFirmwareQualification>
  view: PackageView
  requestedRevision: string
  /** A package build is being started. */
  busy: boolean
  /** Another job is being started, so a build cannot start yet. */
  disabled?: boolean
  readOnly?: boolean
  review?: ProjectReview | null
  groupedFindings?: GroupedFindings
  onRun: (release: Release) => void | Promise<boolean>
  onApproved?: () => void
  onDownload: (jobId: string, file: string) => void
  onSelectRef: (ref: string) => void
  onOpenStage?: (stage: 'kicad' | 'review') => void
  onOpenLab?: (part: 'circuit' | 'firmware') => void
}

const NO_FINDINGS: GroupedFindings = []

function stepBadge(status: DisplayStep['status']) {
  if (status === 'pass') return 'pass'
  if (status === 'fail') return 'fail'
  if (status === 'skipped') return 'neutral'
  return 'warning'
}

function StepBadge({ step }: { step: DisplayStep }) {
  return <span className="badge" data-status={stepBadge(step.status)}>{statusWord(step.status)}</span>
}

function plural(count: number, singular: string): string {
  return `${count} ${singular}${count === 1 ? '' : 's'}`
}

function caseNames(cases: string[]): ReactNode {
  return <>{cases.slice(0, 2).map((name, index) => <Fragment key={name}>{index > 0 && ', '}<span className="mono">{name}</span></Fragment>)}{cases.length > 2 && ` and ${cases.length - 2} more`}</>
}

function StepDetail({ step }: { step: DisplayStep }) {
  const detail = stepDetail(step)
  return detail ? <p className="package-step-detail muted">{detail}</p> : null
}

function SimulationDetail({ step }: { step: DisplayStep }) {
  const seenCauses = new Map<string, number>()
  return <>
    {step.status === 'skipped' && !!step.skipped?.length && <ul className="package-step-skipped" data-gate-detail="skipped" role="list">
      {step.skipped.map(group => {
        const occurrence = seenCauses.get(group.cause) ?? 0
        seenCauses.set(group.cause, occurrence + 1)
        return <li className="package-step-skipped-item" key={`${group.cause}#${occurrence}`}>
          <p className="package-step-cause">{group.cause}</p>
          {group.cases.length > 0 && <p className="package-step-cases muted">
            {plural(group.cases.length, 'release case')} not run: {caseNames(group.cases)}
          </p>}
        </li>
      })}
    </ul>}
    {step.status === 'fail' && step.failedCases && step.failedCases.failed > 0 && <p className="package-step-detail" data-gate-detail="failed">
      {step.failedCases.failed} of {plural(step.failedCases.total, 'release case')} failed an assertion{step.failedCases.cases.length > 0 ? <>: {caseNames(step.failedCases.cases)}</> : '.'}
    </p>}
    <StepDetail step={step} />
  </>
}

/** The gate marks missing records with "evidence:", which says nothing to a reader. */
function readable(text: string): string {
  return text.replace(/^evidence:\s*/i, '').trim()
}

/** An action in words: what to do, then each detail that adds to it. */
function actionText({ action, details = [] }: GateAction): { lead: string; details: string[] } {
  const lead = readable(action)
  const rest = details.map(readable).map(detail => detail.startsWith(lead) ? detail.slice(lead.length).trim() : detail)
  return { lead, details: [...new Set(rest.filter(Boolean))] }
}

function ActionItem({ action, onSelectRef }: { action: GateAction; onSelectRef: (ref: string) => void }) {
  const evidence = action.evidence_id || action.code
  const refs = [...new Set([...(action.refs ?? []), ...(action.ref ? [action.ref] : [])])]
  const { lead, details } = actionText(action)
  const isEvidenceNamed = [lead, ...details].some(text => text.includes(evidence))
  const facts: ReactNode[] = [...(action.responsible ? [`Responsible: ${action.responsible}`] : []), ...(isEvidenceNamed ? [] : [<span className="mono">{evidence}</span>])]
  return <li className="package-action" data-action-evidence={evidence} data-action-responsible={action.responsible || ''} data-action-step={action.step}>
    <p>{lead}</p>
    {details.map(detail => <p className="muted" key={detail}>{detail}</p>)}
    {facts.length > 0 && <MetaRow items={facts} />}
    {refs.length > 0 && <div className="package-action-refs">{refs.map(ref => <button key={ref} className="btn mono" data-variant="link" type="button" onClick={() => onSelectRef(ref)} aria-label={`Show ${ref} on PCB`}>{ref} ↗</button>)}</div>}
  </li>
}

function ActionList({ actions, onSelectRef }: { actions: GateAction[]; onSelectRef: (ref: string) => void }) {
  return <ul className="package-action-list" role="list">{actions.map(action =>
    <ActionItem key={JSON.stringify([action.evidence_id || action.code, action.responsible, action.step])} action={action} onSelectRef={onSelectRef} />)}</ul>
}

type BlockerCardProps = { id: BlockerGroupId; title: string; badge: ReactNode; readOnly: boolean; actions?: ReactNode; children?: ReactNode }

function BlockerCard({ id, title, badge, readOnly, actions, children }: BlockerCardProps) {
  return <li className="record package-blocker-group" data-blocker-group={id}>
    <div className="package-blocker-heading"><h4 className="package-panel-title">{title}</h4>{badge}</div>
    {!readOnly && children}
    {!readOnly && actions && <div className="package-blocker-actions">{actions}</div>}
  </li>
}

type BlockerContext = Pick<PackageProps, 'project' | 'firmware' | 'view' | 'onSelectRef' | 'onOpenStage' | 'onOpenLab'> & {
  review: ProjectReview | null
  groupedFindings: GroupedFindings
  otherActions: GateAction[]
  readOnly: boolean
}

type GroupCardProps = { context: BlockerContext; jumpVariant: 'primary' | 'secondary' }

function KicadCard({ context: { view, review, groupedFindings, readOnly, onOpenStage }, jumpVariant }: GroupCardProps) {
  const results = kicadResults(view, review)
  const errors = errorFindingCount(groupedFindings)
  const badge = errors > 0 ? <span className="badge" data-status="fail">{plural(errors, 'error')}</span>
    : <span className="badge" data-status="warning">{results?.state === 'findings' ? 'Findings' : 'Unknown'}</span>
  return <BlockerCard id="kicad" title="KiCad checks" badge={badge} readOnly={readOnly}
    actions={onOpenStage && <button type="button" className="btn" data-variant={jumpVariant} data-open-stage="kicad" onClick={() => onOpenStage('kicad')}>View KiCad checks →</button>}>
    {results && <p className="muted" data-gate-detail="checks"><MetaRow items={[`ERC ${results.erc ?? 'unknown'}`, `DRC ${results.drc ?? 'unknown'}`, `Parity ${results.parity ?? 'unknown'}`]} /></p>}
  </BlockerCard>
}

function ReviewCard({ context: { review, readOnly, onOpenStage }, jumpVariant }: GroupCardProps) {
  const count = openRequiredReviewItems(review).length
  return <BlockerCard id="review" title="Engineering review" badge={<span className="badge" data-status="warning">{count} required</span>} readOnly={readOnly}
    actions={onOpenStage && <button type="button" className="btn" data-variant={jumpVariant} data-open-stage="review" onClick={() => onOpenStage('review')}>Review {count} required {count === 1 ? 'item' : 'items'} →</button>}>
    <p className="muted">The package requires {count === 1 ? 'this item' : 'these items'} to be resolved.</p>
  </BlockerCard>
}

function stepOf(view: PackageView, id: GateStepId): DisplayStep | undefined {
  return view.steps.find(step => step.id === id)
}

function actionsOf(view: PackageView, id: GateStepId): GateAction[] {
  return packageActions(view).filter(action => action.step === id)
}

function SimulationCard({ context: { project, view, readOnly, onSelectRef, onOpenLab } }: GroupCardProps) {
  const step = stepOf(view, 'simulation')
  if (!step) return null
  const actions = actionsOf(view, 'simulation')
  const isExplained = !!step.skipped?.length || !!step.failedCases?.failed || !actions.length
  return <BlockerCard id="simulation" title="Circuit simulation" badge={<StepBadge step={step} />} readOnly={readOnly} actions={<>
    {onOpenLab && <button id="package-open-circuit-lab" type="button" className="btn" data-variant="secondary" onClick={() => onOpenLab('circuit')}>Open Lab →</button>}
    <AgentPrompt target="simulation" name="simulation" text={buildSimulationPrompt(project.name, project.revision, step)} promptKind="simulation" />
  </>}>
    {isExplained ? <SimulationDetail step={step} /> : <ActionList actions={actions} onSelectRef={onSelectRef} />}
  </BlockerCard>
}

function PcbwayCard({ context: { project, view, readOnly, onSelectRef } }: GroupCardProps) {
  const step = stepOf(view, 'pcbway_rules')
  if (!step) return null
  const actions = actionsOf(view, 'pcbway_rules')
  return <BlockerCard id="pcbway" title="PCBWay rules" badge={<StepBadge step={step} />} readOnly={readOnly}
    actions={actions.length > 0 && <AgentPrompt target="pcbway" name="PCBWay rules" text={buildPcbwayPrompt(project.name, project.revision, actions)} promptKind="pcbway" />}>
    {actions.length ? <ActionList actions={actions} onSelectRef={onSelectRef} /> : <StepDetail step={step} />}
  </BlockerCard>
}

function FirmwareCard({ context: { project, firmware, view, readOnly, onOpenLab } }: GroupCardProps) {
  const { qualification, error } = firmware
  const openLab = onOpenLab && (() => onOpenLab('firmware'))
  const failedRows = qualification?.rows.filter(row => row.status === 'fail') ?? []
  const step = stepOf(view, 'firmware')
  const badge = <span className="badge" data-status="fail">{failedRows.length ? `${failedRows.length} failed` : 'Fail'}</span>
  if (!failedRows.length && !error) return <BlockerCard id="firmware" title="Firmware" badge={badge} readOnly={readOnly}
    actions={openLab && <button id="package-open-firmware-lab" type="button" className="btn" data-variant="secondary" onClick={openLab}>Open Firmware Lab →</button>}>
    {step && <StepDetail step={step} />}
  </BlockerCard>
  return <BlockerCard id="firmware" title="Firmware" badge={badge} readOnly={readOnly}>
    <FirmwareExceptions project={project} state={firmware} onOpenLab={openLab} />
  </BlockerCard>
}

function LastRunCard({ context: { firmware, otherActions, readOnly, onSelectRef } }: GroupCardProps) {
  return <BlockerCard id="run" title="Last package run" badge={<span className="badge" data-status="fail">Blocked</span>} readOnly={readOnly}>
    <ActionList actions={otherActions} onSelectRef={onSelectRef} />
    {firmware.error && <div className="banner" data-tone="error" role="alert"><p>{firmware.error}</p><button type="button" className="btn" data-variant="secondary" onClick={firmware.reload}>Retry</button></div>}
  </BlockerCard>
}

const blockerCards: Record<BlockerGroupId, (props: GroupCardProps) => ReactNode> = {
  kicad: KicadCard, review: ReviewCard, simulation: SimulationCard, pcbway: PcbwayCard, firmware: FirmwareCard, run: LastRunCard,
}

function PassedSummary({ items }: { items: string[] }) {
  return items.length ? <p id="package-passed" className="muted"><MetaRow items={items} /></p> : null
}

function PackageAbout({ project, view }: Pick<PackageProps, 'project' | 'view'>) {
  const [copy, setCopy] = useState<CopyState>('idle')
  const copyRevision = () => {
    const write = navigator.clipboard?.writeText(project.revision)
    if (!write) { setCopy('failed'); return }
    void write.then(() => setCopy('copied'), () => setCopy('failed'))
  }
  return <>
    <InfoTip id="package-about" label="About this package">
      <p id="package-idle-note" className="muted">A build runs the engineering checks, simulation and PCBWay rules for this revision, then makes the files for PCBWay. Firmware runs are optional, but a failed run blocks the package.</p>
      <dl id="package-revision" className="kv">
        <dt>Revision</dt><dd><span className="mono">{project.revision}</span> <button type="button" className="btn" data-variant="link" onClick={copyRevision}>{copyLabel(copy)}</button></dd>
        {view.evidenceRevision && view.evidenceRevision !== project.revision && <><dt>Evidence</dt><dd className="mono">{view.evidenceRevision}</dd></>}
      </dl>
    </InfoTip>
    <span className="sr-only" aria-live="polite">{copy === 'idle' ? '' : copyLabel(copy)}</span>
  </>
}

function SubmissionFiles({ view, onDownload }: Pick<PackageProps, 'view' | 'onDownload'>) {
  return <>
    <div id="package-submission-files">{view.submissionFiles.map((file, index) => <button key={file} type="button" className="btn" data-variant={index === 0 ? 'primary' : 'secondary'} data-file-name={file} onClick={() => onDownload(view.jobId, file)}>Download {file}</button>)}</div>
    <p id="package-disclaimer" className="muted">{PACKAGE_DISCLAIMER}{view.release === 'first_article' && ' Prototype only — not for production.'}</p>
    {!!view.excluded?.length && <p id="package-excluded">Excluded from assembly: <span className="mono">{view.excluded.join(', ')}</span></p>}
  </>
}

type PackagePhase = Exclude<PackageStatus, 'sign-off'> | 'recheck'

function packagePhase({ view, busy, review = null, firmware, groupedFindings = NO_FINDINGS }: PackageProps): PackagePhase {
  const checks = { review, firmware: firmware.qualification, groupedFindings }
  // Whether the owner still has to approve is known only later, and changes the button but not the phase.
  const status = packageStatus({ view, isStarting: busy, isLocked: !canDisclosePackageBuild({ view, ...checks }), awaitsApproval: false })
  if (status === 'sign-off') return 'ready'
  return status === 'locked' && !hasLivePreBuildBlockers(checks) ? 'recheck' : status
}

const phaseTitles: Record<PackagePhase, string> = {
  running: 'PCBWay package',
  checking: 'PCBWay package',
  eligible: 'PCBWay package',
  locked: 'Resolve remaining blockers to unlock PCBWay package',
  recheck: 'Resolve remaining blockers to unlock PCBWay package',
  ready: 'PCBWay package',
}
const repeatLabels: Partial<Record<PackagePhase, string>> = { eligible: 'Rebuild', recheck: 'Recheck package' }

/** The other phases say in their title or button what the tag would. */
const TAGGED_PHASES = ['running', 'checking', 'eligible'] as const

function PhaseTag({ phase }: { phase: PackagePhase }) {
  const tagged = TAGGED_PHASES.find(name => name === phase)
  if (!tagged) return null
  const { tone, word } = packageStatusBadges[tagged]
  return <span className="badge" data-status={tone} data-variant="tag">{word}</span>
}

/** Which release to build: the server says whether the owner has to accept bench checks first. */
function useReleaseChoice(key: string) {
  const [answer, setAnswer] = useState<{ key: string; state: FirstArticleState } | null>(null)
  const [refresh, setRefresh] = useState(0)
  const onStateChange = useCallback((state: FirstArticleState) => setAnswer({ key, state }), [key])
  const reload = useCallback(() => { setAnswer(null); setRefresh(value => value + 1) }, [])
  return { state: answer?.key === key ? answer.state : null, onStateChange, refresh, reload }
}

export function Package(props: PackageProps) {
  const { project, api, firmware, view, requestedRevision, busy, disabled = false, readOnly = false, review = null, groupedFindings = NO_FINDINGS, onRun, onApproved, onDownload } = props
  const key = JSON.stringify([project.name, project.revision])
  const { state: firstArticle, onStateChange, refresh, reload } = useReleaseChoice(key)
  const runButton = useRef<HTMLButtonElement>(null)
  const focusRunButton = useRef(false)
  const currentKey = useRef<string | null>(key)
  useEffect(() => { currentKey.current = key; return () => { currentKey.current = null } }, [key])
  useEffect(() => {
    if (!focusRunButton.current) return
    focusRunButton.current = false
    runButton.current?.focus()
  }, [firstArticle])

  const phase = packagePhase(props)
  const checks = { view, review, firmware: firmware.qualification, groupedFindings }
  const isLatest = isLatestRevision(project, requestedRevision)
  const asksForRelease = isLatest && (phase === 'ready' || phase === 'recheck')
  const isReleaseUnknown = asksForRelease && !firstArticle
  const awaitsApproval = asksForRelease && !!firstArticle?.requiresApproval && !firstArticle.approved
  const isPrototype = phase === 'eligible' ? view.release === 'first_article' : !!firstArticle?.requiresApproval && firstArticle.approved
  const release: Release = isPrototype ? 'first_article' : 'production'
  // A run before the approval was only a check, so the approved prototype is still to be built.
  const offersBuild = !awaitsApproval && (phase === 'ready' || (phase === 'recheck' && isPrototype && view.release !== 'first_article'))
  const runLabel = awaitsApproval ? 'Check package' : offersBuild ? 'Build PCBWay package' : repeatLabels[phase]
  const guard = packageRunGuard(project, requestedRevision, busy, view)
  const canRun = guard.enabled && !disabled && !readOnly && !isReleaseUnknown
  const disabledBy = [guard.reason && 'package-disabled-reason', readOnly && 'package-read-only', isReleaseUnknown && 'package-first-article-loading'].filter(Boolean).join(' ')
  const run = () => {
    if (!canRun) return
    const result = onRun(release)
    if (release === 'first_article' && result) void result.then(isStarted => {
      if (!isStarted && currentKey.current === key) reload()
    })
  }

  const { groups, otherActions } = packageBlockers(checks)
  const showsBlockers = phase === 'locked' || phase === 'recheck' || (phase === 'running' && hasLivePreBuildBlockers(checks))
  const context: BlockerContext = { ...props, review, groupedFindings, otherActions, readOnly: phase === 'running' }
  const isSummaryQuiet = phase === 'running' || phase === 'eligible' || view.state === 'blocked' || (view.state === 'idle' && isLatest)
  const summary = phase === 'running' ? 'Building…' : view.state === 'blocked' ? `${blockerCountText(releaseBlockerCount(checks))} remaining` : view.summary

  return <section id="package-panel" className="panel" role="tabpanel" aria-labelledby="checks-stage-package" data-package-state={view.state} data-package-phase={phase}>
    <div id="package-overview" className="panel-header">
      <div className="package-overview-title"><h3>{phaseTitles[phase]}</h3><PhaseTag phase={phase} /></div>
      <PackageAbout key={key} project={project} view={view} />
    </div>
    <p id="package-summary" className={isSummaryQuiet ? 'sr-only' : 'muted'} aria-live="polite">{summary}</p>
    {phase === 'eligible' && <SubmissionFiles view={view} onDownload={onDownload} />}
    {showsBlockers && groups.length > 0 && <ul id="package-blocker-groups" className="record-list" role="list">{groups.map((id, index) => {
      const Card = blockerCards[id]
      return <Card key={id} context={context} jumpVariant={phase === 'locked' && index === 0 ? 'primary' : 'secondary'} />
    })}</ul>}
    {phase === 'recheck' && view.missingSubmission && <div className="record-row" id="package-submission-missing"><span className="badge" data-status="fail">Missing</span><div><span className="mono">{packageArchive(view.release)}</span><p>The checks passed, but the run produced no submission ZIP. Recheck the package. If it repeats, report it.</p></div></div>}
    {asksForRelease && <FirstArticle key={`${key}:${refresh}`} api={api} project={project.name} revision={project.revision} current={isLatest} readOnly={readOnly} onStateChange={onStateChange} onApproved={() => { focusRunButton.current = true; onApproved?.() }} latestExploratory={view.exploratory} />}
    {runLabel && <div className="package-blocker-actions"><button ref={runButton} id="package-run" className="btn package-run" data-variant={offersBuild ? 'primary' : 'secondary'} type="button" aria-disabled={!canRun} aria-describedby={disabledBy || undefined} onClick={run}>{runLabel}</button></div>}
    {guard.reason && <p id="package-disabled-reason" className="muted">{guard.reason}</p>}
    {readOnly && <p id="package-read-only" className="muted">Viewers cannot build packages.</p>}
    {phase !== 'running' && <PassedSummary items={passedChecks(checks)} />}
  </section>
}
