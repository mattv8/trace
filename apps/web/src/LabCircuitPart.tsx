import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { CSSProperties, FormEvent, ReactNode } from 'react'
import { ApiError } from './api'
import type { createApi } from './api'
import { FieldStatus } from './FieldStatus'
import { LabBench } from './LabBench'
import type { BenchBoard } from './LabBench'
import { LabFields } from './LabFields.tsx'
import { numberRows, retainGeneralSettings, validSettings } from './labFields'
import { LabGenerator } from './LabGenerator.tsx'
import { LabGeneratorCaveat, LabGeneratorResult } from './LabGeneratorResult.tsx'
import { LabScope } from './LabScope.tsx'
import { ResizeHandle } from './ResizeHandle'
import { GUTTER_PX, labCircuitSidebarBounds, labEventsStackBounds, labNewSimulationBounds, labResultListBounds, labScopeHeightBounds } from './panelSizes'
import { useContainerWidthBand, useResizablePane } from './useResizablePane'
import { LabStimulusLine, stimulusSummary } from './LabFirmware.tsx'
import { CheckRows, LabDiagnostics } from './LabReview.tsx'
import { LabCircuitModel } from './LabCircuitModel'
import { LabResultList } from './LabResultList'
import { benchResult, cacheReport, expectedSummary, firstResult, freshResults, loadReport, matchRun, reportDiagnostics, storedCopies, withExpected } from './labCircuitState'
import { checkWords, comparisonLine, faultReplayNotice, previousResult, resultTitle, SOURCE_WORDS } from './labResults'
import { relativeTime } from './labRuns'
import { readLabState, writeLabState } from './labPart'
import { MetaRow } from './MetaRow'
import { Icon } from './EditorShell'
import { useLabGenerator } from './useLabGenerator'
import { useMedia } from './useMedia'
import type { GeneratorPad } from './useLabGenerator'
import type { LabInfo, LabReport, LabResultSummary, LabSettings, LabStoredResult } from './lab'
import type { FirmwareLoad, OpenTrace } from './labFirmware'
import { classifyStimulus } from './labFirmwareGuard'
import { isCurrentLabRevision } from './firmwareLive'
import type { Project } from './types'
import './LabCircuitPart.css'

/** From these widths on, the sidebar stands beside the results, and the events beside the scope. */
const SIDEBAR_BESIDE_PX = 960
const EVENTS_BESIDE_PX = 880

type LabCircuitPartProps = {
  project: Project
  api: ReturnType<typeof createApi>
  onError: (error: unknown) => void
  revision: string
  canWrite: boolean
  firmware: FirmwareLoad | null
  onShowTrace: (trace: OpenTrace, opener: HTMLElement) => void
  onLabel: (label: string) => void
  storageKey: string
  onCount: (count: number) => void
  generatorTarget?: GeneratorPad | null
  board: BenchBoard
}

function retainedSettings(info: LabInfo, previous: LabSettings): LabSettings {
  return Object.fromEntries(Object.entries(info.defaults).map(([key, fallback]) => {
    let value = previous[key] ?? fallback
    const range = numberRows(info).find((field) => field.key === key)
    if (range && String(value).trim() && Number.isFinite(Number(value))) {
      value = Math.min(range.max, Math.max(range.min, Number(value)))
    }
    return [key, value]
  }))
}

const modelFidelities = ['spice', 'analytical', 'behavioral', 'unsupported']
const modelCountLabels: Record<string, string> = { spice: 'SPICE', analytical: 'analytical', behavioral: 'behavioral', unsupported: 'not modeled' }
const statusLabels: Record<string, string> = { partial: 'Partial', simulated: 'Simulated', unavailable: 'Unavailable' }

function modelCounts(models: LabInfo['models']) {
  const unknown = [...new Set(models.map((model) => model.fidelity as string).filter((fidelity) => !modelFidelities.includes(fidelity)))]
  return [...modelFidelities, ...unknown].map((fidelity) => ({
    fidelity,
    count: models.filter((model) => model.fidelity === fidelity).length,
    label: modelCountLabels[fidelity] ?? fidelity,
  }))
}

type ModelCount = ReturnType<typeof modelCounts>[number]
const isMissingModel = ({ fidelity, count }: ModelCount) => fidelity === 'unsupported' && count > 0

function ModelCounts({ models }: { models: ModelCount[] }) {
  return <span className="lab-summary-counts"><span className="muted">Models</span>{models.map(model =>
    <span key={model.fidelity} className={isMissingModel(model) ? 'lab-warning' : undefined}>{model.count} {model.label}</span>)}</span>
}

