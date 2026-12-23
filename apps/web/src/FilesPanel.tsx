import { useState } from 'react'
import { Package } from './Package.tsx'
import { Icon, jobBadgeTone } from './EditorShell'
import { MetaRow } from './MetaRow'
import { InfoTip } from './InfoTip'
import { defaultSelectedJobId, groupJobFiles, historyFiles, jobTag } from './package'
import type { PackageView } from './package'
import type { Job, Project } from './types'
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

function formatJobStatus(status: string): string {
  return status ? status[0].toUpperCase() + status.slice(1) : status
}

export function FilesPanel({ project, api, firmware, chips, pkg, requestedRevision, busy, canWrite, onRunPackage, onDownload, onSelectRef }: FilesPanelProps) {
  const [explicit, setExplicit] = useState<{ project: string; revision: string; id: string } | null>(null)
  const [query, setQuery] = useState('')
  const explicitId = explicit?.project === project.name && explicit.revision === requestedRevision ? explicit.id : ''
  const explicitJob = explicitId ? project.jobs.find(job => job.id === explicitId) : undefined
  const fallbackId = explicitJob ? '' : defaultSelectedJobId(project.jobs, requestedRevision)
  const selectedJob = explicitJob ?? project.jobs.find(job => job.id === fallbackId)
  const currentJobs = project.jobs.filter(job => job.revision === requestedRevision)
  const olderJobs = project.jobs.filter(job => job.revision !== requestedRevision)
  const files = selectedJob ? historyFiles(selectedJob) : []
  const filtered = files.filter(file => file.toLowerCase().includes(query.trim().toLowerCase()))
  const tag = selectedJob && pkg ? jobTag(selectedJob, pkg) : undefined
  const selectedRevision = selectedJob && selectedJob.revision !== requestedRevision ? selectedJob.revision.slice(0, 12) : ''
  const jobRow = (job: Job, isOlder: boolean) => {
    const jobFiles = historyFiles(job)
    const jobCategory = pkg ? jobTag(job, pkg) : undefined
    return <button type="button" className="list-row job-list-row" key={job.id} data-job-row={job.id} aria-current={job.id === selectedJob?.id ? 'true' : undefined} onClick={event => { setExplicit({ project: project.name, revision: requestedRevision, id: job.id }); const list = event.currentTarget.closest<HTMLElement>('#job-list'); list?.togglePopover?.(false) }}>
      <span className="job-list-heading"><strong>{job.kind}</strong><span className="badge" data-status={jobBadgeTone(job.status)}>{formatJobStatus(job.status)}</span></span>
      <MetaRow items={[...(isOlder ? [<span className="mono">{job.revision.slice(0, 12)}</span>] : []), ...(jobCategory ? [<span className="badge" data-status={jobCategory === 'submission' ? 'info' : 'neutral'} data-variant="tag">{jobCategory}</span>] : []), `${jobFiles.length} ${jobFiles.length === 1 ? 'file' : 'files'}`]} />
    </button>
  }
  return <section id="files-panel" className="page" data-ground="desk" aria-labelledby="files-title"><h2 id="files-title" className="page-title sr-only" tabIndex={-1}>Files</h2><div className="files-layout">
    {pkg && <Package project={project} api={api} firmware={firmware} chips={chips} view={pkg} requestedRevision={requestedRevision} busy={busy} readOnly={!canWrite} onRun={onRunPackage} onDownload={onDownload} onSelectRef={onSelectRef} />}
    <section id="job-history" className="panel job-history-panel">
      <div className="pane-header"><h3>Design files</h3>
        {selectedJob && <><div data-job-list-toggle><button type="button" className="btn" data-variant="secondary" popoverTarget="job-list" aria-label={`Jobs (${project.jobs.length}), ${selectedJob.kind} ${formatJobStatus(selectedJob.status)} selected${selectedRevision ? `, revision ${selectedRevision}` : ''}`}><strong className="job-kind">{selectedJob.kind}</strong><span className="badge" data-status={jobBadgeTone(selectedJob.status)}>{formatJobStatus(selectedJob.status)}</span>{selectedRevision && <span className="mono muted">{selectedRevision}</span>}{tag && <span className="badge" data-status={tag === 'submission' ? 'info' : 'neutral'} data-variant="tag">{tag}</span>}<span className="badge" data-status="neutral" data-variant="count">{project.jobs.length}</span><Icon name="Chevron" /></button></div>
          <InfoTip id="job-about" label="About this job"><dl className="kv"><dt>Job</dt><dd className="mono">{selectedJob.id.slice(0, 12)}</dd><dt>Revision</dt><dd className="mono">{selectedJob.revision.slice(0, 12)}</dd></dl></InfoTip></>}
        {project.jobs.length > 0 && <label className="job-filter-label"><span className="sr-only">Filter files</span><input id="job-files-filter" className="job-files-filter" type="search" placeholder="Filter files…" value={query} onChange={event => setQuery(event.target.value)} /></label>}
      </div>
      {!selectedJob ? <div className="empty-state" data-inline>No jobs yet. Update renders to generate files.</div> : <div id="job-history-body" className="job-history-body">
        <nav id="job-list" aria-label="Jobs" popover="auto" className="popover">
          {currentJobs.length > 0 && <><div className="job-list-label">This revision</div>{currentJobs.map(job => jobRow(job, false))}</>}
          {olderJobs.length > 0 && <details open={olderJobs.some(job => job.id === selectedJob.id) || !currentJobs.length || undefined}><summary>Older revisions ({olderJobs.length})</summary>{olderJobs.map(job => jobRow(job, true))}</details>}
        </nav>
        <div className="history-record job-detail" data-job-id={selectedJob.id} data-job-kind={selectedJob.kind}>
          <div id="job-files">{!files.length ? <p className="muted">{selectedJob.status === 'queued' || selectedJob.status === 'running' ? 'Files appear when the job finishes.' : 'No files available.'}</p> : !filtered.length ? <p className="muted">No files match "{query.trim()}".</p> : groupJobFiles(filtered).map(group => {
            const buttons = <div className="job-file-grid">{group.files.map(file => <button type="button" className="list-row job-file" key={file} data-file-name={file} aria-label={`Download ${file}`} title={file} onClick={() => onDownload(selectedJob.id, file)}><span className="mono job-file-name">{file}</span><Icon name="Download" /></button>)}</div>
            const heading = <><span>{group.label}</span><span className="badge" data-status="neutral" data-variant="count">{group.files.length}</span></>
            return group.defaultFolded ? <details key={group.id} className="job-file-fold" data-file-group={group.id} open={Boolean(query.trim()) || undefined}><summary>{heading}</summary><div className="job-file-fold-body">{buttons}</div></details> : <section key={group.id} className="job-file-group" data-file-group={group.id}><h4 className="job-file-group-title">{heading}</h4>{buttons}</section>
          })}</div>
        </div>
      </div>}
    </section>
  </div></section>
}
