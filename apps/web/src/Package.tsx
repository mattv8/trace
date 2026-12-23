import { useState } from 'react'
import { copyLabel, groupBlockers, packageRunGuard, statusWord } from './package'
import type { CopyState, PackageView } from './package'
import type { Project } from './types'
import type { createApi } from './api'
import { FirmwareExceptions, isLatestRevision, useFirmwareQualification } from './FirmwareExceptions'
import { ChipStatements } from './ChipStatements'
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
  return <ul id={id} className="package-files" role="list">{files.map((file) => <li key={file}><button className="list-row" data-file-name={file} aria-label={`Download ${file}`} onClick={() => onDownload(jobId, file)}><span className="mono">{file}</span><span>Download</span></button></li>)}</ul>
}

function stepBadge(status: PackageView['steps'][number]['status']) {
  if (status === 'pass') return 'pass'
  if (status === 'running') return 'info'
  if (status === 'fail') return 'fail'
  if (status === 'skipped' || status === 'queued') return 'neutral'
  return 'warning'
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
  const refsLinkable = view.state !== 'stale'
  const copyRevision = () => {
    const write = navigator.clipboard?.writeText(project.revision)
    if (!write) { setCopy('failed'); return }
    void write.then(() => setCopy('copied'), () => setCopy('failed'))
  }

  return <section id="package-panel" data-package-state={view.state}>
    <div className="page-header">
      <div><h2 className="page-title">PCBWay package</h2><p id="package-summary" className="page-subtitle" aria-live="polite">{view.summary}</p></div>
      <button id="package-run" className="btn" data-variant="primary" type="button" aria-disabled={!guard.enabled || readOnly} aria-describedby={[guard.reason && 'package-disabled-reason', readOnly && 'package-read-only'].filter(Boolean).join(' ') || undefined} onClick={() => { if (guard.enabled && !readOnly) onRun() }}>{runLabel(view, busy)}</button>
    </div>
    {guard.reason && <p id="package-disabled-reason" className="muted">{guard.reason}</p>}
    {readOnly && <p id="package-read-only" className="muted">Viewers cannot build packages.</p>}
    {view.state === 'idle' && <p id="package-idle-note" className="muted">Runs engineering checks, simulation, firmware qualification, PCBWay rules and the review package for this revision. Submission files require all gates to be eligible, including any recorded exceptions.</p>}
    <dl id="package-revision" className="kv">
      <dt>Revision</dt><dd><span className="mono">{project.revision}</span> <button type="button" className="btn" data-variant="link" onClick={copyRevision}>{copyLabel(copy)}</button></dd>
      {view.evidenceRevision && view.evidenceRevision !== project.revision && <><dt>Evidence</dt><dd className="mono">{view.evidenceRevision}</dd></>}
    </dl>
    <span className="sr-only" aria-live="polite">{copy === 'idle' ? '' : copyLabel(copy)}</span>
    {!!view.steps.length && <ol id="package-steps" role="list">
      {view.steps.map((step) => <li className="record-row package-step" data-gate-step={step.id} key={step.id}>
        <span className="badge" data-status={stepBadge(step.status)}>{statusWord(step.status)}</span>
        <span>{step.label}</span>
        <span className="muted">{step.detail}</span>
      </li>)}
    </ol>}
    <ChipStatements state={chips.state} actions={chips.actions} access={chipsAccess(readOnly, project, requestedRevision)} assignedFirmware={firmwareRefs(firmware.qualification)} />
    <FirmwareExceptions project={project} api={api} requestedRevision={requestedRevision} state={firmware} waitingRefs={waitingRefs} />
    {!!view.blockers.length && <details id="package-blockers" open={view.blockers.length <= 5}><summary className="section-title">Blockers <span className="badge" data-status="neutral">{view.blockers.length}</span></summary>
      <div id="package-blocker-list" role="list">{groupBlockers(view.blockers).map(({ key, blocker, count }) => <div className="record-row" role="listitem" data-blocker-code={blocker.code} data-blocker-key={key} key={key}>
        <span className="badge" data-status="fail">Blocked</span>
        <div><strong className="mono">{blocker.code}</strong>{count > 1 && <span className="muted">{`× ${count}`}</span>}<p>{blocker.message}</p></div>
        {blocker.ref && (refsLinkable
          ? <button className="btn mono" data-variant="link" onClick={() => onSelectRef(blocker.ref!)} aria-label={`Show ${blocker.ref} on PCB`}>{blocker.ref} ↗</button>
          : <span className="muted">{blocker.ref}</span>)}
      </div>)}</div>
    </details>}
    {view.state === 'eligible' && <section id="package-submission"><h2 className="section-title">Submission files</h2>
      <p id="package-disclaimer" className="muted">Exports are not a certification. Independent engineering review is still required. No order is placed.</p>
      <FileList id="package-submission-files" files={view.submissionFiles} jobId={view.jobId} onDownload={onDownload} />
    </section>}
    {!!view.reviewFiles.length && <section id="package-review"><h2 className="section-title">Review files</h2>
      <p className="muted">Review only. Not for ordering.{view.state === 'stale' && view.evidenceRevision && ` Made for ${view.evidenceRevision.slice(0, 12)}.`}</p>
      <FileList id="package-review-files" files={view.reviewFiles} jobId={view.jobId} onDownload={onDownload} />
    </section>}
  </section>
}
