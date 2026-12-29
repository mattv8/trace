import { useRef, useState, type CSSProperties } from 'react'
import { ResizeHandle } from './ResizeHandle'
import { packagePanelBounds, packagePanelStackBounds } from './panelSizes'
import { useResizablePane } from './useResizablePane'
import { Package } from './Package.tsx'
import { Icon, capitalizeWord } from './EditorShell'
import { currentRevision, filterRevisionGroups, revisionFiles } from './package'
import type { PackageView } from './package'
import type { Project } from './types'
import type { createApi } from './api'
import type { useFirmwareQualification } from './FirmwareCoverage'
import type { useChips } from './useChips'
import './FilesPanel.css'

export function canSignPackage(hasAccounts: boolean, role: string | undefined): boolean {
  return !hasAccounts || role === 'owner'
}

type FilesPanelProps = {
  project: Project
  api: ReturnType<typeof createApi>
  firmware: ReturnType<typeof useFirmwareQualification>
  chips: ReturnType<typeof useChips>
  pkg: PackageView | null
  requestedRevision: string
  busy: boolean
  canWrite: boolean
  canSign: boolean
  ownerName?: string
  onSign: (jobId: string, note: string) => Promise<void>
  onRunPackage: () => void
  onDownload: (jobId: string, file: string) => void
  onSelectRef: (ref: string) => void
}

export function FilesPanel({ project, api, firmware, chips, pkg, requestedRevision, busy, canWrite, canSign, ownerName, onSign, onRunPackage, onDownload, onSelectRef }: FilesPanelProps) {
  const [query, setQuery] = useState('')
  const panelRef = useRef<HTMLElement>(null)
  const filesSplit = useResizablePane({ id: 'package-panel-resize', unit: 'percent', enabled: Boolean(pkg), containerRef: panelRef, measureBounds: () => packagePanelBounds({ containerWidth: panelRef.current?.clientWidth ?? 0 }) })
  const stackSplit = useResizablePane({ id: 'package-panel-stack-resize', unit: 'pixels', enabled: Boolean(pkg), containerRef: panelRef, measureCurrent: () => panelRef.current?.querySelector('#package-panel')?.getBoundingClientRect().height ?? 0, measureBounds: () => packagePanelStackBounds({ containerWidth: panelRef.current?.clientWidth ?? 0, panelHeight: panelRef.current?.clientHeight ?? 0, viewportWidth: window.innerWidth }) })
  const splitStyle = filesSplit.hasCustomSize || stackSplit.hasCustomSize ? {
    ...(filesSplit.hasCustomSize && { '--files-split': `${filesSplit.value}` }),
    ...(stackSplit.hasCustomSize && { '--files-stack-height': `${stackSplit.value}px` }),
  } as CSSProperties : undefined
  const result = revisionFiles(project.jobs, requestedRevision, pkg)
  const filtered = filterRevisionGroups(result.groups, query)
  return <section id="files-panel" ref={panelRef} className="page" data-ground="desk" aria-labelledby="files-title"><h2 id="files-title" className="page-title sr-only" tabIndex={-1}>Files</h2><div className="files-layout" data-files-layout data-resizable={pkg && filesSplit.active ? 'true' : undefined} data-stack-resizable={pkg && stackSplit.active ? 'true' : undefined} data-stack-resized={pkg && stackSplit.hasCustomSize ? 'true' : undefined} style={splitStyle}>
    {pkg && <Package project={project} api={api} firmware={firmware} chips={chips} view={pkg} requestedRevision={requestedRevision} busy={busy} readOnly={!canWrite} canSign={canSign} ownerName={ownerName} onSign={onSign} onRun={onRunPackage} onDownload={onDownload} onSelectRef={onSelectRef} />}
    {pkg && filesSplit.active && <ResizeHandle id="package-panel-resize" controls="package-panel" direction="horizontal" ariaLabel="Resize package path and design files" value={filesSplit.value} defaultValue={filesSplit.defaultValue} min={filesSplit.min} max={filesSplit.max} valueUnit="percent" onResize={filesSplit.onResize} onResizeTo={filesSplit.onResizeTo} onResizeEnd={filesSplit.onResizeEnd} onResizeCancel={filesSplit.onResizeCancel} onResizeReset={filesSplit.onResizeReset} stickyGrip />}
    {pkg && stackSplit.active && <ResizeHandle id="package-panel-stack-resize" controls="package-panel" direction="vertical" ariaLabel="Resize package path and design files" value={stackSplit.value} defaultValue={stackSplit.defaultValue} min={stackSplit.min} max={stackSplit.max} valueUnit="pixels" onResize={stackSplit.onResize} onResizeTo={stackSplit.onResizeTo} onResizeEnd={stackSplit.onResizeEnd} onResizeCancel={stackSplit.onResizeCancel} onResizeReset={stackSplit.onResizeReset} />}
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
            const heading = <><span>{group.label}</span><span className="badge" data-status="neutral" data-variant="count">{group.files.length}</span>{group.badge && <span className="badge" data-status={group.badge.tone}>{group.badge.word}</span>}{group.tag && <span className="badge" data-status={group.tag === 'submission' ? 'info' : 'neutral'} data-variant="tag">{group.tag}</span>}</>
            return group.defaultFolded ? <details key={group.id} className="job-file-fold" data-file-group={group.id} open={Boolean(query.trim()) || undefined}><summary>{heading}</summary><div className="job-file-fold-body">{buttons}</div></details> : <section key={group.id} className="job-file-group" data-file-group={group.id}><h4 className="job-file-group-title">{heading}</h4>{buttons}</section>
          })}</div>
      </div>}
    </section>
  </div></section>
}
