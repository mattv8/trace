import { useState } from 'react'
import { Package } from './Package.tsx'
import { Icon, capitalizeWord, jobBadgeTone } from './EditorShell'
import { currentRevision, filterRevisionGroups, revisionFiles } from './package'
import type { PackageView } from './package'
import type { Project } from './types'
import type { createApi } from './api'
import type { useFirmwareQualification } from './FirmwareExceptions'
import type { useChips } from './useChips'
import './FilesPanel.css'

type FilesPanelProps = {
  project: Project
  api: ReturnType<typeof createApi>
  firmware: ReturnType<typeof useFirmwareQualification>
  chips: ReturnType<typeof useChips>
  pkg: PackageView | null
  requestedRevision: string
  busy: boolean
  canWrite: boolean
  onRunPackage: () => void
  onDownload: (jobId: string, file: string) => void
  onSelectRef: (ref: string) => void
}

export function FilesPanel({ project, api, firmware, chips, pkg, requestedRevision, busy, canWrite, onRunPackage, onDownload, onSelectRef }: FilesPanelProps) {
  const [query, setQuery] = useState('')
  const result = revisionFiles(project.jobs, requestedRevision, pkg)
  const filtered = filterRevisionGroups(result.groups, query)
  return <section id="files-panel" className="page" data-ground="desk" aria-labelledby="files-title"><h2 id="files-title" className="page-title sr-only" tabIndex={-1}>Files</h2><div className="files-layout">
    {pkg && <Package project={project} api={api} firmware={firmware} chips={chips} view={pkg} requestedRevision={requestedRevision} busy={busy} readOnly={!canWrite} onRun={onRunPackage} onDownload={onDownload} onSelectRef={onSelectRef} />}
    <section id="job-history" className="panel job-history-panel">
      <div className="pane-header"><h3>Design files</h3>
        {project.jobs.length > 0 && <label className="job-filter-label"><span className="sr-only">Filter files</span><input id="job-files-filter" className="job-files-filter" type="search" placeholder="Filter files…" value={query} onChange={event => setQuery(event.target.value)} /></label>}
      </div>
      {!project.jobs.length ? <div className="empty-state" data-inline>{requestedRevision === currentRevision(project) ? 'No jobs yet. Update renders to generate files.' : 'No files were generated for this revision.'}</div> : <div id="job-history-body" className="job-history-body">
          <div id="job-files">
            {result.fallback && <p id="job-files-fallback" className="muted">From revision <span className="mono">{result.revision.slice(0, 12)}</span>. {result.pending ? 'Files for this revision appear when the job finishes.' : 'Update renders to generate files for this revision.'}</p>}
            {result.pending && !result.fallback && <p id="job-files-pending" className="muted">Files appear when the job finishes.</p>}
            {result.failedRuns.map(kind => <p key={kind} className="job-files-failed" data-failed-run={kind}><span className="badge" data-status="fail">Failed</span> The latest {capitalizeWord(kind)} run produced no files.</p>)}
            {!result.groups.length && !result.pending ? <p className="muted">No files available.</p> : result.groups.length > 0 && !filtered.length ? <p className="muted">No files match "{query.trim()}".</p> : filtered.map(group => {
            const buttons = <div className="job-file-grid">{group.files.map(file => <button type="button" className="list-row job-file" key={file.name} data-file-name={file.name} data-job-id={file.jobId} aria-label={`Download ${file.name}`} title={file.name} onClick={() => onDownload(file.jobId, file.name)}><span className="mono job-file-name">{file.name}</span><Icon name="Download" /></button>)}</div>
            const heading = <><span>{group.label}</span><span className="badge" data-status="neutral" data-variant="count">{group.files.length}</span>{group.status !== 'ready' && <span className="badge" data-status={jobBadgeTone(group.status)}>{capitalizeWord(group.status)}</span>}{group.tag && <span className="badge" data-status={group.tag === 'submission' ? 'info' : 'neutral'} data-variant="tag">{group.tag}</span>}</>
            return group.defaultFolded ? <details key={group.id} className="job-file-fold" data-file-group={group.id} open={Boolean(query.trim()) || undefined}><summary>{heading}</summary><div className="job-file-fold-body">{buttons}</div></details> : <section key={group.id} className="job-file-group" data-file-group={group.id}><h4 className="job-file-group-title">{heading}</h4>{buttons}</section>
          })}</div>
      </div>}
    </section>
  </div></section>
}
