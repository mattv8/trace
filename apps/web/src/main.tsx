import { useCallback, useEffect, useMemo, useState } from 'react'
import { createRoot } from 'react-dom/client'
import Viewer from './Viewer'
import { Checks } from './Checks'
import { DesignTable } from './DesignTable'
import { Drawers, Icon, Inspector, ToolRail, ViewTabs, extraTabs, fixedTabs, orderedTabs, tabLabel } from './EditorShell'
import { Lab } from './Lab.tsx'
import { Package } from './Package.tsx'
import { historyFiles, jobTag, packageView } from './package'
import { ApiError, createApi, currentFindings, groupFindings, matchesComponent, projectFromHash, viewerProject } from './api'
import type { Job, Project, ProjectSummary } from './types'
import './style.css'

const REFRESH_INTERVAL_MS = 5000
type ViewState = { tab: string; openTabs: string[] }
const defaultViews: ViewState = { tab: 'Schematic', openTabs: ['Checks'] }

function storedViews(): Record<string, ViewState> {
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem('trace-project-views') || '{}')
    if (!saved || typeof saved !== 'object' || Array.isArray(saved)) return {}
    const views: Record<string, ViewState> = {}
    for (const [project, value] of Object.entries(saved)) {
      if (!value || typeof value !== 'object') continue
      const entry = value as Partial<ViewState>
      const openTabs = Array.isArray(entry.openTabs) ? entry.openTabs.filter((item): item is string => typeof item === 'string' && (extraTabs as readonly string[]).includes(item)) : ['Checks']
      const tab = typeof entry.tab === 'string' && [...fixedTabs, ...openTabs].includes(entry.tab as never) ? entry.tab : 'Schematic'
      views[project] = { tab, openTabs: [...new Set(openTabs)] }
    }
    return views
  } catch {
    return {}
  }
}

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
  const [views, setViews] = useState(storedViews)
  const { tab, openTabs } = views[name] ?? defaultViews
  const setTab = (next: string) => setViews(current => ({ ...current, [name]: { ...(current[name] ?? defaultViews), tab: next } }))
  const setOpenTabs = (next: string[] | ((current: string[]) => string[])) => setViews(current => {
    const state = current[name] ?? defaultViews
    return { ...current, [name]: { ...state, openTabs: typeof next === 'function' ? next(state.openTabs) : next } }
  })
  const [labVisited, setLabVisited] = useState(false)
  const [selected, setSelected] = useState('')
  const [selectedNet, setSelectedNet] = useState('')
  const [objectsOpen, setObjectsOpen] = useState(false)
  const [viewOpen, setViewOpen] = useState(false)
  const [viewPanel, setViewPanel] = useState<HTMLElement | null>(null)
  const [inspectorOpen, setInspectorOpen] = useState(() => {
    const saved = localStorage.getItem('trace-inspector')
    return window.matchMedia('(min-width: 1024px)').matches && saved !== 'closed'
  })
  const [addOpen, setAddOpen] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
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
      const requested = projectFromHash(window.location.hash)
      const next = projects.find(item => item.name === requested)?.name ?? projects[0]?.name
      if (next && next !== name) {
        chooseProject(next)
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
  const nets = useMemo(() => {
    const entries = new Map<string, { ref: string; pin: string }[]>()
    for (const component of components) for (const [pin, net] of Object.entries(component.pins ?? {})) {
      if (!net) continue
      entries.set(net, [...(entries.get(net) ?? []), { ref: component.ref, pin }])
    }
    return entries
  }, [components])
  const highlightedRefs = selectedNet ? [...new Set((nets.get(selectedNet) ?? []).map((entry) => entry.ref))] : []
  const selectRef = (ref: string) => {
    setSelected(ref)
    if (!nets.get(selectedNet)?.some(pin => pin.ref === ref)) setSelectedNet('')
    setInspectorOpen(true)
  }
  const selectNet = (net: string) => {
    if (net && !nets.get(net)?.some(pin => pin.ref === selected)) setSelected('')
    setSelectedNet(net)
    setInspectorOpen(true)
  }
  useEffect(() => {
    if (!inspectorOpen) return
    const target = selectedNet ? 'net-details' : 'component-details'
    document.getElementById(target)?.scrollIntoView({ block: 'nearest' })
  }, [selectedNet, selected, inspectorOpen])
  useEffect(() => {
    if (!menuOpen && !addOpen) return
    function dismiss(event: PointerEvent) {
      if (!(event.target instanceof Element)) return
      if (!event.target.closest('#menu-trigger, #app-menu')) setMenuOpen(false)
      if (!event.target.closest('#add-view-trigger, #add-view-menu')) setAddOpen(false)
    }
    document.addEventListener('pointerdown', dismiss)
    return () => document.removeEventListener('pointerdown', dismiss)
  }, [menuOpen, addOpen])
  const activateTab = (item: string) => { setTab(item); if ((extraTabs as readonly string[]).includes(item)) setOpenTabs(current => current.includes(item) ? current : [...current, item]); if (item === 'Lab') setLabVisited(true) }
  const isCanvas = ['Schematic', 'PCB', '3D'].includes(tab)
  useEffect(() => { sessionStorage.setItem('trace-project-views', JSON.stringify(views)) }, [views])
  useEffect(() => { if (tab === 'Lab') setLabVisited(true) }, [tab, name])
  useEffect(() => {
    if (window.matchMedia('(min-width: 1024px)').matches) {
      localStorage.setItem('trace-inspector', inspectorOpen ? 'open' : 'closed')
    }
  }, [inspectorOpen])

  useEffect(() => {
    const desktop = window.matchMedia('(min-width: 1024px)')
    const resize = () => setInspectorOpen(desktop.matches && localStorage.getItem('trace-inspector') !== 'closed')
    resize()
    desktop.addEventListener('change', resize)
    return () => desktop.removeEventListener('change', resize)
  }, [])
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null
      if (event.key === 'Escape') {
        if (addOpen) { setAddOpen(false); document.getElementById('add-view-trigger')?.focus() }
        else if (menuOpen) { setMenuOpen(false); document.getElementById('menu-trigger')?.focus() }
        else if (target?.closest('#objects-panel')) { setObjectsOpen(false); document.getElementById('objects-trigger')?.focus() }
        else if (target?.closest('#view-panel')) { setViewOpen(false); document.getElementById('view-trigger')?.focus() }
        else if (selectedNet) setSelectedNet('')
        else if (selected) setSelected('')
        else if (viewOpen) { setViewOpen(false); document.getElementById('view-trigger')?.focus() }
        else if (objectsOpen) { setObjectsOpen(false); document.getElementById('objects-trigger')?.focus() }
        else if (inspectorOpen && window.matchMedia('(max-width: 1023px)').matches) { setInspectorOpen(false); document.getElementById('inspector-toggle')?.focus() }
        return
      }
      if (target?.closest('input, textarea, select, [contenteditable="true"]') || event.ctrlKey || event.metaKey || event.altKey) return
      if (event.key === '[' || event.key === ']') {
        const tabs = orderedTabs(openTabs)
        const offset = event.key === ']' ? 1 : -1
        activateTab(tabs[(tabs.indexOf(tab) + offset + tabs.length) % tabs.length])
      } else if (event.key === '/' && isCanvas) {
        event.preventDefault()
        setObjectsOpen(true)
        requestAnimationFrame(() => document.querySelector<HTMLInputElement>('#objects-panel input')?.focus())
      } else if (event.key.toLowerCase() === 'i' && tab !== 'Lab') setInspectorOpen(current => !current)
      else if (event.key.toLowerCase() === 'f' && isCanvas) document.querySelector<HTMLButtonElement>('#zoom-controls button')?.click()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [selected, selectedNet, objectsOpen, viewOpen, addOpen, menuOpen, inspectorOpen, tab, openTabs, name, isCanvas])
  const findings = currentFindings(project)
  const groupedFindings = groupFindings(findings)
  const worst = groupedFindings[0]?.finding.severity
  const preview = project && viewerProject(project).jobs.find(job => job.revision === project.revision && job.kind === 'preview' && job.files.length > 0)
  const latestPreview = project?.jobs.find(job => job.revision === project.revision && job.kind === 'preview' && job.status !== 'queued' && job.status !== 'running')
  const latest = project?.jobs[0]
  const stale = latest && latest.revision !== project?.revision
  const pkg = project ? packageView(project) : null
  const currentRevision = project?.history[0]
  const historicalRevision = !!currentRevision && (!!revision && revision !== currentRevision || !!project && project.revision !== currentRevision)
  const refreshData = () => setRefresh((value) => value + 1)
  async function startJob(kind: string) {
    if (!project || (kind === 'preview' && (!currentRevision || historicalRevision || project.revision !== currentRevision))) return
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
    setSearch('')
    window.location.hash = `/projects/${encodeURIComponent(value)}`
    setName(value); setRevision(''); setComparisonRevision(''); setSelected(''); setSelectedNet(''); setProject(null); setLabVisited(false)
  }
  function chooseRevision(value: string) { setRevision(value); if (tab !== 'Lab') setProject(null) }
  const compareParts = comparison?.design.components ?? []
  const added = components.filter((item) => !compareParts.some((other) => other.ref === item.ref))
  const removed = compareParts.filter((item) => !components.some((other) => other.ref === item.ref))
  const changed = components.filter((item) => { const other = compareParts.find((p) => p.ref === item.ref); return other && JSON.stringify(item) !== JSON.stringify(other) })

  return <div id="trace-app">
    <header id="app-bar">
      <div className="menu-wrap">
        <button id="menu-trigger" aria-label="Open menu" aria-expanded={menuOpen} aria-controls="app-menu" onClick={() => { setMenuOpen(!menuOpen); if (!menuOpen) requestAnimationFrame(() => document.querySelector<HTMLButtonElement>('#app-menu button')?.focus()) }}><Icon name="Menu" /></button>
        {menuOpen && <div id="app-menu">
          {project && <label id="mobile-revision">Revision
            <select value={revision || project.revision} onChange={event => { chooseRevision(event.target.value); setMenuOpen(false) }}>
              {project.history.map(item => <option key={item} value={item}>{item.slice(0, 12)}</option>)}
            </select>
          </label>}
          <button onClick={() => { refreshData(); setMenuOpen(false) }}>Refresh</button>
          <button disabled={!project || busy || !currentRevision || historicalRevision} onClick={() => { void startJob('preview'); setMenuOpen(false) }}>Run preview</button>
          <button disabled={!project || busy} onClick={() => { void startJob('checks'); setMenuOpen(false) }}>Run checks</button>
          <button onClick={() => { activateTab('Files'); setMenuOpen(false); requestAnimationFrame(() => document.querySelector<HTMLButtonElement>('#package-panel button')?.focus()) }}>Generate manufacturing files…</button>
          <button onClick={() => { setAuthRequired(true); setMenuOpen(false) }}>Connection token…</button>
          <button onClick={() => { setSelected(''); setSelectedNet(''); setInspectorOpen(true); setMenuOpen(false) }}>Project details</button>
        </div>}
      </div>
      <h1 className="brand"><strong>Trace</strong><span className="sr-only">{name} {tabLabel(tab)}</span></h1><span className="separator" />
      <label className="compact-label"><span className="sr-only">Project</span><select value={name} onChange={(e) => chooseProject(e.target.value)}>{!projects.length && <option value="">No projects</option>}{projects.map((item) => <option key={item.name} value={item.name}>{item.name}</option>)}</select></label>
      {project && <label className="revision-label">Revision <select value={revision || project.revision} onChange={(e) => chooseRevision(e.target.value)}>{project.history.map((item) => <option key={item} value={item}>{item.slice(0, 12)}</option>)}</select></label>}
      <div className="top-actions"><span className="connection-status"><i className={error ? 'status-dot error' : 'status-dot'} />{loading ? 'Loading' : error ? 'Connection issue' : project ? 'Connected' : 'No project'} {latest ? `· ${latest.kind}: ${latest.status}` : ''}</span><button className="primary" disabled={!project || busy || !currentRevision || historicalRevision} title={historicalRevision ? 'Return to the latest revision to run a preview' : undefined} onClick={() => void startJob('preview')}>{busy ? 'Starting…' : 'Run preview'}</button></div>
    </header>
    <ViewTabs tab={tab} openTabs={openTabs} worst={worst} findingCount={groupedFindings.length}
      addOpen={addOpen} inspectorOpen={inspectorOpen} onActivate={activateTab}
      onClose={item => { setOpenTabs(current => current.filter(value => value !== item)); if (tab === item) setTab('Schematic') }}
      onAddOpen={open => { setAddOpen(open); if (open) requestAnimationFrame(() => document.querySelector<HTMLButtonElement>('#add-view-menu button')?.focus()) }}
      onInspector={() => setInspectorOpen(!inspectorOpen)} />
    {error && <div id="error-banner" role="alert"><span>{error}</span><button onClick={() => setError('')}>Dismiss</button></div>}
    {authRequired && <form id="auth-form" onSubmit={(event) => { event.preventDefault(); setToken(tokenDraft); setAuthRequired(false); setRefresh((n) => n + 1) }}><label>Bearer token <input type="password" value={tokenDraft} onChange={(e) => setTokenDraft(e.target.value)} autoComplete="off" /></label><button type="submit">Connect</button></form>}
    <main id="workspace">
      <section id="main-view" data-canvas={isCanvas} aria-label={`${tab} view`}>
        {isCanvas && <ToolRail objectsOpen={objectsOpen} viewOpen={viewOpen}
          onObjects={() => { setObjectsOpen(!objectsOpen); if (!objectsOpen) requestAnimationFrame(() => document.querySelector<HTMLInputElement>('#objects-panel input')?.focus()) }}
          onView={() => { setViewOpen(!viewOpen); if (!viewOpen) requestAnimationFrame(() => document.querySelector<HTMLElement>('#view-panel select, #view-panel input, #view-panel button')?.focus()) }}
          onLibrary={() => activateTab('BOM')} onReview={() => activateTab('Checks')} />}
        {isCanvas && <Drawers objectsOpen={objectsOpen} viewOpen={viewOpen} components={components}
          filtered={filtered} selected={selected} search={search} nets={nets} onSearch={setSearch}
          onSelect={selectRef} onNet={selectNet} onViewPanel={setViewPanel} />}
        {loading && !project ? <div className="empty">Loading project…</div> : !project ? <div className="empty">{projects.length ? 'Select a project to begin.' : 'No projects available.'}</div> : <>
          {stale && <div className="notice">Latest job is from another revision.{!historicalRevision && ' Run a preview to update artifacts.'}</div>}
          {historicalRevision && <div className="notice">Viewing an older revision. <button className="notice-link" onClick={() => chooseRevision('')}>Return to latest</button></div>}
          {(preview?.status === 'partial' || preview?.status === 'failed' || latestPreview?.status === 'partial' || latestPreview?.status === 'failed') && <div className="notice" role="status">Preview {latestPreview?.status === 'partial' || latestPreview?.status === 'failed' ? latestPreview.status : preview?.status}; artifacts may have issues. {tab !== 'Checks' && <button className="notice-link" onClick={() => activateTab('Checks')}>View checks</button>}</div>}
          {comparison && <div id="comparison-summary">Compared with {comparison.revision.slice(0, 12)}: {added.length} added, {removed.length} removed, {changed.length} changed {([...added, ...removed, ...changed].length > 0) && <span> · {[...added, ...removed, ...changed].map((item) => item.ref).join(', ')}</span>}</div>}
          {isCanvas && <Viewer tab={tab} project={viewerProject(project)} selected={selected} onSelect={selectRef} load={load} highlightedRefs={highlightedRefs} viewPanel={viewOpen ? viewPanel : null} />}
          {(tab === 'Components' || tab === 'Nets' || tab === 'BOM') &&
            <DesignTable key={`${name}:${tab}`} projectName={name} kind={tab} components={components} onSelect={(ref) => { selectRef(ref); setTab('PCB') }} onNet={selectNet} />}
          {tab === 'Checks' && <Checks
            key={`${name}:${project.revision}`}
            groups={groupedFindings}
            notes={project.design.notes}
            submission={pkg?.checksLine}
            busy={busy}
            running={project.jobs.some(job => job.kind === 'checks' && job.revision === project.revision && (job.status === 'queued' || job.status === 'running'))}
            onRun={() => void startJob('checks')}
            onPackage={() => setTab('Files')}
            onSelect={ref => { selectRef(ref); setTab('PCB') }}
          />}
          {tab === 'Files' && <section id="files-panel">
            {pkg && <Package project={project} view={pkg} requestedRevision={revision || project.revision} busy={busy} onRun={() => void startJob('manufacturing')} onDownload={(jobId, file) => void download(jobId, file)} onSelectRef={(ref) => { selectRef(ref); setTab('PCB') }} />}
            <div className="section-heading"><div><h2>Job history</h2><p>Generated artifacts by job.</p></div></div>
            {project.jobs.length === 0 && <div className="empty-inline">No jobs yet. Run a preview to generate files.</div>}
            {project.jobs.map((job) => <JobHistory key={job.id} job={job} tag={pkg ? jobTag(job, pkg) : undefined} onDownload={(file) => void download(job.id, file)} />)}
          </section>}
          {labVisited && <div id="lab-view" hidden={tab !== 'Lab'}><Lab project={project} api={api} onError={handleError} requestedRevision={revision || project.revision} /></div>}
        </>}
      </section>
      {inspectorOpen && tab !== 'Lab' && <Inspector project={project} part={part} selected={selected}
        selectedNet={selectedNet} nets={nets} comparisonRevision={comparisonRevision} latest={latest}
        onClose={() => setInspectorOpen(false)} onClear={() => { setSelected(''); setSelectedNet('') }}
        onNet={selectNet} onSelect={selectRef} onCompare={setComparisonRevision} onFiles={() => setTab('Files')} />}
      {!inspectorOpen && isCanvas && project && <button id="inspector-peek" aria-label="Open inspector" onClick={() => setInspectorOpen(true)}><Icon name="Inspect" /> <span>{project.name} · {project.design.width} × {project.design.height} mm · {project.design.layers} layers</span></button>}
    </main>
  </div>
}

function JobHistory({ job, tag, onDownload }: { job: Job; tag?: string; onDownload: (file: string) => void }) {
  const files = historyFiles(job)
  return <div className="job" data-job-id={job.id} data-job-kind={job.kind}><div className="job-heading"><strong>{job.kind}</strong>{tag && <span className="muted job-tag">{tag}</span>}<span>{job.status}</span><span className="muted">{job.revision.slice(0, 12)} · {job.id}</span></div>{files.length ? files.map((file) => <button className="file-row" key={file} onClick={() => onDownload(file)}><span>{file}</span><span>Download ↓</span></button>) : <p className="muted">No files available.</p>}</div>
}

createRoot(document.getElementById('root')!).render(<App />)
