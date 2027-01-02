import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ApiError, type createApi } from './api'
import { firmwareSupportsInteractive, firmwareUnavailableReason, type FirmwareCapabilities, type FirmwareRun, type FirmwareTimes, type HumanIoPart } from './firmwareLive'
import { LabRunDetail } from './LabRunDetail.tsx'
import type { RevisionMeta } from './RevisionSelect'
import { LabExperiment } from './LabExperiment.tsx'
import { LabHumanIo } from './LabHumanIo.tsx'
import { LabPins } from './LabPins.tsx'
import { LIVE_SHORT_WINDOW_NS, type PinLabel } from './labPins'
import { LabSerial } from './LabSerial.tsx'
import { readParts, type IoReading } from './labHumanIo'
import { createPresser, type Presser } from './labPress'
import type { LabFirmwareRun } from './lab'
import { isActive } from './labFirmwareState'
import { firmwareSerialMode } from './labRunLayout'
import { problemText } from './labProblems'
import type { RunEnding } from './labRuns'
import { pressBlock, serialParts, serialView } from './labRunView'
import { eventsAt } from './pinRecord'
import { blockText } from './serialTail'
import { useTheme } from './theme'
import { useFirmwareRun } from './useFirmwareRun'
import type { useLiveSession } from './useLiveSession'
import { useRunPins } from './useRunPins'
import { useSerialPart } from './useSerialPart'
import { formatFirmwarePin, formatFirmwarePinSpeech, isPortNamedTarget } from './firmwarePins'

const OPTIMISTIC_TIMEOUT_MS = 3000
const escapeRegExp = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/** The texts that name a pin in serial output. On a port-named target only the port counts, so GPIO5 is not PA5 there. */
export function serialPinNames(target: string, gpio: number): string[] {
  return isPortNamedTarget(target) ? [formatFirmwarePin(target, gpio)] : [`GPIO${gpio}`, `GPIO ${gpio}`]
}

export type BoardState = { readings: IoReading[]; live: boolean; pressed: ReadonlySet<string>; blocked(part: HumanIoPart): string; onPress(part: HumanIoPart): void; onRelease(ref: string): void; linkedGpios: ReadonlySet<number>; onHoverGpio(gpio: number | null): void; restart?: { available: boolean; run(): void } }
type Props = { revisionMeta?: RevisionMeta; api: ReturnType<typeof createApi>; name: string; revision: string; history: string[]; now: Date; current: boolean; canWrite: boolean; runId: string; listed: FirmwareRun; times?: FirmwareTimes; capabilities: FirmwareCapabilities; labels: Record<string, PinLabel>; live: ReturnType<typeof useLiveSession>; board: ((state: BoardState) => ReactNode) | null; visible(): boolean; onCreated(run: FirmwareRun): void; onUnauthorized(error: unknown): void
  /** The run in the list of open runs, null once it has ended. */
  open: LabFirmwareRun | null
  ending: RunEnding
  /** Starts an experiment from this run, and shows it or says why it could not start. */
  onRepeat(run: FirmwareRun): Promise<void>
  /** Why that was refused. */
  repeatProblem: string; namesDevice?: boolean }

