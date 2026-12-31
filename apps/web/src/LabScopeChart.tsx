import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent, type PointerEvent } from 'react'
import { flushSync } from 'react-dom'
import type { FieldClock } from './fieldClock'
import type { LabEvent, TraceDisplayMeta } from './lab'
import type { Lane } from './labChannels'
import { axisScale, decadesBetween, formatSi, keyTarget, nearestIndex, position, quantity, scaleLabel, shownPart, tracePoints, zoomed, type ScopeUnits, type Shown } from './labScope'
import type { ScopeWindow, Series } from './scopeMath'
import { CHART_LEFT, CHART_RIGHT, LANE_TOP, LANE_HEIGHT, LANE_PITCH, NARROW, plotColumns, chartHeight, type ScopeLimit, type ScopeView } from './scopeGeometry'
import { cursorAt, useClock } from './scopeClock'
import { laneFrames, type LaneFrame } from './laneFrames'
import { useLaneFrames } from './useLaneFrames'
import { createReadingStore, type ReadingStore } from './scopeReading'
import { wheelPan, type Swipe } from './scopeWheel'
import { dragReadingFor, readingFor, sampleInWindow } from './scopeHover'
import { ScopeReading } from './LabScopeReading'
import { ScopeTraceEnds } from './LabScopeTraceEnds'
const TICK_DIGITS = 4
/** Longer labels, of a signal that hardly moves, do not fit beside the plot and stand in it. */
const MARGIN_LETTERS = 9
/** Least distance between the labels of limits. */
const LABEL_PITCH = 12
const DRAG_START = 4
export const DECADE_LABEL_WIDTH = 60
const REACH = { mouse: 6, touch: 22 }
const WHEEL_SPEED = 0.01

/** A text that follows the clock. */
export function ClockText({ clock, read, ...attributes }: { clock: FieldClock; read: () => string; className?: string; role?: string }) {
  const element = useRef<HTMLSpanElement>(null)
  useClock(clock, () => {
    const text = read()
    if (element.current!.textContent !== text) element.current!.textContent = text
  })
  return <span ref={element} {...attributes}>{read()}</span>
}

const TENTHS = Array.from({ length: 11 }, (_, index) => index / 10)

/** `columns` are shares of the width. */
function LaneGrid({ top, width, columns: shares }: { top: number; width: number; columns: number[] }) {
  const right = width - CHART_RIGHT
  const columns = shares.map(share => `M${CHART_LEFT + (right - CHART_LEFT) * share} ${top}v${LANE_HEIGHT}`)
  const rows = Array.from({ length: 5 }, (_, index) => `M${CHART_LEFT} ${top + LANE_HEIGHT * index / 4}H${right}`)
  return <path className="lab-scope-division" d={[...columns, ...rows].join('')} />
}

type LanesProps = { frames: LaneFrame[]; window: ScopeWindow; width: number; units: ScopeUnits }

/** Everything that a moving cursor leaves alone. */
export const ScopeLanes = memo(function ScopeLanes({ frames, window, width, units }: LanesProps) {
  const [from, to] = window
  const plotWidth = plotColumns(width)
  const scale = axisScale(units.axis, window)
  const decades = scale.isLog ? decadesBetween(scale.on(from), scale.on(to)) : []
  const share = (exponent: number) => (exponent - scale.on(from)) / (scale.on(to) - scale.on(from))
  const columns = scale.isLog ? [0, ...decades.map(share), 1] : TENTHS
  const every = Math.ceil(DECADE_LABEL_WIDTH / (plotWidth * (share(1) - share(0))))
  const last = to === from ? 0 : width < NARROW ? 2 : 4
  const ticks = Array.from({ length: last + 1 }, (_, index) => from + (to - from) * index / (last || 1))
  return <>
    {frames.map((frame, index) => <ScopeLane key={frame.lane.key} frame={frame} columns={columns} top={LANE_TOP + index * LANE_PITCH} window={window} width={width} units={units} />)}
    {decades.filter((_, index) => index % every === 0).map(decade => <text key={decade} x={Math.min(width - DECADE_LABEL_WIDTH / 2, CHART_LEFT + plotWidth * share(decade))}
      y={chartHeight(frames.length) - 7} textAnchor="middle">{formatSi(10 ** decade, units.axis)}</text>)}
    {!scale.isLog && ticks.map((value, index) => <text key={index} x={to === from ? CHART_LEFT + plotWidth / 2 : CHART_LEFT + plotWidth * index / last}
      y={chartHeight(frames.length) - 7} textAnchor={index === 0 && last ? 'start' : index === last && last ? 'end' : 'middle'}>{tickLabel(value, window, units, index === last)}</text>)}
  </>
})