function naturalContentHeight(container: Element | null): number {
  if (!(container instanceof HTMLElement)) return 0
  const style = getComputedStyle(container)
  const padY = (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0)
  const gapY = parseFloat(style.rowGap) || 0
  const children = [...container.children].filter((child): child is HTMLElement => child instanceof HTMLElement && getComputedStyle(child).display !== 'none')
  const childrenHeight = children.reduce((sum, child) => {
    const childStyle = getComputedStyle(child)
    return sum + child.offsetHeight + (parseFloat(childStyle.marginTop) || 0) + (parseFloat(childStyle.marginBottom) || 0)
  }, 0)
  const gaps = children.length > 1 ? gapY * (children.length - 1) : 0
  return Math.max(0, Math.round(padY + childrenHeight + gaps))
}

/** On a phone the board comes before what identifies the run. */
function RunDetails({ isFolded, children }: { isFolded: boolean; children: ReactNode }) {
  return isFolded ? <details id="lab-run-details" className="lab-run-details"><summary>Run details</summary>{children}</details> : children
}

export function LabCircuitPart({ project, api, onError, revision, canWrite, firmware, onShowTrace, onLabel, storageKey, onCount, generatorTarget, board }: LabCircuitPartProps) {
  const identity = `${project.name}\0${revision}`
  const current = useRef(identity)
  const epoch = useRef(0)
  if (current.current !== identity) {
    current.current = identity
    epoch.current++
  }
  const previous = useRef<{ profile: LabInfo['profile']; settings: LabSettings } | null>(null)
  const [infoState, setInfoState] = useState<{ identity: string; info: LabInfo } | null>(null)
  const [settings, setSettings] = useState<LabSettings>({})
  const [resultState, setResultState] = useState<Pick<LabStoredResult, 'report' | 'additional_diagnostics'> & { identity: string; sent: LabSettings; limitationsOpen?: boolean } | null>(null)
  const [noticeState, setNoticeState] = useState<{ identity: string; text: string } | null>(null)
  const [inspectError, setInspectError] = useState('')
  const [runError, setRunError] = useState('')
  const [running, setRunning] = useState(false)
  const [retry, setRetry] = useState(0)
  const [list, setList] = useState<LabResultSummary[]>([])
  const [listLoading, setListLoading] = useState(true)
  const [listError, setListError] = useState('')
  const [listRetry, setListRetry] = useState(0)
  const [selected, setSelected] = useState('')
  const [displayedId, setDisplayedId] = useState('')
  const [detailBusy, setDetailBusy] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [detailRetry, setDetailRetry] = useState(0)
  const [madeRun, setMadeRun] = useState(false)
  const [formOpen, setFormOpen] = useState<boolean | null>(null)
  const [seen] = useState(() => readLabState(storageKey).seenCircuit)
  const [expected, setExpected] = useState<LabResultSummary | null>(null)
  const madeHere = useRef(new Set<string>())
  const cache = useRef(new Map<string, LabReport>())
  const pendingRun = useRef<{ settings: LabSettings; report: LabReport } | null>(null)
  const justRunId = useRef('')
  const initialized = useRef(false)
  const listEpoch = useRef(0)
  const detailEpoch = useRef(0)
  const rootRef = useRef<HTMLDivElement>(null)
  const resultsRef = useRef<HTMLDivElement>(null)
  const layoutRef = useRef<HTMLDivElement>(null)
  const sidebarRef = useRef<HTMLDivElement>(null)
  const simSummaryRef = useRef<HTMLElement>(null)
  const resultContentRef = useRef<HTMLDivElement>(null)
  const scopeEventsPaneRef = useRef<HTMLDivElement>(null)
  const [scopeEventsHost, setScopeEventsHost] = useState<HTMLDivElement | null>(null)
  const showScopeEventsHost = useCallback((host: HTMLDivElement | null) => {
    scopeEventsPaneRef.current = host
    setScopeEventsHost(host)
  }, [])
  const focusAfterRun = useRef<HTMLElement | null>(null)
  const info = infoState?.identity === identity ? infoState.info : null
  const result = resultState?.identity === identity ? resultState : null

  useEffect(() => {
    writeLabState(storageKey, { seenCircuit: new Date().toISOString() })
  }, [storageKey])

  useEffect(() => {
    setList([])
    setListLoading(true)
    setListError('')
    setSelected('')
    setDisplayedId('')
    setFormOpen(null)
    initialized.current = false
    pendingRun.current = null
    setExpected(null)
    justRunId.current = ''
    cache.current = new Map()
    madeHere.current = new Set()
  }, [identity])

  useEffect(() => {
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    let visibleBefore = false
    async function refresh() {
      if (!active || document.hidden || rootRef.current?.closest('[hidden]')) return
      const request = ++listEpoch.current
      try {
        const next = await api.labResults(project.name)
        if (!active || request !== listEpoch.current) return
        setList(next)
        setListError('')
        setListLoading(false)
        onCount(next.filter(item => item.revision === revision).length)
        setFormOpen(current => current === null ? !next.some(item => item.revision === revision) : current)
        if (pendingRun.current) {
          const found = matchRun(storedCopies(next, pendingRun.current.report), revision, pendingRun.current.settings)
          if (found) {
            cache.current = cacheReport(cache.current, found.id, pendingRun.current.report)
            justRunId.current = found.id
            setDisplayedId(found.id)
          }
          pendingRun.current = null
          setExpected(null)
          if (found) madeHere.current.add(found.id)
          initialized.current = true
          setSelected(found?.id ?? '')
        } else if (!initialized.current) {
          initialized.current = true
          setSelected(firstResult(next, revision) ?? '')
        }
      } catch (error) {
        if (!active || request !== listEpoch.current) return
        setListLoading(false)
        setListError(error instanceof Error ? error.message : 'Request failed')
        setFormOpen(current => current ?? true)
      }
    }
    function checkVisibility() {
      const visible = !document.hidden && !!rootRef.current && !rootRef.current.closest('[hidden]')
      if (visible && !visibleBefore) void refresh()
      visibleBefore = visible
    }
    function tick() {
      if (!active) return
      if (!document.hidden && !rootRef.current?.closest('[hidden]')) void refresh()
      timer = setTimeout(tick, 10000)
    }
    const observer = new MutationObserver(checkVisibility)
    let node: HTMLElement | null = rootRef.current
    while (node) { observer.observe(node, { attributes: true, attributeFilter: ['hidden'] }); node = node.parentElement }
    document.addEventListener('visibilitychange', checkVisibility)
    checkVisibility()
    timer = setTimeout(tick, 10000)
    return () => {
      active = false
      listEpoch.current++
      observer.disconnect()
      document.removeEventListener('visibilitychange', checkVisibility)
      if (timer) clearTimeout(timer)
    }
  }, [api, project.name, revision, identity, onCount, listRetry])

  useEffect(() => {
    const request = ++detailEpoch.current
    setDetailError('')
    if (!selected) { setDetailBusy(false); return }
    if (selected === justRunId.current) {
      justRunId.current = ''
      setDetailBusy(false)
      return
    }
    const cached = cache.current.get(selected)
    if (!cached) {
      setResultState(null)
      setDisplayedId('')
    }
    setDetailBusy(true)
    loadReport(selected, {
      cached,
      fetch: id => api.labResult(project.name, id),
      show: ({ report, additional_diagnostics }) => {
        if (request !== detailEpoch.current || current.current !== identity) return
        cache.current = cacheReport(cache.current, selected, report)
        setResultState({ identity, report, additional_diagnostics, sent: report.settings })
        setDisplayedId(selected)
      },
    }).catch((error: unknown) => {
      if (request !== detailEpoch.current || current.current !== identity) return
      const message = error instanceof ApiError && error.status === 404 ? 'This result is no longer stored.' : error instanceof Error ? error.message : 'Request failed'
      setDetailError(cached ? `${message} Showing the saved report only. Later fault notices could not be checked.` : message)
    }).finally(() => {
      if (request === detailEpoch.current && current.current === identity) setDetailBusy(false)
    })
    return () => { detailEpoch.current++ }
  }, [api, project.name, identity, selected, detailRetry])

  useEffect(() => {
    let active = true
    current.current = identity
    setInfoState(null)
    setInspectError('')
    setRunError('')
    setRunning(false)
    api.labInspect(project.name, revision).then((next) => {
      if (!active || current.current !== identity) return
      if (next.revision !== revision) throw new Error('Lab models returned for a different revision.')
      let nextSettings: LabSettings = { ...next.defaults }
      let nextNotice = ''
      if (next.profile === 'general') {
        const retained = retainGeneralSettings(next, previous.current?.profile === next.profile ? previous.current.settings : {})
        nextSettings = retained.settings
        nextNotice = retained.notice ?? ''
      } else if (previous.current?.profile === next.profile) {
        nextSettings = retainedSettings(next, previous.current.settings)
      }
      previous.current = { profile: next.profile, settings: nextSettings }
      setSettings(nextSettings)
      setNoticeState(nextNotice ? { identity, text: nextNotice } : null)
      setInfoState({ identity, info: next })
      onLabel(next.label)
    }).catch((error: unknown) => {
      if (!active || current.current !== identity) return
      if (error instanceof ApiError && error.status === 401) onError(error)
      else setInspectError(error instanceof Error ? error.message : 'Request failed')
    })
    return () => {
      active = false
      if (current.current === identity) { current.current = ''; epoch.current++ }
    }
  }, [api, project.name, revision, identity, onError, retry, onLabel])

  useEffect(() => {
    if (running || !focusAfterRun.current) return
    const target = focusAfterRun.current
    focusAfterRun.current = null
    if (target.isConnected && !target.closest('[hidden]')) target.focus({ preventScroll: true })
  }, [running])

  const nets = [...new Set(project.design.components.flatMap((component) => Object.values(component.pins ?? {})))].sort()
  const updateSettings = (next: LabSettings) => {
    setSettings(next)
    setNoticeState(null)
    setRunError('')
    if (info) previous.current = { profile: info.profile, settings: next }
  }

  const signal = useLabGenerator({ project, info, settings, request: generatorTarget, onOpen: () => setFormOpen(true), onSettings: updateSettings })
  const canRunSettings = !!info && validSettings(info, settings, nets) && signal.ready

  async function run(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canWrite || !info || running || !isCurrentLabRevision(revision, project.revision, project.history) || !canRunSettings) return
    const sent = { ...settings, ...signal.runSettings() }
    numberRows(info).forEach(({ key }) => { sent[key] = Number(sent[key]) })
    const requestIdentity = identity
    const requestEpoch = ++epoch.current
    const isCurrent = () => current.current === requestIdentity && epoch.current === requestEpoch
    focusAfterRun.current = event.currentTarget.contains(document.activeElement) ? document.activeElement as HTMLElement : null
    setRunning(true)
    setRunError('')
    try {
      const report = await api.labRun(project.name, revision, sent)
      if (!isCurrent()) return
      if (report.revision !== revision) throw new Error('Lab result returned for a different revision.')
      setResultState({ identity: requestIdentity, report, sent })
      setDisplayedId('')
      detailEpoch.current++
      setSelected('')
      setMadeRun(true)
      const generatorRefused = signal.readRefusal(report)
      pendingRun.current = { settings: report.settings, report }
      setExpected(expectedSummary(report, new Date().toISOString()))
      setListRetry(value => value + 1)
      if (!generatorRefused && window.matchMedia('(max-width: 719px)').matches && !resultsRef.current?.closest('[hidden]')) resultsRef.current?.scrollIntoView({ block: 'start' })
    } catch (error) {
      if (!isCurrent()) return
      if (error instanceof ApiError && error.status === 401) onError(error)
      else setRunError(error instanceof Error ? error.message : 'Request failed')
    } finally {
      if (isCurrent()) setRunning(false)
    }
  }

  const report = result?.report
  const stimulus = report ? classifyStimulus(report.stimulus, report.status) : null
  const differences = result && Object.entries(report!.settings)
    .filter(([key, value]) => result.sent[key] !== value)
    .map(([key, value]) => `${key} ${result.sent[key]} → ${value}`)
  const general = info?.profile === 'general'
  const { field } = board
  const { selectResult } = field
  const shownResult = useMemo(() => {
    const result = general ? benchResult(displayedId, report) : null
    return result && { ...result, corner: String(report!.settings.corner) }
  }, [general, displayedId, report])
  // Before the browser paints, so that a new report never stands beside the fields of an earlier one.
  useLayoutEffect(() => selectResult(shownResult), [selectResult, shownResult])
  const hasBench = general && !!report && report.status !== 'unavailable'
  const canHaveFields = !!displayedId || !!expected
  const shownList = (expected ? withExpected(list, expected) : list).map(item => item.id === field.result?.id && field.state ? { ...item, fields: field.state } : item)
  const noBenches = general && !info.benches?.length
  const staleRevision = !isCurrentLabRevision(revision, project.revision, project.history)
  const notice = noticeState?.identity === identity ? noticeState.text : ''
  const reportIsCurrent = !report || report.revision === revision
  const coverage = report?.coverage ?? (reportIsCurrent ? info?.coverage : undefined)
  const unverifiedCount = Array.isArray(coverage?.unverified) ? coverage.unverified.length : 0
  const unverifiedModels = (reportIsCurrent && !!info?.models.some(model => model.verified === false)) || unverifiedCount > 0
  const statusLabel = report && (report.status === 'simulated' && general && unverifiedModels ? 'Simulated (unverified models)' : statusLabels[report.status] ?? report.status)
  const statusTone = report && (report.status === 'simulated' ? (general ? 'warning' : 'pass') : report.status === 'partial' ? 'warning' : 'neutral')
  const shown = (key: string) => String(report?.settings[key] ?? result?.sent[key] ?? '—')
  const diagnostics = reportDiagnostics(running ? null : result, info)
  const shownDiagnostics = diagnostics.filter(item => !((running || !result) && noBenches && item.code === 'NO_BENCH'))
  const shownLimitations = !report ? [] : general && report.status === 'unavailable' ? report.limitations.filter(item => !shownDiagnostics.some(diagnostic => diagnostic.message === item)) : report.limitations
  const hasLimitations = !running && shownLimitations.length > 0
  const limitationsOpen = result?.limitationsOpen ?? (report?.status === 'unavailable')
  const runDescribedBy = [noBenches && 'lab-no-benches', staleRevision && 'lab-run-reason', !canWrite && 'lab-viewer-reason', !signal.ready && 'lab-generator-reason'].filter(Boolean).join(' ') || undefined
  const selectedSummary = shownList.find(item => item.id === displayedId)
  const faultCase = !running && report ? (report.fault_case ?? selectedSummary?.fault_case) : undefined
  const comparison = selectedSummary && selectedSummary.revision === revision ? comparisonLine(previousResult(shownList, selectedSummary), selectedSummary) : ''
  const fresh = freshResults(shownList.filter(item => item !== expected), seen, madeHere.current)
  const noSidebar = info?.profile === 'unsupported' && !list.length && !listLoading && !listError
  const isPhone = useMedia('(max-width: 719px)')
  const models = report && report.revision === revision && info ? modelCounts(info.models) : []
  const layoutBand = useContainerWidthBand(layoutRef, SIDEBAR_BESIDE_PX, Boolean(info) && !noSidebar)
  const isStackedLayout = layoutBand === 'narrow'
  const hasNonBenchScope = Boolean(info && report && report.status !== 'unavailable' && !hasBench)
  const scopeBand = useContainerWidthBand(resultContentRef, EVENTS_BESIDE_PX, hasNonBenchScope)
  const isNarrowScope = scopeBand === 'narrow'
  const eventCount = report?.events.length ?? 0
  const hasNarrowEvents = hasNonBenchScope && isNarrowScope && eventCount > 0
  const sidebarSplit = useResizablePane({
    id: 'lab-circuit-sidebar-resize', unit: 'pixels', enabled: Boolean(info) && !noSidebar, containerRef: layoutRef,
    measureBounds: () => labCircuitSidebarBounds({ containerWidth: layoutRef.current?.clientWidth ?? 0 }),
  })
  const simSplit = useResizablePane({
    id: 'lab-new-simulation-resize', unit: 'pixels', enabled: Boolean(info) && !noSidebar && info?.profile !== 'unsupported' && formOpen === true,
    containerRef: layoutRef, observeRef: sidebarRef, measureKey: `${formOpen === true}:${isStackedLayout}:${Boolean(signal.generator)}:${info?.profile ?? ''}`,
    measureCurrent: () => sidebarRef.current?.querySelector('#lab-settings')?.getBoundingClientRect().height ?? 0,
    measureBounds: () => {
      const panel = layoutRef.current?.closest('#lab-panel')
      const header = panel?.querySelector('#lab-header')
      const headerHeight = header instanceof HTMLElement ? header.offsetHeight + GUTTER_PX : 0
      const budgetHeight = panel instanceof HTMLElement ? Math.max(0, panel.clientHeight - headerHeight) : 0
      const contentHeight = naturalContentHeight(sidebarRef.current?.querySelector('#lab-settings') ?? null)
      return labNewSimulationBounds({
        containerWidth: layoutRef.current?.clientWidth ?? 0, budgetHeight, summaryHeight: simSummaryRef.current?.offsetHeight ?? 35,
        viewportWidth: window.innerWidth, viewportHeight: window.innerHeight, contentHeight,
      })
    },
  })
  const resultListSplit = useResizablePane({
    id: 'lab-result-list-resize', unit: 'pixels', enabled: Boolean(info) && !noSidebar && isStackedLayout,
    containerRef: layoutRef, observeRef: sidebarRef, measureKey: `${shownList.length}:${listLoading}:${isStackedLayout}:${formOpen === true}`,
    measureCurrent: () => sidebarRef.current?.querySelector('#lab-result-list')?.getBoundingClientRect().height ?? 0,
    measureBounds: () => {
      const listEl = sidebarRef.current?.querySelector('#lab-result-list')
      const headerEl = listEl?.querySelector('.pane-header')
      const scrollEl = listEl?.querySelector('.lab-result-scroll')
      const headerHeight = headerEl instanceof HTMLElement ? headerEl.offsetHeight : 35
      const contentHeight = scrollEl instanceof HTMLElement ? headerHeight + naturalContentHeight(scrollEl) + 2 : 0
      return labResultListBounds({ containerWidth: layoutRef.current?.clientWidth ?? 0, viewportWidth: window.innerWidth, viewportHeight: window.innerHeight, contentHeight })
    },
  })
  const scopeHeightSplit = useResizablePane({
    id: 'lab-scope-height-resize', storageId: 'lab-scope-height-resize:scope', unit: 'pixels', enabled: hasNonBenchScope, containerRef: resultContentRef,
    measureKey: `${Boolean(info)}:${report?.revision ?? ''}:${report?.status ?? ''}:${hasBench}`,
    measureCurrent: () => resultContentRef.current?.querySelector('#lab-scope-grid')?.getBoundingClientRect().height ?? 0,
    measureBounds: () => labScopeHeightBounds({ containerWidth: resultContentRef.current?.clientWidth ?? 0, viewportWidth: window.innerWidth, viewportHeight: window.innerHeight }),
  })
  const scopeEventsSplit = useResizablePane({
    id: 'lab-events-stack-resize', unit: 'pixels', enabled: hasNarrowEvents, containerRef: resultContentRef,
    measureKey: `${hasNarrowEvents}:${eventCount}`,
    measureCurrent: () => (scopeEventsPaneRef.current?.querySelector('#lab-events') ?? scopeEventsPaneRef.current)?.getBoundingClientRect().height ?? 0,
    measureBounds: () => labEventsStackBounds({ containerWidth: resultContentRef.current?.clientWidth ?? 0, viewportWidth: window.innerWidth }),
  })
  const layoutSizes = {
    ...(sidebarSplit.hasCustomSize && { '--lab-sidebar-size': `${sidebarSplit.value}px` }),
    ...(resultListSplit.hasCustomSize && { '--lab-result-list-height': `${resultListSplit.value}px` }),
  } as CSSProperties
  const checks = checkWords((report?.checks ?? []).reduce((counts, check) => {
    counts[check.status]++
    return counts
  }, { fail: 0, unknown: 0, pass: 0 }))

  return <div ref={rootRef}>
    {!info && <div id="lab-run-summary" aria-live="polite" />}
    {inspectError ? <div role="alert" className="banner" data-tone="error">{inspectError} <button className="btn" data-variant="ghost" type="button" onClick={() => setRetry((value) => value + 1)}>Retry</button></div> : !info ? <div className="empty-state" data-inline>Loading lab models…</div> : <>
      <div id="lab-layout" className="lab-layout" ref={layoutRef} data-single-column={noSidebar || undefined}
        data-resizable={!noSidebar && sidebarSplit.active ? 'true' : undefined}
        data-list-resizable={!noSidebar && resultListSplit.active ? 'true' : undefined}
        data-list-resized={!noSidebar && resultListSplit.hasCustomSize ? 'true' : undefined}
        style={noSidebar ? undefined : layoutSizes}>
        {!noSidebar && <div id="lab-circuit-sidebar" className="lab-circuit-sidebar" ref={sidebarRef}
          data-sim-resizable={info.profile !== 'unsupported' && formOpen === true && simSplit.active ? 'true' : undefined}
          data-sim-resized={info.profile !== 'unsupported' && formOpen === true && simSplit.hasCustomSize ? 'true' : undefined}
          style={info.profile !== 'unsupported' && formOpen === true && simSplit.hasCustomSize ? { '--lab-settings-height': `${simSplit.value}px` } as CSSProperties : undefined}>
        {info.profile !== 'unsupported' && formOpen !== null && <details id="lab-new-simulation" className="details-panel" open={formOpen} onToggle={event => setFormOpen(event.currentTarget.open)}><summary ref={simSummaryRef}>New simulation</summary><form id="lab-settings" noValidate onSubmit={(event) => void run(event)}><fieldset disabled={running}><legend>Settings</legend><LabFields info={info} settings={settings} nets={nets} onChange={updateSettings} />{noBenches && <p className="empty-state" data-inline id="lab-no-benches">This design has no testbenches. Add one to the simulation spec to run the Lab.</p>}{general && <p className="muted" id="lab-settings-notice" aria-live="polite">{notice}</p>}{signal.generator && signal.bench && <LabGenerator generator={signal.generator} bench={signal.bench} refusal={signal.refusal} onChange={signal.change} />}</fieldset><div id="lab-settings-footer" className="lab-settings-footer"><button className="btn lab-run" data-variant="primary" type="submit" disabled={!canWrite || running || staleRevision || !canRunSettings} aria-describedby={runDescribedBy}>{running ? 'Running…' : general ? 'Run bench' : info.fields.some((field) => field.key === 'scenario') ? 'Run scenario' : 'Run analysis'}</button>{!canWrite && <p id="lab-viewer-reason" className="muted">Viewers cannot run simulations.</p>}{staleRevision && <p id="lab-run-reason" className="muted">Lab runs only on the current revision. Switch to latest to run.</p>}{!signal.ready && <p id="lab-generator-reason" className="muted">{signal.blockedReason}</p>}</div></form></details>}
        {info.profile !== 'unsupported' && formOpen === true && simSplit.active && <ResizeHandle id="lab-new-simulation-resize" controls="lab-new-simulation" direction="vertical" ariaLabel="Resize new simulation and result list" value={simSplit.value} defaultValue={simSplit.defaultValue} min={simSplit.min} max={simSplit.max} valueUnit="pixels" onResize={simSplit.onResize} onResizeTo={simSplit.onResizeTo} onResizeEnd={simSplit.onResizeEnd} onResizeCancel={simSplit.onResizeCancel} onResizeReset={simSplit.onResizeReset} />}
        <LabResultList results={shownList} revision={revision} selected={expected ? expected.id : selected} fresh={fresh} loading={listLoading} error={listError} unsupported={info.profile === 'unsupported'} showsFields={general} onSelect={id => { if (!id) return; pendingRun.current = null; setExpected(null); initialized.current = true; setMadeRun(false); setSelected(id) }} onRetry={() => setListRetry(value => value + 1)} />
        </div>}
        {!noSidebar && resultListSplit.active && <ResizeHandle id="lab-result-list-resize" controls="lab-result-list" direction="vertical" ariaLabel="Resize result list and results" value={resultListSplit.value} defaultValue={resultListSplit.defaultValue} min={resultListSplit.min} max={resultListSplit.max} valueUnit="pixels" onResize={resultListSplit.onResize} onResizeTo={resultListSplit.onResizeTo} onResizeEnd={resultListSplit.onResizeEnd} onResizeCancel={resultListSplit.onResizeCancel} onResizeReset={resultListSplit.onResizeReset} />}
        {!noSidebar && sidebarSplit.active && <ResizeHandle id="lab-circuit-sidebar-resize" controls="lab-circuit-sidebar" direction="horizontal" ariaLabel="Resize simulation sidebar" value={sidebarSplit.value} defaultValue={sidebarSplit.defaultValue} min={sidebarSplit.min} max={sidebarSplit.max} valueUnit="pixels" onResize={sidebarSplit.onResize} onResizeTo={sidebarSplit.onResizeTo} onResizeEnd={sidebarSplit.onResizeEnd} onResizeCancel={sidebarSplit.onResizeCancel} onResizeReset={sidebarSplit.onResizeReset} stickyGrip />}
        <div id="lab-results" ref={resultsRef} aria-busy={running || detailBusy}>
          <section id="lab-result-header" className="panel" hidden={!running && !report && !comparison && !shownDiagnostics.length}>
            <div id="lab-run-summary" aria-live="polite">
              {running ? 'Running…' : report ? <>
                <div className="panel-header">
                  <strong>{selectedSummary ? resultTitle(selectedSummary) : 'Simulation result'}</strong>
                  <span className="lab-status">
                    <span className="badge" data-status={statusTone} data-variant="tag">{statusLabel}</span>
                    {report.generator && <span className="badge" data-status="neutral" data-variant="tag">Exploratory</span>}
                    {hasLimitations && <button id="lab-limitations-toggle" type="button" className="icon-btn"
                      aria-label="Simulation limitations" aria-expanded={limitationsOpen} aria-controls="lab-limitations"
                      title="Simulation limitations" onClick={() => setResultState(current =>
                        current && current === result ? { ...current, limitationsOpen: !limitationsOpen } : current
                      )}><Icon name="Info" /></button>}
                  </span>
                  {selectedSummary && <span className="muted"><MetaRow items={[SOURCE_WORDS[selectedSummary.source], relativeTime(selectedSummary.created, new Date())]} /></span>}
                </div>
                <RunDetails isFolded={isPhone}>
                  <div className="lab-summary-facts"><span><span className="muted">Engine</span> {report.engine}{report.version ? ` ${report.version}` : ''}</span>{general && <><span><span className="muted">Bench</span> <span className="mono">{shown('bench')}</span></span><span data-lab-meta="corner" className="lab-meta-corner"><span className="muted">Corner</span> <span className="mono">{shown('corner')}</span></span></>}<span><span className="muted">Revision</span> <span className="mono">{report.revision.slice(0, 12)}</span></span>{report.waveform_sha256 && <span><span className="muted">Waveform</span> <span className="mono" title={report.waveform_sha256}>{report.waveform_sha256.slice(0, 12)}</span></span>}</div>
                  {isPhone && models.length > 0 && <ModelCounts models={models} />}
                </RunDetails>
                <div className="lab-summary-counts">{checks.map(count => <span key={count}>{count}</span>)}{isPhone ? models.filter(isMissingModel).map(({ count, label }) => <span key={label} className="lab-warning">{count} {label}</span>) : models.length > 0 && <ModelCounts models={models} />}</div>
                {madeRun && <span className="sr-only">{`Run complete: ${statusLabel}, ${checks.join(', ')}${stimulus ? `, stimulus ${stimulusSummary(stimulus)}` : ''}.`}</span>}
              </> : null}
            </div>
            {!running && hasBench && <div id="lab-field-status">{canHaveFields ? <FieldStatus field={field} canRun={canWrite} /> : <p className="muted">This result is not stored, so it has no fields.</p>}</div>}
            {!running && report && <LabGeneratorResult report={report} onReuse={signal.bench ? () => signal.reuse(report.settings) : undefined} />}
            {faultCase && <div id="lab-fault-replay" className="banner" data-tone="warning">{faultReplayNotice(faultCase)}</div>}
            {hasLimitations && <div id="lab-limitations" className="lab-limitations" role="region"
              aria-labelledby="lab-limitations-title" hidden={!limitationsOpen}>
              <h3 id="lab-limitations-title" className="section-title">Limitations</h3>
              <ul id="lab-limitations-list">{shownLimitations.map((item, index) => <li key={`${item}-${index}`}>{item}</li>)}</ul>
            </div>}
            {comparison && <p id="lab-comparison" className="muted">{comparison}</p>}
            {!!differences?.length && <div className="banner" data-tone="info">Server adjusted: {differences.join(', ')}</div>}
            {stimulus && <LabStimulusLine stimulus={stimulus} load={firmware} onShowTrace={onShowTrace} />}
            <LabDiagnostics key={displayedId} diagnostics={shownDiagnostics} showsAll={!report || report.status === 'unavailable'} />
          </section>
          {report && report.revision !== revision && <div className="banner" data-tone="info">This result used revision {report.revision.slice(0, 12)}, before the latest design change. It may not hold now.</div>}
          {detailError && <div role="alert" className="banner" data-tone="error">{detailError} <button className="btn" data-variant="link" type="button" onClick={() => setDetailRetry(value => value + 1)}>Retry</button></div>}
          {runError && <div role="alert" className="banner" data-tone="error">{runError} <button className="btn" data-variant="ghost" type="button" onClick={() => setRunError('')}>Dismiss</button></div>}
          <div id="lab-result-content" ref={resultContentRef} className={running ? 'lab-previous' : undefined}
            data-scope-resized={scopeHeightSplit.hasCustomSize ? 'true' : undefined}
            style={scopeHeightSplit.hasCustomSize ? { '--lab-scope-height': `${scopeHeightSplit.value}px` } as CSSProperties : undefined}>
            {report ? <>
              {report.status === 'partial' && <div className="banner" data-tone="warning">Partial result. Some parts use simplified or no models; passing checks cover only the modeled behavior. <button type="button" className="btn" data-variant="link" onClick={() => { const details = document.getElementById('lab-about-model') as HTMLDetailsElement | null; if (details) details.open = true; document.getElementById('lab-models')?.scrollIntoView({ block: 'start' }) }}>View models</button></div>}
              {hasBench
                ? <LabBench board={board} report={report} canHaveFields={canHaveFields} storageKey={storageKey} project={project} canRun={canWrite} onConnectGenerator={signal.connect} />
                : report.status !== 'unavailable' && <LabScope report={report} eventsHost={isNarrowScope ? scopeEventsHost : undefined} />}
              {scopeHeightSplit.active && <ResizeHandle id="lab-scope-height-resize" controls="lab-scope-grid" direction="vertical" ariaLabel={hasNarrowEvents ? 'Resize scope and events' : 'Resize scope and checks'} value={scopeHeightSplit.value} defaultValue={scopeHeightSplit.defaultValue} min={scopeHeightSplit.min} max={scopeHeightSplit.max} valueUnit="pixels" onResize={scopeHeightSplit.onResize} onResizeTo={scopeHeightSplit.onResizeTo} onResizeEnd={scopeHeightSplit.onResizeEnd} onResizeCancel={scopeHeightSplit.onResizeCancel} onResizeReset={scopeHeightSplit.onResizeReset} flexGutter />}
              {!hasBench && isNarrowScope && <div id="lab-scope-events" ref={showScopeEventsHost} data-resized={scopeEventsSplit.hasCustomSize || undefined}
                style={scopeEventsSplit.hasCustomSize ? { '--lab-events-stack-height': `${scopeEventsSplit.value}px` } as CSSProperties : undefined} />}
              {hasNarrowEvents && scopeEventsSplit.active && <ResizeHandle id="lab-events-stack-resize" controls="lab-events" direction="vertical" ariaLabel="Resize events and checks" value={scopeEventsSplit.value} defaultValue={scopeEventsSplit.defaultValue} min={scopeEventsSplit.min} max={scopeEventsSplit.max} valueUnit="pixels" onResize={scopeEventsSplit.onResize} onResizeTo={scopeEventsSplit.onResizeTo} onResizeEnd={scopeEventsSplit.onResizeEnd} onResizeCancel={scopeEventsSplit.onResizeCancel} onResizeReset={scopeEventsSplit.onResizeReset} flexGutter />}
              <section id="lab-checks" className="panel"><h2 className="section-title">Lab checks <span className="muted"><MetaRow items={checks} /></span></h2><LabGeneratorCaveat report={report} /><CheckRows checks={report.checks} general={general} empty={report.status !== 'unavailable'} /></section>
            </> : <div className="panel"><div className="empty-state" data-inline>{info.profile === 'unsupported' ? 'No circuit model for this revision.' : `Set inputs and run. Results apply to revision ${revision.slice(0, 12)}.`}</div></div>}
            <LabCircuitModel info={info} coverage={report?.coverage ?? info.coverage} />
          </div>
        </div>
      </div>
    </>}
  </div>
}
