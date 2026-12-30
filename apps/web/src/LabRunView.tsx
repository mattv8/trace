import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ApiError, type createApi } from './api'
import { firmwareUnavailableReason, type FirmwareCapabilities, type FirmwareRun, type FirmwareTimes, type HumanIoPart } from './firmwareLive'
import { LabRunDetail } from './LabRunDetail.tsx'
import type { RevisionMeta } from './RevisionSelect'
import { LabExperiment } from './LabExperiment.tsx'
import { LabHumanIo } from './LabHumanIo.tsx'
import { LabPins } from './LabPins.tsx'
import type { PinLabel } from './labPins'
import { LabSerial } from './LabSerial.tsx'
import { readParts, type IoReading } from './labHumanIo'
import { createPresser, type Presser } from './labPress'
import type { LabFirmwareRun } from './lab'
import { problemText } from './labProblems'
import type { RunEnding } from './labRuns'
import { pressBlock, serialParts, serialView } from './labRunView'
import { eventsAt } from './pinRecord'
import { useTheme } from './theme'
import { useFirmwareRun } from './useFirmwareRun'
import type { useLiveSession } from './useLiveSession'
import { useRunPins } from './useRunPins'
import { useSerialPart } from './useSerialPart'

export type BoardState = { readings: IoReading[]; live: boolean; pressed: ReadonlySet<string>; blocked(part: HumanIoPart): string; onPress(part: HumanIoPart): void; onRelease(ref: string): void; restart?: { available: boolean; run(): void } }
type Props = { revisionMeta?: RevisionMeta; api: ReturnType<typeof createApi>; name: string; revision: string; history: string[]; now: Date; current: boolean; canWrite: boolean; runId: string; listed: FirmwareRun; times?: FirmwareTimes; capabilities: FirmwareCapabilities; labels: Record<string, PinLabel>; live: ReturnType<typeof useLiveSession>; board: ((state: BoardState) => ReactNode) | null; visible(): boolean; onCreated(run: FirmwareRun): void; onUnauthorized(error: unknown): void
  /** The run in the list of open runs, null once it has ended. */
  open: LabFirmwareRun | null
  ending: RunEnding
  /** Starts an experiment from this run, and shows it or says why it could not start. */
  onRepeat(run: FirmwareRun): Promise<void>
  /** Why that was refused. */
  repeatProblem: string }

