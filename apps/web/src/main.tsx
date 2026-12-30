import './styles/fonts.css'
import './styles/tokens.css'
import './styles/base.css'
import './styles/primitives.css'
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import { initTheme, setThemePreference, useTheme } from './theme'
import Viewer from './Viewer'
import { choosePlace, hasResults, placeBeside, useFieldView } from './useFieldView'
import type { GeneratorTarget } from './FieldPadActions'
import { fieldQuantities } from './fieldApi'
import { useLayoutView } from './useLayoutView'
import { escapeAction } from './inspectorSections'
import { routeForTab } from './routedPathUi'
import { Checks } from './Checks'
import { usePackageTargetSession } from './PackageTarget'
import { Notes } from './Notes'
import { SystemNotesPage } from './SystemNotesPage'
import { DesignTable } from './DesignTable'
import { MetaRow } from './MetaRow'
import { formatRevision, RevisionSelect } from './RevisionSelect'
import { Drawers, Icon, Inspector, ToolRail, ViewTabs, extraTabs, fixedTabs, orderedTabs, tabLabel, type InspectorStatusItem } from './EditorShell'
import { ResizeHandle } from './ResizeHandle'
import { drawersBounds, inspectorBounds, readTokenPx } from './panelSizes'
import { useResizablePane } from './useResizablePane'
import { Lab } from './Lab.tsx'
import { sameInspectorData, type LabCircuitInspectorData } from './LabCircuitRunDetails'
import { FilesPanel } from './FilesPanel'
import { useFirmwareQualification } from './FirmwareExceptions'
import { useReleaseDecisions } from './ReleaseDecisions'
import { useEngineeringReview } from './useEngineeringReview'
import { Onboarding } from './Onboarding.tsx'
import { ProjectHome } from './ProjectHome.tsx'
import { HOME_RENDER_OPTIMISTIC_MS, canWriteProject, homeRenderErrorMessage, pruneHomeRenderErrors, pruneQueuedHomeRenders, sortProjects, type QueuedHomeRender } from './projectHome'
import { LogoMark } from './LogoMark'
import type { OnboardingInfo } from './onboarding'
import { hasRenderNotice, RenderNotice, UpdateRendersButton } from './RenderStatus.tsx'
import { needsRender, renderState, updateRendersTitle } from './renderStatus'
import { canDisclosePackageBuild, errorFindingCount, hasFailedFirmware, packageView, releaseBlockerCount, revalidatePackageView } from './package'
import { checksActionBadge, defaultChecksStage, type ChecksStage } from './checksBadge'
import { kicadPart, packagePart } from './engineeringReview'
import { ApiError, createApi, currentFindings, groupFindings, isProjectHomeHash, isUnreachable, matchesComponent, projectFromHash, viewerProject } from './api'
import type { Job, Project, ProjectSummary, Release, RoutedPathResult } from './types'
import { hiddenRouteLayers } from './LayoutCanvas'
import type { User } from './accountApi'
import { AccountGate, githubAccountReturn } from './accounts/AccountGate'
import { AccountPanel } from './accounts/AccountPanel'
import { AdminPanel } from './accounts/AdminPanel'
import { SharePanel } from './accounts/SharePanel'
import { ArchivedPanel } from './accounts/ArchivedPanel'
import './style.css'

const DEFAULT_RAIL_WIDTH_PX = 40
const DEFAULT_DRAWER_WIDTH_PX = 274

const REFRESH_INTERVAL_MS = 5000
const accountPanelLabels = { account: 'Account', share: 'Share project', archived: 'Project archived', admin: 'Administration', systemNotes: 'System notes' }
type ViewState = { tab: string; openTabs: string[] }
const defaultViews: ViewState = { tab: 'Schematic', openTabs: ['Checks', 'Notes'] }

/** Focuses the Lab return target when it is visible, else the Inspector toggle when asked or when a target was set. Clears the target. */
function restoreInspectorFocus(returnRef: { current: string | null }, fallbackToToggle: boolean) {
  const targetId = returnRef.current
  returnRef.current = null
  const target = targetId ? document.getElementById(targetId) : null
  const focusTarget = target && !target.closest('[hidden]') ? target : fallbackToToggle || targetId ? document.getElementById('inspector-toggle') : null
  focusTarget?.focus()
}

function storedViews(key: string): Record<string, ViewState> {
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem(key) || '{}')
    if (!saved || typeof saved !== 'object' || Array.isArray(saved)) return {}
    const views: Record<string, ViewState> = {}
    for (const [project, value] of Object.entries(saved)) {
      if (!value || typeof value !== 'object') continue
      const entry = value as Partial<ViewState>
      const openTabs = Array.isArray(entry.openTabs) ? entry.openTabs.filter((item): item is string => typeof item === 'string' && (extraTabs as readonly string[]).includes(item)) : ['Checks', 'Notes']
      const tab = typeof entry.tab === 'string' && [...fixedTabs, ...openTabs].includes(entry.tab as never) ? entry.tab : 'Schematic'
      views[project] = { tab, openTabs: [...new Set(openTabs)] }
    }
    return views
  } catch {
    return {}
  }
}

