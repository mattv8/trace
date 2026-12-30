import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ApiError } from './api'
import type { createApi } from './api'
import { isCurrentLabRevision } from './firmwareLive'
import { takeRequest } from './inspectorSections'
import { LabCircuitPart } from './LabCircuitPart'
import { sameInspectorData, type LabCircuitInspectorData } from './LabCircuitRunDetails'
import type { GeneratorTarget } from './FieldPadActions'
import { LabFirmwarePart } from './LabFirmwarePart'
import type { LabReport } from './lab'
import { devices } from './labFirmwareState'
import { shortHash, type FirmwareLoad, type OpenTrace } from './labFirmware'
import { defaultPart, readLabState, writeLabState, type LabPart } from './labPart'
import { createLabRunSession, nothingShown } from './labRunSession'
import type { Project } from './types'
import type { FieldView } from './useFieldView'
import type { LayoutView } from './useLayoutView'
import { useSession } from './useSession'
import './Lab.css'

type LabProps = {
  partSwitchHost: HTMLElement | null
  project: Project
  api: ReturnType<typeof createApi>
  onError: (error: unknown) => void
  requestedRevision?: string
  canWrite?: boolean
  storageKey: string
  /** Lab is the open tab. */
  active: boolean
  field: FieldView
  layout: LayoutView
  load: (jobId: string, file: string) => Promise<Blob>
  selected: string
  onSelect: (ref: string) => void
  selectedNet: string
  /** The selected net if the person chose it, not a place. */
  chosenNet: string
  onNet: (net: string) => void
  /** Selects the net of a chosen place. */
  onPlaceNet: (net: string) => void
  /** Opens a tab with results on. */
  onOpen: (tab: 'PCB' | '3D') => void
  /** The pad a generator was last asked for, on any tab. Each request is a new object. */
  generatorTarget: GeneratorTarget | null
  /** Asks to change the time limit. Each request is a new object. */
  limitRequest: object | null
  /** Asks to open the Circuit part. Each request is a new object. */
  circuitRequest?: object | null
  /** Asks to open the Firmware part. Each request is a new object. */
  firmwareRequest?: object | null
  onChangeLimit: () => void
  onInspectorRun?: (data: LabCircuitInspectorData | null) => void
  onOpenRunDetails?: () => void
}

// Outlives Lab, which mounts again when the project was gone for a moment: an old request must not change the part then.
const openedFor = new WeakSet<object>()

type PartRequests = { circuit: (object | null | undefined)[]; firmware: object | null | undefined }

/** Takes each new request once. Firmware wins when both parts are asked for at the same time: only a direct link asks for it. */
export function takePartRequest({ circuit, firmware }: PartRequests, answered: WeakSet<object>): LabPart | null {
  const newCircuitRequests = circuit.filter(request => takeRequest(request ?? null, answered))
  if (takeRequest(firmware ?? null, answered)) return 'firmware'
  return newCircuitRequests.length ? 'circuit' : null
}

