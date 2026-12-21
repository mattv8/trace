import { useCallback, useEffect, useMemo, useState } from 'react'
import { createRoot } from 'react-dom/client'
import Viewer from './Viewer'
import { Lab } from './Lab.tsx'
import { ApiError, createApi, currentFindings, groupFindings, matchesComponent, projectFromHash, viewerProject } from './api'
import type { Finding, Project, ProjectSummary } from './types'
import './style.css'

const tabs = ['Schematic', 'PCB', '3D', 'Checks', 'Lab', 'Files'] as const
const REFRESH_INTERVAL_MS = 5000

function App() {
  const [token, setToken] = useState('')
  const [tokenDraft, setTokenDraft] = useState('')
  const [authRequired, setAuthRequired] = useState(false)
  const [projects, setProjects] = useState<ProjectSummary[]>([])
  const [name, setName] = useState(() => projectFromHash(window.location.hash))
  const [revision, setRevision] = useState('')
  const [project, setProject] = useState<Project | null>(null)
  const [comparisonRevision, setComparisonRevision] = useState('')
  const [comparison, setComparison] = useState<Project | null>(null)
  const [tab, setTab] = useState<string>('Schematic')
  const [labVisited, setLabVisited] = useState(false)
  const [selected, setSelected] = useState('')
  const [search, setSearch] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const api = useMemo(() => createApi(token), [token])
  const handleError = useCallback((err: unknown) => {
    if (err instanceof ApiError && err.status === 401) setAuthRequired(true)
    setError(err instanceof Error ? err.message : 'Request failed')
  }, [])

  useEffect(() => {
    let active = true
    setLoading(true); setError('')
    api.projects().then((items) => {
      if (!active) return
      setProjects(items)
      setName((current) => items.some((item) => item.name === current) ? current : items[0]?.name ?? '')
      setAuthRequired(false)
    }).catch((err) => { if (active) handleError(err) }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [api, handleError, refresh])

  useEffect(() => {
    if (!name) { setProject(null); return }
    let active = true
    let inFlight = false
    setLoading(true); setError('')
    const update = async (initial = false) => {
      if (inFlight) return
      inFlight = true
      try {
        const data = await api.project(name, revision || undefined)
        if (active) setProject(data)
      } catch (err) {
        if (active) { if (initial) setProject(null); handleError(err) }
      } finally {
        inFlight = false
        if (active && initial) setLoading(false)
      }
    }
    void update(true)
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') void update() }, REFRESH_INTERVAL_MS)
    const onVisibility = () => { if (document.visibilityState === 'visible') void update() }
    document.addEventListener('visibilitychange', onVisibility)
    return () => { active = false; window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisibility) }
  }, [api, name, revision, refresh, handleError])

  useEffect(() => {
    const onHashChange = () => {
      const next = projectFromHash(window.location.hash) || projects[0]?.name
      if (next && next !== name) {
        setName(next); setRevision(''); setComparisonRevision(''); setSelected(''); setProject(null)
      }
    }
    window.addEventListener('hashchange', onHashChange)
    return () => window.removeEventListener('hashchange', onHashChange)
  }, [name, projects])

  useEffect(() => {
    setComparison(null)
    if (!name || !comparisonRevision) return
    let active = true
    api.project(name, comparisonRevision).then((data) => { if (active) setComparison(data) }).catch((err) => { if (active) handleError(err) })
    return () => { active = false }
  }, [api, name, comparisonRevision, handleError, refresh])

  const load = useCallback((jobId: string, file: string) => api.file(name, jobId, file), [api, name])
  const components = project?.design.components ?? []
  const filtered = components.filter((part) => matchesComponent(part, search))
  const part = components.find((item) => item.ref === selected)
  const findings = currentFindings(project)
  const groupedFindings = groupFindings(findings)
  const worst = groupedFindings[0]?.finding.severity
  const preview = project && viewerProject(project).jobs.find(job => job.revision === project.revision && job.kind === 'preview' && job.files.length > 0)
  const latestPreview = project?.jobs.find(job => job.revision === project.revision && job.kind === 'preview' && job.status !== 'queued' && job.status !== 'running')
  const latest = project?.jobs[0]
  const stale = latest && latest.revision !== project?.revision
  const refreshData = () => setRefresh((value) => value + 1)
  async function startJob(kind: string) {
    if (!project) return
    setBusy(true); setError('')
    try { await api.startJob(project.name, project.revision, kind); refreshData() } catch (err) { handleError(err) } finally { setBusy(false) }
  }
  async function download(jobId: string, file: string) {
    try {
      const blob = await load(jobId, file)
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a'); link.href = url; link.download = file; link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (err) { handleError(err) }
  }
  function chooseProject(value: string) {
    if (value === name) return
    window.location.hash = `/projects/${encodeURIComponent(value)}`
    setName(value); setRevision(''); setComparisonRevision(''); setSelected(''); setProject(null); setLabVisited(false)
  }
  function chooseRevision(value: string) { setRevision(value); if (tab !== 'Lab') setProject(null) }
  const compareParts = comparison?.design.components ?? []
  const added = components.filter((item) => !compareParts.some((other) => other.ref === item.ref))
  const removed = compareParts.filter((item) => !components.some((other) => other.ref === item.ref))
  const changed = components.filter((item) => { const other = compareParts.find((p) => p.ref === item.ref); return other && JSON.stringify(item) !== JSON.stringify(other) })

  return <div id="trace-app">
    <header id="topbar"><div className="brand"><span className="mark">⌁</span><strong>Trace</strong></div><span className="separator" />
      <label className="compact-label"><span className="sr-only">Project</span><select value={name} onChange={(e) => chooseProject(e.target.value)}>{!projects.length && <option value="">No projects</option>}{projects.map((item) => <option key={item.name} value={item.name}>{item.name}</option>)}</select></label>
      {project && <label className="revision-label">Revision <select value={revision || project.revision} onChange={(e) => chooseRevision(e.target.value)}>{project.history.map((item) => <option key={item} value={item}>{item.slice(0, 12)}</option>)}</select></label>}
      <div className="top-actions"><button onClick={refreshData} disabled={loading}>↻ <span>Refresh</span></button><button className="primary" disabled={!project || busy || (!!revision && revision !== project.revision)} onClick={() => void startJob('preview')}>{busy ? 'Starting…' : 'Run preview'}</button></div>
    </header>
    <nav id="view-tabs" aria-label="Project views">{tabs.map((item) => <button key={item} className={tab === item ? 'active' : ''} aria-current={tab === item ? 'page' : undefined} onClick={() => { setTab(item); if (item === 'Lab') setLabVisited(true) }}>{item}{item === 'Checks' && worst && <span className={`count severity ${worst}`} aria-label={`${findings.length} findings, worst severity ${worst}`}>{worst} · {findings.length}</span>}</button>)}</nav>
    {error && <div id="error-banner" role="alert"><span>{error}</span><button onClick={() => setError('')}>Dismiss</button></div>}
    {authRequired && <form id="auth-form" onSubmit={(event) => { event.preventDefault(); setToken(tokenDraft); setAuthRequired(false); setRefresh((n) => n + 1) }}><label>Bearer token <input type="password" value={tokenDraft} onChange={(e) => setTokenDraft(e.target.value)} autoComplete="off" /></label><button type="submit">Connect</button></form>}
    <main id="workspace">
      <section id="main-view" aria-label={`${tab} view`}>
        {loading && !project ? <div className="empty">Loading project…</div> : !project ? <div className="empty">{projects.length ? 'Select a project to begin.' : 'No projects available.'}</div> : <>
          <div id="view-toolbar"><div><strong>{tab}</strong><span className="muted"> / {project.name}</span></div><div className="toolbar-actions"><label>Compare <select value={comparisonRevision} onChange={(e) => setComparisonRevision(e.target.value)}><option value="">None</option>{project.history.filter((item) => item !== project.revision).map((item) => <option key={item} value={item}>{item.slice(0, 12)}</option>)}</select></label></div></div>
          {stale && <div className="notice">Latest job is from another revision. Run a preview to update artifacts.</div>}
          {(preview?.status === 'partial' || preview?.status === 'failed' || latestPreview?.status === 'partial' || latestPreview?.status === 'failed') && <div className="notice" role="status">Preview {latestPreview?.status === 'partial' || latestPreview?.status === 'failed' ? latestPreview.status : preview?.status}; artifacts may have issues. <button className="notice-link" onClick={() => setTab('Checks')}>View checks</button></div>}
          {comparison && <div id="comparison-summary">Compared with {comparison.revision.slice(0, 12)}: {added.length} added, {removed.length} removed, {changed.length} changed {([...added, ...removed, ...changed].length > 0) && <span> · {[...added, ...removed, ...changed].map((item) => item.ref).join(', ')}</span>}</div>}
          {tabs.slice(0, 3).includes(tab as typeof tabs[number]) ? <Viewer tab={tab} project={viewerProject(project)} selected={selected} onSelect={setSelected} load={load} /> : tab === 'Checks' ? <section id="checks-panel"><div className="section-heading"><div><h1>Checks</h1><p>Design and job findings for this revision.</p></div><button disabled={busy} onClick={() => void startJob('checks')}>Run checks</button></div>{!!project.design.notes?.length && <section id="design-notes"><h2>Design notes</h2><ul>{project.design.notes.map((note, index) => <li key={index}>{note}</li>)}</ul></section>}<FindingList findings={findings} onSelect={(ref) => { setSelected(ref); setTab('PCB') }} />{!findings.length && <div className="empty-inline">No findings to show. Run checks to validate this revision.</div>}</section> : tab === 'Lab' ? null : <section id="files-panel"><div className="section-heading"><div><h1>Files</h1><p>Generated artifacts by job.</p></div><button disabled={busy} onClick={() => void startJob('manufacturing')}>Generate manufacturing files</button></div>{project.jobs.length === 0 && <div className="empty-inline">No jobs yet. Run a preview to generate files.</div>}{project.jobs.map((job) => <div className="job" data-job-id={job.id} key={job.id}><div className="job-heading"><strong>{job.kind}</strong><span>{job.status}</span><span className="muted">{job.revision.slice(0, 12)} · {job.id}</span></div>{job.files.length ? job.files.map((file) => <button className="file-row" key={file} onClick={() => void download(job.id, file)}><span>{file}</span><span>Download ↓</span></button>) : <p className="muted">No files available.</p>}</div>)}</section>}
          {labVisited && <div hidden={tab !== 'Lab'}><Lab project={project} api={api} onError={handleError} requestedRevision={revision || project.revision} /></div>}
        </>}
      </section>
      {tab !== 'Checks' && tab !== 'Lab' && tab !== 'Files' && <aside id="inspector"><div className="inspector-heading"><strong>Components</strong><span>{components.length}</span></div><label className="search"><span className="sr-only">Search components</span><input placeholder="Search components…" value={search} onChange={(e) => setSearch(e.target.value)} /></label><div id="component-list">{filtered.map((item) => <button key={item.ref} data-component-ref={item.ref} className={`component-row ${selected === item.ref ? 'selected' : ''}`} onClick={() => setSelected(item.ref)}><strong>{item.ref}</strong><span>{item.value}</span><small>{item.footprint}</small></button>)}{project && !filtered.length && <p className="muted list-empty">No matching components.</p>}</div>{part && <section id="component-details" aria-label={`Component ${part.ref} details`}><div className="details-heading"><strong>{part.ref}</strong><button onClick={() => setSelected('')} aria-label="Clear selection">×</button></div><p>{part.value}</p><dl><dt>Footprint</dt><dd>{part.footprint}</dd>{part.mpn && <><dt>MPN</dt><dd>{part.mpn}</dd></>}<dt>Position</dt><dd>{part.x}, {part.y} mm</dd><dt>Rotation</dt><dd>{part.rotation}°</dd></dl><h2>Pins</h2>{Object.entries(part.pins ?? {}).map(([pin, net]) => <div className="pin-row" key={pin}><span>{pin}</span><span>{net}</span></div>)}</section>}</aside>}
    </main>
    <footer id="status-bar"><span><i className={error ? 'status-dot error' : 'status-dot'} />{loading ? 'Loading' : error ? 'Connection issue' : project ? 'Connected' : 'No project'}</span><span>{project ? `${project.design.width} × ${project.design.height} mm · ${project.design.layers} layers` : 'Trace workspace'}</span><span>{latest ? `${latest.kind}: ${latest.status}` : 'No jobs'}</span></footer>
  </div>
}

function FindingList({ findings, onSelect }: { findings: Finding[]; onSelect: (ref: string) => void }) {
  return <div id="finding-list">{groupFindings(findings).map(({ finding, count }) => <div className="finding" data-finding-code={finding.code} key={JSON.stringify([finding.severity, finding.code, finding.message, finding.ref])}><span className={`severity ${finding.severity}`}>{finding.severity}</span><div><strong>{finding.code}</strong>{count > 1 && <span> · {count} occurrences</span>}<p>{finding.message}</p></div>{finding.ref && <button onClick={() => onSelect(finding.ref!)} aria-label={`Show ${finding.ref} on PCB`}>{finding.ref} ↗</button>}</div>)}</div>
}

createRoot(document.getElementById('root')!).render(<App />)