function App({ user, logout }: { user: User | null; logout: () => void }) {
  const suffix = user ? `:${user.id}` : ''
  const viewsKey = `trace-project-views${suffix}`
  const inspectorKey = `trace-inspector${suffix}`
  const { preference } = useTheme()
  const [token, setToken] = useState('')
  const [tokenDraft, setTokenDraft] = useState('')
  const [authRequired, setAuthRequired] = useState(false)
  const [projects, setProjects] = useState<ProjectSummary[]>([])
  const [projectsStatus, setProjectsStatus] = useState<'loading' | 'ready' | 'unauthorized' | 'failed'>('loading')
  const projectsReqSeq = useRef(0)
  const projectsInFlight = useRef(false)
  const projectsRefreshPending = useRef(false)
  const hashLookup = useRef(0)
  const inaccessibleProject = useRef('')
  const shareClosedByPoll = useRef('')
  const systemNotesEscape = useRef<() => boolean>(() => false)
  const packageTargetEscape = useRef<() => boolean>(() => false)
  const [checkingProjects, setCheckingProjects] = useState(false)
  const [onboardingOpen, setOnboardingOpen] = useState(false)
  const [autoWelcome, setAutoWelcome] = useState(false)
  const [onboardingInfo, setOnboardingInfo] = useState<OnboardingInfo | null>(null)
  const [onboardingInfoStatus, setOnboardingInfoStatus] = useState<'loading' | 'ready' | 'failed'>('loading')
  const [onboardingRetry, setOnboardingRetry] = useState(0)
  const [name, setName] = useState(() => projectFromHash(window.location.hash))
  const [homeNotice, setHomeNotice] = useState('')
  const [homeNoticeTone, setHomeNoticeTone] = useState<'warning' | 'info'>('warning')
  const [focusName, setFocusName] = useState('')
  const [focusHome, setFocusHome] = useState(false)
  const nameRef = useRef(name)
  nameRef.current = name
  const [revision, setRevision] = useState('')
  const [project, setProject] = useState<Project | null>(null)
  const [comparisonRevision, setComparisonRevision] = useState('')
  const [comparison, setComparison] = useState<Project | null>(null)
  const desktopRevisionFocus = useRef<{ project: string; revision: string; source: Element | null; target: 'revision' | 'menu' } | null>(null)
  const [views, setViews] = useState(() => storedViews(viewsKey))
  const { tab, openTabs } = views[name] ?? defaultViews
  const [checksRoute, setChecksRoute] = useState<string | null>(null)
  const [checksVisits, setChecksVisits] = useState(0)
  const [activeChecksStage, setActiveChecksStage] = useState<ChecksStage | null>(null)
  const setTab = (next: string) => { inspectorReturnFocusRef.current = null; setChecksRoute(null); if (next === 'Checks' && tab !== 'Checks') setChecksVisits(count => count + 1); setViews(current => ({ ...current, [name]: { ...(current[name] ?? defaultViews), tab: next } })) }
  const setOpenTabs = (next: string[] | ((current: string[]) => string[])) => setViews(current => {
    const state = current[name] ?? defaultViews
    return { ...current, [name]: { ...state, openTabs: typeof next === 'function' ? next(state.openTabs) : next } }
  })
  const [labVisited, setLabVisited] = useState(false)
  const [labSwitchHost, setLabSwitchHost] = useState<HTMLDivElement | null>(null)
  const [notesVisited, setNotesVisited] = useState(false)
  const [systemNotesVisited, setSystemNotesVisited] = useState(false)
  const [selected, setSelected] = useState('')
  const [selectedNet, setSelectedNet] = useState('')
  /** A route shown on Layout. It is kept only for the revision it came from; never in storage. */
  const [routeHighlight, setRouteHighlight] = useState<{ revision: string; route: RoutedPathResult } | null>(null)
  // A place selects its net too, but is marked by its own ring and not by all parts of the net.
  const [isNetOfPlace, setNetOfPlace] = useState(false)
  const [generatorTarget, setGeneratorTarget] = useState<GeneratorTarget | null>(null)
  /** Asks Lab to show the time limit for changing. Each request is a new object. */
  const [limitRequest, setLimitRequest] = useState<object | null>(null)
  /** Asks Lab to open the Circuit part. Each request is a new object. */
  const [circuitRequest, setCircuitRequest] = useState<object | null>(null)
  /** Asks Lab to open the Firmware part. Each request is a new object. */
  const [firmwareRequest, setFirmwareRequest] = useState<object | null>(null)
  /** Asks Checks for a stage. Each request is a new object. */
  const [checksStageRequest, setChecksStageRequest] = useState<{ stage: ChecksStage } | null>(null)
  /** Asks the inspector to open Visualization. Each request is a new object. */
  const [visualizationRequest, setVisualizationRequest] = useState<object | null>(null)
  /** Asks the inspector to open Project details. Each request is a new object. */
  const [projectRequest, setProjectRequest] = useState<object | null>(null)
  const [objectsOpen, setObjectsOpen] = useState(false)
  const [viewOpen, setViewOpen] = useState(false)
  const [viewPanel, setViewPanel] = useState<HTMLElement | null>(null)
  const [inspectorOpen, setInspectorOpen] = useState(() => {
    const saved = localStorage.getItem(inspectorKey)
    return window.matchMedia('(min-width: 1024px)').matches && saved !== 'closed'
  })
  const [labRunInspector, setLabRunInspector] = useState<LabCircuitInspectorData | null>(null)
  /** Asks the inspector to unfold Run details. Each request is a new object. */
  const [labRunRequest, setLabRunRequest] = useState<object | null>(null)
  /** Element id to refocus when the Inspector closes, set only by Lab's Run details link. */
  const inspectorReturnFocusRef = useRef<string | null>(null)
  const handleInspectorRun = useCallback((next: LabCircuitInspectorData | null) => {
    setLabRunInspector(prev => sameInspectorData(prev, next) ? prev : next)
  }, [])
  const openLabRunDetails = useCallback(() => {
    inspectorReturnFocusRef.current = 'lab-run-details-toggle'
    setInspectorOpen(true)
    setLabRunRequest({})
  }, [])
  const closeInspector = useCallback(() => {
    setInspectorOpen(false)
    requestAnimationFrame(() => restoreInspectorFocus(inspectorReturnFocusRef, false))
  }, [])
  const [addOpen, setAddOpen] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const [accountPanel, setAccountPanel] = useState<keyof typeof accountPanelLabels | null>(() => user && githubAccountReturn(window.location.search) ? 'account' : null)
  const [archivedProject, setArchivedProject] = useState('')
  const accountPanelRef = useRef(accountPanel)
  accountPanelRef.current = accountPanel
  const archivedProjectRef = useRef(archivedProject)
  archivedProjectRef.current = archivedProject
  const [search, setSearch] = useState('')
  const [error, setError] = useState('')
  const [unreachable, setUnreachable] = useState(false)
  const [loading, setLoading] = useState(true)
  const [startingJobs, setStartingJobs] = useState<Record<string, string>>({})
  const startingJobsRef = useRef(startingJobs)
  const [startingHomeRenders, setStartingHomeRenders] = useState<Record<string, boolean>>({})
  const startingHomeRendersRef = useRef(startingHomeRenders)
  const startingKind = name ? (startingJobs[name] ?? (startingHomeRenders[name] ? 'preview' : '')) : ''
  const busy = !!startingKind
  const [queuedHomeRenders, setQueuedHomeRenders] = useState<Record<string, QueuedHomeRender>>({})
  const queuedHomeRendersRef = useRef(queuedHomeRenders)
  const [homeRenderErrors, setHomeRenderErrors] = useState<Record<string, string>>({})
  const [homeRenderAnnouncement, setHomeRenderAnnouncement] = useState('')
  const homeRenderTimers = useRef<Record<string, number>>({})
  const [refresh, setRefresh] = useState(0)
  const projectsRef = useRef(projects)
  projectsRef.current = projects
  const api = useMemo(() => createApi(token, path => {
    if (!user) return true
    const match = /^\/api\/projects\/([^/]+)\//.exec(path)
    if (!match) return false
    const role = projectsRef.current.find(item => encodeURIComponent(item.name) === match[1])?.role
    return role === 'owner' || role === 'editor'
  }, !!user, user?.id), [token, user])
  const role = projects.find(item => item.name === name)?.role
  const canWrite = !user || role === 'owner' || role === 'editor'
  const clearHomeRenderState = useCallback(() => {
    startingHomeRendersRef.current = {}; setStartingHomeRenders({})
    Object.values(homeRenderTimers.current).forEach(window.clearTimeout)
    homeRenderTimers.current = {}; queuedHomeRendersRef.current = {}; setQueuedHomeRenders({})
    setHomeRenderErrors({}); setHomeRenderAnnouncement('')
  }, [])
  useEffect(() => {
    const clear = () => {
      projectsReqSeq.current++
      setProjects([]); setProject(null); setComparison(null); setViews({}); setOnboardingInfo(null)
      setSelected(''); setSelectedNet(''); setSearch(''); setRevision(''); setComparisonRevision('')
      setToken(''); setTokenDraft('')
      startingJobsRef.current = {}; setStartingJobs({})
      clearHomeRenderState()
      setSystemNotesVisited(false); setAccountPanel(current => current === 'systemNotes' ? null : current)
      if (!user) { setProjectsStatus('unauthorized'); setAuthRequired(true) }
    }
    window.addEventListener('trace:unauthorized', clear)
    return () => window.removeEventListener('trace:unauthorized', clear)
  }, [user, clearHomeRenderState])
  useEffect(() => () => { Object.values(homeRenderTimers.current).forEach(window.clearTimeout) }, [])
  useEffect(() => {
    const { next, removed } = pruneQueuedHomeRenders(queuedHomeRendersRef.current, projects)
    if (removed.length) {
      for (const projectName of removed) {
        window.clearTimeout(homeRenderTimers.current[projectName])
        delete homeRenderTimers.current[projectName]
      }
      queuedHomeRendersRef.current = next
      setQueuedHomeRenders(next)
    }
    setHomeRenderErrors(current => pruneHomeRenderErrors(current, projects))
    setHomeRenderAnnouncement(current => {
      if (!current.startsWith('Rendering ')) return current
      const projectName = current.slice('Rendering '.length)
      const summary = projects.find(item => item.name === projectName)
      return summary && (summary.preview?.state === 'rendering' || startingHomeRendersRef.current[projectName] || queuedHomeRendersRef.current[projectName]) ? current : ''
    })
  }, [projects])
  const handleError = useCallback((err: unknown) => {
    if (isUnreachable(err)) { setUnreachable(true); return }
    if (!user && err instanceof ApiError && err.status === 401) {
      setProjects([]); setProject(null); setComparison(null); setAuthRequired(true)
    }
    setError(err instanceof Error ? err.message : 'Request failed')
  }, [user])
  const autoOnboarding = projectsStatus === 'ready' && (projects.length === 0 || autoWelcome)
  const showOnboarding = (onboardingOpen || autoOnboarding) && accountPanel !== 'archived'
  useEffect(() => {
    if (accountPanel === 'archived') setAutoWelcome(false)
  }, [accountPanel, autoWelcome])
  const accessibleProjects = (items: ProjectSummary[]) => {
    const inaccessible = inaccessibleProject.current
    if (!inaccessible) return items
    if (!items.some(item => item.name === inaccessible)) inaccessibleProject.current = ''
    return items.filter(item => item.name !== inaccessible)
  }
  const applyProjectName = useCallback((nextName: string, updateHash = false) => {
    if (nextName) setAutoWelcome(false)
    if (nextName !== nameRef.current) {
      setActiveChecksStage(null)
      if (!nextName) { setFocusName(nameRef.current); setFocusHome(true) }
      // Losing access closes Share, which belongs to the project, but not Account or Administration.
      setAccountPanel(current => (nextName || current === 'share') ? null : current)
      nameRef.current = nextName
      setSearch(''); setRevision(''); setComparisonRevision(''); setSelected(''); setSelectedNet(''); setProject(null); setComparison(null); setGeneratorTarget(null); setLimitRequest(null); setCircuitRequest(null); setFirmwareRequest(null); setChecksStageRequest(null); setVisualizationRequest(null); setProjectRequest(null); setLabRunInspector(null); setLabRunRequest(null); inspectorReturnFocusRef.current = null; setLabVisited(false); setNotesVisited(false); setName(nextName)
    }
    if (updateHash) window.location.hash = nextName ? `/projects/${encodeURIComponent(nextName)}` : '/projects'
  }, [])
  const missingProject = useCallback(() => {
    applyProjectName('')
    setOnboardingOpen(false)
    setHomeNoticeTone('warning')
    setHomeNotice("That project doesn't exist or you no longer have access.")
    history.replaceState(null, '', `${window.location.pathname}${window.location.search}#/projects`)
  }, [applyProjectName])

  useEffect(() => {
    if (!window.location.hash) history.replaceState(null, '', `${window.location.pathname}${window.location.search}#/projects`)
  }, [])
  useEffect(() => { document.title = `${name || 'Projects'} – Trace` }, [name])

  const checkProjectsSilentlyRef = useRef<(manual?: boolean) => Promise<void>>(async () => {})
  const checkProjectsSilently = useCallback(async (manual = false) => {
    if (hashLookup.current) return
    if (projectsInFlight.current) { projectsRefreshPending.current = true; return }
    projectsInFlight.current = true
    if (manual) setCheckingProjects(true)
    const seq = ++projectsReqSeq.current
    try {
      const response = await api.projects()
      if (seq !== projectsReqSeq.current) return
      const items = accessibleProjects(response)
      if (autoOnboarding) {
        const personal = items.filter(item => item.access_source !== 'workspace')
        if (personal.length > 0) {
          setFocusName(sortProjects(personal)[0].name)
          setFocusHome(document.activeElement === document.body || !!document.activeElement?.closest('#onboarding-panel'))
          setAutoWelcome(false)
          setOnboardingOpen(false)
        }
      }
      if (items.length === 0) setAutoWelcome(true)
      setUnreachable(false); projectsRef.current = items; setProjects(current => JSON.stringify(current) === JSON.stringify(items) ? current : items)
      if (items.length > 0) {
        const requested = projectFromHash(window.location.hash)
        if (requested && items.some(item => item.name === requested) && nameRef.current !== requested) {
          applyProjectName(requested); setOnboardingOpen(false)
        }
      }
    } catch (err) {
      if (seq === projectsReqSeq.current && err instanceof ApiError && err.status === 401) { setProjectsStatus('unauthorized'); handleError(err) }
      else if (seq === projectsReqSeq.current && isUnreachable(err)) setUnreachable(true)
    } finally {
      projectsInFlight.current = false
      if (manual) setCheckingProjects(false)
      if (projectsRefreshPending.current) {
        projectsRefreshPending.current = false
        void checkProjectsSilentlyRef.current()
      }
    }
  }, [api, applyProjectName, handleError, autoOnboarding])
  checkProjectsSilentlyRef.current = checkProjectsSilently

  function markHomeRendering(projectName: string, previousJobId: string | null) {
    const entry = { since: Date.now(), previousJobId }
    window.clearTimeout(homeRenderTimers.current[projectName])
    queuedHomeRendersRef.current = { ...queuedHomeRendersRef.current, [projectName]: entry }
    setQueuedHomeRenders(queuedHomeRendersRef.current)
    homeRenderTimers.current[projectName] = window.setTimeout(() => {
      if (queuedHomeRendersRef.current[projectName] !== entry) return
      delete homeRenderTimers.current[projectName]
      const next = { ...queuedHomeRendersRef.current }; delete next[projectName]
      queuedHomeRendersRef.current = next; setQueuedHomeRenders(next)
      setHomeRenderAnnouncement(current => current === `Rendering ${projectName}` ? '' : current)
    }, HOME_RENDER_OPTIMISTIC_MS)
    setHomeRenderAnnouncement(`Rendering ${projectName}`)
  }

  async function startProjectRender(summary: ProjectSummary) {
    const projectName = summary.name
    if (!canWriteProject(summary) || unreachable || startingHomeRendersRef.current[projectName] || startingJobsRef.current[projectName]) return
    startingHomeRendersRef.current = { ...startingHomeRendersRef.current, [projectName]: true }
    setStartingHomeRenders(startingHomeRendersRef.current)
    setHomeRenderErrors(current => { const next = { ...current }; delete next[projectName]; return next })
    setHomeRenderAnnouncement('')
    try {
      const latest = await api.project(projectName)
      const latestState = renderState(latest)
      if (latestState === 'queued' || latestState === 'running') markHomeRendering(projectName, summary.preview?.job_id ?? null)
      else if (needsRender(latestState)) {
        await api.startJob(projectName, latest.revision, 'preview')
        markHomeRendering(projectName, summary.preview?.job_id ?? null)
      }
      projectsReqSeq.current++
      void checkProjectsSilentlyRef.current()
    } catch (err) {
      setHomeRenderAnnouncement('')
      if (err instanceof ApiError && err.status === 401) {
        if (!user) { setProjects([]); setProject(null); setComparison(null); setAuthRequired(true) }
        clearHomeRenderState()
      } else if (isUnreachable(err)) setUnreachable(true)
      else {
        if (err instanceof ApiError && (err.status === 404 || err.status === 409)) void checkProjectsSilentlyRef.current()
        const message = homeRenderErrorMessage(err)
        setHomeRenderErrors(current => ({ ...current, [projectName]: message }))
      }
    } finally {
      const next = { ...startingHomeRendersRef.current }
      delete next[projectName]
      startingHomeRendersRef.current = next
      setStartingHomeRenders(next)
    }
  }

  useEffect(() => {
    let active = true
    const seq = ++projectsReqSeq.current
    setLoading(true); setError(''); setProjectsStatus(current => current === 'ready' && projectsRef.current.length ? current : 'loading')
    api.projects().then((response) => {
      if (!active || seq !== projectsReqSeq.current) return
      const items = accessibleProjects(response)
      setUnreachable(false)
      projectsRef.current = items
      setProjects(items)
      setAutoWelcome(items.length === 0)
      setProjectsStatus('ready')
      const requested = projectFromHash(window.location.hash)
      if (isProjectHomeHash(window.location.hash)) applyProjectName('')
      else if (requested && items.some(item => item.name === requested)) applyProjectName(requested)
      else missingProject()
      if (!items.length) setError('')
      setAuthRequired(false)
    }).catch((err) => { if (active && seq === projectsReqSeq.current) { setProjectsStatus(err instanceof ApiError && err.status === 401 ? 'unauthorized' : projectsRef.current.length ? 'ready' : 'failed'); handleError(err) } }).finally(() => { if (active && seq === projectsReqSeq.current) setLoading(false) })
    return () => { active = false }
  }, [api, applyProjectName, handleError, missingProject, refresh])

  useEffect(() => {
    if (projectsStatus !== 'ready' || (name && !user && projects.length > 0)) return
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') void checkProjectsSilently() }, REFRESH_INTERVAL_MS)
    return () => window.clearInterval(timer)
  }, [projectsStatus, projects.length, checkProjectsSilently, user, name])

  useEffect(() => {
    if (!showOnboarding || projectsStatus !== 'ready') return
    let active = true
    setOnboardingInfoStatus('loading')
    api.onboarding().then(info => { if (active) { setOnboardingInfo(info); setOnboardingInfoStatus('ready') } }).catch(err => {
      if (!active) return
      if (err instanceof ApiError && err.status === 401) { setProjectsStatus('unauthorized'); handleError(err) }
      else setOnboardingInfoStatus('failed')
    })
    return () => { active = false }
  }, [api, showOnboarding, projectsStatus, onboardingRetry, handleError])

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
        if (active && nameRef.current === name) { setUnreachable(false); setProject(data) }
      } catch (err) {
        let headMissing = !revision
        if (revision && err instanceof ApiError && err.status === 404) {
          try {
            await api.project(name)
          } catch (headError) {
            err = headError
            headMissing = headError instanceof ApiError && headError.status === 404
          }
        }
        if (active && nameRef.current === name) {
          if (err instanceof ApiError && err.status === 404 && headMissing) {
            active = false
            inaccessibleProject.current = name
            if (accountPanelRef.current === 'share') shareClosedByPoll.current = name
            projectsRef.current = projectsRef.current.filter(item => item.name !== name)
            setProjects(projectsRef.current)
            setComparison(null)
            setViews(current => { const next = { ...current }; delete next[name]; return next })
            setLoading(false)
            const requested = projectFromHash(window.location.hash)
            if (requested && requested !== name) applyProjectName('')
            else missingProject()
          } else {
            if (initial) setProject(null)
            handleError(err)
          }
        }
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
  }, [api, name, revision, refresh, handleError, applyProjectName, missingProject])

  useEffect(() => {
    const onHashChange = async () => {
      setAccountPanel(null)
      setHomeNotice('')
      shareClosedByPoll.current = ''
      const requested = projectFromHash(window.location.hash)
      hashLookup.current = 0
      if (requested) {
        if (inaccessibleProject.current === requested) inaccessibleProject.current = ''
        if (projectsRef.current.some(item => item.name === requested)) { if (projectsStatus !== 'loading') projectsReqSeq.current++; setOnboardingOpen(false); applyProjectName(requested); return }
        if (projectsStatus === 'loading') return
        const seq = ++projectsReqSeq.current
        hashLookup.current = seq
        try {
          const response = await api.projects()
          if (seq !== projectsReqSeq.current || projectFromHash(window.location.hash) !== requested) return
          const items = accessibleProjects(response)
          setUnreachable(false); projectsRef.current = items; setProjects(items)
          if (items.some(item => item.name === requested)) { setOnboardingOpen(false); applyProjectName(requested) }
          else missingProject()
        } catch (err) {
          if (seq !== projectsReqSeq.current || projectFromHash(window.location.hash) !== requested) return
          if (isUnreachable(err)) {
            applyProjectName(''); setOnboardingOpen(false)
            history.replaceState(null, '', `${window.location.pathname}${window.location.search}#/projects`)
          }
          handleError(err)
        } finally {
          if (hashLookup.current === seq) hashLookup.current = 0
        }
      } else if (isProjectHomeHash(window.location.hash)) {
        if (projectsStatus !== 'loading') projectsReqSeq.current++
        setFocusHome(true); setOnboardingOpen(false); applyProjectName('')
      } else missingProject()
    }
    window.addEventListener('hashchange', onHashChange)
    return () => window.removeEventListener('hashchange', onHashChange)
  }, [api, projectsStatus, applyProjectName, handleError, missingProject])

  useEffect(() => {
    setComparison(null)
    if (!name || !comparisonRevision) return
    let active = true
    api.project(name, comparisonRevision).then((data) => { if (active && nameRef.current === name) setComparison(data) }).catch((err) => { if (active && nameRef.current === name) handleError(err) })
    return () => { active = false }
  }, [api, name, comparisonRevision, handleError, refresh])

  useEffect(() => {
    if (project?.name === name && project.revision === comparisonRevision && comparisonRevision) setComparisonRevision('')
  }, [project, name, comparisonRevision])

  useEffect(() => {
    const pending = desktopRevisionFocus.current
    if (!pending) return
    if (pending.project !== name || revision !== pending.revision) { desktopRevisionFocus.current = null; return }
    if (!project) return
    if (project.name !== pending.project || project.revision !== (pending.revision || project.history[0])) return
    desktopRevisionFocus.current = null
    if (document.activeElement === document.body || document.activeElement === pending.source) {
      document.querySelector<HTMLElement>(pending.target === 'menu' ? '#menu-trigger' : '#revision-picker')?.focus()
    }
  }, [project, name, revision])

  const load = useCallback((jobId: string, file: string) => api.file(name, jobId, file), [api, name])
  const loadPreview = useCallback((projectName: string, jobId: string, file: string) => api.file(projectName, jobId, file), [api])
  const preview = project ? viewerProject(project).jobs.find(item => item.revision === project.revision && item.kind === 'preview' && item.files.length > 0) : undefined
  const layout = useLayoutView(name ? `${name}${suffix}` : '', preview?.files ?? [])
  const field = useFieldView({ api, name, storageKey: `${name}${suffix}`, revision: project?.revision ?? '', tab: accountPanel || showOnboarding ? '' : tab, canRun: canWrite, selectedNet, layout, onError: handleError })
  const components = project?.design.components ?? []
  const filtered = components.filter((part) => matchesComponent(part, search))
  const part = components.find((item) => item.ref === selected)
  const nets = useMemo(() => {
    const entries = new Map<string, { ref: string; pin: string }[]>()
    for (const component of components) for (const [pin, net] of Object.entries(component.pins ?? {})) {
      if (!net) continue
      let bucket = entries.get(net)
      if (!bucket) { bucket = []; entries.set(net, bucket) }
      bucket.push({ ref: component.ref, pin })
    }
    return entries
  }, [components])
  const chosenNet = isNetOfPlace ? '' : selectedNet
  const highlightedRefs = useMemo(() => chosenNet ? [...new Set((nets.get(chosenNet) ?? []).map((entry) => entry.ref))] : [], [chosenNet, nets])
  const markRef = (ref: string) => {
    setSelected(ref)
    if (!nets.get(selectedNet)?.some(pin => pin.ref === ref)) setSelectedNet('')
  }
  const markNet = (net: string) => {
    if (net && !nets.get(net)?.some(pin => pin.ref === selected)) setSelected('')
    setSelectedNet(net)
    setNetOfPlace(false)
    setRouteHighlight(null)
  }
  // A route belongs to the revision it was found in, so a newer revision drops it.
  const activeRoute = routeHighlight && project && routeHighlight.revision === project.revision ? routeHighlight.route : null
  const layoutRoute = routeForTab(tab, activeRoute)
  const clearRoute = () => setRouteHighlight(null)
  /** Shows a route on Layout. The Inspector opens on desktop only, and the board moves only when the route is out of view. */
  const showRoute = (route: RoutedPathResult) => {
    if (!project) return
    setRouteHighlight({ revision: project.revision, route })
    setSelectedNet('')
    setNetOfPlace(false)
    activateTab('PCB')
    const desktop = window.matchMedia('(min-width: 720px)').matches
    if (desktop) setInspectorOpen(true)
    requestAnimationFrame(() => {
      const target = desktop ? document.querySelector<HTMLElement>('#route-details > summary')
        : document.querySelector<HTMLElement>('#layout-hint button') ?? document.getElementById('measure-distance') ?? document.querySelector<HTMLElement>('.viewer-canvas')
      target?.focus()
    })
  }
  const showRouteLayer = (layer: string) => layout.setVisible([layer], true)
  const backToChecks = () => {
    const rule = activeRoute?.rule_id
    activateTab('Checks')
    setChecksRoute(rule ?? '')
  }
  /** Opens Inspect at its route section, opened if it was folded. */
  const openRouteDetails = () => {
    setInspectorOpen(true)
    requestAnimationFrame(() => {
      const details = document.getElementById('route-details') as HTMLDetailsElement | null
      if (!details) return
      details.open = true
      details.querySelector<HTMLElement>('summary')?.focus()
    })
  }
  const markPlaceNet = (net: string) => {
    if (net === selectedNet) return
    markNet(net)
    setNetOfPlace(true)
  }
  const selectRef = (ref: string) => { markRef(ref); setInspectorOpen(true) }
  const selectNet = (net: string) => { markNet(net); setInspectorOpen(true) }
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
  const activateTab = (item: string) => {
    setAccountPanel(null); setOnboardingOpen(false); setTab(item); inspectorReturnFocusRef.current = null
    if (window.matchMedia('(max-width: 719px)').matches && !['Schematic', 'PCB', '3D'].includes(item)) {
      const focusWasInInspector = !!document.activeElement?.closest('#inspector')
      setInspectorOpen(false)
      const headingIds: Record<string, string> = {
        Files: 'files-title', Checks: 'checks-title', Notes: 'notes-title', Lab: 'lab-title',
        Components: 'design-table-title-components', Nets: 'design-table-title-nets', BOM: 'design-table-title-bom',
      }
      if (focusWasInInspector) requestAnimationFrame(() => document.getElementById(headingIds[item])?.focus())
    }
    if ((extraTabs as readonly string[]).includes(item)) setOpenTabs(current => current.includes(item) ? current : [...current, item])
    if (item === 'Lab') setLabVisited(true)
    if (item === 'Notes') setNotesVisited(true)
  }
  const connectGenerator = (target: GeneratorTarget) => { setGeneratorTarget({ ...target }); activateTab('Lab') }
  const changeLimit = () => { setLimitRequest({}); activateTab('Lab') }
  const openResultsIn = (view: 'PCB' | '3D') => { field.setShownIn('PCB', true); field.setShownIn('3D', true); activateTab(view) }
  const openLabPart = (part: 'circuit' | 'firmware') => {
    if (part === 'firmware') setFirmwareRequest({})
    else setCircuitRequest({})
    activateTab('Lab')
  }
  const openChecksStage = (stage: ChecksStage = 'package') => { setChecksStageRequest({ stage }); activateTab('Checks') }
  /** Lab shows the run on display, not the one it had, and opens the Circuit part. */
  const showInLab = () => {
    if (field.shownRun) field.pickRun(field.shownRun)
    setCircuitRequest({})
    activateTab('Lab')
  }
  /** Opens the inspector at Visualization. On phones the drawers are sheets in the same place, so they close. */
  const openVisualization = () => {
    if (window.matchMedia('(max-width: 719px)').matches) { setObjectsOpen(false); setViewOpen(false) }
    setInspectorOpen(true)
    setVisualizationRequest({})
  }
  const isCanvas = ['Schematic', 'PCB', '3D'].includes(tab)
  const canvasActive = !!name && isCanvas && !showOnboarding && !accountPanel
  const drawersOpen = canvasActive && (objectsOpen || viewOpen)
  const inspectorVisible = Boolean(name && inspectorOpen && !accountPanel && !showOnboarding)
  const workspaceRef = useRef<HTMLElement>(null)
  const mainViewRef = useRef<HTMLElement>(null)
  const drawersSplit = useResizablePane({
    id: 'drawers-resize', unit: 'pixels', enabled: drawersOpen, containerRef: mainViewRef,
    measureBounds: () => drawersBounds({
      mainViewWidth: mainViewRef.current?.clientWidth ?? 0, viewportWidth: window.innerWidth,
      railWidth: mainViewRef.current?.querySelector('#tool-rail')?.getBoundingClientRect().width || readTokenPx('--w-rail', DEFAULT_RAIL_WIDTH_PX),
    }),
  })
  const inspectorSplit = useResizablePane({
    id: 'inspector-resize', unit: 'pixels', invert: true, enabled: inspectorVisible, containerRef: workspaceRef,
    measureKey: `${canvasActive}:${drawersOpen}:${Math.round(drawersSplit.hasCustomSize ? drawersSplit.value : readTokenPx('--w-drawer', DEFAULT_DRAWER_WIDTH_PX))}`,
    measureBounds: () => inspectorBounds({
      workspaceWidth: workspaceRef.current?.clientWidth ?? 0, viewportWidth: window.innerWidth,
      isCanvas: canvasActive, drawersOpen,
      railWidth: mainViewRef.current?.querySelector('#tool-rail')?.getBoundingClientRect().width || readTokenPx('--w-rail', DEFAULT_RAIL_WIDTH_PX),
      drawerWidth: drawersSplit.hasCustomSize ? drawersSplit.value : readTokenPx('--w-drawer', DEFAULT_DRAWER_WIDTH_PX),
    }),
  })
  const closeAccountPanel = () => { setAccountPanel(null); document.getElementById('menu-trigger')?.focus() }
  const goHome = () => {
    setOnboardingOpen(false); setAccountPanel(null); setMenuOpen(false); setHomeNotice(''); setHomeNoticeTone('warning')
    if (projects.length > 0) setAutoWelcome(false)
    if (!name && (accountPanel || showOnboarding)) {
      requestAnimationFrame(() => document.querySelector<HTMLElement>(projects.length ? '#project-home .page-title' : '#onboarding-title')?.focus())
    }
  }
  const openAccountPanel = (panel: 'account' | 'admin' | 'share' | 'systemNotes') => {
    shareClosedByPoll.current = ''
    if (panel === 'systemNotes') setSystemNotesVisited(true)
    setAccountPanel(panel); setMenuOpen(false)
    requestAnimationFrame(() => document.querySelector<HTMLElement>(panel === 'systemNotes' ? '#system-notes-page .page-title' : `#${panel}-panel .page-title`)?.focus())
  }
  // Drawers and Inspect are both bottom sheets on phones, so opening a drawer replaces Inspect.
  const clearPhoneSheet = () => { if (window.matchMedia('(max-width: 719px)').matches) setInspectorOpen(false) }
  useEffect(() => { sessionStorage.setItem(viewsKey, JSON.stringify(views)) }, [views, viewsKey])
  useEffect(() => { if (tab === 'Lab') setLabVisited(true) }, [tab, name])
  useEffect(() => { if (tab === 'Notes') setNotesVisited(true) }, [tab, name])
  useEffect(() => {
    if (window.matchMedia('(min-width: 1024px)').matches) {
      localStorage.setItem(inspectorKey, inspectorOpen ? 'open' : 'closed')
    }
  }, [inspectorOpen, inspectorKey])

  useEffect(() => {
    const desktop = window.matchMedia('(min-width: 1024px)')
    const resize = () => setInspectorOpen(desktop.matches && localStorage.getItem(inspectorKey) !== 'closed')
    resize()
    desktop.addEventListener('change', resize)
    return () => desktop.removeEventListener('change', resize)
  }, [inspectorKey])
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null
      if (event.key === 'Escape') {
        if (CSS.supports('selector(:popover-open)') && document.querySelector(':popover-open')) return
        if (addOpen) { setAddOpen(false); document.getElementById('add-view-trigger')?.focus() }
        else if (menuOpen) { setMenuOpen(false); document.getElementById('menu-trigger')?.focus() }
        else if (accountPanel) {
          if (accountPanel === 'systemNotes' && systemNotesEscape.current()) return
          if (!target?.closest('input, textarea, select, [contenteditable="true"]')) closeAccountPanel()
        }
        // The draft outlives its tab, so only a visible draft on Checks may take Escape; a hidden one must not swallow it.
        else if (tab === 'Checks' && document.getElementById('package-target-form') !== null && packageTargetEscape.current()) return
        else if (onboardingOpen && projects.length > 0) { setOnboardingOpen(false); document.getElementById('menu-trigger')?.focus() }
        else if (tab === 'PCB' && layout.layers.length && layout.measuring) layout.stopMeasure()
        else if (tab === 'PCB' && layout.layers.length && layout.focus) layout.clearFocus()
        else {
          const action = escapeAction({
            focusedObjects: !!target?.closest('#objects-panel'), focusedView: !!target?.closest('#view-panel'),
            hasRoute: !!layoutRoute, hasSelectedNet: !!selectedNet, hasSelection: !!selected,
            viewOpen, objectsOpen, closeInspector: inspectorOpen && window.matchMedia('(max-width: 1023px)').matches,
          })
          if (action === 'objects') { setObjectsOpen(false); document.getElementById('objects-trigger')?.focus() }
          else if (action === 'view') { setViewOpen(false); document.getElementById('view-trigger')?.focus() }
          else if (action === 'route') {
            const inInspector = !!target?.closest('#inspector')
            const inHint = !!target?.closest('#layout-hint')
            clearRoute()
            if (inInspector) document.getElementById('inspector-toggle')?.focus()
            else if (inHint) (document.getElementById('measure-distance') ?? document.getElementById('flip-board'))?.focus()
          }
          else if (action === 'net') setSelectedNet('')
          else if (action === 'selection') setSelected('')
          else if (action === 'inspector') {
            setInspectorOpen(false)
            restoreInspectorFocus(inspectorReturnFocusRef, true)
          }
        }
        return
      }
      if (target?.closest('input:not([type="checkbox"]), textarea, select, [contenteditable="true"], .lab-serial-terminal, .xterm') || event.ctrlKey || event.metaKey || event.altKey) return
      if (!name) return
      if (accountPanel && event.key !== '[' && event.key !== ']') return
      if (showOnboarding) {
        if (projects.length > 0 && (event.key === '[' || event.key === ']')) {
          const tabs = orderedTabs(openTabs)
          const offset = event.key === ']' ? 1 : -1
          activateTab(tabs[(tabs.indexOf(tab) + offset + tabs.length) % tabs.length])
        }
        return
      }
      if ((tab === 'PCB' || tab === '3D') && hasResults(field)) {
        const quantity = fieldQuantities[Number(event.key) - 1]
        if (quantity) { field.setQuantity(quantity); field.setShownIn(tab, true); return }
        const places = field.shown?.data?.header.places
        if (event.key.toLowerCase() === 'n' && places) {
          const next = placeBeside(places, field.place, event.shiftKey ? -1 : 1)
          if (next) { field.setShownIn(tab, true); choosePlace(field, next); markPlaceNet(next.net) }
          return
        }
      }
      if (tab === 'PCB' && layout.layers.length) {
        const key = event.key.toLowerCase()
        if (key === 'b' && layout.canFlip) { layout.setFlipped(!layout.flipped); return }
        if (key === 'm') { layout.measuring ? layout.stopMeasure() : layout.startMeasure(); return }
        if (key === ',' || key === '.') { layout.stepFocus(key === ',' ? -1 : 1); return }
        if ((key === 'pageup' || key === 'pagedown') && !target?.closest('#drawers, #inspector')) {
          event.preventDefault()
          const layer = key === 'pageup' ? 'F.Cu' : 'B.Cu'
          if (layout.layers.some(item => item.name === layer) && layout.focus !== layer) layout.toggleFocus(layer)
          return
        }
        if (key === '=' || key === '+' || key === '-') {
          event.preventDefault()
          document.querySelector<HTMLButtonElement>(`#zoom-controls [aria-label="Zoom ${key === '-' ? 'out' : 'in'}"]`)?.click()
          return
        }
      }
      if (event.key === '[' || event.key === ']') {
        const tabs = orderedTabs(openTabs)
        const offset = event.key === ']' ? 1 : -1
        activateTab(tabs[(tabs.indexOf(tab) + offset + tabs.length) % tabs.length])
      } else if (event.key === '/' && isCanvas) {
        event.preventDefault()
        setObjectsOpen(true)
        requestAnimationFrame(() => document.querySelector<HTMLInputElement>('#objects-panel input')?.focus())
      } else if (event.key.toLowerCase() === 'i') {
        inspectorReturnFocusRef.current = null
        setInspectorOpen(current => !current)
      }
      else if (event.key.toLowerCase() === 'f' && isCanvas) document.querySelector<HTMLButtonElement>('#zoom-controls button')?.click()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [selected, selectedNet, layoutRoute, objectsOpen, viewOpen, addOpen, menuOpen, inspectorOpen, tab, openTabs, name, isCanvas, layout, field, showOnboarding, onboardingOpen, projects.length, accountPanel])
  const findings = currentFindings(project)
  const groupedFindings = groupFindings(findings)
  const firmware = useFirmwareQualification(project, api)
  const decisions = useReleaseDecisions(project, api)
  const rawPackage = project ? revalidatePackageView(project, packageView(project), firmware, decisions.error ? null : decisions.data) : null
  const pkg = rawPackage ? { ...rawPackage, decisionStatus: decisions.error ? 'error' as const : !decisions.data || decisions.loading ? 'loading' as const : undefined } : null
  const review = useEngineeringReview(project, api, Boolean(project) && !accountPanel && !showOnboarding, checksVisits)
  const blockerCount = pkg ? releaseBlockerCount({ view: pkg, review: review.review, firmware: firmware.qualification, groupedFindings, decisions: decisions.data }) : 0
  const errorCount = errorFindingCount(groupedFindings)
  const checksRunning = project?.jobs.some(job => job.kind === 'checks' && job.revision === project.revision && (job.status === 'queued' || job.status === 'running'))
  const qualification = firmware.qualification
  const noteCount = project?.project_notes?.count ?? 0
  const shownChecksStage = activeChecksStage ?? defaultChecksStage({ review, pkg, groupedFindings })
  const kicadStatus = kicadPart({ review: review.review, status: review.status, running: !!checksRunning, now: new Date(), findingCount: groupedFindings.length, errorFindingCount: errorCount })
  const packageStatus = packagePart(pkg, { blockerCount, isStarting: startingKind === 'manufacturing' })
  const statusItems: InspectorStatusItem[] = [
    { id: 'checks', label: 'KiCad checks', badge: { text: kicadStatus.word, tone: kicadStatus.tone }, active: tab === 'Checks' && shownChecksStage !== 'package', onClick: () => openChecksStage('kicad') },
    { id: 'package', label: 'Release package', badge: { text: packageStatus.word, tone: packageStatus.tone }, active: tab === 'Checks' && shownChecksStage === 'package', onClick: () => openChecksStage('package') },
    { id: 'lab', label: 'Lab', badge: hasFailedFirmware(qualification) ? { tone: 'fail', text: 'Failed' }
      : qualification?.status === 'exception' ? { tone: 'warning', text: 'Exceptions' }
      : qualification?.status === 'pass' ? { tone: 'pass', text: 'Recorded' } : undefined, active: tab === 'Lab', onClick: () => activateTab('Lab') },
    { id: 'notes', label: 'Notes', badge: { tone: 'neutral', text: `${noteCount} ${noteCount === 1 ? 'note' : 'notes'}` }, active: tab === 'Notes', onClick: () => activateTab('Notes') },
    { id: 'files', label: 'Manufacturing files', active: tab === 'Files', onClick: () => activateTab('Files') },
    { id: 'components', label: 'Components', detail: `${components.length} ${components.length === 1 ? 'part' : 'parts'}`, active: tab === 'Components', onClick: () => activateTab('Components') },
    { id: 'nets', label: 'Nets', detail: `${nets.size} ${nets.size === 1 ? 'net' : 'nets'}`, active: tab === 'Nets', onClick: () => activateTab('Nets') },
    { id: 'bom', label: 'BOM', active: tab === 'BOM', onClick: () => activateTab('BOM') },
  ]
  const priority = ['fail', 'warning', 'info', 'pass']
  const top = statusItems.slice(0, 3).map(item => item.badge).filter(badge => badge && priority.includes(badge.tone)).sort((a, b) => priority.indexOf(a!.tone) - priority.indexOf(b!.tone))[0]
  const statusSummary: ReactNode = top ? <span className="badge" data-status={top.tone}>{top.text}</span> : undefined
  const badge = checksActionBadge({ review, blockerCount, groupedFindings })
  const canBuildPackage = !!pkg && !pkg.decisionStatus && canDisclosePackageBuild({ view: pkg, review: review.review, firmware: firmware.qualification, groupedFindings, decisions: decisions.data })
  const currentRevision = project?.history[0]
  const historicalRevision = !!currentRevision && (!!revision && revision !== currentRevision || !!project && project.revision !== currentRevision)
  const state = renderState(project)
  const noticeProps = { state, actionNotice: badge?.noticeText ?? null, unreachable, onChecks: tab === 'Checks' ? undefined : () => activateTab('Checks') }
  const renderEnabled = canWrite && !!project && !busy && !unreachable && !!currentRevision && !historicalRevision
  const renderInactive = !renderEnabled || state === 'queued' || state === 'running'
  const refreshData = () => setRefresh((value) => value + 1)
  // Saved at the head: the poll and the 200 response both show the newer project, so a stale poll cannot overwrite it.
  const handleProjectUpdated = (saved: Project) => { setProject(saved); setChecksStageRequest({ stage: 'package' }); refreshData() }
  const targetSession = usePackageTargetSession(project, api, historicalRevision, handleProjectUpdated, revision || project?.revision)
  packageTargetEscape.current = targetSession.handleEscape
  const leftProject = (projectName: string, remainingRole: 'viewer' | 'editor' | null) => {
    if (remainingRole === null && (nameRef.current === projectName || shareClosedByPoll.current === projectName)) {
      shareClosedByPoll.current = ''
      projectsRef.current = projectsRef.current.filter(item => item.name !== projectName)
      setProjects(projectsRef.current)
      if (nameRef.current === projectName) { applyProjectName(''); history.replaceState(null, '', `${window.location.pathname}${window.location.search}#/projects`) }
      setAccountPanel(null); setHomeNoticeTone('info'); setHomeNotice(`You left ${projectName}.`)
    }
    refreshData()
  }
  const projectRestored = (projectName: string) => {
    if (inaccessibleProject.current === projectName) inaccessibleProject.current = ''
    refreshData()
  }
  const archiveProject = (projectName: string) => {
    const sharing = accountPanelRef.current === 'share' && nameRef.current === projectName
    const showArchived = sharing || (accountPanelRef.current === null && shareClosedByPoll.current === projectName)
    shareClosedByPoll.current = ''
    if (nameRef.current === projectName) {
      applyProjectName('')
      if (projectFromHash(window.location.hash) === projectName) history.replaceState(null, '', `${window.location.pathname}${window.location.search}#/projects`)
    }
    if (showArchived) {
      setHomeNotice('')
      setArchivedProject(projectName)
      setAccountPanel('archived')
    }
    refreshData()
  }
  const restoreArchivedProject = (projectName: string) => {
    if (accountPanelRef.current === 'archived' && archivedProjectRef.current === projectName) {
      setAccountPanel(null)
      // Drop any list requested before the restore. pushState fires no hashchange, so only the refresh below looks the project up.
      projectsReqSeq.current++
      history.pushState(null, '', `#/projects/${encodeURIComponent(projectName)}`)
    }
    projectRestored(projectName)
  }
  const dismissAuth = () => { setAuthRequired(false); document.getElementById('menu-trigger')?.focus() }
  async function startJob(kind: string, release?: Release) {
    if (!canWrite || !project || (kind === 'preview' && (!currentRevision || historicalRevision || project.revision !== currentRevision))) return false
    const targetName = project.name
    const targetRevision = project.revision
    if (startingJobsRef.current[targetName] || startingHomeRendersRef.current[targetName]) return false
    startingJobsRef.current = { ...startingJobsRef.current, [targetName]: kind }
    setStartingJobs(startingJobsRef.current); setError('')
    try {
      const job = await api.startJob(targetName, targetRevision, kind, release)
      setProject(current => current && current.name === targetName && current.revision === targetRevision && !current.jobs.some(item => item.id === job.id)
        ? { ...current, jobs: [job, ...current.jobs] } : current)
      refreshData()
      return true
    } catch (err) { handleError(err); return false } finally {
      const next = { ...startingJobsRef.current }
      delete next[targetName]
      startingJobsRef.current = next
      setStartingJobs(next)
    }
  }
  async function runPackage(release: Release) {
    const isStarted = await startJob('manufacturing', release)
    decisions.reload()
    return isStarted
  }
  async function retryKicad(jobId: string) {
    if (!canWrite || !project) return
    const targetName = project.name
    if (startingJobsRef.current[targetName] || startingHomeRendersRef.current[targetName]) return
    startingJobsRef.current = { ...startingJobsRef.current, [targetName]: 'checks' }
    setStartingJobs(startingJobsRef.current); setError('')
    try {
      await api.retryJob(targetName, jobId)
      refreshData()
      review.retry()
    } catch (err) { handleError(err) } finally {
      const next = { ...startingJobsRef.current }
      delete next[targetName]
      startingJobsRef.current = next
      setStartingJobs(next)
    }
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
    setOnboardingOpen(false)
    setHomeNotice('')
    setHomeNoticeTone('warning')
    setAccountPanel(null)
    shareClosedByPoll.current = ''
    if (value === name) return
    applyProjectName(value, true)
  }
  function chooseRevision(value: string) {
    setActiveChecksStage(null)
    setRevision(value === currentRevision ? '' : value)
    if (tab !== 'Lab' && tab !== 'Notes') setProject(null)
  }
  const activeComparison = comparison?.name === name && comparison.revision === comparisonRevision && project?.revision !== comparisonRevision ? comparison : null
  const compareParts = activeComparison?.design.components ?? []
  const comparisonTime = activeComparison?.revision_created_at?.[comparisonRevision]
  const inspectorProject = project && comparisonTime !== undefined && project.name === activeComparison?.name
    ? { ...project, revision_created_at: { [comparisonRevision]: comparisonTime, ...project.revision_created_at } }
    : project
  const added = components.filter((item) => !compareParts.some((other) => other.ref === item.ref))
  const removed = compareParts.filter((item) => !components.some((other) => other.ref === item.ref))
  const changed = components.filter((item) => { const other = compareParts.find((p) => p.ref === item.ref); return other && JSON.stringify(item) !== JSON.stringify(other) })
  const ownedProjects = projects.filter(item => item.role === 'owner')
  const sharedProjects = projects.filter(item => item.role !== 'owner' && item.access_source !== 'workspace')
  const workspaceProjects = projects.filter(item => item.role !== 'owner' && item.access_source === 'workspace')
  const currentProjectSummary = projects.find(item => item.name === name)
  const renderTitle = updateRendersTitle({ name, canWrite, historicalRevision, unreachable })

  return <div id="trace-app">
    <header id="app-bar">
      <div className="menu-wrap">
        <button id="menu-trigger" className="icon-btn" aria-label="Open menu" aria-expanded={menuOpen} aria-controls="app-menu" onClick={() => { setMenuOpen(!menuOpen); if (!menuOpen) requestAnimationFrame(() => document.querySelector<HTMLButtonElement>('#app-menu button')?.focus()) }}><Icon name="Menu" /></button>
        {menuOpen && <div id="app-menu" className="menu">
          {name && <button className="menu-item" onClick={() => { chooseProject(''); setMenuOpen(false) }}>All projects</button>}
          <button className="menu-item" onClick={() => { refreshData(); setMenuOpen(false) }}>Refresh</button>
          {name && <>
            <div className="menu-separator" />
            <div id="menu-project" role="group" aria-labelledby="menu-project-label">
              <div id="menu-project-label" className="menu-label">Project</div>
              {project && <label id="mobile-revision"><span className="sr-only">Revision</span>
                <RevisionSelect className="mobile-revision-select" project={project} value={revision || project.revision} onChange={value => { chooseRevision(value); setMenuOpen(false); requestAnimationFrame(() => document.getElementById('menu-trigger')?.focus()) }} />
              </label>}
              <button className="menu-item" disabled={renderInactive} title={renderTitle} onClick={() => { void startJob('preview'); setMenuOpen(false) }}>Update renders</button>
              <button className="menu-item" disabled={!canWrite || !project || busy} onClick={() => { void startJob('checks'); setMenuOpen(false) }}>Run checks</button>
              <button className="menu-item" onClick={() => { activateTab('Files'); setMenuOpen(false); requestAnimationFrame(() => document.querySelector<HTMLElement>('#files-package-card button, #job-files-filter')?.focus()) }}>Manufacturing files</button>
              <button className="menu-item" onClick={() => { setAccountPanel(null); setOnboardingOpen(false); setSelected(''); setSelectedNet(''); setInspectorOpen(true); setProjectRequest({}); setMenuOpen(false) }}>Project details</button>
              {user && <button className="menu-item" onClick={() => openAccountPanel('share')}>Share project…</button>}
            </div>
          </>}
          {!user && <>
            <div className="menu-separator" />
            <div id="menu-connection" role="group" aria-labelledby="menu-connection-label">
              <div id="menu-connection-label" className="menu-label">Connection</div>
              <button className="menu-item" onClick={() => { setAuthRequired(true); setMenuOpen(false) }}>Connection token…</button>
            </div>
          </>}
          <div className="menu-separator" />
          <div id="menu-agents" role="group" aria-labelledby="menu-agents-label">
            <div id="menu-agents-label" className="menu-label">Agents</div>
            <button className="menu-item" onClick={() => { setAccountPanel(null); setOnboardingOpen(true); setMenuOpen(false); requestAnimationFrame(() => document.getElementById('onboarding-title')?.focus()) }}>Connect AI harness…</button>
            <button id="menu-system-notes" className="menu-item" onClick={() => openAccountPanel('systemNotes')}>System notes…</button>
          </div>
          {user && <>
            <div className="menu-separator" />
            <div id="menu-account" role="group" aria-labelledby="menu-account-label">
              <div id="menu-account-label" className="menu-label">Account</div>
              <button className="menu-item" onClick={() => openAccountPanel('account')}>Account…</button>
              {user.site_role === 'admin' && <button className="menu-item" onClick={() => openAccountPanel('admin')}>Administration…</button>}
              <button className="menu-item" onClick={() => { setMenuOpen(false); logout() }}>Sign out</button>
            </div>
          </>}
          <div className="menu-separator" />
          <div className="menu-label">Appearance</div>
          <div id="theme-switch" className="segmented" role="group" aria-label="Appearance">
            <button aria-pressed={preference === 'system'} onClick={() => setThemePreference('system')}>Auto</button>
            <button aria-pressed={preference === 'dark'} onClick={() => setThemePreference('dark')}>Dark</button>
            <button aria-pressed={preference === 'light'} onClick={() => setThemePreference('light')}>Light</button>
          </div>
        </div>}
      </div>
      <a id="brand-home" className="brand" href="#/projects" aria-label="Trace, all projects" aria-current={!name ? 'page' : undefined} onClick={goHome}><LogoMark size={18} /><strong>Trace</strong></a>{name && <><span className="sr-only">{name} {tabLabel(tab)}</span><span className="separator" />
      <label className="compact-label"><span className="sr-only">Project</span><select className="field-quiet" value={name} onChange={(e) => chooseProject(e.target.value)}>{!projects.length && <option value="">No projects</option>}{user ? <>{ownedProjects.length > 0 && <optgroup label="My projects">{ownedProjects.map(item => <option key={item.name} value={item.name}>{item.name}</option>)}</optgroup>}{sharedProjects.length > 0 && <optgroup label="Shared with me">{sharedProjects.map(item => <option key={item.name} value={item.name}>{item.name}</option>)}</optgroup>}{workspaceProjects.length > 0 && <optgroup label="Open to all members">{workspaceProjects.map(item => <option key={item.name} value={item.name}>{item.name}</option>)}</optgroup>}</> : projects.map(item => <option key={item.name} value={item.name}>{item.name}</option>)}</select></label>
      {user && (role === 'viewer' || role === 'editor') && <span className="badge" data-status="neutral" data-variant="tag">{role === 'viewer' ? 'Viewer' : 'Editor'}</span>}
      {project && <label className="revision-label"><span className="sr-only">Revision</span><RevisionSelect id="revision-picker" className="field-quiet" project={project} value={revision || project.revision} onChange={value => { desktopRevisionFocus.current = { project: name, revision: value === currentRevision ? '' : value, source: document.activeElement, target: 'revision' }; chooseRevision(value) }} /></label>}</>}
      <div className="top-actions" data-home={!name}><span id="render-status" role="status">{(name || unreachable) && <RenderNotice {...noticeProps} announceUpdated />}</span>{name && <UpdateRendersButton state={state} starting={startingKind === 'preview'} enabled={renderEnabled} visible={canWrite && !historicalRevision && state !== 'ready' && state !== 'idle'} title={renderTitle} onRun={() => void startJob('preview')} />}</div>
    </header>
    {!!name && <ViewTabs tab={tab} openTabs={openTabs} checksBadge={badge} noteCount={project?.project_notes?.count} overlayActive={Boolean(accountPanel) || showOnboarding} onLabSwitchHost={setLabSwitchHost}
      addOpen={addOpen} inspectorOpen={inspectorVisible} onActivate={activateTab}
      onClose={item => { setAccountPanel(null); setOpenTabs(current => current.filter(value => value !== item)); if (tab === item) setTab('Schematic') }}
      onAddOpen={open => { setAddOpen(open); if (open) requestAnimationFrame(() => document.querySelector<HTMLButtonElement>('#add-view-menu button')?.focus()) }}
      onInspector={() => {
        inspectorReturnFocusRef.current = null
        if (accountPanel || showOnboarding) {
          setAccountPanel(null); setOnboardingOpen(false); setInspectorOpen(true)
        } else setInspectorOpen(!inspectorOpen)
      }} />}
    {error && <div id="error-banner" className="banner" data-tone="error" role="alert"><span>{error}</span><button className="btn" data-variant="ghost" onClick={() => setError('')}>Dismiss</button></div>}
    {!!name && <div id="render-status-banner" className={hasRenderNotice(noticeProps) ? 'banner' : 'sr-only'} data-tone={unreachable || state === 'failed' ? 'error' : state === 'ready' ? 'warning' : 'info'} role="status"><RenderNotice {...noticeProps} /></div>}
    {authRequired && <form id="auth-form" className="banner" data-tone="info" onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); dismissAuth() } }} onSubmit={(event) => { event.preventDefault(); setToken(tokenDraft); setAuthRequired(false); setRefresh((n) => n + 1) }}><label>Bearer token <input type="password" value={tokenDraft} onChange={(e) => setTokenDraft(e.target.value)} autoComplete="off" /></label><button className="btn" data-variant="primary" type="submit">Connect</button><button className="btn" data-variant="ghost" type="button" onClick={dismissAuth}>Cancel</button></form>}
    <span id="package-target-status" className="sr-only" aria-live="polite">{targetSession.statusMessage}</span>
    <main id="workspace" ref={workspaceRef} style={inspectorSplit.hasCustomSize ? { '--inspector-size': `${inspectorSplit.value}px` } as CSSProperties : undefined}>
      <section id="main-view" ref={mainViewRef} style={drawersSplit.hasCustomSize ? { '--drawer-size': `${drawersSplit.value}px` } as CSSProperties : undefined} data-canvas={canvasActive} aria-label={accountPanel ? accountPanelLabels[accountPanel] : showOnboarding ? projects.length ? 'Connect AI harness' : 'Welcome to Trace' : !name ? 'Projects' : `${tab} view`}>
        {!name && projects.length > 0 && <ProjectHome accountMode={!!user} noticeTone={homeNoticeTone} projects={projects} load={loadPreview} focusName={focusName} focusOnMount={focusHome && !accountPanel && !showOnboarding} onFocusConsumed={() => { setFocusName(''); setFocusHome(true) }} notice={homeNotice} hidden={!!accountPanel || showOnboarding} onUpdateRender={startProjectRender} startingRenders={startingHomeRenders} queuedRenders={queuedHomeRenders} renderErrors={homeRenderErrors} renderAnnouncement={homeRenderAnnouncement} unreachable={unreachable} />}
        {accountPanel === 'account' && user && <AccountPanel email={user.email} onClose={closeAccountPanel} onProjectRestored={projectRestored} />}
        {accountPanel === 'admin' && user && <AdminPanel currentUserId={user.id} onClose={closeAccountPanel} />}
        {accountPanel === 'share' && name && user && <SharePanel name={name} currentUserId={user.id} listRole={role} listDirectRole={currentProjectSummary?.direct_role} listAccessSource={currentProjectSummary?.access_source} listGeneralAccess={currentProjectSummary?.general_access} onClose={closeAccountPanel} onChanged={refreshData} onArchived={archiveProject} onLeft={leftProject} />}
        {accountPanel === 'archived' && <ArchivedPanel name={archivedProject} onClose={closeAccountPanel} onRestored={restoreArchivedProject} />}
        {systemNotesVisited && <div id="system-notes-view" hidden={accountPanel !== 'systemNotes'}><SystemNotesPage api={api} isOpen={accountPanel === 'systemNotes'} hasAccounts={!!user} onClose={closeAccountPanel} escapeRef={systemNotesEscape} /></div>}
        {!accountPanel && <>
        {canvasActive && <ToolRail objectsOpen={objectsOpen} viewOpen={viewOpen}
          onObjects={() => { setObjectsOpen(!objectsOpen); clearPhoneSheet(); if (!objectsOpen) requestAnimationFrame(() => document.querySelector<HTMLInputElement>('#objects-panel input')?.focus()) }}
          onView={() => { setViewOpen(!viewOpen); clearPhoneSheet(); if (!viewOpen) requestAnimationFrame(() => document.querySelector<HTMLElement>('#view-options select, #view-options input, #view-options button')?.focus()) }}
          onBom={() => activateTab('BOM')} onReview={() => activateTab('Checks')} />}
        {canvasActive && <Drawers objectsOpen={objectsOpen} viewOpen={viewOpen} components={components}
          filtered={filtered} selected={selected} selectedNet={selectedNet} search={search} nets={nets} onSearch={setSearch}
          onSelect={selectRef} onNet={selectNet} onViewPanel={setViewPanel} onCloseObjects={() => { setObjectsOpen(false); document.getElementById('objects-trigger')?.focus() }} onCloseView={() => { setViewOpen(false); document.getElementById('view-trigger')?.focus() }} />}
        {drawersOpen && drawersSplit.active && <ResizeHandle id="drawers-resize" controls="drawers" direction="horizontal" ariaLabel="Resize drawers" value={drawersSplit.value} defaultValue={drawersSplit.defaultValue} min={drawersSplit.min} max={drawersSplit.max} valueUnit="pixels" onResize={drawersSplit.onResize} onResizeTo={drawersSplit.onResizeTo} onResizeEnd={drawersSplit.onResizeEnd} onResizeCancel={drawersSplit.onResizeCancel} onResizeReset={drawersSplit.onResizeReset} />}
        {showOnboarding && <>{!projects.length && homeNotice && <div className="banner" data-tone={homeNoticeTone} role="status">{homeNotice}</div>}<Onboarding info={onboardingInfo} infoStatus={onboardingInfoStatus} signInAvailable={!!user} checkingProjects={checkingProjects} browserOrigin={window.location.origin} onRetryInfo={() => setOnboardingRetry(value => value + 1)} onRefreshProjects={() => void checkProjectsSilently(true)} onClose={onboardingOpen && !autoOnboarding && projects.length > 0 ? () => { setOnboardingOpen(false); requestAnimationFrame(() => document.getElementById('menu-trigger')?.focus()) } : undefined} /></>}
        {!showOnboarding && !(!name && projects.length > 0) && (loading && !project ? <div className="empty-state">{name ? 'Loading project…' : 'Loading projects…'}</div> : !project ? error || unreachable ? <div className="empty-state"><strong className="empty-state-title">Could not load projects</strong><span>Check the connection and try again.</span><button className="btn" data-variant="secondary" onClick={refreshData}>Retry</button></div> : <div className="empty-state">{projects.length ? 'Select a project to begin.' : 'No projects available.'}</div> : <>
          {historicalRevision && <div className="banner" data-tone="warning">Viewing {formatRevision(project, project.revision)}. <button className="btn" data-variant="link" onClick={() => { desktopRevisionFocus.current = { project: name, revision: '', source: document.activeElement, target: window.matchMedia('(max-width: 719px)').matches ? 'menu' : 'revision' }; chooseRevision('') }}>Return to latest</button></div>}
          {activeComparison && <div id="comparison-summary" className="banner" data-tone="info"><span>Compared with {formatRevision(inspectorProject, activeComparison.revision)}: {added.length} added, {removed.length} removed, {changed.length} changed</span>{([...added, ...removed, ...changed].length > 0) && <span>{[...added, ...removed, ...changed].map((item) => item.ref).join(', ')}</span>}</div>}
          {canvasActive && <Viewer tab={tab} project={viewerProject(project)} selected={selected} onSelect={selectRef} onMark={markRef} selectedNet={selectedNet} chosenNet={chosenNet} onNet={selectNet} layout={layout} latest={!historicalRevision} load={load} highlightedRefs={highlightedRefs} viewPanel={viewOpen ? viewPanel : null} field={field} canRun={canWrite} onConnectGenerator={connectGenerator} onOpenResults={openVisualization} route={activeRoute} inspectorOpen={inspectorOpen} onRouteDetails={openRouteDetails} onClearRoute={clearRoute} renderState={state} renderStarting={startingKind === 'preview'} unreachable={unreachable} onUpdateRenders={() => void startJob('preview')} />}
          {(tab === 'Components' || tab === 'Nets' || tab === 'BOM') &&
            <DesignTable key={`${name}:${tab}`} projectName={`${name}${suffix}`} kind={tab} components={components} onSelect={(ref) => { selectRef(ref); setTab('PCB') }} onNet={selectNet} />}
          {tab === 'Checks' && <Checks
            key={`${name}:${project.revision}`}
            stageRequest={checksStageRequest}
            initialRouteRule={checksRoute}
            groups={groupedFindings}
            notes={project.design.notes}
            revision={project.revision}
            candidateSource={{ project: name, load: api.boardCandidates }}
            pkg={pkg}
            review={review}
            project={project}
            api={api}
            firmware={firmware}
            decisions={decisions}
            targetSession={targetSession}
            requestedRevision={revision || project.revision}
            busy={busy}
            packageStarting={startingKind === 'manufacturing'}
            onStageChange={setActiveChecksStage}
            readOnly={!canWrite}
            running={project.jobs.some(job => job.kind === 'checks' && job.revision === project.revision && (job.status === 'queued' || job.status === 'running'))}
            onRun={() => void startJob('checks')}
            onRetryKicad={jobId => void retryKicad(jobId)}
            onRunPackage={runPackage}
            onDownload={(jobId, file) => void download(jobId, file)}
            onOpenLab={openLabPart}
            onSelect={ref => { selectRef(ref); setTab('PCB') }}
            onShowRoute={showRoute}
            onChooseRevision={chooseRevision}
          />}
          {tab === 'Files' && <FilesPanel project={project} pkg={pkg} requestedRevision={revision || project.revision} busy={startingKind === 'manufacturing'} disabled={busy} canWrite={canWrite}
            canBuildPackage={canBuildPackage} openBlockerCount={blockerCount} onOpenChecks={openChecksStage} onRunPackage={runPackage} onDownload={(jobId, file) => void download(jobId, file)} />}
        </>)}
        </>}
        {project && labVisited && <div id="lab-view" hidden={!!accountPanel || tab !== 'Lab' || showOnboarding}><Lab project={project} api={api} onError={handleError} requestedRevision={revision || project.revision} canWrite={canWrite} storageKey={`${name}${suffix}`} partSwitchHost={labSwitchHost}
          active={tab === 'Lab' && !accountPanel && !showOnboarding} field={field} layout={layout} load={load} selected={selected} onSelect={markRef} selectedNet={selectedNet} chosenNet={chosenNet} onNet={markNet} onPlaceNet={markPlaceNet} onOpen={openResultsIn} generatorTarget={generatorTarget} limitRequest={limitRequest} circuitRequest={circuitRequest} firmwareRequest={firmwareRequest} onChangeLimit={changeLimit} onInspectorRun={handleInspectorRun} onOpenRunDetails={openLabRunDetails} /></div>}
        {!!name && notesVisited && <div id="notes-view" hidden={!project || !!accountPanel || tab !== 'Notes' || showOnboarding}><Notes key={name} name={name} change={project?.project_notes?.change} history={project?.history ?? []} revisionCreatedAt={project?.revision_created_at} viewed={project?.revision} canWrite={canWrite} api={api} onRevision={chooseRevision} onSystemNotes={() => openAccountPanel('systemNotes')} /></div>}
      </section>
      {inspectorVisible && inspectorSplit.active && <ResizeHandle id="inspector-resize" controls="inspector" direction="horizontal" ariaLabel="Resize Inspector" value={inspectorSplit.value} defaultValue={inspectorSplit.defaultValue} min={inspectorSplit.min} max={inspectorSplit.max} valueUnit="pixels" onResize={inspectorSplit.onResize} onResizeTo={inspectorSplit.onResizeTo} onResizeEnd={inspectorSplit.onResizeEnd} onResizeCancel={inspectorSplit.onResizeCancel} onResizeReset={inspectorSplit.onResizeReset} flexGutter />}
      {inspectorVisible && <Inspector project={inspectorProject} part={part} selected={selected} requestedRevision={revision} storageKey={`trace-inspector-sections${suffix}`}
        selectedNet={selectedNet} nets={nets} comparisonRevision={comparisonRevision}
        onClose={closeInspector} labRunDetails={tab === 'Lab' ? labRunInspector : null} labRunRequest={labRunRequest} onClear={() => { setSelected(''); setSelectedNet('') }}
        onNet={selectNet} onSelect={selectRef} onCompare={setComparisonRevision} onRevision={chooseRevision}
        activeTab={tab} statusItems={statusItems} statusSummary={statusSummary} onShowLayout={() => activateTab('PCB')}
        visualizationRequest={visualizationRequest} projectRequest={projectRequest}
        route={layoutRoute ? {
          route: layoutRoute,
          hiddenLayers: hiddenRouteLayers(layoutRoute, layout),
          onShowLayer: showRouteLayer,
          onClear: clearRoute,
          onBack: backToChecks,
        } : null}
        fieldDetails={tab === 'PCB' || tab === '3D' ? {
          field, tab, canRun: canWrite, onPlaceNet: markPlaceNet, onOpenLab: showInLab, onChangeLimit: changeLimit,
          hasKicad: tab === '3D' || (layout.layers.length > 0 && !!field.result && field.result.revision === project?.revision),
        } : undefined} />}
      {!inspectorOpen && canvasActive && project && <button id="inspector-peek" className="icon-btn" aria-label="Open inspector" onClick={() => setInspectorOpen(true)}><Icon name="Inspect" /> <MetaRow items={[project.name, `${project.design.width} × ${project.design.height} mm`, `${project.design.layers} layers`]} /></button>}
    </main>
  </div>
}

initTheme()
createRoot(document.getElementById('root')!).render(<AccountGate>{(user, logout) => <App key={user?.id ?? 'local'} user={user} logout={logout} />}</AccountGate>)
