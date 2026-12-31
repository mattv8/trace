import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { CSSProperties, FormEvent, MutableRefObject, PointerEvent, RefObject } from 'react'
import { ApiError } from './api'
import type { createApi } from './api'
import { LabBench } from './LabBench'
import type { BenchBoard } from './LabBench'
import { LabChecks } from './LabChecks'
import { LabStressAdvisories, stressSummaryCounts } from './LabStressAdvisories'
import { LabCampaigns } from './LabCampaigns'
import { LabFields } from './LabFields.tsx'
import { numberRows, retainGeneralSettings, validSettings } from './labFields'
import { LabGenerator } from './LabGenerator.tsx'
import { LabLimit, LabLimitForm, useSharedLimit } from './LabLimit'
import { LabOpenRuns } from './LabOpenRuns.tsx'
import { LabScope } from './LabScope.tsx'
import { ResizeHandle } from './ResizeHandle'
import { labCircuitSidebarBounds, labEventsStackBounds, labNewSimulationBounds, labResultListBounds, labScopeHeightBounds } from './panelSizes'
import { useContainerWidthBand, useResizablePane } from './useResizablePane'
import { stimulusSummary } from './LabFirmware.tsx'
import { splitDiagnostics } from './LabReview.tsx'
import { LabResultHeader, tallyRow, type ResultLine } from './LabResultHeader'
import { EMPTY_NOTES, type LabCircuitInspectorData, type ModelLine, type Tone } from './LabCircuitRunDetails'
import { LabCircuitModel } from './LabCircuitModel'
import { LabResultList } from './LabResultList'
import { formatRevision } from './RevisionSelect'
import { benchResult, freshResults, reportDiagnostics, withExpected } from './labCircuitState'
import { isOpen, runEntries } from './labOpenRuns'
import type { LabRunSession, LabRunSessionState } from './labRunSession'
import { awaitedText } from './openRunTexts'
import { useLabResultHints } from './labResultHint'
import { checkWords, comparisonLine, previousResult, resultTitle, SOURCE_WORDS, tallyChecks } from './labResults'
import { relativeTime } from './labRuns'
import { readLabState, writeLabState } from './labPart'
import { useLabGenerator } from './useLabGenerator'
import type { GeneratorPad } from './useLabGenerator'
import type { LabInfo, LabReport, LabSettings, LabSimulationSpec, TraceDisplayMeta } from './lab'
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
  onCircuitRun?: (data: LabCircuitInspectorData | null) => void
  onOpenRunDetails?: () => void
  storageKey: string
  onCount: (count: number) => void
  generatorTarget?: GeneratorPad | null
  limitRequest: object | null
  board: BenchBoard
  session: LabRunSession
  runs: LabRunSessionState
  /** Called when a result is shown because its run ended. */
  whenShown: MutableRefObject<(report: LabReport, wasQuick: boolean) => void>
  /** This part is the open one, on whichever tab. */
  isOpenPart: boolean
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

const modelFidelities = ['spice', 'analytical', 'behavioral', 'unsupported', 'port']
const modelCountLabels: Record<string, string> = { spice: 'SPICE', analytical: 'analytical', behavioral: 'behavioral', unsupported: 'not modeled', port: 'pin map only' }
const statusLabels: Record<string, string> = { partial: 'Partial', simulated: 'Simulated', unavailable: 'Unavailable' }
const PROTECTED_PATH_STATES: Record<number, string> = { 0: 'off', 1: 'slewing', 2: 'on', 3: 'limiting', 4: 'reverse_blocked', 5: 'fault_latched', 6: 'retry_wait' }

export function probeMetadata(info: LabInfo | null, benchId: string | number | undefined): Record<string, TraceDisplayMeta> {
  const probes = info?.benches?.find(bench => bench.id === benchId)?.probes ?? []
  return Object.fromEntries(probes.flatMap<[string, TraceDisplayMeta]>(probe => {
    if (probe.kind === 'device_current' && probe.ref && probe.observable) return [[probe.id, { direction: `Positive: from the board into ${probe.ref} (${probe.observable})` }]]
    if (probe.kind === 'current' && probe.source) return [[probe.id, { direction: `Positive: reference direction through ${probe.source} (+ to − branch)` }]]
    if (probe.kind !== 'device_state') return []
    const model = info?.models.find(item => item.ref === probe.ref)
    const stateLabels = probe.observable === 'state'
      ? (model?.state_codes ?? (model?.model === 'protected_path' ? PROTECTED_PATH_STATES : undefined))
      : undefined
    return stateLabels ? [[probe.id, { stateLabels: Object.fromEntries(Object.entries(stateLabels).map(([code, label]) => {
      const words = label.replace(/_/g, ' ')
      return [code, words.charAt(0).toUpperCase() + words.slice(1)]
    })) }]] : []
  }))
}

