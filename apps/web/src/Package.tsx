import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { copyLabel, currentRevision, groupBlockers, packagePath, packageRunGuard, packageStateBadge, pathStepTone, statusWord } from './package'
import { Icon } from './EditorShell'
import { InfoTip, InfoTipButton, InfoTipNote } from './InfoTip'
import type { CopyState, PackageView, PathStep as PathStepModel } from './package'
import type { Project } from './types'
import type { createApi } from './api'
import { FirmwareExceptions, FirmwarePolicyNote, isLatestRevision, useFirmwareQualification } from './FirmwareExceptions'
import { ChipStatements, chipTipContent } from './ChipStatements'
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
  onRun: () => void
  onDownload: (jobId: string, file: string) => void
  onSelectRef: (ref: string) => void
}

function runLabel(view: PackageView, busy: boolean) {
  if (busy || view.state === 'running') return 'Running…'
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

function PathStep({ step, number, titleId, tip, children }: { step: PathStepModel; number: number; titleId?: string; tip?: { id: string; label: string; content: ReactNode }; children: ReactNode }) {
  const [initialOpen] = useState(step.open)
  const detailsRef = useRef<HTMLDetailsElement>(null)
  const settledOpen = useRef(step.open)
  useEffect(() => {
    // A reload passes through 'todo'; skipping it keeps a step the person closed from re-opening afterwards.
    if (step.state === 'todo') return
    if (step.open && !settledOpen.current && detailsRef.current) detailsRef.current.open = true
    settledOpen.current = step.open
  }, [step.open, step.state])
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
  const waitingRefs = openChipRefs(chips.state)
  const guard = packageRunGuard(project, requestedRevision, busy, view)
  const stateBadge = packageStateBadge(view.state)
  const path = packagePath(view, firmware, chips.state)
  const chipsTip = chipTipContent(chips.state)
  const refsLinkable = view.state !== 'stale'
  const copyRevision = () => {
    const write = navigator.clipboard?.writeText(project.revision)
    if (!write) { setCopy('failed'); return }
    void write.then(() => setCopy('copied'), () => setCopy('failed'))
  }

  return <section id="package-panel" className="panel" data-package-state={view.state}>
    <div id="package-overview" className="panel-header">
      <div className="package-overview-title"><h3>PCBWay package</h3><span className="badge" data-status={stateBadge.tone} data-variant="tag">{stateBadge.word}</span></div>
      <InfoTip id="package-about" label="About this package">
        <p id="package-idle-note" className="muted">Runs engineering checks, simulation, firmware qualification, PCBWay rules and the review package for this revision. Submission files require all gates to be eligible, including any recorded exceptions.</p>
        <dl id="package-revision" className="kv">
          <dt>Revision</dt><dd><span className="mono">{project.revision}</span> <button type="button" className="btn" data-variant="link" onClick={copyRevision}>{copyLabel(copy)}</button></dd>
          {view.evidenceRevision && view.evidenceRevision !== project.revision && <><dt>Evidence</dt><dd className="mono">{view.evidenceRevision}</dd></>}
        </dl>
      </InfoTip>
      <button id="package-run" className="btn package-run" data-variant="primary" type="button" aria-disabled={!guard.enabled || readOnly} aria-describedby={[guard.reason && 'package-disabled-reason', readOnly && 'package-read-only'].filter(Boolean).join(' ') || undefined} onClick={() => { if (guard.enabled && !readOnly) onRun() }}>{runLabel(view, busy)}</button>
    </div>
    <p id="package-summary" className={view.state === 'idle' && project.revision === currentRevision(project) ? 'sr-only' : 'muted'} aria-live="polite">{view.summary}</p>
    {guard.reason && <p id="package-disabled-reason" className="muted">{guard.reason}</p>}
    {readOnly && <p id="package-read-only" className="muted">Viewers cannot build packages.</p>}
    <span className="sr-only" aria-live="polite">{copy === 'idle' ? '' : copyLabel(copy)}</span>
    <span id="package-chips-status" className="sr-only" aria-live="polite">{chips.state.announcement}</span>
    <ol id="package-path" role="list">
    <PathStep step={path[0]} number={1} titleId="package-chips-title" tip={chipsTip ? { id: 'package-chips-about', label: 'About chips without firmware', content: chipsTip } : undefined}><ChipStatements state={chips.state} actions={chips.actions} access={chipsAccess(readOnly, project, requestedRevision)} assignedFirmware={firmwareRefs(firmware.qualification)} /></PathStep>
    <PathStep step={path[1]} number={2} tip={firmware.qualification && !firmware.error ? { id: 'package-firmware-about', label: 'About firmware exceptions', content: <FirmwarePolicyNote /> } : undefined}><FirmwareExceptions project={project} api={api} requestedRevision={requestedRevision} state={firmware} waitingRefs={waitingRefs} /></PathStep>
    <PathStep step={path[2]} number={3}>
    {view.steps.length ? <ol id="package-steps" role="list">
      {view.steps.map((step) => <li className="package-step" data-gate-step={step.id} key={step.id}>
        <div className="package-step-heading"><span>{step.label}</span><span className="badge" data-status={stepBadge(step.status)}>{statusWord(step.status)}</span></div>
        {step.detail && <span className="muted">{step.detail}</span>}
      </li>)}
    </ol> : <p id="package-path-run-empty" className="muted">Blockers from a run are listed here.</p>}
    {!!view.blockers.length && <section id="package-blockers"><h5 className="package-panel-title">Blockers</h5>
      <div id="package-blocker-list" role="list">{groupBlockers(view.blockers).map(({ key, blocker, count }) => <div className="record-row" role="listitem" data-blocker-code={blocker.code} data-blocker-key={key} key={key}>
        <span className="badge" data-status="fail">Blocked</span>
        <div><strong className="mono">{blocker.code}</strong>{count > 1 && <span className="muted">{`× ${count}`}</span>}<p>{blocker.message}</p></div>
        {blocker.ref && (refsLinkable
          ? <button className="btn mono" data-variant="link" onClick={() => onSelectRef(blocker.ref!)} aria-label={`Show ${blocker.ref} on PCB`}>{blocker.ref} ↗</button>
          : <span className="muted">{blocker.ref}</span>)}
      </div>)}</div>
    </section>}
    </PathStep>
    <PathStep step={path[3]} number={4}>
    {view.state === 'eligible' && <section id="package-submission"><h5 className="package-panel-title">Submission files</h5>
      <p id="package-disclaimer" className="muted">Exports are not a certification. Independent engineering review is still required. No order is placed.</p>
      <FileList id="package-submission-files" files={view.submissionFiles} jobId={view.jobId} onDownload={onDownload} />
    </section>}
    {!!view.reviewFiles.length && <section id="package-review"><h5 className="package-panel-title">Review files</h5>
      <p className="muted">Review only. Not for ordering.{view.state === 'stale' && view.evidenceRevision && ` Made for ${view.evidenceRevision.slice(0, 12)}.`}</p>
      <FileList id="package-review-files" files={view.reviewFiles} jobId={view.jobId} onDownload={onDownload} />
    </section>}
    {!view.submissionFiles.length && !view.reviewFiles.length && <p id="package-path-files-empty" className="muted">Available after a run.</p>}
    </PathStep>
    </ol>
  </section>
}
