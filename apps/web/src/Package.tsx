import { Fragment, useState } from 'react'
import type { ReactNode } from 'react'
import { groupFirmwareRows, isLatestRevision, useFirmwareQualification } from './FirmwareExceptions'
import { ReleaseDecisions, type ReleaseDecisionsState } from './ReleaseDecisions'
import { InfoTip } from './InfoTip'
import { MetaRow } from './MetaRow'
import { PACKAGE_DISCLAIMER, blockerCountText, canDisclosePackageBuild, copyLabel, errorFindingCount, firmwareItemMatchesRow, hasLivePreBuildBlockers, hasSimulationGateBlocker, kicadResults, packageActions, packageArchive, packageBlockers, packageRunGuard, packageStatus, packageStatusBadges, passedChecks, releaseBlockerCount, statusWord, stepDetail } from './package'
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
  decisions?: ReleaseDecisionsState
  onRun: (release: Release) => void | Promise<boolean>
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

function stepOf(view: PackageView, id: GateStepId): DisplayStep | undefined {
  return view.steps.find(step => step.id === id)
}

function actionsOf(view: PackageView, id: GateStepId): GateAction[] {
  return packageActions(view).filter(action => action.step === id)
}

function SimulationCard({ context: { view, readOnly, onSelectRef, onOpenLab } }: GroupCardProps) {
  const step = stepOf(view, 'simulation')
  if (!step) return null
  const actions = actionsOf(view, 'simulation')
  const isExplained = !!step.skipped?.length || !!step.failedCases?.failed || !actions.length
  return <BlockerCard id="simulation" title="Circuit simulation" badge={<StepBadge step={step} />} readOnly={readOnly} actions={<>
    {onOpenLab && <button id="package-open-circuit-lab" type="button" className="btn" data-variant="secondary" onClick={() => onOpenLab('circuit')}>Open Lab →</button>}
  </>}>
    {isExplained ? <SimulationDetail step={step} /> : <ActionList actions={actions} onSelectRef={onSelectRef} />}
  </BlockerCard>
}

function PcbwayCard({ context: { view, readOnly, onSelectRef } }: GroupCardProps) {
  const step = stepOf(view, 'pcbway_rules')
  if (!step) return null
  const actions = actionsOf(view, 'pcbway_rules')
  return <BlockerCard id="pcbway" title="PCBWay rules" badge={<StepBadge step={step} />} readOnly={readOnly}>
    {actions.length ? <ActionList actions={actions} onSelectRef={onSelectRef} /> : <StepDetail step={step} />}
  </BlockerCard>
}

function FirmwareCard({ context: { firmware, readOnly, onOpenLab } }: GroupCardProps) {
  const failed = groupFirmwareRows((firmware.qualification?.rows ?? []).filter(row => row.status === 'fail'))
  return <BlockerCard id="firmware" title="Firmware qualification" badge={<span className="badge" data-status="fail">Failed</span>} readOnly={readOnly}
    actions={onOpenLab && <button id="package-open-firmware-lab" type="button" className="btn" data-variant="secondary" onClick={() => onOpenLab('firmware')}>Open Firmware Lab →</button>}>
    {failed.map(({ key, rows }) => <div className="record-row" data-firmware-row={key} key={key}>
      <strong className="mono">{rows[0].ref}</strong>
      <span>{rows[0].scenario}</span>
      <span>{[...new Set(rows.map(row => row.detail))].join('; ')}</span>
    </div>)}
  </BlockerCard>
}

function LastRunCard({ context: { firmware, otherActions, readOnly, onSelectRef } }: GroupCardProps) {
  return <BlockerCard id="run" title="Last package run" badge={<span className="badge" data-status="fail">Blocked</span>} readOnly={readOnly}>
    <ActionList actions={otherActions} onSelectRef={onSelectRef} />
    {firmware.error && <div className="banner" data-tone="error" role="alert"><p>{firmware.error}</p><button type="button" className="btn" data-variant="secondary" onClick={firmware.reload}>Retry</button></div>}
  </BlockerCard>
}