/** The models a result used, without the kinds it had none of. An unmodeled part is flagged. */
function modelsInUse(models: LabInfo['models']): ModelLine[] {
  const unknown = [...new Set(models.map((model) => model.fidelity as string).filter((fidelity) => !modelFidelities.includes(fidelity)))]
  return [...modelFidelities, ...unknown]
    .map((fidelity) => ({ fidelity, count: models.filter((model) => model.fidelity === fidelity).length, label: modelCountLabels[fidelity] ?? fidelity }))
    .filter(({ count }) => count > 0)
    .map(({ fidelity, count, label }) => ({ label, count, missing: fidelity === 'unsupported' }))
}

function statusTag(report: LabReport, general: boolean, unverifiedModels: boolean): { label: string; tone: Tone } {
  const simulatedUnverified = report.status === 'simulated' && general && unverifiedModels
  return {
    label: simulatedUnverified ? 'Simulated (unverified models)' : statusLabels[report.status] ?? report.status,
    tone: report.status === 'simulated' ? (general ? 'warning' : 'pass') : report.status === 'partial' ? 'warning' : 'neutral',
  }
}

// Outlives this part, so that an old request does not open the form again.
const answeredLimitRequests = new WeakSet<object>()

/** Hears of every use of an element, but not of a finger that only scrolls the page. */
function useTouches(onTouch: () => void) {
  const finger = useRef<number | null>(null)
  return {
    onKeyDownCapture: onTouch,
    onPointerDownCapture: ({ pointerType, pointerId }: PointerEvent) => {
      if (pointerType === 'touch') finger.current = pointerId
      else onTouch()
    },
    onPointerUpCapture: ({ pointerId }: PointerEvent) => { if (finger.current === pointerId) onTouch() },
    onPointerCancelCapture: () => { finger.current = null },
  }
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

type NewSimulationFormProps = {
  info: LabInfo
  formOpen: boolean
  onToggle: (open: boolean) => void
  summaryRef: RefObject<HTMLElement | null>
  settings: LabSettings
  nets: string[]
  onChange: (settings: LabSettings) => void
  onSubmit: (event: FormEvent<HTMLFormElement>) => void
  signal: ReturnType<typeof useLabGenerator>
  general: boolean
  noBenches: boolean
  notice: string
  canWrite: boolean
  staleRevision: boolean
  canRunSettings: boolean
  starting: LabRunSessionState['starting']
  runDescribedBy: string | undefined
  isOpenPart: boolean
  limitS: number | null
  isChangingLimit: boolean
  onChangingLimit: (isChanging: boolean) => void
  onSaveLimit: LabRunSession['saveLimit']
}

/** The new-simulation details and its form. The limit form stays beside the settings, so that Enter in the limit input starts no simulation. */
function NewSimulationForm({ info, formOpen, onToggle, summaryRef, settings, nets, onChange, onSubmit, signal, general, noBenches, notice, canWrite, staleRevision, canRunSettings, starting, runDescribedBy, isOpenPart, limitS, isChangingLimit, onChangingLimit, onSaveLimit }: NewSimulationFormProps) {
  return <details id="lab-new-simulation" className="details-panel" open={formOpen} onToggle={event => onToggle(event.currentTarget.open)}><summary ref={summaryRef}>New simulation</summary><form id="lab-settings" noValidate onSubmit={onSubmit}><fieldset><legend>Settings</legend><LabFields info={info} settings={settings} nets={nets} onChange={onChange} />{noBenches && <p className="empty-state" data-inline id="lab-no-benches">This design has no testbenches. Add one to the simulation spec to run the Lab.</p>}{general && <p className="muted" id="lab-settings-notice" aria-live="polite">{notice}</p>}{signal.generator && signal.bench && <LabGenerator generator={signal.generator} bench={signal.bench} refusal={signal.refusal} onChange={signal.change} />}</fieldset><div id="lab-settings-footer" className="lab-settings-footer"><button className="btn lab-run" data-variant="primary" type="submit" disabled={!canWrite || staleRevision || !canRunSettings} aria-disabled={!!starting || undefined} aria-describedby={runDescribedBy}>{starting && !starting.again ? 'Running…' : general ? 'Run bench' : info.fields.some((field) => field.key === 'scenario') ? 'Run scenario' : 'Run analysis'}</button>{!canWrite && <p id="lab-viewer-reason" className="muted">Viewers cannot run simulations.</p>}{staleRevision && <p id="lab-run-reason" className="muted">Lab runs only on the current revision. Switch to latest to run.</p>}{!signal.ready && <p id="lab-generator-reason" className="muted">{signal.blockedReason}</p>}{general && isOpenPart && <LabLimit limitS={limitS} canChange={canWrite} isChanging={isChangingLimit} onChanging={onChangingLimit} onSave={onSaveLimit} />}</div></form></details>
}

export function LabCircuitPart({ project, api, onError, revision, canWrite, firmware, onShowTrace, onCircuitRun, onOpenRunDetails, storageKey, onCount, generatorTarget, limitRequest, board, session, runs, whenShown, isOpenPart }: LabCircuitPartProps) {
  const identity = `${project.name}\0${revision}`
  const previous = useRef<{ profile: LabInfo['profile']; settings: LabSettings } | null>(null)
  const [infoState, setInfoState] = useState<{ identity: string; info: LabInfo } | null>(null)
  const [settings, setSettings] = useState<LabSettings>({})
  const [noticeState, setNoticeState] = useState<{ identity: string; text: string } | null>(null)
  const [inspectError, setInspectError] = useState('')
  const [retry, setRetry] = useState(0)
  const [formOpen, setFormOpen] = useState<boolean | null>(null)
  const [seen] = useState(() => readLabState(storageKey).seenCircuit)
  const [isChangingLimit, setChangingLimit] = useState(false)
  const { results: list, isListLoaded, listError, shown: result, expected, starting } = runs
  const touches = useTouches(session.touch)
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
  const info = infoState?.identity === identity ? infoState.info : null

  useEffect(() => {
    writeLabState(storageKey, { seenCircuit: new Date().toISOString() })
  }, [storageKey])

  useEffect(() => { setFormOpen(null) }, [identity])
  const hasResults = list.some(item => item.revision === revision)
  useEffect(() => {
    if (formOpen === null && (isListLoaded || listError)) setFormOpen(!hasResults)
  }, [formOpen, isListLoaded, listError, hasResults])
  const count = isListLoaded && !listError ? list.filter(item => item.revision === revision).length : null
  useEffect(() => { if (count !== null) onCount(count) }, [count, onCount])

  useSharedLimit({ ofRuns: runs.limitS, ofFields: board.field.projectLimitS, tellRuns: session.limitChanged, tellFields: board.field.limitChanged })
  useEffect(() => {
    if (!limitRequest || !canWrite || answeredLimitRequests.has(limitRequest)) return
    answeredLimitRequests.add(limitRequest)
    setFormOpen(true)
    setChangingLimit(true)
  }, [limitRequest, canWrite])

  useEffect(() => {
    let active = true
    setInfoState(null)
    setInspectError('')
    api.labInspect(project.name, revision).then((next) => {
      if (!active) return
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
    }).catch((error: unknown) => {
      if (!active) return
      if (error instanceof ApiError && error.status === 401) onError(error)
      else setInspectError(error instanceof Error ? error.message : 'Request failed')
    })
    return () => { active = false }
  }, [api, project.name, revision, identity, onError, retry])

  const nets = [...new Set(project.design.components.flatMap((component) => Object.values(component.pins ?? {})))].sort()
  const updateSettings = (next: LabSettings) => {
    setSettings(next)
    setNoticeState(null)
    session.dismissError()
    if (info) previous.current = { profile: info.profile, settings: next }
  }

  const signal = useLabGenerator({ project, info, settings, request: generatorTarget, onOpen: () => setFormOpen(true), onSettings: updateSettings })
  const isCurrentRevision = (id: string) => isCurrentLabRevision(id, project.revision, project.history)
  const staleRevision = !isCurrentRevision(revision)
  const canRunSettings = !!info && validSettings(info, settings, nets) && signal.ready

  function run(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canWrite || !info || starting || staleRevision || !canRunSettings) return
    const sent = { ...settings, ...signal.runSettings() }
    numberRows(info).forEach(({ key }) => { sent[key] = Number(sent[key]) })
    void session.press({ revision, settings: sent })
  }
  whenShown.current = (report, wasQuick) => {
    // The generator in the form may belong to another bench by now.
    const isRefused = report.settings.bench === settings.bench && signal.readRefusal(report)
    if (wasQuick && !isRefused && window.matchMedia('(max-width: 719px)').matches) resultsRef.current?.scrollIntoView({ block: 'start' })
  }

  const report = result?.report
  const traceBench = report?.settings.bench ?? settings.bench
  const traceMeta = useMemo(() => probeMetadata(info, traceBench), [info, traceBench])
  const stimulus = report ? classifyStimulus(report.stimulus, report.status) : null
  const differences = result && Object.entries(report!.settings)
    .filter(([key, value]) => result.sent[key] !== value)
    .map(([key, value]) => `${key} ${result.sent[key]} → ${value}`)
  const general = info?.profile === 'general'
  const { field } = board
  const { selectResult } = field
  const groundNet = (project.design as { simulation_spec?: LabSimulationSpec }).simulation_spec?.ground
  const displayedId = result?.id ?? ''
  const shownResult = useMemo(() => {
    const result = general ? benchResult(displayedId, report) : null
    return result && { ...result, corner: String(report!.settings.corner) }
  }, [general, displayedId, report])
  // Before the browser paints, so that a new report never stands beside the fields of an earlier one.
  useLayoutEffect(() => selectResult(shownResult), [selectResult, shownResult])
  // It runs only when the shown result changes, not when a pick does: right after a pick on a board, Lab still shows the earlier result.
  useLayoutEffect(() => { if (result && result.id !== field.pickedRun) field.pickRun(null) }, [result])
  const hasBench = general && !!report && report.status !== 'unavailable'
  const canHaveFields = !!displayedId || !!expected
  const shownList = (expected ? withExpected(list, expected) : list).map(item => item.id === field.result?.id && field.state ? { ...item, fields: field.state, fields_code: field.code || null } : item)
  const resultHints = useLabResultHints({ enabled: general, projectName: project.name, revision, groundNet, info, field, api, storageKey, results: shownList })
  const noBenches = general && !info.benches?.length
  const notice = noticeState?.identity === identity ? noticeState.text : ''
  const reportIsCurrent = !report || report.revision === revision
  const coverage = report?.coverage ?? (reportIsCurrent ? info?.coverage : undefined)
  const unverifiedCount = Array.isArray(coverage?.unverified) ? coverage.unverified.length : 0
  const unverifiedModels = (reportIsCurrent && !!info?.models.some(model => model.verified === false)) || unverifiedCount > 0
  const status = report && statusTag(report, general, unverifiedModels)
  const runDescribedBy = [noBenches && 'lab-no-benches', staleRevision && 'lab-run-reason', !canWrite && 'lab-viewer-reason', !signal.ready && 'lab-generator-reason'].filter(Boolean).join(' ') || undefined
  const selectedSummary = shownList.find(item => item.id === displayedId)
  const pendingSummary = !report && runs.selected ? shownList.find(item => item.id === runs.selected) : undefined
  const pendingSummaryId = pendingSummary?.id ?? ''
  const { shownDiagnostics, notes } = useMemo(() => {
    const diagnostics = reportDiagnostics(result, info)
    const shownDiagnostics = diagnostics.filter(item => !(!result && noBenches && item.code === 'NO_BENCH'))
    return { shownDiagnostics, notes: pendingSummaryId ? EMPTY_NOTES : splitDiagnostics(shownDiagnostics) }
  }, [result, info, noBenches, pendingSummaryId])
  const shownLimitations = useMemo(() => !report ? [] : general && report.status === 'unavailable' ? report.limitations.filter(item => !shownDiagnostics.some(diagnostic => diagnostic.message === item)) : report.limitations, [report, general, shownDiagnostics])
  const faultCase = report ? (report.fault_case ?? selectedSummary?.fault_case) : undefined
  const comparison = selectedSummary && selectedSummary.revision === revision ? comparisonLine(previousResult(shownList, selectedSummary), selectedSummary) : ''
  const fresh = freshResults(shownList.filter(item => item !== expected), { before: seen, results: runs.seen, selected: runs.selected })
  const entries = runEntries({ runs: runs.runs, results: list, dismissed: runs.dismissed, canRun: canWrite })
  const awaited = runs.runs.find(run => run.revision === revision && isOpen(run) && entries.some(entry => entry.kind === 'own' && entry.run === run))
  const noSidebar = info?.profile === 'unsupported' && !list.length && !entries.length && isListLoaded && !listError
  const models = useMemo(() => report && report.revision === revision && info ? modelsInUse(info.models) : [], [report, revision, info])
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
    containerRef: layoutRef, observeRef: sidebarRef, measureKey: `${formOpen === true}:${isStackedLayout}:${Boolean(signal.generator)}:${isChangingLimit}:${info?.profile ?? ''}`,
    measureCurrent: () => sidebarRef.current?.querySelector('#lab-settings')?.getBoundingClientRect().height ?? 0,
    measureBounds: () => {
      const panel = layoutRef.current?.closest('#lab-panel')
      const budgetHeight = panel instanceof HTMLElement ? panel.clientHeight : 0
      const contentHeight = naturalContentHeight(sidebarRef.current?.querySelector('#lab-settings') ?? null)
      return labNewSimulationBounds({
        containerWidth: layoutRef.current?.clientWidth ?? 0, budgetHeight, summaryHeight: simSummaryRef.current?.offsetHeight ?? 35,
        viewportWidth: window.innerWidth, viewportHeight: window.innerHeight, contentHeight,
      })
    },
  })
  const resultListSplit = useResizablePane({
    id: 'lab-result-list-resize', unit: 'pixels', enabled: Boolean(info) && !noSidebar && isStackedLayout,
    containerRef: layoutRef, observeRef: sidebarRef, measureKey: `${shownList.length}:${entries.length}:${isListLoaded}:${isStackedLayout}:${formOpen === true}`,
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
  const reportTally = report ? tallyChecks(report.checks) : null
  const stressCounts = report && report.status !== 'unavailable' ? stressSummaryCounts(report.stress_advisories) : null
  const stimulusNote = stimulus ? { view: stimulus, load: firmware, onShowTrace } : undefined
  const line: ResultLine | undefined = report ? {
    title: resultTitle(selectedSummary ?? report),
    benchPurpose: report.purpose ?? selectedSummary?.purpose,
    status,
    exploratory: !!report.generator,
    checks: report.status === 'unavailable' ? null : reportTally,
    stress: stressCounts && (stressCounts.exceeded > 0 || stressCounts.unverified > 0) ? { exceeded: stressCounts.exceeded, unverified: stressCounts.unverified } : undefined,
    unmodeled: models.find(model => model.missing)?.count ?? 0,
    source: selectedSummary && SOURCE_WORDS[selectedSummary.source],
    age: selectedSummary && relativeTime(selectedSummary.created, new Date()),
    completion: status && result?.isFromRun && reportTally ? `Run complete: ${status.label}, ${checkWords(reportTally).join(', ')}${stimulus ? `, stimulus ${stimulusSummary(stimulus)}` : ''}.` : undefined,
  } : pendingSummary && {
    title: resultTitle(pendingSummary),
    benchPurpose: pendingSummary.purpose,
    exploratory: false,
    checks: pendingSummary.status === 'unavailable' ? null : tallyRow(pendingSummary),
    unmodeled: 0,
    source: SOURCE_WORDS[pendingSummary.source],
    age: relativeTime(pendingSummary.created, new Date()),
  }
  const title = line?.title
  const inspectorData = useMemo<LabCircuitInspectorData | null>(() => {
    if (report) return { title, report, models, notes, limitations: shownLimitations, comparison, revisionMeta: project, onTouch: session.touch }
    if (pendingSummaryId) return { title, pending: true, models: [], notes: EMPTY_NOTES, limitations: [], comparison: '', revisionMeta: project, onTouch: session.touch }
    if (notes.parameterNotes.length || notes.corrections.length) return { title: undefined, models: [], notes, limitations: [], comparison: '', revisionMeta: project, onTouch: session.touch }
    return null
  }, [title, report, models, notes, shownLimitations, comparison, project, session.touch, pendingSummaryId])
  useLayoutEffect(() => { onCircuitRun?.(inspectorData) }, [onCircuitRun, inspectorData])
  useLayoutEffect(() => () => onCircuitRun?.(null), [onCircuitRun])
  const reuse = report && signal.bench ? () => signal.reuse(report.settings) : undefined
  function chooseRun(id: string) {
    // A run whose result is not stored yet stands in the list without an id.
    const run = id ? shownList.find(item => item.id === id) : undefined
    if (!run) return
    resultHints.cancelForSelection(id)
    // The boards have nothing to show of a built-in circuit.
    if (general) field.pickRun(run)
    session.select(id)
  }

  return <div>
    {isOpenPart && <LabLimitForm />}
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
        {info.profile !== 'unsupported' && formOpen !== null && <NewSimulationForm info={info} formOpen={formOpen} onToggle={setFormOpen} summaryRef={simSummaryRef} settings={settings} nets={nets} onChange={updateSettings} onSubmit={run} signal={signal} general={general} noBenches={noBenches} notice={notice} canWrite={canWrite} staleRevision={staleRevision} canRunSettings={canRunSettings} starting={starting} runDescribedBy={runDescribedBy} isOpenPart={isOpenPart} limitS={runs.limitS} isChangingLimit={isChangingLimit} onChangingLimit={setChangingLimit} onSaveLimit={session.saveLimit} />}
        {info.profile !== 'unsupported' && formOpen === true && simSplit.active && <ResizeHandle id="lab-new-simulation-resize" controls="lab-new-simulation" direction="vertical" ariaLabel="Resize new simulation and result list" value={simSplit.value} defaultValue={simSplit.defaultValue} min={simSplit.min} max={simSplit.max} valueUnit="pixels" onResize={simSplit.onResize} onResizeTo={simSplit.onResizeTo} onResizeEnd={simSplit.onResizeEnd} onResizeCancel={simSplit.onResizeCancel} onResizeReset={simSplit.onResizeReset} />}
        <LabResultList revisionMeta={project} results={shownList} revision={revision} selected={expected ? expected.id : runs.selected} fresh={fresh} loading={!isListLoaded} error={listError} unsupported={noSidebar} showsFields={general}
          onSelect={chooseRun} rowHintProps={resultHints.rowHintProps} onRetry={session.retryList} hasRuns={entries.length > 0}>
          {isOpenPart && <LabOpenRuns revisionMeta={project} session={session} state={runs} entries={entries} revision={revision} isCurrentRevision={isCurrentRevision} canRun={canWrite} />}
          <LabCampaigns api={api} project={project.name} revision={revision} canWrite={canWrite} staleRevision={staleRevision} />
        </LabResultList>
        </div>}
        {!noSidebar && resultListSplit.active && <ResizeHandle id="lab-result-list-resize" controls="lab-result-list" direction="vertical" ariaLabel="Resize result list and results" value={resultListSplit.value} defaultValue={resultListSplit.defaultValue} min={resultListSplit.min} max={resultListSplit.max} valueUnit="pixels" onResize={resultListSplit.onResize} onResizeTo={resultListSplit.onResizeTo} onResizeEnd={resultListSplit.onResizeEnd} onResizeCancel={resultListSplit.onResizeCancel} onResizeReset={resultListSplit.onResizeReset} />}
        {!noSidebar && sidebarSplit.active && <ResizeHandle id="lab-circuit-sidebar-resize" controls="lab-circuit-sidebar" direction="horizontal" ariaLabel="Resize simulation sidebar" value={sidebarSplit.value} defaultValue={sidebarSplit.defaultValue} min={sidebarSplit.min} max={sidebarSplit.max} valueUnit="pixels" onResize={sidebarSplit.onResize} onResizeTo={sidebarSplit.onResizeTo} onResizeEnd={sidebarSplit.onResizeEnd} onResizeCancel={sidebarSplit.onResizeCancel} onResizeReset={sidebarSplit.onResizeReset} stickyGrip />}
        <div id="lab-results" ref={resultsRef} aria-busy={runs.isDetailBusy} {...touches}>
          <LabResultHeader line={line} report={report} notes={notes} limitations={shownLimitations}
            differences={differences ?? []} faultCase={faultCase} stimulus={stimulusNote} onReuse={reuse} onOpenDetails={onOpenRunDetails} />
          {report && report.revision !== revision && <div className="banner" data-tone="info">This result used {formatRevision(project, report.revision)}, before the latest design change. It may not hold now.</div>}
          {runs.detailError && <div role="alert" className="banner" data-tone="error">{runs.detailError} <button className="btn" data-variant="link" type="button" onClick={session.retryDetail}>Retry</button></div>}
          {runs.error && <div role="alert" className="banner" data-tone="error">{runs.error} <button className="btn" data-variant="ghost" type="button" onClick={session.dismissError}>Dismiss</button></div>}
          <div id="lab-result-content" ref={resultContentRef}
            data-scope-resized={scopeHeightSplit.hasCustomSize ? 'true' : undefined}
            style={scopeHeightSplit.hasCustomSize ? { '--lab-scope-height': `${scopeHeightSplit.value}px` } as CSSProperties : undefined}>
            {report ? <>
              {report.status === 'partial' && <div className="banner" data-tone="warning">Partial result. Some parts use simplified or no models; passing checks cover only the modeled behavior. <button type="button" className="btn" data-variant="link" onClick={() => { const details = document.getElementById('lab-about-model') as HTMLDetailsElement | null; if (details) details.open = true; document.getElementById('lab-models')?.scrollIntoView({ block: 'start' }) }}>View models</button></div>}
              {hasBench
                ? <LabBench board={board} report={report} traceMeta={traceMeta} canHaveFields={canHaveFields} isStarting={runs.isJustShown || !!expected} storageKey={storageKey} project={project} canRun={canWrite} onConnectGenerator={signal.connect} />
                : report.status !== 'unavailable' && <LabScope report={report} traceMeta={traceMeta} eventsHost={isNarrowScope ? scopeEventsHost : undefined} />}
              {scopeHeightSplit.active && <ResizeHandle id="lab-scope-height-resize" controls="lab-scope-grid" direction="vertical" ariaLabel={hasNarrowEvents ? 'Resize scope and events' : 'Resize scope and checks'} value={scopeHeightSplit.value} defaultValue={scopeHeightSplit.defaultValue} min={scopeHeightSplit.min} max={scopeHeightSplit.max} valueUnit="pixels" onResize={scopeHeightSplit.onResize} onResizeTo={scopeHeightSplit.onResizeTo} onResizeEnd={scopeHeightSplit.onResizeEnd} onResizeCancel={scopeHeightSplit.onResizeCancel} onResizeReset={scopeHeightSplit.onResizeReset} flexGutter />}
              {!hasBench && isNarrowScope && <div id="lab-scope-events" ref={showScopeEventsHost} data-resized={scopeEventsSplit.hasCustomSize || undefined}
                style={scopeEventsSplit.hasCustomSize ? { '--lab-events-stack-height': `${scopeEventsSplit.value}px` } as CSSProperties : undefined} />}
              {hasNarrowEvents && scopeEventsSplit.active && <ResizeHandle id="lab-events-stack-resize" controls="lab-events" direction="vertical" ariaLabel="Resize events and checks" value={scopeEventsSplit.value} defaultValue={scopeEventsSplit.defaultValue} min={scopeEventsSplit.min} max={scopeEventsSplit.max} valueUnit="pixels" onResize={scopeEventsSplit.onResize} onResizeTo={scopeEventsSplit.onResizeTo} onResizeEnd={scopeEventsSplit.onResizeEnd} onResizeCancel={scopeEventsSplit.onResizeCancel} onResizeReset={scopeEventsSplit.onResizeReset} flexGutter />}
              <LabChecks report={report} general={!!general} />
              <LabStressAdvisories report={report} />
            </> : <div id="lab-result-empty" className="panel"><div className="empty-state" data-inline>{info.profile === 'unsupported' ? 'No circuit model for this revision.' : awaited ? awaitedText(awaited) : `Set inputs and run. Results apply to ${formatRevision(project, revision)}.`}</div></div>}
            <LabCircuitModel info={info} coverage={report?.coverage ?? info.coverage} benchElements={report?.bench_elements ?? info.benches?.find(bench => bench.id === (report?.settings.bench ?? settings.bench))?.elements} />
          </div>
        </div>
      </div>
    </>}
  </div>
}