export function Lab({ project, api, onError, requestedRevision, canWrite = true, storageKey, active, partSwitchHost, generatorTarget, limitRequest, circuitRequest, firmwareRequest, onChangeLimit, field, layout, load, selected, onSelect, selectedNet, chosenNet, onNet, onPlaceNet, onOpen, onInspectorRun, onOpenRunDetails }: LabProps) {
  const revision = requestedRevision || project.revision
  const identity = `${project.name}\0${revision}`
  const [selection, setSelection] = useState<{ identity: string; part: LabPart | undefined }>(() => ({
    identity, part: readLabState(storageKey).part,
  }))
  const part = selection.identity === identity ? selection.part : readLabState(storageKey).part
  const [visited, setVisited] = useState({ firmware: part === 'firmware', circuit: part === 'circuit' })
  const [circuitRun, setCircuitRun] = useState<LabCircuitInspectorData | null>(null)
  const handleCircuitRun = useCallback((next: LabCircuitInspectorData | null) => setCircuitRun(prev => sameInspectorData(prev, next) ? prev : next), [])
  const [firmwareCount, setFirmwareCount] = useState<number | null>(null)
  const [circuitCount, setCircuitCount] = useState<number | null>(null)
  const [firmwareState, setFirmwareState] = useState<{ identity: string; load: FirmwareLoad } | null>(null)
  const [firmwareRetry, setFirmwareRetry] = useState(0)
  const [openTrace, setOpenTrace] = useState<OpenTrace | null>(null)
  const [traceOpens, setTraceOpens] = useState(0)
  const traceOpener = useRef<HTMLElement | null>(null)
  const traceFromCircuit = useRef(false)
  const focusAfterClose = useRef<{ opener: HTMLElement | null; heading: string } | null>(null)
  const firmware = firmwareState?.identity === identity ? firmwareState.load : null
  const whenShown = useRef<(report: LabReport, wasQuick: boolean) => void>(() => {})
  const reportError = useRef(onError)
  reportError.current = onError
  const session = useMemo(() => createLabRunSession({
    api, project: project.name, storageKey, onError: error => reportError.current(error),
    onShown: (report, wasQuick) => whenShown.current(report, wasQuick),
  }), [api, project.name, storageKey])
  const latest = useSession(session)
  const runs = latest.revision === revision ? latest : { ...latest, ...nothingShown }

  useLayoutEffect(() => {
    session.open()
    return session.close
  }, [session])
  const showsResults = active && part === 'circuit'
  useLayoutEffect(() => { onInspectorRun?.(showsResults ? circuitRun : null) }, [onInspectorRun, showsResults, circuitRun])
  useLayoutEffect(() => () => onInspectorRun?.(null), [onInspectorRun])
  // Before the results come into view: whoever asks to see a run uses them, so one that ended meanwhile must not take its place.
  useLayoutEffect(() => { if (circuitRequest && !openedFor.has(circuitRequest)) session.touch() }, [session, circuitRequest])
  useLayoutEffect(() => session.look({ revision, isVisible: active, showsResults, canRun: canWrite }), [session, revision, active, showsResults, canWrite])
  // Also while Lab is hidden or on its Firmware part, so that fields, time and channels stay when the person comes here.
  useEffect(() => { if (field.pickedRun) session.followPick(field.pickedRun) }, [session, field.pickedRun])

  useEffect(() => { setFirmwareCount(null); setCircuitCount(null) }, [identity])

  useEffect(() => {
    let active = true
    const stored = readLabState(storageKey).part
    setSelection({ identity, part: stored })
    if (!stored) {
      api.firmwareCapabilities(project.name, revision).then((capabilities) => {
        if (!active) return
        setSelection(current => current.identity === identity && current.part ? current : { identity, part: defaultPart(undefined, devices(capabilities).length > 0) })
      }).catch(() => {
        if (active) setSelection(current => current.identity === identity && current.part ? current : { identity, part: 'circuit' })
      })
    }
    return () => { active = false }
  }, [api, project.name, revision, identity, storageKey])

  useEffect(() => {
    if (part) setVisited(current => current[part] ? current : { ...current, [part]: true })
  }, [part])

  useEffect(() => {
    const requestedPart = takePartRequest({ circuit: [generatorTarget, limitRequest, circuitRequest], firmware: firmwareRequest }, openedFor)
    if (requestedPart) choosePart(requestedPart)
  }, [generatorTarget, limitRequest, circuitRequest, firmwareRequest, identity, storageKey])

  useEffect(() => {
    let active = true
    setFirmwareState(null)
    setOpenTrace(null)
    api.labFirmware(project.name, revision).then((view) => {
      if (!active) return
      if (view && view.revision !== revision) throw new Error('Firmware evidence returned for a different revision.')
      setFirmwareState({ identity, load: { status: 'loaded', view } })
    }).catch((error: unknown) => {
      if (!active) return
      if (error instanceof ApiError && error.status === 401) onError(error)
      else setFirmwareState({ identity, load: { status: 'error', message: error instanceof Error ? error.message : 'Request failed' } })
    })
    return () => { active = false }
  }, [api, project.name, revision, identity, onError, firmwareRetry])

  useLayoutEffect(() => {
    const pending = focusAfterClose.current
    if (!pending) return
    focusAfterClose.current = null
    const reachable = pending.opener?.isConnected && !pending.opener.closest('details:not([open]), [hidden]')
    const target = reachable ? pending.opener : document.getElementById(pending.heading)
    target?.focus({ preventScroll: true })
  }, [part, openTrace])

  function choosePart(next: LabPart) {
    setSelection({ identity, part: next })
    writeLabState(storageKey, { part: next })
  }

  function showTrace(trace: OpenTrace, opener: HTMLElement) {
    traceOpener.current = opener
    traceFromCircuit.current = part === 'circuit'
    setOpenTrace(trace)
    setTraceOpens(count => count + 1)
    if (part === 'circuit') choosePart('firmware')
  }

  function closeTrace() {
    if (!openTrace) return
    focusAfterClose.current = { opener: traceOpener.current, heading: `lab-evidence-${shortHash(openTrace.record.sha256)}` }
    setOpenTrace(null)
    if (traceFromCircuit.current) choosePart('circuit')
    traceFromCircuit.current = false
  }

  const partButtons = <>
    <button className="lab-part-button tray-chip" type="button" aria-pressed={part === 'firmware'} onClick={() => choosePart('firmware')}>Firmware {firmwareCount !== null && <><span className="badge" data-variant="count" data-status="neutral" aria-hidden="true">{firmwareCount}</span><span className="sr-only">, {firmwareCount} {firmwareCount === 1 ? 'run' : 'runs'}</span></>}</button>
    <button className="lab-part-button tray-chip" type="button" aria-pressed={part === 'circuit'} onClick={() => choosePart('circuit')}>Circuit {circuitCount !== null && <><span className="badge" data-variant="count" data-status="neutral" aria-hidden="true">{circuitCount}</span><span className="sr-only">, {circuitCount} {circuitCount === 1 ? 'result' : 'results'}</span></>}</button>
  </>
  return <section id="lab-panel" className="page" data-ground="desk" aria-labelledby="lab-title">
    <h2 id="lab-title" className="page-title sr-only" tabIndex={-1}>Lab</h2>
    <p id="lab-run-announce" className="sr-only" aria-live="polite">{runs.announcement}</p>
    {active && partSwitchHost ? createPortal(partButtons, partSwitchHost) : null}
    {!part && <div className="empty-state" data-inline>Loading firmware…</div>}
    <div id="lab-firmware-part" hidden={part !== 'firmware'}>
      {(visited.firmware || part === 'firmware') && <LabFirmwarePart project={project} api={api} onError={onError} revision={revision} canWrite={canWrite}
        current={isCurrentLabRevision(revision, project.revision, project.history)} firmware={firmware} onRetryFirmware={() => setFirmwareRetry(value => value + 1)}
        openTrace={openTrace} openCount={traceOpens} onShowTrace={showTrace} onCloseTrace={closeTrace} storageKey={storageKey} onCount={setFirmwareCount}
        session={session} runs={runs} isOpenPart={part === 'firmware'} />}
    </div>
    <div id="lab-circuit-part" hidden={part !== 'circuit'}>
      {(visited.circuit || part === 'circuit') && <LabCircuitPart project={project} api={api} onError={onError} revision={revision} canWrite={canWrite}
        firmware={firmware} onShowTrace={showTrace} onCircuitRun={handleCircuitRun} onOpenRunDetails={onOpenRunDetails} storageKey={storageKey} onCount={setCircuitCount}
        generatorTarget={part === 'circuit' ? generatorTarget : null} limitRequest={part === 'circuit' ? limitRequest : null}
        board={{ field, layout, load, selected, onSelect, selectedNet, chosenNet, onNet, onPlaceNet, onOpen, onChangeLimit, visible: showsResults }}
        session={session} runs={runs} whenShown={whenShown} isOpenPart={part === 'circuit'} />}
    </div>
  </section>
}
