import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { copyLabel, currentRevision, engineeringDecisionCount, groupBlockers, packagePath, packageRunGuard, packageStateBadge, pathStepTone, statusWord, stepDetail } from './package'
import { Icon } from './EditorShell'
import { MetaRow } from './MetaRow'
import { InfoTip, InfoTipButton, InfoTipNote } from './InfoTip'
import type { CopyState, DisplayStep, PackageView, PathStep as PathStepModel } from './package'
import type { GateNativeChecks, Project } from './types'
import type { createApi } from './api'
import { FirmwareExceptions, FirmwarePolicyNote, isLatestRevision, useFirmwareQualification } from './FirmwareExceptions'
import { ChipStatements, chipTipContent } from './ChipStatements'
import { FirstArticle } from './FirstArticle'
import { firmwareRefs } from './chips'
import type { ChipsState } from './chips'
import type { useChips } from './useChips'
import './Package.css'

type PackageProps = {
  project: Project
  api: ReturnType<typeof createApi>
  firmware: ReturnType<typeof useFirmwareQualification>
  chips: ReturnType<typeof useChips>
  view: PackageView
  requestedRevision: string
  busy: boolean
  readOnly?: boolean
  onRun: (release: 'production' | 'first_article') => void | Promise<boolean>
  onDownload: (jobId: string, file: string) => void
  onSelectRef: (ref: string) => void
}

function runLabel(view: PackageView, busy: boolean, release: 'production' | 'first_article') {
  if (busy || view.state === 'running') return 'Running…'
  if (release === 'first_article') return 'Build first-article package'
  return view.evidenceRevision ? 'Run again' : 'Run checks and build package'
}

function FileList({ id, files, jobId, onDownload }: { id: string; files: string[]; jobId: string; onDownload: (jobId: string, file: string) => void }) {
  return <ul id={id} className="package-files job-file-grid" role="list">{files.map((file) => <li key={file}><button type="button" className="list-row job-file" data-file-name={file} aria-label={`Download ${file}`} title={file} onClick={() => onDownload(jobId, file)}><span className="mono job-file-name">{file}</span><Icon name="Download" /></button></li>)}</ul>
}

function stepBadge(status: PackageView['steps'][number]['status']) {
  if (status === 'pass') return 'pass'
  if (status === 'running') return 'info'
  if (status === 'fail') return 'fail'
  if (status === 'skipped' || status === 'queued') return 'neutral'
  return 'warning'
}

function caseNames(cases: string[]): ReactNode {
  return <>{cases.slice(0, 2).map((name, index) => <Fragment key={name}>{index > 0 && ', '}<span className="mono">{name}</span></Fragment>)}{cases.length > 2 && ` and ${cases.length - 2} more`}</>
}

function PackageStep({ step, nativeChecks, decisions }: { step: DisplayStep; nativeChecks?: GateNativeChecks; decisions: number }) {
  const detail = stepDetail(step)
  const seenCauses = new Map<string, number>()
  return <li className="package-step" data-gate-step={step.id}>
    <div className="package-step-heading">
      <span className="package-step-label">{step.label}</span>
      <span className="badge" data-status={stepBadge(step.status)}>{statusWord(step.status)}</span>
    </div>
    {step.id === 'checks' && nativeChecks && <dl className="kv package-gate-checks" data-gate-detail="checks">
      <dt data-gate-part="kicad">KiCad</dt>
      <dd className="package-gate-value">
        <span className="badge" data-status={nativeChecks.state === 'clean' ? 'pass' : 'warning'}>
          {nativeChecks.state === 'clean' ? 'Clean' : nativeChecks.state === 'findings' ? 'Findings' : 'Unknown'}
        </span>
        <span className="package-gate-counts">
          <MetaRow items={[`ERC ${nativeChecks.erc ?? 'unknown'}`, `DRC ${nativeChecks.drc ?? 'unknown'}`, `Parity ${nativeChecks.parity ?? 'unknown'}`]} />
        </span>
      </dd>
      <dt data-gate-part="decisions">Engineering decisions</dt>
      <dd className="package-gate-value">
        <span className="badge" data-status={decisions ? 'warning' : nativeChecks.state === 'unknown' ? 'neutral' : 'pass'}>
          {decisions ? `${decisions} open` : nativeChecks.state === 'unknown' ? 'Not checked' : 'None'}
        </span>
      </dd>
    </dl>}
    {step.status === 'skipped' && !!step.skipped?.length && <ul className="package-step-skipped" data-gate-detail="skipped" role="list">
      {step.skipped.map(group => {
        const occurrence = seenCauses.get(group.cause) ?? 0
        seenCauses.set(group.cause, occurrence + 1)
        return <li className="package-step-skipped-item" key={`${group.cause}#${occurrence}`}>
          <p className="package-step-cause">{group.cause}</p>
          {group.cases.length > 0 && <p className="package-step-cases muted">
            {group.cases.length} release {group.cases.length === 1 ? 'case' : 'cases'} not run: {caseNames(group.cases)}
          </p>}
        </li>
      })}
    </ul>}
    {step.status === 'fail' && step.failedCases && step.failedCases.failed > 0 && <p className="package-step-detail" data-gate-detail="failed">
      {step.failedCases.failed} of {step.failedCases.total} release {step.failedCases.total === 1 ? 'case' : 'cases'} failed an assertion{step.failedCases.cases.length > 0 ? <>: {caseNames(step.failedCases.cases)}</> : '.'}
    </p>}
    {detail && <p className="package-step-detail muted">{detail}</p>}
  </li>
}

