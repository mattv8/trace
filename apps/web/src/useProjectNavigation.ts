import { useCallback, useRef, useState, type Dispatch, type RefObject, type SetStateAction } from 'react'
import { ApiError, isProjectHomeHash, isUnreachable, projectFromHash, type createApi } from './api'
import { sortProjects } from './projectHome'
import type { ProjectSummary } from './types'

type Setter<T> = Dispatch<SetStateAction<T>>
type ProjectsStatus = 'loading' | 'ready' | 'unauthorized' | 'failed'
type AccountPanel = 'account' | 'share' | 'archived' | 'admin' | 'systemNotes' | null

interface NavigationOptions {
  api: ReturnType<typeof createApi>
  autoOnboarding: boolean
  projectsStatus: ProjectsStatus
  projectsRef: RefObject<ProjectSummary[]>
  nameRef: RefObject<string>
  inaccessibleProject: RefObject<string>
  shareClosedByPoll: RefObject<string>
  accountPanelRef: RefObject<AccountPanel>
  archivedProjectRef: RefObject<string>
  applyProjectName: (name: string, updateHash?: boolean) => void
  missingProject: () => void
  handleError: (error: unknown) => void
  setProjects: Setter<ProjectSummary[]>
  setProjectsStatus: Setter<ProjectsStatus>
  setOnboardingOpen: Setter<boolean>
  setAutoWelcome: Setter<boolean>
  setFocusName: Setter<string>
  setFocusHome: Setter<boolean>
  setUnreachable: Setter<boolean>
  setLoading: Setter<boolean>
  setError: Setter<string>
  setAuthRequired: Setter<boolean>
  setAccountPanel: Setter<AccountPanel>
  setHomeNotice: Setter<string>
  setArchivedProject: Setter<string>
  setRefresh: Setter<number>
}

export function useProjectNavigation(options: NavigationOptions) {
  const { api, autoOnboarding, projectsStatus, projectsRef, nameRef, inaccessibleProject, shareClosedByPoll,
    accountPanelRef, archivedProjectRef, applyProjectName, missingProject, handleError, setProjects,
    setProjectsStatus, setOnboardingOpen, setAutoWelcome, setFocusName, setFocusHome, setUnreachable,
    setLoading, setError, setAuthRequired, setAccountPanel, setHomeNotice, setArchivedProject, setRefresh } = options
  const projectsReqSeq = useRef(0)
  const projectsInFlight = useRef(false)
  const projectsRefreshPending = useRef(false)
  const hashLookup = useRef(0)
  const [checkingProjects, setCheckingProjects] = useState(false)
  const checkProjectsSilentlyRef = useRef<(manual?: boolean) => Promise<void>>(async () => {})
  const accessibleProjects = (items: ProjectSummary[]) => {
    const inaccessible = inaccessibleProject.current
    if (!inaccessible) return items
    if (!items.some(item => item.name === inaccessible)) inaccessibleProject.current = ''
    return items.filter(item => item.name !== inaccessible)
  }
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

  const loadProjects = () => {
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
  }

  const pollProjects = ({ name, hasUser, projectCount, intervalMs }: { name: string; hasUser: boolean; projectCount: number; intervalMs: number }) => {
    if (projectsStatus !== 'ready' || (name && !hasUser && projectCount > 0)) return
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') void checkProjectsSilently() }, intervalMs)
    return () => window.clearInterval(timer)
  }

  const listenForHashChanges = () => {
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
  }

  const projectRestored = (projectName: string) => {
    if (inaccessibleProject.current === projectName) inaccessibleProject.current = ''
    setRefresh(value => value + 1)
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
    setRefresh(value => value + 1)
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

  return { projectsReqSeq, checkingProjects, checkProjectsSilently, checkProjectsSilentlyRef, loadProjects, pollProjects, listenForHashChanges, projectRestored, archiveProject, restoreArchivedProject }
}