function tickLabel(value: number, window: ScopeWindow, units: ScopeUnits, isLast: boolean): string {
  return scaleLabel(value, window, units.si || isLast ? units.axis : '', units, TICK_DIGITS).trim()
}

function ScopeLane({ frame, columns, top, window, width, units }: { frame: LaneFrame; columns: number[]; top: number; window: ScopeWindow; width: number; units: ScopeUnits }) {
  const { lane, lines, range, labels, isManual, limits: own } = frame
  const plotWidth = plotColumns(width)
  if (!lane.signals.length) return <g data-lab-lane={lane.key}>
    <LaneGrid top={top} width={width} columns={columns} />
    <text x={CHART_LEFT + 6} y={top + LANE_HEIGHT / 2}>Loading…</text>
  </g>
  const scale = axisScale(units.axis, window)
  const shownWindow: ScopeWindow = [scale.on(window[0]), scale.on(window[1])]
  const y = (value: number) => top + LANE_HEIGHT * (range[1] - value) / (range[1] - range[0])
  const labelHeights = limitLabels(own.map(y), top)
  const { perDivision } = lane.settings
  return <g data-lab-lane={lane.key}>
    <LaneGrid top={top} width={width} columns={columns} />
    {isManual && <text x={CHART_LEFT + 6} y={top + 14}>{`Channel ${lane.signals[0].number}${perDivision === null ? '' : `, ${quantity(perDivision, lane.unit, units)}/div`}`}</text>}
    {own.map(y).filter(at => at >= top && at <= top + LANE_HEIGHT).map(at => <line key={at} x1={CHART_LEFT} x2={width - CHART_RIGHT} y1={at} y2={at} className="lab-scope-limit" />)}
    <svg x={CHART_LEFT} y={top} width={plotWidth} height={LANE_HEIGHT} viewBox="0 0 100 100" preserveAspectRatio="none" overflow="hidden">
      {lines.map(({ signal, line }) => <polyline key={signal.id} data-lab-trace={signal.name} points={tracePoints(line.x, line.y, shownWindow, range)}
        fill="none" style={{ stroke: signal.color }} strokeWidth="2" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />)}
    </svg>
    {own.map((limit, index) => <LimitLabel key={limit} text={`limit ${quantity(limit, lane.unit, units)}`} y={y(limit)} labelY={labelHeights[index]} top={top} width={width} />)}
    {(labels[0] === labels[1] ? [labels[1]] : [labels[1], labels[0]]).map(value => {
      const text = scaleLabel(value, labels, lane.unit, units)
      const isWide = text.length > MARGIN_LETTERS
      return <text key={value} x={isWide ? CHART_LEFT + 4 : CHART_LEFT - 6} y={Math.min(top + LANE_HEIGHT - 1, Math.max(top + 9, y(value) + 4))} textAnchor={isWide ? 'start' : 'end'} className={isWide ? 'lab-scope-inside' : undefined}>{text}</text>
    })}
  </g>
}

/** Heights of the labels of limits from high to low, for lines at `heights`: beside their line, but apart and inside the lane. */
function limitLabels(heights: number[], top: number): number[] {
  const bottom = top + LANE_HEIGHT
  const labels: number[] = []
  for (const y of heights) {
    const beside = y < top ? top + 11 : y > bottom ? bottom - 4 : y - 4 < top + 9 ? y + 12 : y - 4
    labels.push(Math.max(beside, (labels.at(-1) ?? -Infinity) + LABEL_PITCH))
  }
  let lowest = bottom - 4
  for (let index = labels.length - 1; index >= 0; index--) {
    labels[index] = Math.min(labels[index], lowest)
    lowest = labels[index] - LABEL_PITCH
  }
  return labels
}

