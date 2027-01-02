import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import type { createApi } from './api'
import { firmwareSupportsLive, firmwareUnavailableReason, type FirmwareCapabilities, type FirmwareRun } from './firmwareLive'
import type { LabFirmwareRun } from './lab'
import { boardJob } from './labBoard'
import { LabBoard } from './LabBoard.tsx'
import { LabDevice } from './LabDevice.tsx'
import { LabLimit, LabLimitForm } from './LabLimit'
import { LabOpenRuns } from './LabOpenRuns.tsx'
import { LabPower } from './LabPower.tsx'
import { LabRecord } from './LabRecord.tsx'
import type { FirmwareLoad, OpenTrace } from './labFirmware'
import { LabFirmware } from './LabFirmware.tsx'
import { absentDevicePower, activeLive, devicePower, devices, endedRuns, freshRunIds, knownRuns, liveBadge, newestEndFirst, pinLabels, runEndings, runTimes, scenarioRows, shownRun, type ScenarioRow } from './labFirmwareState'
import { firmwareEntries, isOpen } from './labOpenRuns'
import { readLabState, writeLabState } from './labPart'
import { blockedReason } from './labPower'
import { problemText, START_UNKNOWN } from './labProblems'
import { DEFAULT_CHIP_SECONDS, longestChipTime } from './labRecord'
import { firmwareRunId, type LabRunSession, type LabRunSessionState } from './labRunSession'
import { LabRuns } from './LabRuns.tsx'
import { MetaRow } from './MetaRow'
import { LabRunView, type BoardState } from './LabRunView.tsx'
import { labFirmwareBenchBounds, labFirmwareRunsBounds } from './panelSizes'
import { ResizeHandle } from './ResizeHandle'
import type { UploadPayload } from './labUpload'
import type { Project } from './types'
import { problemAt, useFirmwareLab } from './useFirmwareLab'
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
  session: LabRunSession
  runs: LabRunSessionState
  /** This part is the open one, on whichever tab. */
  isOpenPart: boolean
}

type ChipTimes = Record<string, string>

export function LabFirmwarePart(props: Props) {
  const [chipTimes, setChipTimes] = useState<ChipTimes>({})
  return <FirmwarePart key={`${props.project.name}\0${props.revision}`} {...props} chipTimes={chipTimes} onChipTime={(ref, text) => setChipTimes(previous => ({ ...previous, [ref]: text }))} />
}

