import { useState } from 'react'
import { copyLabel, groupBlockers, packageRunGuard, statusWord } from './package'
import type { CopyState, PackageView } from './package'
import type { Project } from './types'
import './Package.css'

type PackageProps = {
  project: Project
  view: PackageView
  requestedRevision: string
  busy: boolean
  onRun: () => void
  onDownload: (jobId: string, file: string) => void
  onSelectRef: (ref: string) => void
}

function runLabel(view: PackageView, busy: boolean) {
  if (busy || view.state === 'running') return 'Running…'
  return view.evidenceRevision ? 'Run again' : 'Run checks and build package'
}

function FileList({ id, files, jobId, onDownload }: { id: string; files: string[]; jobId: string; onDownload: (jobId: string, file: string) => void }) {
  return <ul id={id} className="package-files" role="list">{files.map((file) => <li key={file}><button className="file-row" data-file-name={file} onClick={() => onDownload(jobId, file)}><span>{file}</span><span>Download ↓</span></button></li>)}</ul>
}

export function Package({ project, view, requestedRevision, busy, onRun, onDownload, onSelectRef }: PackageProps) {
  const [copy, setCopy] = useState<CopyState>('idle')
  const guard = packageRunGuard(project, requestedRevision, busy, view)
  const refsLinkable = view.state !== 'stale'
  const copyRevision = () => {
    const write = navigator.clipboard?.writeText(project.revision)
    if (!write) { setCopy('failed'); return }
    void write.then(() => setCopy('copied'), () => setCopy('failed'))
  }

  return <section id="package-panel" data-package-state={view.state}>
    <div className="section-heading">
      <div><h1>PCBWay package</h1><p id="package-summary" aria-live="polite">{view.summary}</p></div>
      <button id="package-run" type="button" aria-disabled={!guard.enabled} aria-describedby={guard.reason ? 'package-disabled-reason' : undefined} onClick={() => { if (guard.enabled) onRun() }}>{runLabel(view, busy)}</button>
    </div>
    {guard.reason && <p id="package-disabled-reason" className="muted">{guard.reason}</p>}
    {view.state === 'idle' && <p id="package-idle-note" className="muted">Runs engineering checks, simulation, PCBWay rules and the review package for this revision. Submission files are built only when every step passes.</p>}
    <dl id="package-revision">
      <dt>Revision</dt><dd>{project.revision} <button type="button" className="package-copy" onClick={copyRevision}>{copyLabel(copy)}</button></dd>
      {view.evidenceRevision && view.evidenceRevision !== project.revision && <><dt>Evidence</dt><dd>{view.evidenceRevision}</dd></>}
    </dl>
    <span className="sr-only" aria-live="polite">{copy === 'idle' ? '' : copyLabel(copy)}</span>
    {!!view.steps.length && <ol id="package-steps" role="list">
      {view.steps.map((step) => <li className="package-step" data-gate-step={step.id} key={step.id}>
        <span className={`package-status package-status-${step.status}`}>{statusWord(step.status)}</span>
        <span>{step.label}</span>
        <span className="muted">{step.detail}</span>
      </li>)}
    </ol>}
    {!!view.blockers.length && <details id="package-blockers" open={view.blockers.length <= 5}><summary>Blockers · {view.blockers.length}</summary>
      <div id="package-blocker-list" role="list">{groupBlockers(view.blockers).map(({ key, blocker, count }) => <div className="finding" role="listitem" data-blocker-code={blocker.code} data-blocker-key={key} key={key}>
        <span className="severity error">Blocked</span>
        <div><strong>{blocker.code}</strong>{count > 1 && <span className="muted">{`× ${count}`}</span>}<p>{blocker.message}</p></div>
        {blocker.ref && (refsLinkable
          ? <button onClick={() => onSelectRef(blocker.ref!)} aria-label={`Show ${blocker.ref} on PCB`}>{blocker.ref} ↗</button>
          : <span className="muted">{blocker.ref}</span>)}
      </div>)}</div>
    </details>}
    {view.state === 'eligible' && <section id="package-submission"><h2>Submission files</h2>
      <p id="package-disclaimer" className="muted">Exports are not a certification. Independent engineering review is still required. No order is placed.</p>
      <FileList id="package-submission-files" files={view.submissionFiles} jobId={view.jobId} onDownload={onDownload} />
    </section>}
    {!!view.reviewFiles.length && <section id="package-review"><h2>Review files</h2>
      <p className="muted">Review only. Not for ordering.{view.state === 'stale' && view.evidenceRevision && ` Made for ${view.evidenceRevision.slice(0, 12)}.`}</p>
      <FileList id="package-review-files" files={view.reviewFiles} jobId={view.jobId} onDownload={onDownload} />
    </section>}
  </section>
}