export function LabRunView({ api, name, revision, revisionMeta, history, now, current, canWrite, runId, listed, times, capabilities, labels, live, board, visible, onCreated, onUnauthorized, open, ending, onRepeat, repeatProblem, namesDevice = true }: Props) {
  const followed = live.session?.runId === runId ? live.session : null
  const following = !!followed && followed.phase !== 'off'
  const loaded = useFirmwareRun({ api, name, runId: following ? '' : runId, canReadSerial: canWrite, visible, onUnauthorized })
  const data = following ? null : loaded.data?.run.id === runId ? loaded.data : null
  const run = { ...listed, ...(data ? data.run : followed ? { status: followed.status, checks: followed.checks } : {}), work: data?.run.work ?? listed.work }
  const [chosen, setChosen] = useState<{ runId: string; position: number | null; partNs: number }>({ runId, position: null, partNs: 0 })
  const { position, partNs } = chosen.runId === runId ? chosen : { position: null, partNs: 0 }
  const [liveWindowNs, setLiveWindowNs] = useState(LIVE_SHORT_WINDOW_NS)
  const [optimistic, setOptimistic] = useState<ReadonlyMap<number, { at_ns: number; level: 0 | 1 }>>(new Map())
  const optimisticTimers = useRef(new Map<number, ReturnType<typeof setTimeout>>())
  const [optimisticAnalog, setOptimisticAnalog] = useState<ReadonlyMap<number, { at_ns: number; mv: number }>>(new Map())
  const optimisticAnalogTimers = useRef(new Map<number, ReturnType<typeof setTimeout>>())
  const [draggingAnalog, setDraggingAnalog] = useState<{ pin: number; mv: number } | null>(null)
  const [hoveredGpio, setHoveredGpio] = useState<number | null>(null)
  const linkedGpios = useMemo(() => {
    const linked = new Set<number>()
    if (hoveredGpio !== null) linked.add(hoveredGpio)
    if (draggingAnalog) linked.add(draggingAnalog.pin)
    return linked
  }, [hoveredGpio, draggingAnalog])
  const { placeNs, ...pins } = useRunPins({ api, name, run, record: data?.record ?? null, hasFailed: !!loaded.problem, session: followed, position, partNs, liveWindowNs })
  const partCount = serialParts(data?.serial ?? null, run)
  const serialPart = useSerialPart({ api, name, runId, count: partCount })
  const [view, setView] = useState<'tiles' | 'board'>('tiles')
  const [pressed, setPressed] = useState<ReadonlySet<string>>(new Set())
  const pendingPresses = useRef(new Set<string>())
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
    setOptimistic(new Map())
    setOptimisticAnalog(new Map())
    setDraggingAnalog(null)
    setHoveredGpio(null)
    return () => {
      for (const timer of optimisticTimers.current.values()) clearTimeout(timer)
      optimisticTimers.current.clear()
      for (const timer of optimisticAnalogTimers.current.values()) clearTimeout(timer)
      optimisticAnalogTimers.current.clear()
    }
  }, [runId, followed?.phase])
  useEffect(() => {
    if (!pins.around) return
    const events = [...pins.around.state, ...pins.around.events]
    setOptimistic(previous => {
      const next = new Map(previous)
      for (const [gpio, value] of previous) {
        if (events.some(event => event.kind === 'input' && event.gpio === gpio && event.level === value.level && event.at_ns >= value.at_ns)) {
          next.delete(gpio)
          clearTimeout(optimisticTimers.current.get(gpio))
          optimisticTimers.current.delete(gpio)
        }
      }
      return next.size === previous.size ? previous : next
    })
    setOptimisticAnalog(previous => {
      const next = new Map(previous)
      for (const [pin, value] of previous) {
        if (events.some(event => event.kind === 'analog' && event.pin === pin && event.mv === value.mv && event.at_ns >= value.at_ns)) {
          next.delete(pin)
          clearTimeout(optimisticAnalogTimers.current.get(pin))
          optimisticAnalogTimers.current.delete(pin)
        }
      }
      return next.size === previous.size ? previous : next
    })
  }, [pins.around])
  useEffect(() => {
    setPressed(new Set())
    pendingPresses.current.clear()
    setPressProblem('')
    if (!followed || followed.phase !== 'on') return
    const instance = createPresser({
      send: (gpio, level) => api.firmwareInject(name, { expected: followed.revision, run_id: followed.runId, gpio, level }),
      onChange: value => { if (active()) setPressed(value) },
      onError: error => {
        if (!active()) return
        pendingPresses.current.clear()
        for (const timer of optimisticTimers.current.values()) clearTimeout(timer)
        optimisticTimers.current.clear()
        setOptimistic(new Map())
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
    return `${formatFirmwarePinSpeech(run.target ?? '', gpio)} ${level ? 'high' : 'low'} queued.`
  }

  const sameRevision = run.revision === revision
  const readings = readParts(capabilities.human_io ?? [], run.ref, pins.recordState === 'failed' ? 'failed' : pins.around && eventsAt(pins.around, placeNs), placeNs, run.target ?? '')
  const blocked = (part: HumanIoPart) => pressBlock({ canWrite, current, phase: followed?.phase ?? 'off', injectable: followed?.injectable ?? [], gpio: part.gpio, target: run.target })
  const mark = (part: HumanIoPart, level: 0 | 1 | null) => {
    if (part.gpio === null || level === null) return
    const gpio = part.gpio
    clearTimeout(optimisticTimers.current.get(gpio))
    setOptimistic(previous => new Map(previous).set(gpio, { at_ns: pins.reachedNs, level }))
    optimisticTimers.current.set(gpio, setTimeout(() => {
      optimisticTimers.current.delete(gpio)
      setOptimistic(previous => {
        const next = new Map(previous)
        next.delete(gpio)
        return next
      })
    }, OPTIMISTIC_TIMEOUT_MS))
  }
  const onPress = (part: HumanIoPart) => { if (!blocked(part) && presser.current && !pendingPresses.current.has(part.ref)) { pendingPresses.current.add(part.ref); setPressProblem(''); mark(part, part.active); presser.current.press(part) } }
  const onRelease = (ref: string) => {
    const part = readings.find(reading => reading.part.ref === ref)?.part
    if (part && pendingPresses.current.delete(ref)) mark(part, part.released)
    presser.current?.release(ref)
  }
  const injectableAnalog = following && followed?.phase === 'on' && canWrite && current ? followed.injectableAnalog : []
  const onAnalog = (part: HumanIoPart, mv: number) => {
    if (!followed || part.gpio === null || !injectableAnalog.includes(part.gpio)) return
    const pin = part.gpio
    clearTimeout(optimisticAnalogTimers.current.get(pin))
    setOptimisticAnalog(previous => new Map(previous).set(pin, { at_ns: pins.reachedNs, mv }))
    optimisticAnalogTimers.current.set(pin, setTimeout(() => {
      optimisticAnalogTimers.current.delete(pin)
      setOptimisticAnalog(previous => {
        const next = new Map(previous)
        next.delete(pin)
        return next
      })
    }, OPTIMISTIC_TIMEOUT_MS))
    void api.firmwareInject(name, { expected: followed.revision, run_id: followed.runId, gpio: pin, mv }).catch(error => {
      clearTimeout(optimisticAnalogTimers.current.get(pin))
      optimisticAnalogTimers.current.delete(pin)
      if (!active()) return
      setOptimisticAnalog(previous => {
        const next = new Map(previous)
        next.delete(pin)
        return next
      })
      if (error instanceof ApiError && error.status === 401) context.current.onUnauthorized(error)
      else setPressProblem(problemText(error, 'press'))
    })
  }
  const restart = canWrite && current && (following || (!!followed && live.busy === 'restart')) ? {
    available: followed?.phase === 'on' && !live.busy,
    run: () => { if (followed?.phase === 'on' && !live.busy) void live.restart().then(created => { if (created && active()) context.current.onCreated(created) }) },
  } : undefined
  const boardState: BoardState = { readings, live: following, pressed, blocked, onPress, onRelease, restart, linkedGpios, onHoverGpio: setHoveredGpio }
  const choose = (change: Partial<typeof chosen>) => setChosen({ runId, position, partNs, ...change })
  const serial = serialView({ session: followed, serial: data?.serial ?? null, run, loading: loaded.loading || (!!followed && !data && followed.phase === 'off'), hasFailed: !!loaded.problem })
  const hasSerialText = Boolean(serial.text?.length) || Boolean(serial.tail?.blocks.some(block => block.bytes.length > 0))
  const serialMode = firmwareSerialMode({ serialReadable: canWrite, isLive: following, isOpen: Boolean(open) || isActive(run), isLoading: Boolean(serial.isLoading), hasText: hasSerialText, hasPages: partCount > 1 })
  const serialText = useMemo(() => linkedGpios.size ? serial.text ?? (serial.tail ? serial.tail.blocks.map(blockText).join('') : '') : '', [linkedGpios, serial.text, serial.tail])
  const serialLinked = [...linkedGpios].some(gpio => {
    const names = new Set<string>(serialPinNames(run.target ?? '', gpio))
    if (sameRevision) {
      const label = labels[String(gpio)]?.name
      if (label && label.length >= 2) names.add(label)
      for (const part of capabilities.human_io ?? []) {
        if (!part.traced || part.mcu !== run.ref || part.gpio !== gpio) continue
        if (part.ref.length >= 2) names.add(part.ref)
        if (part.label && part.label.length >= 3) names.add(part.label)
        for (const word of part.label?.match(/[A-Za-z0-9_]{3,}/g) ?? []) names.add(word)
        if (part.net && part.net.length >= 3) names.add(part.net)
      }
    }
    return [...names].some(pinName => new RegExp(`(?<![A-Za-z0-9_])${escapeRegExp(pinName)}(?![A-Za-z0-9_])`, 'i').test(serialText))
  })

  return <LabRunDetail revisionMeta={revisionMeta} run={run} times={times} now={now} revision={revision} history={history} problem={loaded.problem ? problemText(loaded.problem, 'run') : ''} onRetry={loaded.retry} serialReadable={canWrite} serialMode={serialMode} ioCount={sameRevision ? readings.length : 0} open={open} ending={ending} namesDevice={namesDevice} hideSummary={following} linkedGpios={linkedGpios} onHoverGpio={setHoveredGpio} pinLabels={sameRevision ? labels : undefined}
    io={sameRevision ? <LabHumanIo {...boardState} target={run.target ?? ''} board={board?.(boardState) ?? null} view={view} onView={setView} problem={pressProblem} injectableAnalog={injectableAnalog} onAnalog={onAnalog} onDragAnalog={setDraggingAnalog} /> : null}
    serial={partCount > 1
      ? <LabSerial key={`serial:${runId}`} mode={serialMode} text={serialPart.text} live={false} caption="Not on the time axis" pages={serialPart.pages} allowed={canWrite} resolvedTheme={resolved} linked={serialLinked} />
      : <LabSerial key={`serial:${runId}`} {...serial} mode={serialMode} note={loaded.problem && !serial.note ? 'Serial output is unavailable.' : serial.note} allowed={canWrite} resolvedTheme={resolved} linked={serialLinked} />}
    pins={<LabPins key={`pins:${runId}`} {...pins} target={run.target ?? ''} position={position} onPosition={value => choose({ position: value !== null && value < pins.reachedNs ? value : null })} partNs={partNs} onPart={value => choose({ partNs: value })} labels={sameRevision ? labels : {}} liveWindowNs={liveWindowNs} onLiveWindow={setLiveWindowNs} optimistic={optimistic} optimisticAnalog={optimisticAnalog} draggingAnalog={draggingAnalog} linkedGpios={linkedGpios} onHoverGpio={setHoveredGpio} />}
    experiment={<LabExperiment run={run} pins={capabilities.mcus.find(mcu => mcu.ref === run.ref)?.pins ?? {}} current={current} canWrite={canWrite}
      unavailable={firmwareUnavailableReason(capabilities, run.target)} interactive={firmwareSupportsInteractive(capabilities, run.target)}
      busy={actionState.busy} notice={actionState.notice} problem={actionState.problem || repeatProblem} onStart={() => void perform(repeat)} onInject={(gpio, level) => void perform(() => inject(gpio, level))} />}
  />
}
