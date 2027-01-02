import { useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import type { FirmwareMark } from './firmwareLive'
import { analogY56, buildLanes, formatScaledVoltage, laneWord, levelAt, levelWord, partLengths, partWord, seconds, ticks, voltageAt, LIVE_SHORT_WINDOW_NS, LIVE_WINDOW_NS, RECORD_WORDS, type PinEvent, type PinLabel, type PinLevel, type PinMode, type PinPicture, type RecordState } from './labPins'
import { digitalPath, drawEvents, drawMarks, eventsAtMarks, laneX, NARROWEST_CHANGE_PX, voltagePath56, type LaneDrawing, type TimeRange } from './pinDrawing'
import { countUntil, eventsAt, timeAfter, timeBefore, type Stretch } from './pinRecord'
import './LabPins.css'
import { formatFirmwarePin, formatFirmwarePinSpeech } from './firmwarePins'

type Props = {
  target?: string
  recordState: RecordState
  mode: PinMode
  /** The end of the time axis, and how far the record goes on it. */
  axisNs: number
  reachedNs: number
  liveReceivedAt?: number
  isLiveOn?: boolean
  /** Null for the newest place. */
  position: number | null
  onPosition(next: number | null): void
  /** The length of the part to show, 0 for the whole record. */
  partNs: number
  onPart(partNs: number): void
  range: TimeRange
  picture: PinPicture
  /** The marks of the whole record, so that a part has the same lanes. */
  recordMarks: FirmwareMark[]
  /** Whether the lanes are drawn only up to the place. */
  isRevealed: boolean
  /** The piece of the record around the place, null until it is loaded. */
  around: Stretch | null
  /** Whether it says for sure which event comes after the place. */
  isNextKnown: boolean
  isLoading: boolean
  hasProblem: boolean
  /** Whether the part shown could not be loaded any further, although the record goes on in it. */
  isPartCut: boolean
  onRetry(): void
  labels: Record<string, PinLabel>
  liveWindowNs?: number
  onLiveWindow?(ns: number): void
  optimistic?: ReadonlyMap<number, { at_ns: number; level: 0 | 1 }>
  optimisticAnalog?: ReadonlyMap<number, { at_ns: number; mv: number }>
  draggingAnalog?: { pin: number; mv: number } | null
  linkedGpios?: ReadonlySet<number>
  onHoverGpio?(gpio: number | null): void
}

const LANE_WIDTH_BEFORE_MEASURING_PX = 1000
const LOADING = 'Loading…'
const DASHES = { solid: undefined, unknown: '5 3', undriven: '1 4' }
const EMPTY_DRAWING: LaneDrawing = { lines: [], busy: [] }

/** The events in a stretch of time, with the last one before it. */
function eventsWithin(events: PinEvent[], { fromNs, toNs }: TimeRange): PinEvent[] {
  return events.slice(Math.max(0, countUntil(events, fromNs) - 1), countUntil(events, toNs))
}

function marksAround(marks: FirmwareMark[], { fromNs, toNs }: TimeRange): FirmwareMark[] {
  return marks.slice(Math.max(0, countUntil(marks, fromNs) - 1), countUntil(marks, toNs) + 1)
}

function joinPins(pins: string[]): string {
  return pins.length < 2 ? pins.join('') : `${pins.slice(0, -1).join(', ')} and ${pins.at(-1)}`
}

/** A changed width is measured in the next frame, as the observer may not change sizes itself. */
function useLaneWidth() {
  const section = useRef<HTMLElement>(null)
  const [width, setWidth] = useState(LANE_WIDTH_BEFORE_MEASURING_PX)
  useLayoutEffect(() => {
    const element = section.current
    if (!element) return
    const measure = () => {
      const graph = element.querySelector('.lab-pin-graph')
      if (graph) setWidth(graph.getBoundingClientRect().width || LANE_WIDTH_BEFORE_MEASURING_PX)
    }
    measure()
    let frame = 0
    const observer = new ResizeObserver(() => { cancelAnimationFrame(frame); frame = requestAnimationFrame(measure) })
    observer.observe(element)
    return () => { cancelAnimationFrame(frame); observer.disconnect() }
  }, [])
  return { section, width }
}

function wordsWithoutLanes({ recordState, mode }: Pick<Props, 'recordState' | 'mode'>): string {
  if (recordState !== 'known') return RECORD_WORDS[recordState]
  return mode === 'ended' ? 'No pin changes recorded.' : 'Nothing is recorded yet.'
}

export function LabPins(props: Props) {
  const { recordState, reachedNs, picture, isLoading } = props
  if (recordState === 'known' && (reachedNs || picture.events.length || (props.mode === 'live' && !!props.optimisticAnalog?.size))) return <PinLanes {...props} />
  return <section id="firmware-gpio-lanes" className="panel" aria-labelledby="firmware-pins-title" aria-busy={isLoading || undefined}>
    <h3 id="firmware-pins-title" className="section-title">Pins</h3>
    <p className="empty-state" data-inline>{wordsWithoutLanes(props)}</p>
  </section>
}

function PinLanes({ target = '', mode, axisNs: pollAxisNs, reachedNs, liveReceivedAt, isLiveOn, position, onPosition, partNs, onPart, range: providedRange, picture, recordMarks, isRevealed, around, isNextKnown, isLoading, hasProblem, isPartCut, onRetry, labels, liveWindowNs, onLiveWindow, optimistic, optimisticAnalog, draggingAnalog, linkedGpios, onHoverGpio }: Props) {
  const isLive = mode === 'live'
  const axisNs = useLiveAxis(pollAxisNs, reachedNs, isLive && !!isLiveOn, liveReceivedAt)
  const [localWindowNs, setLocalWindowNs] = useState(LIVE_SHORT_WINDOW_NS)
  const activeLiveWindowNs = liveWindowNs ?? localWindowNs
  const range = isLive ? { fromNs: Math.max(0, axisNs - activeLiveWindowNs), toNs: axisNs } : providedRange
  const placeNs = Math.max(0, Math.min(position ?? reachedNs, reachedNs))
  const { section, width } = useLaneWidth()
  const { playing, setPlaying } = usePlaying({ canPlay: !isLive && !hasProblem, isWaiting: !around, placeNs, reachedNs, onPosition })
  const lanes = useMemo(() => buildLanes(picture.events, recordMarks), [picture.events, recordMarks])
  const analogLanes = useMemo(() => {
    const byPin = new Map(lanes.analog.map(lane => [lane.pin, lane]))
    if (isLive && optimisticAnalog) {
      for (const pin of optimisticAnalog.keys()) {
        if (!byPin.has(pin)) byPin.set(pin, { key: `${pin}-analog`, pin, events: [] })
      }
    }
    return [...byPin.values()].sort((a, b) => a.pin - b.pin)
  }, [lanes.analog, isLive, optimisticAnalog])
  const drawnRange = { fromNs: range.fromNs, toNs: Math.min(range.toNs, picture.knownNs, isRevealed ? placeNs : reachedNs) }
  const drawings = useMemo(() => {
    const narrowestNs = NARROWEST_CHANGE_PX * (range.toNs - range.fromNs) / width
    const marks = marksAround(picture.marks, drawnRange)
    const atMarks = eventsAtMarks(marks)
    return new Map([...lanes.digital, ...lanes.analog].map(lane => {
      const overview = drawMarks(marks, atMarks.get(lane.key) ?? [], narrowestNs)
      const exact = drawEvents(eventsWithin(lane.events, drawnRange), drawnRange.toNs, narrowestNs)
      return [lane.key, { lines: [...overview.lines, ...exact.lines], busy: [...overview.busy, ...exact.busy] }]
    }))
  }, [picture.marks, lanes, range.fromNs, range.toNs, drawnRange.toNs, width])
  const drawing = (key: string) => drawings.get(key) ?? EMPTY_DRAWING

  const now = useMemo(() => around && eventsAt(around, placeNs), [around, placeNs])
  const levelOf = (lane: { gpio: number; kind: string }) => now ? levelAt(now, lane.gpio, placeNs, lane.kind) : undefined
  const optimisticFor = (lane: { gpio: number; kind: string }) => {
    const value = isLive && lane.kind === 'input' ? optimistic?.get(lane.gpio) : undefined
    return value && (value.at_ns >= picture.knownNs || value.level !== levelOf(lane)) ? value : undefined
  }
  const levelText = (lane: { gpio: number; kind: string }) => {
    const value = optimisticFor(lane)
    return value ? levelWord(value.level, labels[String(lane.gpio)], lane.kind) : now ? levelWord(levelOf(lane), labels[String(lane.gpio)], lane.kind) : LOADING
  }
  const optimisticAnalogFor = (pin: number) => {
    const value = isLive ? optimisticAnalog?.get(pin) : undefined
    return value && (value.at_ns >= picture.knownNs || value.mv !== (now ? voltageAt(now, pin, placeNs) : undefined)) ? value : undefined
  }
  const voltageText = (pin: number) => {
    const opt = optimisticAnalogFor(pin)
    if (opt) return `${opt.mv} mV`
    if (!now) return LOADING
    const voltage = voltageAt(now, pin, placeNs)
    return voltage === undefined ? 'Not known' : `${voltage} mV`
  }
  const hidden = lanes.digital.filter(lane => lane.kind === 'gpio' && !lane.isDriven)
  const digital = lanes.digital.filter(lane => !hidden.includes(lane)).sort((a, b) => {
    const aOrder = labels[String(a.gpio)]?.order ?? Infinity
    const bOrder = labels[String(b.gpio)]?.order ?? Infinity
    return (aOrder === bOrder ? 0 : aOrder - bOrder) || a.gpio - b.gpio || (a.kind === 'input' ? -1 : b.kind === 'input' ? 1 : a.kind.localeCompare(b.kind))
  })
  const hiddenAt = (level: PinLevel) => hidden.filter(lane => levelOf(lane) === level).map(lane => formatFirmwarePin(target, lane.gpio))
  const styles = new Set(digital.flatMap(lane => drawing(lane.key).lines.map(line => line.style)))
  const isBusy = [...digital, ...analogLanes].some(lane => drawing(lane.key).busy.length)
  const lengths = partLengths(axisNs)
  const canShorten = !isLive && lengths.some(length => !partNs || length < partNs)
  const marker = laneX(placeNs, range)

  function move(time: number) {
    setPlaying(false)
    setSteppingOn(false)
    onPosition(time)
  }

  const [isSteppingOn, setSteppingOn] = useState(false)
  useEffect(() => {
    if (!isSteppingOn || !around || !isNextKnown) return
    setSteppingOn(false)
    onPosition(timeAfter(around, placeNs) ?? reachedNs)
  }, [isSteppingOn, around, isNextKnown, placeNs, reachedNs])

  function stepOn() {
    setPlaying(false)
    setSteppingOn(true)
  }

  function onSliderKey(event: KeyboardEvent<HTMLInputElement>) {
    const next = sliderTarget(event.key, { placeNs, shownNs: range.toNs - range.fromNs, reachedNs })
    if (next === undefined) return
    event.preventDefault()
    move(next)
  }

  return <section id="firmware-gpio-lanes" ref={section} className="panel" aria-labelledby="firmware-pins-title" aria-busy={isLoading || undefined}>
    <h3 id="firmware-pins-title" className="section-title">Pins</h3>
    <div id="lab-pin-toolbar" className="toolbar lab-pin-toolbar">
      {isLive ? <><span className="badge" data-status="info">Live</span><span className="num">Chip time {seconds(placeNs)}</span>
        <label className="lab-pin-span">Show <select id="lab-pin-span" className="field-quiet lab-pin-span-length" value={activeLiveWindowNs} onChange={event => { const next = Number(event.target.value); setLocalWindowNs(next); onLiveWindow?.(next) }}>
          <option value={LIVE_SHORT_WINDOW_NS}>Last 10 s</option><option value={LIVE_WINDOW_NS}>Last 60 s</option>
        </select></label></> : <>
        <button type="button" className="btn" data-variant="secondary" onClick={() => setPlaying(!playing)}>{playing ? 'Pause' : 'Play'}</button>
        <button type="button" className="btn" data-variant="secondary" aria-disabled={!around || undefined} onClick={() => { if (around) move(timeBefore(around, placeNs)) }}>Previous event</button>
        <button type="button" className="btn" data-variant="secondary" aria-disabled={!around || undefined} onClick={() => { if (around) stepOn() }}>Next event</button>
        <span className="num">{seconds(placeNs)} of {seconds(mode === 'open' ? reachedNs : axisNs)}{mode === 'open' && ' so far'}</span>
        {!!lengths.length && <label className="lab-pin-span">Show <select id="lab-pin-span" className="field-quiet lab-pin-span-length" value={partNs} onChange={event => onPart(Number(event.target.value))}>
          <option value={0}>Whole record</option>
          {lengths.map(length => <option key={length} value={length}>{partWord(length)}</option>)}
        </select></label>}
      </>}
    </div>
    {(hasProblem || isPartCut) && <div role="alert" className="banner" data-tone="error"><span>This part of the record could not be loaded{isPartCut && ' any further'}.</span> <button type="button" className="btn" data-variant="link" onClick={onRetry}>Retry</button></div>}
    {!isLive && <div className="lab-pin-axis-row"><input className="lab-pin-slider" type="range" aria-label="Replay time" aria-valuetext={`${seconds(placeNs)} of ${seconds(axisNs)}`} min="0" max={axisNs} step="any" value={placeNs} onKeyDown={onSliderKey} onChange={event => move(Math.round(Number(event.target.value)))} /></div>}
    {!lanes.digital.length && !analogLanes.length && <p className="empty-state" data-inline>No pin changes recorded.</p>}
    {digital.map(lane => {
      const label = labels[String(lane.gpio)]
      const opt = optimisticFor(lane)
      const prior = levelOf(lane)
      const digitalOptimistic = opt ? { ...opt, from: (prior === 0 || prior === 1) && prior !== opt.level && opt.at_ns >= range.fromNs ? prior : undefined } : undefined
      return <div className="record-row lab-pin-lane" data-firmware-gpio={lane.key} data-linked={linkedGpios?.has(lane.gpio) ? 'true' : undefined} onMouseEnter={() => onHoverGpio?.(lane.gpio)} onMouseLeave={() => onHoverGpio?.(null)} key={lane.key}>
        <div className="lab-pin-label"><strong>{label?.name || formatFirmwarePin(target, lane.gpio)}</strong>{label && <span className="mono muted"> {formatFirmwarePin(target, lane.gpio)}</span>}<span className="muted lab-pin-kind">{laneWord(lane.kind)}</span></div>
        <span className="lab-pin-value">{levelText(lane)}</span>
        <LaneGraph label={`${formatFirmwarePinSpeech(target, lane.gpio)} ${laneWord(lane.kind)}`} drawing={drawing(lane.key)} range={range} marker={marker} toPath={digitalPath} live={isLive} pending={isLive && axisNs > reachedNs ? reachedNs : undefined} optimistic={digitalOptimistic} />
      </div>
    })}
    {analogLanes.map((lane, index) => {
      const label = labels[String(lane.pin)]
      const opt = optimisticAnalogFor(lane.pin)
      const polled = now ? voltageAt(now, lane.pin, placeNs) : undefined
      const voltage = opt?.mv ?? polled
      const scaled = voltage === undefined ? null : formatScaledVoltage(voltage, label?.scale)
      const analogOptimistic = opt ? { at_ns: opt.at_ns, mv: opt.mv, fromMv: polled !== undefined && polled !== opt.mv && opt.at_ns >= range.fromNs ? polled : undefined } : undefined
      return <div className="record-row lab-pin-lane" data-firmware-gpio={lane.key} data-linked={linkedGpios?.has(lane.pin) ? 'true' : undefined} onMouseEnter={() => onHoverGpio?.(lane.pin)} onMouseLeave={() => onHoverGpio?.(null)} key={lane.key}>
        <div className="lab-pin-label"><strong>{label?.name || formatFirmwarePin(target, lane.pin)}</strong>{label && <span className="mono muted"> {formatFirmwarePin(target, lane.pin)}</span>}<span className="muted lab-pin-kind">{isLive && label?.liveSettable ? 'Voltage, set by you' : 'Voltage'}</span><div className="lab-pin-scale num" aria-hidden="true"><span>3.3 V</span><span>0</span></div></div>
        <span className="lab-pin-value">{voltageText(lane.pin)}{scaled && <span className="muted lab-pin-kind">{scaled}</span>}</span>
        <LaneGraph label={`${formatFirmwarePinSpeech(target, lane.pin)} Voltage`} drawing={drawing(lane.key)} range={range} marker={marker} toPath={voltagePath56} analog live={isLive} color={`var(--scope-${label?.scopeIndex ?? (index % 4 + 1)})`} pending={isLive && axisNs > reachedNs ? reachedNs : undefined} analogOptimistic={analogOptimistic} guide={draggingAnalog?.pin === lane.pin ? draggingAnalog.mv : undefined} />
      </div>
    })}
    {!!(digital.length || analogLanes.length) && <div className="lab-pin-axis-row">
      {[5, 3].map(count => <div className={`lab-pin-ticks lab-pin-ticks-${count}`} key={count}>{ticks(range, count).map((tick, index) => <span key={index}>{tick}</span>)}</div>)}
    </div>}
    <dl id="firmware-readout" className="sr-only">
      <dt>Time</dt><dd>{seconds(placeNs)}</dd>
      {digital.map(lane => <div className="lab-pin-reading" key={lane.key}><dt>{formatFirmwarePinSpeech(target, lane.gpio)} {laneWord(lane.kind)} {labels[String(lane.gpio)]?.name}</dt><dd>{levelText(lane)}</dd></div>)}
      {analogLanes.map(lane => <div className="lab-pin-reading" key={lane.key}><dt>{formatFirmwarePinSpeech(target, lane.pin)} Voltage {labels[String(lane.pin)]?.name}</dt><dd>{voltageText(lane.pin)}</dd></div>)}
    </dl>
    {isBusy && <p className="muted">Filled: changes too fast to draw at this width.{canShorten && ' Choose a shorter part under Show.'}</p>}
    {isLive && axisNs > reachedNs && <p className="muted">Shaded: not reported yet.</p>}
    {!!hiddenAt('Z').length && <p className="muted">Not driven by the chip: {joinPins(hiddenAt('Z'))}.</p>}
    {!!hiddenAt('X').length && <p className="muted">Level not known: {joinPins(hiddenAt('X'))}.</p>}
    {(styles.has('unknown') || styles.has('undriven')) && <p className="muted">{styles.has('unknown') && 'Dashed: not known.'}{styles.has('unknown') && styles.has('undriven') && ' '}{styles.has('undriven') && 'Dotted: not driven by the chip.'}</p>}
    {(mode === 'open' || isPartCut) && <p className="muted">{mode === 'open' && 'The run goes on. '}{isPartCut ? `Empty after ${seconds(picture.knownNs)}: not loaded.` : 'Empty: not reached yet.'}</p>}
  </section>
}

function optPath(opt: { at_ns: number; level: 0 | 1; from?: 0 | 1 }, range: TimeRange): string {
  const x = laneX(Math.max(range.fromNs, opt.at_ns), range)
  const y = opt.level ? 4 : 28
  const end = laneX(range.toNs, range)
  return opt.from !== undefined ? `M ${x} ${opt.from ? 4 : 28} V ${y} H ${end}` : `M ${x} ${y} H ${end}`
}

function analogOptPath(opt: { at_ns: number; mv: number; fromMv?: number }, range: TimeRange): string {
  const x = laneX(Math.max(range.fromNs, opt.at_ns), range)
  const y = analogY56(opt.mv)
  const end = laneX(range.toNs, range)
  return opt.fromMv !== undefined ? `M ${x} ${analogY56(opt.fromMv)} V ${y} H ${end}` : `M ${x} ${y} H ${end}`
}

function LaneGraph({ label, drawing, range, marker, toPath, analog, live, color, pending, optimistic, analogOptimistic, guide }: { label: string; drawing: LaneDrawing; range: TimeRange; marker: number; toPath: typeof digitalPath; analog?: boolean; live?: boolean; color?: string; pending?: number; optimistic?: { at_ns: number; level: 0 | 1; from?: 0 | 1 }; analogOptimistic?: { at_ns: number; mv: number; fromMv?: number }; guide?: number }) {
  const height = analog ? 56 : 32
  const shapes = useMemo(() => <>
    {drawing.busy.map((band, index) => <rect className="lab-pin-busy" key={index} x={laneX(band.fromNs, range)} width={laneX(band.toNs, range) - laneX(band.fromNs, range)} y={height === 56 ? 6 : 4} height={height === 56 ? 44 : 24} />)}
    {drawing.lines.map((line, index) => <path key={index} d={toPath(line, range)} fill="none" stroke={color ?? 'currentColor'} strokeWidth="2" vectorEffect="non-scaling-stroke" strokeDasharray={DASHES[line.style]} strokeLinecap={line.style === 'undriven' ? 'round' : undefined} />)}
  </>, [drawing, range.fromNs, range.toNs, toPath, color, height])
  return <div className="lab-pin-graph-wrap">
    <svg className="lab-pin-graph" data-analog={analog || undefined} viewBox={`0 0 1000 ${height}`} preserveAspectRatio="none" role="img" aria-label={label}>
    {pending !== undefined && <rect className="lab-pin-pending" x={laneX(pending, range)} width={Math.max(0, laneX(range.toNs, range) - laneX(pending, range))} y="0" height={height} />}
    {analog && <line x1="0" x2="1000" y1="28" y2="28" stroke="var(--color-border)" strokeDasharray="3 3" vectorEffect="non-scaling-stroke" />}
    {shapes}
    {optimistic && <path className="lab-pin-optimistic" d={optPath(optimistic, range)} />}
    {analogOptimistic && <path className="lab-pin-optimistic" style={color ? { stroke: color } : undefined} d={analogOptPath(analogOptimistic, range)} />}
    {guide !== undefined && <line className="lab-pin-guide" x1="0" x2="1000" y1={analogY56(guide)} y2={analogY56(guide)} />}
    <line x1={marker} x2={marker} y1="0" y2={height} stroke="currentColor" strokeWidth="1" vectorEffect="non-scaling-stroke" />
    {live && <line className="lab-pin-now" x1={laneX(range.toNs, range)} x2={laneX(range.toNs, range)} y1="0" y2={height} stroke="currentColor" strokeWidth="1" vectorEffect="non-scaling-stroke" />}
    </svg>
  </div>
}

const SMALL_STEP = 0.01
const LARGE_STEP = 0.1
const MAX_LIVE_AHEAD_NS = 2_000_000_000
const NS_PER_MS = 1_000_000

function useLiveAxis(axisNs: number, reachedNs: number, advancing: boolean, receivedAt?: number): number {
  const [frame, setFrame] = useState<{ receivedAt: number; time: number } | null>(null)
  useEffect(() => {
    if (!advancing || !receivedAt || typeof document === 'undefined' || typeof window === 'undefined' || typeof requestAnimationFrame !== 'function') return
    const motion = window.matchMedia?.('(prefers-reduced-motion: reduce)')
    let frameId: number | undefined
    function update() {
      if (frameId !== undefined) cancelAnimationFrame(frameId)
      frameId = undefined
      if (document.hidden || motion?.matches) { setFrame(null); return }
      frameId = requestAnimationFrame(tick)
    }
    function tick() {
      frameId = undefined
      if (document.hidden || motion?.matches) { setFrame(null); return }
      setFrame({ receivedAt: receivedAt!, time: Date.now() })
      frameId = requestAnimationFrame(tick)
    }
    document.addEventListener('visibilitychange', update)
    motion?.addEventListener?.('change', update)
    update()
    return () => {
      if (frameId !== undefined) cancelAnimationFrame(frameId)
      document.removeEventListener('visibilitychange', update)
      motion?.removeEventListener?.('change', update)
    }
  }, [advancing, receivedAt])
  const ahead = advancing && receivedAt && frame?.receivedAt === receivedAt
    ? Math.min(MAX_LIVE_AHEAD_NS, Math.max(0, frame.time - receivedAt) * NS_PER_MS) : 0
  return advancing ? Math.max(axisNs, reachedNs + ahead) : axisNs
}

/** Where a key on the slider goes: steps of what is shown, not of the whole record. */
export function sliderTarget(key: string, { placeNs, shownNs, reachedNs }: { placeNs: number; shownNs: number; reachedNs: number }): number | undefined {
  const steps: Record<string, number> = {
    ArrowLeft: -SMALL_STEP, ArrowDown: -SMALL_STEP, ArrowRight: SMALL_STEP, ArrowUp: SMALL_STEP,
    PageDown: -LARGE_STEP, PageUp: LARGE_STEP, Home: -Infinity, End: Infinity,
  }
  if (!Object.hasOwn(steps, key)) return undefined
  return Math.round(Math.max(0, Math.min(reachedNs, placeNs + steps[key] * shownNs)))
}

type Playing = { canPlay: boolean; isWaiting: boolean; placeNs: number; reachedNs: number; onPosition(next: number | null): void }

/** Moves the place with the clock, and stands still while the values at the place are not loaded. */
function usePlaying({ canPlay, isWaiting, placeNs, reachedNs, onPosition }: Playing) {
  const [playing, setPlaying] = useState(false)
  const latest = useRef({ isWaiting, placeNs, reachedNs, onPosition })
  latest.current = { isWaiting, placeNs, reachedNs, onPosition }

  useEffect(() => {
    if (!playing || !canPlay) return
    let frame = 0
    let last: number | undefined
    let playedNs = latest.current.placeNs >= latest.current.reachedNs ? 0 : latest.current.placeNs
    latest.current.onPosition(playedNs)
    const tick = (timestamp: number) => {
      const { isWaiting: waits, reachedNs: endNs, onPosition: go } = latest.current
      if (!waits && last !== undefined) playedNs = Math.min(endNs, playedNs + Math.round((timestamp - last) * 1_000_000))
      last = timestamp
      go(playedNs)
      if (playedNs >= endNs) setPlaying(false)
      else frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [playing, canPlay])

  useEffect(() => { if (!canPlay) setPlaying(false) }, [canPlay])
  return { playing, setPlaying }
}