function PathStep({ step, number, titleId, tip, forceOpen, children }: { step: PathStepModel; number: number; titleId?: string; tip?: { id: string; label: string; content: ReactNode }; forceOpen?: boolean; children: ReactNode }) {
  const [initialOpen] = useState(step.open)
  const detailsRef = useRef<HTMLDetailsElement>(null)
  const settledOpen = useRef(step.open)
  useEffect(() => {
    // A reload passes through 'todo'; skipping it keeps a step the person closed from re-opening afterwards.
    if (step.state === 'todo') return
    if (step.open && !settledOpen.current && detailsRef.current) detailsRef.current.open = true
    settledOpen.current = step.open
  }, [step.open, step.state])
  useEffect(() => { if (forceOpen && detailsRef.current) detailsRef.current.open = true }, [forceOpen])
  return <li data-path-step={step.id} data-path-state={step.state}>
    <details ref={detailsRef} open={initialOpen || undefined}>
      <summary className="package-path-summary"><span className="package-path-node" aria-hidden="true">{step.state === 'done' ? '✓' : step.state === 'none' ? '–' : number}</span>
        <h4 className="package-path-title" id={titleId} tabIndex={titleId ? -1 : undefined}>{step.label}</h4>
        {tip && <InfoTipButton id={tip.id} label={tip.label} />}
        <span className="badge" data-status={pathStepTone(step.state)}>{step.word}</span>
        {step.count !== undefined && <span className="badge" data-status={pathStepTone(step.state)} data-variant="count">{step.count}</span>}
      </summary>
      <div className="package-path-body">{children}</div>
    </details>
    {tip && <InfoTipNote id={tip.id} label={tip.label}>{tip.content}</InfoTipNote>}
  </li>
}

/** Refs of the open chips, but only from a loaded list; an older answer must not hide rows of a new revision. */
export function openChipRefs(state: ChipsState): string[] | null {
  return state.load === 'ready' && state.answer ? state.answer.open.map(chip => chip.ref) : null
}

/** Who may change chip statements: viewers never, an older revision only through the latest one. */
export function chipsAccess(readOnly: boolean, project: Project, requestedRevision: string): 'write' | 'viewer' | 'older' {
  if (readOnly) return 'viewer'
  return isLatestRevision(project, requestedRevision) ? 'write' : 'older'
}

