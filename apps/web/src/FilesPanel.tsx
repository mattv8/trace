import { useState } from 'react'
import { Icon, capitalizeWord } from './EditorShell'
import { PACKAGE_DISCLAIMER, blockerCountText, currentRevision, filterRevisionGroups, packageStatus, packageStatusBadges, revisionFiles } from './package'
import { terminationReason } from './engineeringReview'
import type { PackageView } from './package'
import type { Project, Release } from './types'
import './FilesPanel.css'

type PackageCardProps = {
  project: Project
  pkg: PackageView
  requestedRevision: string
  /** A package build is being started. */
  busy: boolean
  /** The build cannot start yet, for a reason that passes by itself. */
  disabled?: boolean
  canWrite: boolean
  canBuildPackage?: boolean
  /** Shown beside Locked; it does not decide whether the package is locked. */
  openBlockerCount?: number
  requiresFirstArticle?: boolean
  firstArticleApproved?: boolean
  onOpenChecks?: (stage?: 'kicad' | 'review' | 'package') => void
  onRunPackage?: (release: Release) => void | Promise<boolean>
  onDownload: (jobId: string, file: string) => void
}

type FilesPanelProps = Omit<PackageCardProps, 'pkg'> & { pkg: PackageView | null }

function PackageDownloads({ pkg, onDownload }: Pick<PackageCardProps, 'pkg' | 'onDownload'>) {
  return <>
    <div id="files-package-downloads" className="files-package-actions">{pkg.submissionFiles.map((file, index) => <button key={file} className="btn" data-variant={index === 0 ? 'primary' : 'secondary'} type="button" data-package-file={file} onClick={() => onDownload(pkg.jobId, file)}>Download {file}</button>)}</div>
    <p id="files-package-disclaimer" className="muted">{PACKAGE_DISCLAIMER}{pkg.release === 'first_article' && ' Prototype only — not for production.'}</p>
  </>
}

function PackageBuild({ project, requestedRevision, disabled, canWrite, requiresFirstArticle, onRunPackage }: PackageCardProps) {
  const disabledReason = !canWrite ? 'Viewers cannot build packages.'
    : requestedRevision !== currentRevision(project) ? 'Viewing an older revision. Switch to the current revision to build its package.' : undefined
  return <>
    <div className="files-package-actions"><button id="files-build-package" className="btn" data-variant="primary" type="button" disabled={disabled || Boolean(disabledReason)} aria-describedby={disabledReason && 'files-build-disabled-reason'} onClick={() => void onRunPackage?.(requiresFirstArticle ? 'first_article' : 'production')}>Build PCBWay package</button></div>
    {disabledReason && <p id="files-build-disabled-reason" className="muted">{disabledReason}</p>}
  </>
}

function PackageCard(props: PackageCardProps) {
  const { pkg, busy, canBuildPackage = true, openBlockerCount = 0, requiresFirstArticle = false, firstArticleApproved = false } = props
  const state = packageStatus({ view: pkg, isStarting: busy, isLocked: !canBuildPackage, awaitsApproval: requiresFirstArticle && !firstArticleApproved })
  const { tone, word } = packageStatusBadges[state]
  return <section id="files-package-card" className="panel" aria-labelledby="files-package-title" data-package-card-state={state}>
    <div className="panel-header"><div className="files-package-heading">
      <h3 id="files-package-title">PCBWay package</h3>
      <span className="badge" data-status={tone} data-variant="tag">{word}</span>
      {state === 'locked' && openBlockerCount > 0 && <span id="files-package-open-count" className="muted">{blockerCountText(openBlockerCount)}</span>}
    </div></div>
    {state === 'eligible' && <PackageDownloads pkg={pkg} onDownload={props.onDownload} />}
    {(state === 'locked' || state === 'sign-off') && <div className="files-package-actions"><button id="files-open-checks" className="btn" data-variant="primary" type="button" onClick={() => props.onOpenChecks?.('package')}>{state === 'locked' ? 'Resolve in Checks' : 'Review in Checks'}</button></div>}
    {state === 'ready' && <PackageBuild {...props} />}
  </section>
}