/** A limit far from the signal stays outside, so that the signal keeps its size; an arrow tells where it is. */
function LimitLabel({ text, y, labelY, top, width }: { text: string; y: number; labelY: number; top: number; width: number }) {
  const arrow = y < top ? ' ↑' : y > top + LANE_HEIGHT ? ' ↓' : ''
  return <text data-lab-limit x={width - CHART_RIGHT - 4} y={labelY} textAnchor="end" className="lab-scope-inside">{text}{arrow}</text>
}

type ChartProps = {
  x: Series
  lanes: Lane[]
  limits: ScopeLimit[]
  view: ScopeView
  width: number
  units: ScopeUnits
  traceMeta?: Record<string, TraceDisplayMeta>
  clock: FieldClock
  isPinned: boolean
  /** The cursor follows the mouse until a click pins it. Beside a board it does not, because it would move the board's picture too. */
  followsMouse: boolean
  cursorB: number | null
  events: { at: number; event: LabEvent }[]
  onView: (next: (window: ScopeWindow) => Shown) => void
  onPin: (isPinned: boolean) => void
  onCursorB: (at: number) => void
}

export function ScopeChart(props: ChartProps) {
  const { x, lanes, limits, view, width, units, clock, isPinned, cursorB, events, onPin, onCursorB, traceMeta } = props
  const { window, whole } = view
  const chart = useRef<SVGSVGElement>(null)
  const cursorA = useRef<SVGGElement>(null)
  const plotWidth = plotColumns(width)
  const bottom = LANE_TOP + (lanes.length - 1) * LANE_PITCH + LANE_HEIGHT
  const scale = axisScale(units.axis, window)
  const [left, right] = [scale.on(window[0]), scale.on(window[1])]
  const place = (value: number) => CHART_LEFT + (left === right ? 0.5 : (scale.on(value) - left) / (right - left)) * plotWidth
  const isInside = (value: number) => value >= window[0] && value <= window[1]
  const signals = lanes.reduce((count, lane) => count + lane.signals.length, 0)
  const [isHeld, setHeld] = useState(false)
  const [store] = useState(createReadingStore)
  const next = useMemo(() => laneFrames({ lanes, limits, window, columns: plotWidth, units }), [lanes, limits, window, plotWidth, units])
  const frames = useLaneFrames(next, isHeld)
  const pointers = useScopePointers(chart, props, store, isHeld, setHeld)

  function onKeyDown(event: KeyboardEvent<SVGSVGElement>) {
    if (event.ctrlKey || event.metaKey || event.altKey) return
    const isB = cursorB !== null && (event.target as Element).closest('[data-lab-cursor="B"]') !== null
    const from = isB ? cursorB : cursorAt(clock, whole)
    const positions = scale.isLog ? Float64Array.from(x, scale.on) : x
    const target = keyTarget(event, { x: positions, at: scale.on(from), window: [left, right], columns: plotWidth })
    if (target === null) return
    const at = x[nearestIndex(positions, target)]
    event.preventDefault()
    store.set({ of: isB ? 'B' : 'A' })
    if (isB) return onCursorB(at)
    clock.set(at)
    onPin(true)
  }
  const label = () => `Scope, ${signals} traces, cursor at ${position(cursorAt(clock, whole), window[1] - window[0], units)}`
  const showCursor = () => {
    const at = cursorAt(clock, whole)
    cursorA.current!.setAttribute('transform', `translate(${place(at)})`)
    cursorA.current!.style.display = isInside(at) ? '' : 'none'
    if (!clock.get().playing) chart.current!.setAttribute('aria-label', label())
  }
  useClock(clock, showCursor)
  useLayoutEffect(() => {
    const show = () => {
      const label = cursorA.current?.querySelector<SVGTextElement>('.lab-scope-cursor-name')
      if (label) label.style.display = cursorB !== null || store.get()?.of === 'pointer' ? '' : 'none'
    }
    show()
    return store.subscribe(show)
  }, [store, cursorB])
  useEffect(() => {
    const key = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing || !store.get()) return
      const target = event.target
      if (target instanceof Element && target.closest('input, textarea, select, [contenteditable="true"]') && !chart.current?.contains(target)) return
      if (typeof CSS !== 'undefined' && CSS.supports('selector(:popover-open)') && document.querySelector(':popover-open')) return
      event.preventDefault()
      event.stopImmediatePropagation()
      store.set(null)
    }
    let listening = false
    const update = () => {
      const showing = !!store.get()
      if (showing === listening) return
      listening = showing
      if (showing) globalThis.window.addEventListener('keydown', key, true)
      else globalThis.window.removeEventListener('keydown', key, true)
    }
    const outside = (event: globalThis.PointerEvent) => {
      if (!chart.current?.contains(event.target as Node)) store.set(null)
    }
    const unsubscribe = store.subscribe(update)
    update()
    document.addEventListener('pointerdown', outside, true)
    return () => {
      unsubscribe()
      globalThis.window.removeEventListener('keydown', key, true)
      document.removeEventListener('pointerdown', outside, true)
    }
  }, [store])

  return <div id="lab-scope-plot" className="lab-scope-plot"><svg ref={chart} id="lab-waveforms" className="lab-scope-chart lab-scope-screen" viewBox={`0 0 ${width} ${chartHeight(lanes.length)}`}
    role="group" tabIndex={0} aria-label={label()}
    data-zoomed={view.isZoomed} onKeyDown={onKeyDown} onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) store.set(null) }} {...pointers}>
    <ScopeLanes frames={frames} window={window} width={width} units={units} />
    <ScopeTraceEnds frames={frames} window={window} width={width} units={units} isHeld={isHeld} store={store} />
    {events.filter(({ at }) => isInside(at)).map(({ at, event }, index) =>
      <line key={index} x1={place(at)} x2={place(at)} y1={bottom + 2} y2={bottom + 9} className="lab-scope-event"><title>{event.message}</title></line>)}
    <g ref={cursorA} data-lab-cursor="A">
      <line y1="8" y2={bottom + 4} className="lab-scope-cursor" data-pinned={isPinned} />
      <CursorLabel x={0} name="A" hidden />
    </g>
    {cursorB !== null && isInside(cursorB) && <g data-lab-cursor="B" role="slider" tabIndex={0} aria-label="Cursor B" aria-orientation="horizontal"
      aria-valuemin={whole[0]} aria-valuemax={whole[1]} aria-valuenow={cursorB} aria-valuetext={position(cursorB, window[1] - window[0], units)}>
      <rect x={place(cursorB) - REACH.mouse} y="0" width={2 * REACH.mouse} height={bottom + 4} fill="transparent" />
      <line x1={place(cursorB)} x2={place(cursorB)} y1="8" y2={bottom + 4} className="lab-scope-cursor" data-cursor-b />
      <CursorLabel x={place(cursorB)} name="B" />
    </g>}
  </svg><ScopeReading store={store} frames={frames} view={view} width={width} units={units} clock={clock} cursorB={cursorB} traceMeta={traceMeta} /></div>
}