export function Package({ project, api, firmware, chips, view, requestedRevision, busy, readOnly = false, onRun, onDownload, onSelectRef }: PackageProps) {
  const [copy, setCopy] = useState<CopyState>('idle')
  const key = JSON.stringify([project.name, project.revision])
  const [selection, setSelection] = useState<{ key: string; release: 'production' | 'first_article' }>({ key, release: 'production' })
  if (selection.key !== key) setSelection({ key, release: 'production' })
  const release = selection.key === key ? selection.release : 'production'
  const [approval, setApproval] = useState<{ key: string; approved: boolean }>({ key, approved: false })
  const [refresh, setRefresh] = useState(0)
  const runButton = useRef<HTMLButtonElement>(null)
  const context = useRef({ key, generation: 0, mounted: true })
  if (context.current.key !== key) context.current = { ...context.current, key, generation: context.current.generation + 1 }
  useEffect(() => { context.current.mounted = true; return () => { context.current.mounted = false } }, [])
  const setApproved = useCallback((approved: boolean) => setApproval({ key, approved }), [key])
  const approved = approval.key === key && approval.approved
  const waitingRefs = openChipRefs(chips.state)
  const guard = packageRunGuard(project, requestedRevision, busy, view)
  const stateBadge = packageStateBadge(view.state)
  const path = packagePath(view, firmware, chips.state)
  const chipsTip = chipTipContent(chips.state)
  const refsLinkable = view.state !== 'stale'
  const decisions = engineeringDecisionCount(view.actions ?? [])
  const run = () => {
    if (!guard.enabled || readOnly || (release === 'first_article' && !approved)) return
    const generation = context.current.generation
    const result = onRun(release)
    if (release === 'first_article' && result) void result.then(ok => {
      if (!ok && context.current.mounted && context.current.key === key && context.current.generation === generation) {
        setApproval({ key, approved: false })
        setRefresh(value => value + 1)
      }
    })
  }
  const copyRevision = () => {
    const write = navigator.clipboard?.writeText(project.revision)
    if (!write) { setCopy('failed'); return }
    void write.then(() => setCopy('copied'), () => setCopy('failed'))
  }

  return <section id="package-panel" className="panel" data-package-state={view.state}>
    <div id="package-overview" className="panel-header">
      <div className="package-overview-title"><h3>PCBWay package</h3><span className="badge" data-status={stateBadge.tone} data-variant="tag">{stateBadge.word}</span>{view.state !== 'idle' && view.state !== 'running' && <span>Latest run: {view.release === 'first_article' ? 'First article' : 'Production'}</span>}</div>
      <InfoTip id="package-about" label="About this package">
        <p id="package-idle-note" className="muted">Runs engineering checks, simulation, firmware qualification, PCBWay rules and the review package for this revision. Submission files require all gates to be eligible, including any recorded exceptions.</p>
        <dl id="package-revision" className="kv">
          <dt>Revision</dt><dd><span className="mono">{project.revision}</span> <button type="button" className="btn" data-variant="link" onClick={copyRevision}>{copyLabel(copy)}</button></dd>
          {view.evidenceRevision && view.evidenceRevision !== project.revision && <><dt>Evidence</dt><dd className="mono">{view.evidenceRevision}</dd></>}
        </dl>
      </InfoTip>
      <button ref={runButton} id="package-run" className="btn package-run" data-variant="primary" type="button" aria-disabled={!guard.enabled || readOnly || (release === 'first_article' && !approved)} aria-describedby={[guard.reason && 'package-disabled-reason', readOnly && 'package-read-only', release === 'first_article' && !approved && 'package-approval-required'].filter(Boolean).join(' ') || undefined} onClick={run}>{runLabel(view, busy, release)}</button>
    </div>
    <p id="package-summary" className={view.state === 'idle' && project.revision === currentRevision(project) ? 'sr-only' : 'muted'} aria-live="polite">{view.summary}</p>
    {guard.reason && <p id="package-disabled-reason" className="muted">{guard.reason}</p>}
    {readOnly && <p id="package-read-only" className="muted">Viewers cannot build packages.</p>}
    <div id="package-release" className="segmented" role="group" aria-label="Release">
      <button type="button" aria-pressed={release === 'production'} onClick={() => setSelection({ key, release: 'production' })}>Production</button>
      <button type="button" aria-pressed={release === 'first_article'} onClick={() => { if (release !== 'first_article') setApproval({ key, approved: false }); setSelection({ key, release: 'first_article' }) }}>First article</button>
    </div>
    {release === 'first_article' && !approved && <p id="package-approval-required" className="muted">First-article approval is required before running.</p>}
    <span className="sr-only" aria-live="polite">{copy === 'idle' ? '' : copyLabel(copy)}</span>
    <span id="package-chips-status" className="sr-only" aria-live="polite">{chips.state.announcement}</span>
    <ol id="package-path" role="list">
    <PathStep step={path[0]} number={1} titleId="package-chips-title" tip={chipsTip ? { id: 'package-chips-about', label: 'About chips without firmware', content: chipsTip } : undefined}><ChipStatements state={chips.state} actions={chips.actions} access={chipsAccess(readOnly, project, requestedRevision)} assignedFirmware={firmwareRefs(firmware.qualification)} /></PathStep>
    <PathStep step={path[1]} number={2} tip={firmware.qualification && !firmware.error ? { id: 'package-firmware-about', label: 'About firmware exceptions', content: <FirmwarePolicyNote /> } : undefined}><FirmwareExceptions project={project} api={api} requestedRevision={requestedRevision} state={firmware} waitingRefs={waitingRefs} /></PathStep>
    <PathStep step={path[2]} number={3} forceOpen={release === 'first_article'}>
    {release === 'first_article' && <FirstArticle key={`${key}:${refresh}`} api={api} project={project.name} revision={project.revision} current={isLatestRevision(project, requestedRevision)} readOnly={readOnly} onApproval={setApproved} onApproved={() => runButton.current?.focus()} latestExploratory={view.exploratory} />}
    {release !== 'first_article' && !!view.exploratory?.length && <section id="package-exploratory"><h5 className="package-panel-title">Exploratory simulations</h5><ul role="list">{view.exploratory.map(item => <li key={item}>{item}</li>)}</ul></section>}
    {view.steps.length ? <ol id="package-steps" role="list">
      {view.steps.map(step => <PackageStep key={step.id} step={step} nativeChecks={view.nativeChecks} decisions={decisions} />)}
    </ol> : <p id="package-path-run-empty" className="muted">Blockers from a run are listed here.</p>}
    {!!view.actions?.length && <section id="package-actions"><h5 className="package-panel-title">Actions <span className="badge" data-status="neutral" data-variant="count">{view.actions.length}</span></h5>
      <div id="package-action-list" role="list">{view.actions.map(action => <div className="record-row" role="listitem" key={JSON.stringify([action.evidence_id || action.code, action.responsible, action.step])} data-action-evidence={action.evidence_id || action.code} data-action-responsible={action.responsible || ''} data-action-step={action.step}>
        <span className="badge" data-status="warning">Open</span>
        <div><p>{action.action}</p>{[...new Set((action.details ?? []).map(detail => detail.startsWith(action.action) ? detail.slice(action.action.length).trim() : detail.trim()).filter(Boolean))].map(detail => <p key={detail}>{detail}</p>)}<MetaRow items={[`Responsible: ${action.responsible || 'Not assigned'}`, view.steps.find(step => step.id === action.step)?.label || action.step, <span className="mono">{action.evidence_id || action.code}</span>]} /></div>
        <div>{[...new Set([...(action.refs ?? []), ...(action.ref ? [action.ref] : [])])].map(ref => refsLinkable ? <button key={ref} className="btn mono" data-variant="link" type="button" onClick={() => onSelectRef(ref)} aria-label={`Show ${ref} on PCB`}>{ref} ↗</button> : <span key={ref} className="mono">{ref}</span>)}</div>
      </div>)}</div>
    </section>}
    {!!view.consequences?.length && <section id="package-consequences">{view.consequences.map(item => <p data-consequence={item.code} key={item.code}><span className="badge" data-status="neutral">Expected</span> {item.message}</p>)}</section>}
    {!!view.blockers.length && <section id="package-blockers"><h5 className="package-panel-title">All gate findings, including actions <span className="badge" data-status="neutral" data-variant="count">{view.blockers.length}</span></h5>
      <div id="package-blocker-list" role="list">{groupBlockers(view.blockers).map(({ key, blocker, count }) => <div className="record-row" role="listitem" data-blocker-code={blocker.code} data-blocker-key={key} data-blocker-role={blocker.code === 'submission_withheld' ? 'consequence' : (view.actions ?? []).some(action => (action.evidence_id || action.code) === (blocker.evidence_id || blocker.code) && action.step === blocker.step && (action.responsible || '') === (blocker.responsible || '')) ? 'action' : 'finding'} key={key}>
        <span className="badge" data-status={blocker.code === 'submission_withheld' ? 'neutral' : 'fail'}>{blocker.code === 'submission_withheld' ? 'Expected' : 'Blocked'}</span>
        <div><strong className="mono">{blocker.code}</strong>{count > 1 && <span className="muted">{`× ${count}`}</span>}<p>{blocker.message}</p></div>
        {blocker.ref && (refsLinkable
          ? <button className="btn mono" data-variant="link" onClick={() => onSelectRef(blocker.ref!)} aria-label={`Show ${blocker.ref} on PCB`}>{blocker.ref} ↗</button>
          : <span className="muted">{blocker.ref}</span>)}
      </div>)}</div>
    </section>}
    </PathStep>
    <PathStep step={path[3]} number={4}>
    {view.missingSubmission && <div className="record-row" id="package-submission-missing"><span className="badge" data-status="fail">Missing</span><div><span className="mono">pcbway-submission.zip</span><p>The checks passed, but the run produced no submission ZIP. Run again. If it repeats, report it.</p></div></div>}
    {view.state === 'eligible' && <section id="package-submission"><h5 className="package-panel-title">{view.release === 'first_article' ? 'First article' : 'Submission files'}</h5>
      <p id="package-disclaimer" className="muted">Exports are not a certification. Independent engineering review is still required. No order is placed.</p>
      {view.release === 'first_article' && <p id="package-prototype-warning">Prototype only. Not for production.</p>}
      <FileList id="package-submission-files" files={view.submissionFiles} jobId={view.jobId} onDownload={onDownload} />
    </section>}
    {!!view.excluded?.length && <p id="package-excluded">Excluded from assembly: <span className="mono">{view.excluded.join(', ')}</span></p>}
    {!!view.reviewFiles.length && <section id="package-review"><h5 className="package-panel-title">Review files</h5>
      <p className="muted">Not for ordering.{view.state === 'stale' && view.evidenceRevision && ` Made for ${view.evidenceRevision.slice(0, 12)}.`}</p>
      <FileList id="package-review-files" files={view.reviewFiles} jobId={view.jobId} onDownload={onDownload} />
    </section>}
    {!view.submissionFiles.length && !view.reviewFiles.length && <p id="package-path-files-empty" className="muted">Available after a run.</p>}
    </PathStep>
    </ol>
  </section>
}