export function FilesPanel({ pkg, ...packageProps }: FilesPanelProps) {
  const { project, requestedRevision, onDownload } = packageProps
  const [query, setQuery] = useState('')
  const result = revisionFiles(project.jobs, requestedRevision)
  const filtered = filterRevisionGroups(result.groups, query)
  const signOffs = project.jobs.flatMap(job => {
    const signOff = job.gate?.sign_off
    if (job.kind !== 'manufacturing' || job.revision !== requestedRevision || !signOff ||
        (signOff.name !== null && (typeof signOff.name !== 'string' || !signOff.name.trim())) || typeof signOff.note !== 'string' ||
        typeof signOff.at !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|\+00:00)$/.test(signOff.at) ||
        !Number.isFinite(Date.parse(signOff.at))) return []
    return [{ id: job.id, ...signOff }]
  })
  return <section id="files-panel" className="page" data-ground="desk" aria-labelledby="files-title"><h2 id="files-title" className="page-title sr-only" tabIndex={-1}>Files</h2><div className="files-layout" data-files-layout>
    {pkg && <PackageCard {...packageProps} pkg={pkg} />}
    <section id="job-history" className="panel job-history-panel">
      <div className="pane-header"><h3>Design files</h3>
        {project.jobs.length > 0 && <label className="job-filter-label"><span className="sr-only">Filter files</span><input id="job-files-filter" className="job-files-filter" type="search" placeholder="Filter files…" value={query} onChange={event => setQuery(event.target.value)} /></label>}
      </div>
      {!project.jobs.length ? <div className="empty-state" data-inline>{requestedRevision === currentRevision(project) ? 'No jobs yet. Update renders to generate files.' : 'No files were generated for this revision.'}</div> : <div id="job-history-body" className="job-history-body">
          <div id="job-files">
            {result.fallback && <p id="job-files-fallback" className="muted">From revision <span className="mono">{result.revision.slice(0, 12)}</span>. {result.pending ? 'Files for this revision appear when the job finishes.' : 'Update renders to generate files for this revision.'}</p>}
            {result.pending && !result.fallback && <p id="job-files-pending" className="muted">Files appear when the job finishes.</p>}
            {result.failedRuns.map(kind => {
              const termination = project.jobs.find(job => job.kind === kind && job.revision === requestedRevision)?.termination
              return <p key={kind} className="job-files-failed" data-failed-run={kind}><span className="badge" data-status="fail">Failed</span> {termination ? `The latest ${capitalizeWord(kind)} run stopped: ${terminationReason(termination)}.${termination.transient === true && termination.kind !== 'timeout' && termination.kind !== 'exit' ? ' Run it again.' : ''}` : `The latest ${capitalizeWord(kind)} run produced no files.`}</p>
            })}
            {!result.groups.length && !result.pending ? <p className="muted">No files available.</p> : result.groups.length > 0 && !filtered.length ? <p className="muted">No files match "{query.trim()}".</p> : filtered.map(group => {
            const buttons = <div className="job-file-grid">{group.files.map(file => <button type="button" className="list-row job-file" key={file.name} data-file-name={file.name} data-job-id={file.jobId} aria-label={`Download ${file.name}`} title={file.name} onClick={() => onDownload(file.jobId, file.name)}><span className="mono job-file-name">{file.name}</span><Icon name="Download" /></button>)}</div>
            const heading = <><span>{group.label}</span><span className="badge" data-status="neutral" data-variant="count">{group.files.length}</span>{group.status === 'failed' && <span className="badge" data-status="fail">Failed</span>}</>
            return group.defaultFolded ? <details key={group.id} className="job-file-fold" data-file-group={group.id} open={Boolean(query.trim()) || undefined}><summary>{heading}</summary><div className="job-file-fold-body">{buttons}</div></details> : <section key={group.id} className="job-file-group" data-file-group={group.id}><h4 className="job-file-group-title">{heading}</h4>{buttons}</section>
          })}</div>
          {signOffs.length > 0 && <section id="earlier-owner-sign-offs" aria-labelledby="earlier-owner-sign-offs-title">
            <h4 id="earlier-owner-sign-offs-title">Earlier owner sign-offs</h4>
            <p>Historical record only. Does not authorize submission.</p>
            {signOffs.map(signOff => <dl className="kv" key={signOff.id} data-sign-off-job-id={signOff.id}>
              <dt>Signed by</dt><dd>{signOff.name ?? 'Name not recorded'}</dd>
              <dt>Date and time</dt><dd><time dateTime={signOff.at}>{new Date(signOff.at).toLocaleString()}</time></dd>
              <dt>Note</dt><dd className="job-sign-off-note">{signOff.note || 'No note recorded'}</dd>
            </dl>)}
          </section>}
      </div>}
    </section>
  </div></section>
}