function CursorLabel({ x, name, hidden = false }: { x: number; name: string; hidden?: boolean }) {
  return <text x={x} y="8" textAnchor="middle" className="lab-scope-cursor-name" style={{ display: hidden ? 'none' : '' }}>{name}</text>
}

/** Hover moves the cursor, a click pins it, dragging pans a zoomed chart, two fingers or Ctrl and the wheel zoom. */
function useScopePointers(
  chart: React.RefObject<SVGSVGElement | null>,
  props: ChartProps,
  store: ReadingStore,
  isHeld: boolean,
  setHeld: (held: boolean) => void,
) {
  const { x, view, width, units, clock, isPinned, followsMouse, cursorB, onView, onPin, onCursorB } = props
  const { window, whole, shortest, isZoomed } = view
  const fingers = useRef(new Map<number, { clientX: number; start: number; at: number }>())
  const drag = useRef<{ span: number; moved: boolean; holdsB: boolean }>({ span: 0, moved: false, holdsB: false })
  const isTouch = useRef(false)
  const didPan = useRef(false)
  const swipe = useRef<Swipe | null>(null)
  const wheelTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pointer = useRef<{ x: number; y: number } | null>(null)
  const plotWidth = plotColumns(width)
  const fraction = (clientX: number) => {
    const bounds = chart.current!.getBoundingClientRect()
    return ((clientX - bounds.left) / (bounds.width || 1) * width - CHART_LEFT) / plotWidth
  }
  const scale = axisScale(units.axis, window)
  const timeAt = (clientX: number) => scale.back(scale.on(window[0]) + fraction(clientX) * (scale.on(window[1]) - scale.on(window[0])))
  const sampleAt = (clientX: number) => sampleInWindow(x, window, timeAt(clientX))

  function startHold() {
    if (!isHeld) flushSync(() => setHeld(true))
    store.set(null)
  }
  function wheelZoom(event: WheelEvent) {
    event.preventDefault()
    if (scale.isLog) return false
    startHold()
    const part = Math.min(1, Math.max(0, fraction(event.clientX)))
    onView(([from, to]) => zoomed([from, to], Math.max(shortest, (to - from) * Math.exp(event.deltaY * WHEEL_SPEED)), from + part * (to - from), whole))
    return true
  }
  function wheelScroll(event: WheelEvent) {
    if (!isZoomed) return false
    const result = wheelPan(event, swipe.current)
    swipe.current = result.swipe
    if (result.swipe === 'pan') {
      event.preventDefault()
      startHold()
      onView(([from, to]) => {
        const currentScale = axisScale(units.axis, [from, to])
        if (currentScale.isLog) {
          const start = currentScale.on(from)
          const span = currentScale.on(to) - start
          const bounds: ScopeWindow = [currentScale.on(whole[0]), currentScale.on(whole[1])]
          const shifted = shownPart(start + result.pixels * span / plotWidth, span, bounds)
          return shifted ? [currentScale.back(shifted[0]), currentScale.back(shifted[1])] : null
        }
        return shownPart(from + result.pixels * (to - from) / plotWidth, to - from, whole)
      })
    }
    return true
  }
  const onWheel = useRef<(event: WheelEvent) => void>(() => {})
  onWheel.current = event => {
    if (!(event.ctrlKey ? wheelZoom(event) : wheelScroll(event))) return
    pointer.current = { x: event.clientX, y: event.clientY }
    const restore = event.ctrlKey || swipe.current === 'pan'
    if (wheelTimer.current) clearTimeout(wheelTimer.current)
    wheelTimer.current = setTimeout(() => {
      swipe.current = null
      wheelTimer.current = null
      if (!fingers.current.size) {
        setHeld(false)
        const point = pointer.current
        const node = chart.current
        if (restore && point && node && node.contains(document.elementFromPoint(point.x, point.y))) latestHover.current(point.x)
      }
    }, 200)
  }
  useEffect(() => {
    const node = chart.current!
    const listener = (event: WheelEvent) => onWheel.current(event)
    node.addEventListener('wheel', listener, { passive: false })
    return () => {
      node.removeEventListener('wheel', listener)
      if (wheelTimer.current) clearTimeout(wheelTimer.current)
    }
  }, [chart])

  function anchorFingers() {
    drag.current.span = window[1] - window[0]
    fingers.current.forEach(finger => { finger.at = timeAt(finger.clientX) })
  }
  function onPointerDown(event: PointerEvent<SVGSVGElement>) {
    if (event.button !== 0) return
    isTouch.current = event.pointerType === 'touch'
    if (fingers.current.size === 0) {
      didPan.current = false
      const reach = event.pointerType === 'mouse' ? REACH.mouse : REACH.touch
      const holdsB = cursorB !== null && Math.abs(fraction(event.clientX) - (scale.on(cursorB) - scale.on(window[0])) / (scale.on(window[1]) - scale.on(window[0]))) * plotWidth <= reach
      drag.current = { span: 0, moved: false, holdsB }
    }
    fingers.current.set(event.pointerId, { clientX: event.clientX, start: event.clientX, at: 0 })
    anchorFingers()
  }
  function onPointerMove(event: PointerEvent<SVGSVGElement>) {
    const wasReleasedOutside = event.pointerType !== 'touch' && event.buttons === 0
    if (event.pointerType !== 'touch') pointer.current = { x: event.clientX, y: event.clientY }
    if (wasReleasedOutside && fingers.current.delete(event.pointerId)) {
      anchorFingers()
      if (!fingers.current.size && !wheelTimer.current) setHeld(false)
    }
    const finger = fingers.current.get(event.pointerId)
    if (finger) {
      finger.clientX = event.clientX
      if (!drag.current.moved && (fingers.current.size > 1 || Math.abs(finger.clientX - finger.start) > DRAG_START)) {
        drag.current.moved = true
        fingers.current.forEach((_, id) => event.currentTarget.setPointerCapture(id))
      }
      if (fingers.current.size > 1) {
        didPan.current = true
        startHold()
        return pinch()
      }
      if (drag.current.holdsB) {
        if (drag.current.moved) {
          store.set({ of: 'B' })
          onCursorB(sampleAt(event.clientX))
        }
        return
      }
      if (isZoomed) {
        const { span, moved } = drag.current
        if (moved) {
          didPan.current = true
          startHold()
          onView(() => shownPart(finger.at - fraction(finger.clientX) * span, span, whole))
        }
        return
      }
      if (drag.current.moved) {
        const at = sampleAt(event.clientX)
        const result = dragReadingFor({ followsMouse, isPinned, isTouch: event.pointerType === 'touch', at })
        if (result.setClock) clock.set(at)
        store.set(result.reading)
      }
      return
    }
    if (!finger && event.pointerType !== 'touch') hover(event.clientX)
  }
  function hover(clientX: number) {
    const at = sampleAt(clientX)
    const result = readingFor({ followsMouse, isPinned, at })
    if (result.setClock) clock.set(at)
    store.set(result.reading)
  }
  const latestHover = useRef(hover)
  latestHover.current = hover
  function pinch() {
    const [a, b] = [...fingers.current.values()]
    const first = fraction(a.clientX)
    const second = fraction(b.clientX)
    if (scale.isLog || first === second || a.at === b.at) return
    const span = Math.max(shortest, Math.abs((b.at - a.at) / (second - first)))
    onView(() => shownPart(a.at - first * span, span, whole))
  }
  function onPointerUp(event: PointerEvent<SVGSVGElement>) {
    fingers.current.delete(event.pointerId)
    anchorFingers()
    if (!fingers.current.size) {
      if (!wheelTimer.current) setHeld(false)
      if (event.pointerType !== 'touch' && drag.current.moved && !drag.current.holdsB && event.type !== 'pointercancel') {
        const bounds = event.currentTarget.getBoundingClientRect()
        if (event.clientX >= bounds.left && event.clientX <= bounds.right && event.clientY >= bounds.top && event.clientY <= bounds.bottom) {
          hover(event.clientX)
        }
      }
    }
  }
  function onClick(event: MouseEvent<SVGSVGElement>) {
    const { moved, holdsB } = drag.current
    if (holdsB || (moved && didPan.current)) return
    const at = sampleAt(event.clientX)
    clock.set(at)
    const pinned = !followsMouse || !isPinned
    onPin(pinned)
    store.set(isTouch.current ? { of: 'A', isTouch: true } : pinned ? { of: 'pointer', at } : { of: 'A' })
  }
  return { onPointerDown, onPointerMove, onPointerUp, onPointerCancel: onPointerUp, onClick, onPointerLeave: (event: PointerEvent<SVGSVGElement>) => { if (event.pointerType !== 'touch') { pointer.current = null; if (!fingers.current.size) store.set(null) } } }
}