export function LabRunView({ api, name, revision, revisionMeta, history, now, current, canWrite, runId, listed, times, capabilities, labels, live, board, visible, onCreated, onUnauthorized, open, ending, onRepeat, repeatProblem }: Props) {
  const followed = live.session?.runId === runId ? live.session : null
  const following = !!followed && followed.phase !== 'off'
  const loaded = useFirmwareRun({ api, name, runId: following ? '' : runId, canReadSerial: canWrite, visible, onUnauthorized })
  const data = following ? null : loaded.data?.run.id === runId ? loaded.data : null
  const run = { ...listed, ...(data ? data.run : followed ? { status: followed.status, checks: followed.checks } : {}), work: data?.run.work ?? listed.work }
  const [chosen, setChosen] = useState<{ runId: string; position: number | null; partNs: number }>({ runId, position: null, partNs: 0 })
  const { position, partNs } = chosen.runId === runId ? chosen : { position: null, partNs: 0 }
  const { placeNs, ...pins } = useRunPins({ api, name, run, record: data?.record ?? null, hasFailed: !!loaded.problem, session: followed, position, partNs })
  const partCount = serialParts(data?.serial ?? null, run)
  const serialPart = useSerialPart({ api, name, runId, count: partCount })
  const [view, setView] = useState<'tiles' | 'board'>('tiles')
  const [pressed, setPressed] = useState<ReadonlySet<string>>(new Set())
  const [pressProblem, setPressProblem] = useState('')
  const [action, setAction] = useState({ runId, busy: false, notice: '', problem: '' })
  const actionState = action.runId === runId ? action : { runId, busy: false, notice: '', problem: '' }
  const presser = useRef<Presser | null>(null)
  const context = useRef({ runId, api, name, onUnauthorized, onCreated })
  const generation = useRef(0)
  if (context.current.runId !== runId || context.current.api !== api || context.current.name !== name) generation.current++
  context.current = { runId, api, name, onUnauthorized, onCreated }
  const mounted = useRef(false)
  const version = generation.current
  const active = () => mounted.current && generation.current === version
  const { resolved } = useTheme()

  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => {
    setPressed(new Set())
    setPressProblem('')
    if (!followed || followed.phase !== 'on') return
    const instance = createPresser({
      send: (gpio, level) => api.firmwareInject(name, { expected: followed.revision, run_id: followed.runId, gpio, level }),
      onChange: value => { if (active()) setPressed(value) },
      onError: error => {
        if (!active()) return
        if (error instanceof ApiError && error.status === 401) context.current.onUnauthorized(error)
        else setPressProblem(problemText(error, 'press'))
      },
    })
    presser.current = instance
    return () => { presser.current = null; instance.releaseAll(); instance.dispose() }
  }, [api, name, runId, followed?.runId, followed?.revision, followed?.phase])

  async function perform(request: () => Promise<string>) {
    if (actionState.busy) return
    setAction({ runId, busy: true, notice: '', problem: '' })
    try {
      const notice = await request()
      if (active()) setAction({ runId, busy: false, notice, problem: '' })
    } catch (error) {
      if (!active()) return
      const isSignedOut = error instanceof ApiError && error.status === 401
      if (isSignedOut) context.current.onUnauthorized(error)
      setAction({ runId, busy: false, notice: '', problem: isSignedOut ? '' : problemText(error, 'press') })
    }
  }

  async function repeat(): Promise<string> {
    await onRepeat(run)
    return ''
  }

  async function inject(gpio: number, level: 0 | 1): Promise<string> {
    await api.firmwareInject(name, { expected: run.revision, run_id: run.id, gpio, level })
    return `GPIO ${gpio} ${level ? 'high' : 'low'} queued.`
  }

  const sameRevision = run.revision === revision
  const readings = readParts(capabilities.human_io ?? [], run.ref, pins.recordState === 'failed' ? 'failed' : pins.around && eventsAt(pins.around, placeNs), placeNs)
  const blocked = (part: HumanIoPart) => pressBlock({ canWrite, current, phase: followed?.phase ?? 'off', injectable: followed?.injectable ?? [], gpio: part.gpio })
  const onPress = (part: HumanIoPart) => { if (!blocked(part)) { setPressProblem(''); presser.current?.press(part) } }
  const onRelease = (ref: string) => presser.current?.release(ref)
  const restart = canWrite && current && (following || (!!followed && live.busy === 'restart')) ? {
    available: followed?.phase === 'on' && !live.busy,
    run: () => { if (followed?.phase === 'on' && !live.busy) void live.restart().then(created => { if (created && active()) context.current.onCreated(created) }) },
  } : undefined
  const boardState: BoardState = { readings, live: following, pressed, blocked, onPress, onRelease, restart }
  const choose = (change: Partial<typeof chosen>) => setChosen({ runId, position, partNs, ...change })
  const serial = serialView({ session: followed, serial: data?.serial ?? null, run, loading: loaded.loading || (!!followed && !data && followed.phase === 'off'), hasFailed: !!loaded.problem })

  return <LabRunDetail revisionMeta={revisionMeta} run={run} times={times} now={now} revision={revision} history={history} problem={loaded.problem ? problemText(loaded.problem, 'run') : ''} onRetry={loaded.retry} serialReadable={canWrite} open={open} ending={ending}
    io={sameRevision ? <LabHumanIo {...boardState} board={board?.(boardState) ?? null} view={view} onView={setView} problem={pressProblem} /> : null}
    serial={partCount > 1
      ? <LabSerial key={runId} text={serialPart.text} live={false} caption="Not on the time axis" pages={serialPart.pages} allowed={canWrite} resolvedTheme={resolved} />
      : <LabSerial key={runId} {...serial} allowed={canWrite} resolvedTheme={resolved} />}
    pins={<LabPins key={runId} {...pins} position={position} onPosition={value => choose({ position: value !== null && value < pins.reachedNs ? value : null })} partNs={partNs} onPart={value => choose({ partNs: value })} labels={sameRevision ? labels : {}} />}
    experiment={<LabExperiment run={run} pins={capabilities.mcus.find(mcu => mcu.ref === run.ref)?.pins ?? {}} current={current} canWrite={canWrite} unavailable={firmwareUnavailableReason(capabilities)} busy={actionState.busy} notice={actionState.notice} problem={actionState.problem || repeatProblem} onStart={() => void perform(repeat)} onInject={(gpio, level) => void perform(() => inject(gpio, level))} />}
  />
}
