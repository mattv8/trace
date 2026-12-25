import { useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import type { createApi } from './api'
import { firmwareUnavailableReason, type FirmwareCapabilities, type FirmwareRun } from './firmwareLive'
import { boardJob } from './labBoard'
import { LabBoard } from './LabBoard.tsx'
import { LabDevice } from './LabDevice.tsx'
import { LabPower } from './LabPower.tsx'
import type { FirmwareLoad, OpenTrace } from './labFirmware'
import { LabFirmware } from './LabFirmware.tsx'
import { activeLive, devicePower, devices, freshRunIds, pinLabels, scenarioRows, shownRun } from './labFirmwareState'
import { readLabState, writeLabState } from './labPart'
import { problemText } from './labProblems'
import { LabRuns } from './LabRuns.tsx'
import { LabRunView, type BoardState } from './LabRunView.tsx'
import { GUTTER_PX, labFirmwareBenchBounds, labFirmwareRunsBounds } from './panelSizes'
import { ResizeHandle } from './ResizeHandle'
import type { UploadPayload } from './labUpload'
import type { Project } from './types'
import { useFirmwareLab } from './useFirmwareLab'
import { useLiveSession } from './useLiveSession'
import { useResizablePane } from './useResizablePane'
import './LabFirmwarePart.css'

const TICK_WHILE_ON_MS = 1000
const TICK_WHILE_OFF_MS = 30_000
const NO_RUNS: FirmwareRun[] = []

type Props = {
  project: Project
  api: ReturnType<typeof createApi>
  onError: (error: unknown) => void
  revision: string
  canWrite: boolean
  current: boolean
  firmware: FirmwareLoad | null
  onRetryFirmware: () => void
  openTrace: OpenTrace | null
  openCount: number
  onShowTrace: (trace: OpenTrace, opener: HTMLElement) => void
  onCloseTrace: () => void
  storageKey: string
  onCount: (count: number) => void
}

export function LabFirmwarePart(props: Props) {
  return <FirmwarePart key={`${props.project.name}\0${props.revision}`} {...props} />
}

function FirmwarePart({ project, api, onError, revision, canWrite, current, firmware, onRetryFirmware, openTrace, openCount, onShowTrace, onCloseTrace, storageKey, onCount }: Props) {
  const { name } = project
  const root = useRef<HTMLDivElement>(null)
  const workbenchRef = useRef<HTMLDivElement>(null)
  const benchRef = useRef<HTMLDivElement>(null)
  const devicesRef = useRef<HTMLDivElement>(null)
  const visible = () => !document.hidden && !root.current?.closest('[hidden]')
  const lab = useFirmwareLab({ api, name, revision, visible, onUnauthorized: onError })
  const live = useLiveSession({ api, name, onUnauthorized: onError })
  const [chosen, setChosen] = useState('')
  const [powered, setPowered] = useState('')
  const seen = useLastVisit(storageKey)
  const phase = live.session?.phase ?? 'off'
  const now = useNow(phase === 'off' ? TICK_WHILE_OFF_MS : TICK_WHILE_ON_MS)

  const { capabilities, history } = lab
  const runs = capabilities?.runs ?? NO_RUNS
  const older = history?.older ?? NO_RUNS
  const shown = shownRun(chosen, runs, older)
  const running = activeLive([...runs, ...older])
  const found = capabilities && devices(capabilities)
  const hasWorkbench = Boolean(capabilities && (found?.length || shown || older.length))
  const hasDevices = Boolean(found?.length)
  const benchSplit = useResizablePane({
    id: 'lab-firmware-bench-resize', unit: 'pixels', enabled: hasWorkbench, containerRef: workbenchRef,
    measureBounds: () => labFirmwareBenchBounds({ containerWidth: workbenchRef.current?.clientWidth ?? 0 }),
  })
  const runsSplit = useResizablePane({
    id: 'lab-firmware-runs-resize', unit: 'pixels', enabled: hasWorkbench && hasDevices, containerRef: workbenchRef, observeRef: benchRef,
    measureCurrent: () => devicesRef.current?.getBoundingClientRect().height ?? 0,
    measureBounds: () => {
      const panel = workbenchRef.current?.closest('#lab-panel')
      const header = panel?.querySelector('#lab-header')
      const headerHeight = header instanceof HTMLElement ? header.offsetHeight + GUTTER_PX : 0
      const budgetHeight = panel instanceof HTMLElement ? Math.max(0, panel.clientHeight - headerHeight) : 0
      return labFirmwareRunsBounds({ containerWidth: workbenchRef.current?.clientWidth ?? 0, budgetHeight })
    },
  })

  // A session found in the lists was started before this page was opened, or by someone else.
  useEffect(() => { if (running) live.resume(running) }, [running?.id])
  useEffect(() => { if (live.session && phase === 'off') lab.retry() }, [live.session?.runId, phase])
  useEffect(() => { if (shown) setChosen(shown.id) }, [shown?.id])
  useEffect(() => { if (capabilities) onCount(runs.length) }, [capabilities, runs.length, onCount])

  const loadFile = useCallback((jobId: string, file: string) => api.file(name, jobId, file), [api, name])
  const render = boardJob(project, revision)
  const board = render && ((state: BoardState) => <LabBoard project={project} {...render} load={loadFile} {...state} />)

  function show(run: FirmwareRun) {
    lab.remember(run)
    setChosen(run.id)
  }

  async function power(ref: string, action: 'on' | 'off') {
    setPowered(ref)
    if (action === 'on') lab.setNote(ref, { notice: '' })
    if (action === 'off') return live.powerOff()
    const run = await live.powerOn(ref, revision)
    if (run) show(run)
  }

  async function showCreated(request: Promise<FirmwareRun | null>) {
    const run = await request
    if (run) setChosen(run.id)
  }

  async function upload(ref: string, payload: UploadPayload) {
    if (await lab.upload(ref, payload)) root.current?.querySelector<HTMLElement>(`[data-power-for="${CSS.escape(ref)}"] [data-power-button]`)?.focus()
  }

  async function reuse(ref: string) {
    if (await lab.reuse(ref)) root.current?.querySelector<HTMLElement>(`[data-power-for="${CSS.escape(ref)}"] [data-power-button]`)?.focus()
  }

  function renderDevice(mcu: FirmwareCapabilities['mcus'][number], loaded: FirmwareCapabilities) {
    const { ref } = mcu
    const note = lab.note(ref)
    const powerProblem = live.problem && (live.session?.ref ?? powered) === ref ? problemText(live.problem, 'power') : ''
    return <LabDevice key={ref} mcu={mcu} flashBytes={loaded.flash?.[mcu.target] ?? 0}
      assignment={loaded.assignments?.[ref]} upload={loaded.uploads?.[ref]} scenarios={scenarioRows(loaded, ref)} reusable={history?.reusable[ref]}
      unavailable={firmwareUnavailableReason(loaded)} canWrite={canWrite} current={current} now={now} projectName={name}
      busy={live.busy && powered === ref ? 'power' : note.busy} problem={powerProblem || note.problem} notice={note.notice}
      uploadProblem={note.uploadProblem} uploadOpen={note.uploadOpen} onUploadOpen={open => lab.setNote(ref, { uploadOpen: open, uploadProblem: '' })}
      onUpload={payload => void upload(ref, payload)}
      onRun={scenario => void showCreated(lab.runScenario(ref, scenario))} onReuse={() => void reuse(ref)} />
  }

  function renderPower(mcu: FirmwareCapabilities['mcus'][number], loaded: FirmwareCapabilities) {
    const { ref } = mcu
    const note = lab.note(ref)
    const powerView = devicePower({ mcu, capabilities: loaded, session: live.session, busy: !!live.busy || !!note.busy, canWrite, current, now: now.getTime() })
    return <LabPower key={ref} mcuRef={ref} power={powerView} onPower={action => void power(ref, action)} onRecord={() => void showCreated(lab.record(ref))} />
  }

  return <div ref={root} className="lab-firmware-part">
    {lab.loadProblem && <div role="alert" className="banner" data-tone="error">{lab.loadProblem} <button type="button" className="btn" data-variant="link" onClick={lab.retry}>Retry</button></div>}
    {!capabilities && !lab.loadProblem && <div className="panel"><p className="empty-state" data-inline>Loading firmware…</p></div>}
    {found?.length === 0 && <div className="panel"><p className="empty-state" data-inline>This design has no microcontroller. Firmware needs one.</p></div>}
    {capabilities && hasWorkbench && <div ref={workbenchRef} className="lab-firmware-workbench" data-firmware-workbench data-resizable={benchSplit.active || undefined}
      style={benchSplit.hasCustomSize ? { '--lab-bench-size': `${benchSplit.value}px` } as CSSProperties : undefined}>
      <div id="lab-firmware-bench" ref={benchRef} className="lab-firmware-bench"
        data-runs-resizable={hasDevices && runsSplit.active ? 'true' : undefined}
        data-runs-resized={hasDevices && runsSplit.hasCustomSize ? 'true' : undefined}
        style={hasDevices && runsSplit.hasCustomSize ? { '--lab-devices-height': `${runsSplit.value}px` } as CSSProperties : undefined}>
      {hasDevices && <div id="lab-firmware-devices" ref={devicesRef} className="lab-firmware-devices" data-firmware-devices>{found?.map(mcu => renderDevice(mcu, capabilities))}</div>}
      {hasDevices && runsSplit.active && <ResizeHandle id="lab-firmware-runs-resize" controls="lab-firmware-devices" direction="vertical" ariaLabel="Resize device controls and runs list"
        value={runsSplit.value} defaultValue={runsSplit.defaultValue} min={runsSplit.min} max={runsSplit.max} valueUnit="pixels"
        onResize={runsSplit.onResize} onResizeTo={runsSplit.onResizeTo} onResizeEnd={runsSplit.onResizeEnd} onResizeCancel={runsSplit.onResizeCancel} onResizeReset={runsSplit.onResizeReset} />}
      <LabRuns runs={runs} older={older} times={lab.times} selected={shown?.id ?? ''} fresh={freshRunIds([...runs, ...older], lab.times, seen, lab.started)} now={now} onSelect={setChosen} />
      </div>
      {benchSplit.active && <ResizeHandle id="lab-firmware-bench-resize" controls="lab-firmware-bench" direction="horizontal" ariaLabel="Resize Bench and Instrument"
        value={benchSplit.value} defaultValue={benchSplit.defaultValue} min={benchSplit.min} max={benchSplit.max} valueUnit="pixels"
        onResize={benchSplit.onResize} onResizeTo={benchSplit.onResizeTo} onResizeEnd={benchSplit.onResizeEnd} onResizeCancel={benchSplit.onResizeCancel} onResizeReset={benchSplit.onResizeReset} stickyGrip />}
      <div id="lab-firmware-instrument" className="lab-firmware-instrument">
      {found?.map(mcu => renderPower(mcu, capabilities))}
      {shown ? <LabRunView api={api} name={name} revision={revision} history={project.history} current={current} canWrite={canWrite}
        runId={shown.id} listed={shown} now={now} times={lab.times[shown.id]} capabilities={capabilities} labels={pinLabels(capabilities, shown.ref)}
        live={live} board={board} visible={visible} onCreated={show} onUnauthorized={onError} /> : found?.length ? <section id="lab-firmware-idle" className="panel"><p className="empty-state" data-inline>Power on {found[0].ref} for a live session, or run a scenario.</p></section> : null}
      </div>
    </div>}
    <StoredRecords firmware={firmware} opened={!!openTrace}>
      <LabFirmware load={firmware} api={api} projectName={name} onError={onError} onRetry={onRetryFirmware}
        openTrace={openTrace} openCount={openCount} onShowTrace={onShowTrace} onCloseTrace={onCloseTrace} />
    </StoredRecords>
  </div>
}

function StoredRecords({ firmware, opened, children }: { firmware: FirmwareLoad | null; opened: boolean; children: ReactNode }) {
  const failed = firmware?.status === 'error'
  const [open, setOpen] = useState(false)
  useEffect(() => { if (opened || failed) setOpen(true) }, [opened, failed])
  if (!firmware || (firmware.status === 'loaded' && !firmware.view)) return null
  return <details id="lab-firmware-evidence" className="details-panel" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Stored firmware records</summary>
    <div className="details-panel-body">{children}</div>
  </details>
}

function useNow(intervalMs: number): Date {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), intervalMs)
    return () => clearInterval(timer)
  }, [intervalMs])
  return now
}

function useLastVisit(storageKey: string): string | undefined {
  const [seen] = useState(() => readLabState(storageKey).seenFirmware)
  useEffect(() => { writeLabState(storageKey, { seenFirmware: new Date().toISOString() }) }, [storageKey])
  return seen
}