const blockerCards: Partial<Record<BlockerGroupId, (props: GroupCardProps) => ReactNode>> = {
  kicad: KicadCard, simulation: SimulationCard, pcbway: PcbwayCard, firmware: FirmwareCard, run: LastRunCard,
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
      <p id="package-idle-note" className="muted">A build runs the checks, simulation and PCBWay rules for this revision, then makes the files for PCBWay. Firmware runs are optional; recorded failures require a release decision.</p>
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

type PackagePhase = PackageStatus | 'recheck'

function packagePhase({ view, busy, review = null, firmware, groupedFindings = NO_FINDINGS, decisions }: PackageProps): PackagePhase {
  const checks = { review, firmware: firmware.qualification, groupedFindings, decisions: decisions?.data }
  if (decisions?.error) return 'locked'
  if (decisions && (decisions.loading || !decisions.data)) return 'checking'
  const status = packageStatus({ view, isStarting: busy, isLocked: !canDisclosePackageBuild({ view, ...checks }) })
  if (view.decisionStatus) return status
  return status === 'locked' && !hasLivePreBuildBlockers(checks) ? 'recheck' : status
}

const phaseTitles: Record<PackagePhase, string> = {
  running: 'PCBWay package',
  checking: 'PCBWay package',
  eligible: 'PCBWay package',
  locked: 'Resolve remaining blockers to unlock PCBWay package',
  recheck: 'PCBWay package',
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

export function Package(props: PackageProps) {
  const { project, firmware, view, requestedRevision, busy, disabled = false, readOnly = false, review = null, groupedFindings = NO_FINDINGS, decisions, onRun, onDownload } = props
  const key = JSON.stringify([project.name, project.revision])

  const phase = packagePhase(props)
  const checks = { view, review, firmware: firmware.qualification, groupedFindings, decisions: decisions?.data }
  const isLatest = isLatestRevision(project, requestedRevision)
  const offersBuild = phase === 'ready'
  const guard = packageRunGuard(project, requestedRevision, busy, view)
  const decisionsUnavailable = Boolean(view.decisionStatus || (decisions && (decisions.error || decisions.loading || !decisions.data)))
  const canRun = guard.enabled && !disabled && !readOnly && !decisionsUnavailable
  const disabledBy = [guard.reason && 'package-disabled-reason', readOnly && 'package-read-only'].filter(Boolean).join(' ')
  const run = () => {
    if (!canRun) return
    void onRun('production')
  }

  const { groups, otherActions } = packageBlockers(checks)
  const showFirmwareCard = (firmware.qualification?.rows ?? []).some(row => row.status === 'fail'
    && !decisions?.data?.items.some(item => firmwareItemMatchesRow(item, row)))
  const visibleGroups = groups.filter(id => (id !== 'firmware' || showFirmwareCard) && (id !== 'simulation' || hasSimulationGateBlocker(checks)))
  const pendingDecisions = decisions?.data?.items.some(item => !item.decision || item.decision.withdrawn) ?? false
  const onlyDecisions = pendingDecisions && visibleGroups.length === 0 && !view.missingSubmission
  const runLabel = decisionsUnavailable || (phase === 'locked' && onlyDecisions) ? undefined
    : offersBuild ? 'Build PCBWay package' : repeatLabels[phase] ?? (phase === 'locked' && view.state === 'blocked' ? 'Recheck package' : undefined)
  const showsBlockers = phase === 'locked' || phase === 'recheck' || (phase === 'running' && hasLivePreBuildBlockers(checks))
  const context: BlockerContext = { ...props, review, groupedFindings, otherActions, readOnly: phase === 'running' }
  const isSummaryQuiet = phase === 'running' || phase === 'eligible' || view.state === 'blocked' || (view.state === 'idle' && isLatest)
  const blockerCount = releaseBlockerCount(checks)
  const summary = phase === 'running' ? 'Building…' : view.state === 'blocked' ? blockerCount ? `${blockerCountText(blockerCount)} remaining` : 'Recheck the package for the current policy.' : view.summary

  return <section id="package-panel" className="panel" role="tabpanel" aria-labelledby="checks-stage-package" data-package-state={view.state} data-package-phase={phase}>
    <div id="package-overview" className="panel-header">
      <div className="package-overview-title"><h3>{phaseTitles[phase]}</h3><PhaseTag phase={phase} /></div>
      <PackageAbout key={key} project={project} view={view} />
    </div>
    <p id="package-summary" className={isSummaryQuiet ? 'sr-only' : 'muted'} aria-live="polite">{summary}</p>
    {phase === 'eligible' && <SubmissionFiles view={view} onDownload={onDownload} />}
    {showsBlockers && visibleGroups.length > 0 && <ul id="package-blocker-groups" className="record-list" role="list">{visibleGroups.map((id, index) => {
      const Card = blockerCards[id]
      return Card ? <Card key={id} context={context} jumpVariant={phase === 'locked' && index === 0 ? 'primary' : 'secondary'} /> : null
    })}</ul>}
    {phase === 'recheck' && view.missingSubmission && <div className="record-row" id="package-submission-missing"><span className="badge" data-status="fail">Missing</span><div><span className="mono">{packageArchive(view.release)}</span><p>The checks passed, but the run produced no submission ZIP. Recheck the package. If it repeats, report it.</p></div></div>}
    {decisions && <ReleaseDecisions state={decisions} readOnly={readOnly || !isLatest} onChanged={decisions.reload} primary={onlyDecisions && !readOnly} packageSnapshot={phase === 'eligible' ? view.gateDecisions : undefined} />}
    {runLabel && <div className="package-blocker-actions"><button id="package-run" className="btn package-run" data-variant={offersBuild || (phase === 'recheck' && !visibleGroups.length) ? 'primary' : 'secondary'} type="button" aria-disabled={!canRun} aria-describedby={disabledBy || undefined} onClick={run}>{runLabel}</button></div>}
    {guard.reason && <p id="package-disabled-reason" className="muted">{guard.reason}</p>}
    {readOnly && <p id="package-read-only" className="muted">Viewers cannot build packages.</p>}
    {phase !== 'running' && <PassedSummary items={passedChecks(checks)} />}
  </section>
}