function FirmwarePart({ project, api, onError, revision, canWrite, current, firmware, onRetryFirmware, openTrace, openCount, onShowTrace, onCloseTrace, storageKey, onCount, session, runs: open, isOpenPart, chipTimes, onChipTime }: Props & { chipTimes: ChipTimes; onChipTime(ref: string, text: string): void }) {
  const { name } = project
  const root = useRef<HTMLDivElement>(null)
  const workbenchRef = useRef<HTMLDivElement>(null)
  const benchRef = useRef<HTMLDivElement>(null)
  const devicesRef = useRef<HTMLDivElement>(null)
  const visible = () => !document.hidden && !root.current?.closest('[hidden]')
  const lab = useFirmwareLab({ api, name, revision, revisionMeta: project, visible, onUnauthorized: onError })
  const live = useLiveSession({ api, name, onUnauthorized: onError })
  const [chosen, setChosen] = useState('')
  const manualLiveChoice = useRef<{ session: string; run: string } | null>(null)
  const [powered, setPowered] = useState({ ref: '', isRestart: false })
  const powerFocusRef = useRef('')
  const seen = useLastVisit(storageKey)
  const phase = live.session?.phase ?? 'off'
  const now = useNow(phase === 'off' ? TICK_WHILE_OFF_MS : TICK_WHILE_ON_MS)

  const { capabilities, history } = lab
  const [isChangingLimit, setChangingLimit] = useState(false)
  const entries = firmwareEntries(open.firmware, canWrite)
  const runs = knownRuns({
    stored: [...(capabilities?.runs ?? NO_RUNS), ...(history?.older ?? NO_RUNS)], times: lab.times, listed: open.firmware, ended: open.endedFirmware, origin: capabilities?.origin ?? 'hosted',
  })
  const times = runTimes(runs, lab.times)
  const endings = runEndings(runs, lab.endings)
  const ended = newestEndFirst(endedRuns(runs, open.firmware), times)
  const rows = ended.filter(run => run.revision === revision)
  const olderRows = ended.filter(run => run.revision !== revision)
  // Both lists decide what is shown first.
  const isEveryListKnown = !!capabilities && (open.limitS !== null || open.isOffline)
  // The rows first, because the top one opens if there is nothing better.
  const running = activeLive(runs)
  const found = capabilities && devices(capabilities)
  const hasDevice = (ref: string) => !!found?.some(mcu => mcu.ref === ref)
  const isLiveBench = Boolean(current && live.session && (live.session.phase !== 'off' || live.busy === 'restart') && hasDevice(live.session.ref))
  const hasOtherOpenRuns = entries.some(entry => entry.kind !== 'live')
  const liveChoice = live.session && manualLiveChoice.current?.session === live.session.runId ? manualLiveChoice.current.run : live.session?.runId
  const shown = isEveryListKnown ? shownRun(isLiveBench ? liveChoice ?? chosen : chosen, [...ended, ...runs.filter(run => !ended.includes(run))], { entries, revision }) : undefined
  const shownEntry = open.firmware.find(run => run.firmware.run === shown?.id && isOpen(run)) ?? null
  const hasWorkbench = Boolean(capabilities && (found?.length || shown || runs.length))
  const hasDevices = Boolean(found?.length)
  const isIdle = !shown && Boolean(found?.length)
  useLayoutEffect(() => {
    const ref = powerFocusRef.current
    if (!ref) return
    root.current?.querySelector<HTMLElement>(`[data-power-for="${CSS.escape(ref)}"] [data-power-button]`)?.focus({ preventScroll: true })
    powerFocusRef.current = ''
  }, [isLiveBench])
  const benchSplit = useResizablePane({
    id: 'lab-firmware-bench-resize', unit: 'pixels', enabled: hasWorkbench && !isLiveBench, containerRef: workbenchRef,
    measureBounds: () => labFirmwareBenchBounds({ containerWidth: workbenchRef.current?.clientWidth ?? 0 }),
  })
  const runsSplit = useResizablePane({
    id: 'lab-firmware-runs-resize', unit: 'pixels', enabled: hasWorkbench && hasDevices && !isLiveBench, containerRef: workbenchRef, observeRef: benchRef,
    measureCurrent: () => devicesRef.current?.getBoundingClientRect().height ?? 0,
    measureBounds: () => {
      const panel = workbenchRef.current?.closest('#lab-panel')
      const budgetHeight = panel instanceof HTMLElement ? panel.clientHeight : 0
      return labFirmwareRunsBounds({ containerWidth: workbenchRef.current?.clientWidth ?? 0, budgetHeight })
    },
  })

  // A session found in the lists was started before this page was opened, or by someone else.
  useEffect(() => { if (running) live.resume(running) }, [running?.id])
  useEffect(() => { if (live.session && phase === 'off') lab.retry() }, [live.session?.runId, phase])
  useEffect(() => { if (shown) setChosen(shown.id) }, [shown?.id])
  useEffect(() => { session.showsFirmware(shown?.id ?? '') }, [session, shown?.id])
  // Not with every ended run: only an answer that came after its end can tell of it.
  useEffect(() => { if (capabilities) session.firmwareListed({ listed: [...capabilities.runs, ...(history?.older ?? NO_RUNS)], revision }) }, [session, capabilities, history, revision])
  useEffect(() => { if (capabilities) onCount(rows.length) }, [capabilities, rows.length, onCount])

  const loadFile = useCallback((jobId: string, file: string) => api.file(name, jobId, file), [api, name])
  const render = boardJob(project, revision)
  const board = render && ((state: BoardState) => <LabBoard project={project} {...render} load={loadFile} {...state} />)

  // Requests of two devices can be answered in the other order. What was chosen or started last stays on display.
  const lastIntent = useRef(0)
  function choose(id: string) {
    lastIntent.current++
    if (isLiveBench && live.session) manualLiveChoice.current = { session: live.session.runId, run: id }
    setChosen(id)
  }

  function take(run: FirmwareRun, { intent, takesFocus = false }: { intent: number; takesFocus?: boolean }) {
    const isLatest = intent === lastIntent.current
    if (isLatest) setChosen(run.id)
    session.follow(run, { comesIntoView: isLatest, takesFocus: takesFocus && isLatest })
  }

  /** Of a run that the shown record has started. */
  function show(run: FirmwareRun) {
    lab.remember(run)
    take(run, { intent: ++lastIntent.current })
  }

  function editChipTime(ref: string, text: string) {
    onChipTime(ref, text)
    const problem = problemAt(lab.note(ref), 'record')
    if (problem && problem !== START_UNKNOWN) lab.clearProblem(ref, 'record')
  }

  async function power(ref: string, action: 'on' | 'off') {
    powerFocusRef.current = ref
    setPowered({ ref, isRestart: false })
    if (action === 'on') lab.setNote(ref, { notice: '' })
    if (action === 'off') return live.powerOff()
    const intent = ++lastIntent.current
    const run = await live.powerOn(ref, revision)
    if (!run) return
    lab.remember(run)
    take(run, { intent })
  }

  function restart() {
    setPowered({ ref: live.session?.ref ?? '', isRestart: true })
    return live.restart()
  }

  async function showCreated(request: Promise<FirmwareRun | null>, focus?: { takesFocus: boolean }) {
    const intent = ++lastIntent.current
    const run = await request
    if (run) take(run, { intent, ...focus })
  }

  function record(ref: string, endNs: number) {
    lab.clearProblem(ref, 'record')
    const same = entries.find(({ run, kind }) => kind === 'own' && run.revision === revision && 'firmware' in run &&
      run.firmware.kind === 'start' && run.firmware.ref === ref && run.firmware.end_ns === endNs)?.run as LabFirmwareRun | undefined
    if (same) session.pointAt(same)
    else void showCreated(lab.record(ref, endNs))
  }

  const runScenario = (ref: string, { id, isTooLong }: ScenarioRow) => showCreated(isTooLong ? lab.experiment(ref, id) : lab.qualify(ref, id))

  /** The button goes with the summary of the ended run, so its focus moves to the new entry. */
  const repeat = (run: FirmwareRun, limitS: number | null) =>
    showCreated(lab.repeat(run, async () => { if (limitS !== null) await session.raiseProject(limitS) }), { takesFocus: true })

  /** Runs the scenario of a stored record again, as an experiment. */
  const repeatRecord = async ({ id, ref, scenario }: FirmwareRun) => showCreated(lab.experiment(ref, scenario.id, { source: id, place: `experiment ${id}` }), { takesFocus: true })

  function focusDeviceControls(ref: string) {
    root.current?.querySelector(`[data-mcu-ref="${CSS.escape(ref)}"]`)
      ?.querySelector<HTMLElement>('[data-power-button], [data-record-button]')?.focus()
  }

  async function upload(ref: string, payload: UploadPayload) {
    if (await lab.upload(ref, payload)) focusDeviceControls(ref)
  }

  async function reuse(ref: string) {
    if (await lab.reuse(ref)) focusDeviceControls(ref)
  }

  const powerProblemOf = (ref: string) => live.problem && powered.ref === ref ? problemText(live.problem, 'power') : ''
  const listedLive = open.firmware.find(run => run.firmware.run === live.session?.runId)
  const absentPower = capabilities && absentDevicePower({ capabilities, session: live.session, listed: listedLive, places: open.places, busy: !!live.busy, canWrite, current, now: now.getTime() })

  function renderDevice(mcu: FirmwareCapabilities['mcus'][number], loaded: FirmwareCapabilities) {
    const { ref } = mcu
    const note = lab.note(ref)
    return <LabDevice revisionMeta={project} key={ref} mcu={mcu} flashBytes={loaded.flash?.[mcu.target] ?? 0} uploadProfile={loaded.profiles?.[mcu.target]?.upload}
      assignment={loaded.assignments?.[ref]} upload={loaded.uploads?.[ref]} scenarios={scenarioRows({ ...loaded, runs, endings }, ref)} reusable={history?.reusable[ref]}
      unavailable={firmwareUnavailableReason(loaded, mcu.target)} canWrite={canWrite} current={current} now={now} projectName={name}
      busy={live.busy && powered.ref === ref ? 'power' : note.busy} problem={problemAt(note, 'device')} notice={note.notice}
      uploadProblem={note.uploadProblem} uploadOpen={note.uploadOpen} onUploadOpen={open => lab.setNote(ref, { uploadOpen: open, uploadProblem: '' })}
      onUpload={payload => void upload(ref, payload)}
      controls={renderPower(mcu, loaded)} onRun={scenario => void runScenario(ref, scenario)} onReuse={() => void reuse(ref)} />
  }

  function renderPower(mcu: FirmwareCapabilities['mcus'][number], loaded: FirmwareCapabilities) {
    const { ref } = mcu
    const note = lab.note(ref)
    const { session: liveSession } = live
    const isBusy = !!live.busy || (!!note.busy && note.busy !== 'run')
    const powerView = devicePower({ mcu, capabilities: loaded, session: liveSession, listed: listedLive, places: open.places, busy: isBusy, canWrite, current, now: now.getTime() })
    const longestNs = longestChipTime(loaded.limits)
    const isBlocked = blockedReason({ issues: mcu.issues, current, available: !firmwareUnavailableReason(loaded, mcu.target), hasFirmware: !!loaded.assignments?.[ref] }) !== null
    return <>
      <LabPower mcuRef={ref} namesDevice={namesDevice} power={powerView} problem={powerProblemOf(ref)} isOwnPress={!powered.isRestart} onPower={action => void power(ref, action)} onAllow={seconds => { if (liveSession) void session.raise(firmwareRunId(liveSession.runId), seconds) }} />
      {canWrite && <LabRecord mcuRef={ref} namesDevice={namesDevice} text={longestNs === null ? DEFAULT_CHIP_SECONDS : chipTimes[ref] ?? DEFAULT_CHIP_SECONDS} onText={text => editChipTime(ref, text)} longestNs={longestNs}
        isBlocked={isBlocked} isBusy={!!note.busy} places={open.places} refusal={problemAt(note, 'record')} onRecord={endNs => record(ref, endNs)} />}
    </>
  }

  const namesDevice = (found?.length ?? 0) > 1 || open.firmware.some(run => isOpen(run) && !hasDevice(run.firmware.ref)) || [...rows, ...olderRows].some(run => !hasDevice(run.ref))
  const liveMcu = found?.find(mcu => mcu.ref === live.session?.ref)
  const liveDevice = capabilities && found?.find(item => firmwareSupportsLive(capabilities, item.target))
  const assignment = liveMcu && capabilities?.assignments?.[liveMcu.ref]
  const runList = isOpenPart && <LabOpenRuns revisionMeta={project} session={session} state={{ ...open, starting: lab.isStarting ? { revision, again: null } : null }} entries={entries} revision={revision} canRun={canWrite}
    isCurrentRevision={id => current && id === revision} firmware={{
      shown: shown?.id ?? '', onShow: run => choose(run.firmware.run), places: open.places, namesDevice, liveBadge: run => liveBadge(run, live.session),
      absent: absentPower && live.session && { run: live.session.runId, power: absentPower, problem: powerProblemOf(live.session.ref), onPowerOff: () => void power(live.session!.ref, 'off') },
    }} />
  const limit = isOpenPart && hasDevices && <LabLimit limitS={open.limitS} canChange={canWrite} isChanging={isChangingLimit} onChanging={setChangingLimit} onSave={session.saveLimit} />

  return <div ref={root} className="lab-firmware-part">
    {isOpenPart && <LabLimitForm />}
    {open.error && isOpenPart && <div role="alert" className="banner" data-tone="error">{open.error} <button type="button" className="btn" data-variant="ghost" onClick={session.dismissError}>Dismiss</button></div>}
    {lab.loadProblem && <div role="alert" className="banner" data-tone="error">{lab.loadProblem} <button type="button" className="btn" data-variant="link" onClick={lab.retry}>Retry</button></div>}
    {!capabilities && !lab.loadProblem && <div className="panel"><p className="empty-state" data-inline>Loading firmware…</p></div>}
    {found?.length === 0 && <div className="panel"><p className="empty-state" data-inline>This design has no microcontroller. Firmware needs one.</p></div>}
    {capabilities && hasWorkbench && <div ref={workbenchRef} className="lab-firmware-workbench" data-firmware-workbench data-live={isLiveBench || undefined} data-idle={isIdle || undefined} data-resizable={benchSplit.active && !isLiveBench || undefined}
      style={benchSplit.hasCustomSize ? { '--lab-bench-size': `${benchSplit.value}px` } as CSSProperties : undefined}>
      {(!isLiveBench || hasOtherOpenRuns) && <div id="lab-firmware-bench" ref={benchRef} className="lab-firmware-bench"
        data-runs-resizable={hasDevices && runsSplit.active ? 'true' : undefined}
        data-runs-resized={hasDevices && runsSplit.hasCustomSize ? 'true' : undefined}
        style={hasDevices && runsSplit.hasCustomSize ? { '--lab-devices-height': `${runsSplit.value}px` } as CSSProperties : undefined}>
      {!isLiveBench && hasDevices && <div id="lab-firmware-devices" ref={devicesRef} className="lab-firmware-devices" data-firmware-devices>{found?.map(mcu => renderDevice(mcu, capabilities))}</div>}
      {hasDevices && runsSplit.active && <ResizeHandle id="lab-firmware-runs-resize" controls="lab-firmware-devices" direction="vertical" ariaLabel="Resize device controls and runs list"
        value={runsSplit.value} defaultValue={runsSplit.defaultValue} min={runsSplit.min} max={runsSplit.max} valueUnit="pixels"
        onResize={runsSplit.onResize} onResizeTo={runsSplit.onResizeTo} onResizeEnd={runsSplit.onResizeEnd} onResizeCancel={runsSplit.onResizeCancel} onResizeReset={runsSplit.onResizeReset} />}
      <LabRuns revisionMeta={project} namesDevice={namesDevice} hideEnded={isLiveBench} runs={rows} older={olderRows} times={times} endings={endings} selected={shown?.id ?? ''} fresh={freshRunIds(ended, times, seen, lab.started)} now={now} onSelect={choose}
        limit={limit} hasOpenRuns={entries.length > 0}>{runList}</LabRuns>
      </div>}
      {benchSplit.active && <ResizeHandle id="lab-firmware-bench-resize" controls="lab-firmware-bench" direction="horizontal" ariaLabel="Resize Bench and Instrument"
        value={benchSplit.value} defaultValue={benchSplit.defaultValue} min={benchSplit.min} max={benchSplit.max} valueUnit="pixels"
        onResize={benchSplit.onResize} onResizeTo={benchSplit.onResizeTo} onResizeEnd={benchSplit.onResizeEnd} onResizeCancel={benchSplit.onResizeCancel} onResizeReset={benchSplit.onResizeReset} stickyGrip />}
      <div id="lab-firmware-instrument" className="lab-firmware-instrument" data-idle={isIdle || undefined}>
      {isLiveBench && liveMcu && <LabPower mcuRef={liveMcu.ref} namesDevice={namesDevice}
        power={devicePower({ mcu: liveMcu, capabilities, session: live.session, listed: listedLive, places: open.places, busy: !!live.busy, canWrite, current, now: now.getTime() })}
        problem={powerProblemOf(liveMcu.ref)} isOwnPress={!powered.isRestart} onPower={action => void power(liveMcu.ref, action)}
        onAllow={seconds => { if (live.session) void session.raise(firmwareRunId(live.session.runId), seconds) }}
        deviceSummary={<MetaRow items={[<strong>{liveMcu.mpn || liveMcu.target}</strong>, ...(assignment ? [<>Firmware <span className="mono">{assignment.image.slice(0, 12)}</span></>] : [])]} />} />}
      {shown ? <LabRunView revisionMeta={project} api={api} name={name} revision={revision} history={project.history} current={current} canWrite={canWrite}
        runId={shown.id} listed={shown} now={now} times={times[shown.id]} capabilities={capabilities} namesDevice={namesDevice} labels={pinLabels(capabilities, shown.ref, { injectableAnalog: live.session?.runId === shown.id ? live.session.injectableAnalog : undefined })}
        live={{ ...live, restart }} board={board} visible={visible} onCreated={show} onRepeat={repeatRecord} repeatProblem={problemAt(lab.note(shown.ref), `experiment ${shown.id}`)} onUnauthorized={onError} open={shownEntry}
        ending={{ code: endings[shown.id], limitS: open.limitS, canRun: canWrite, isCurrentRevision: current && shown.revision === revision, isStarting: lab.isStarting, problem: problemAt(lab.note(shown.ref), `again ${shown.id}`), onAgain: (run, limitS) => void repeat(run, limitS) }} /> : found?.length ? <section id="lab-firmware-idle" className="panel" aria-labelledby="lab-firmware-idle-title">
          <div className="empty-state">
            <p id="lab-firmware-idle-title" className="empty-state-title">No firmware runs yet</p>
            <p>{liveDevice
              ? `Power on${namesDevice ? ` ${liveDevice.ref}` : ''} for a live session, or run a scenario.`
              : 'Run a scripted scenario.'}</p>
          </div>
        </section> : null}
      </div>
    </div>}
    {!isLiveBench && <StoredRecords firmware={firmware} opened={!!openTrace}>
      <LabFirmware load={firmware} api={api} projectName={name} onError={onError} onRetry={onRetryFirmware}
        openTrace={openTrace} openCount={openCount} onShowTrace={onShowTrace} onCloseTrace={onCloseTrace} />
    </StoredRecords>}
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
