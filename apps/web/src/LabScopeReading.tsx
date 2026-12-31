import { useLayoutEffect, useRef } from 'react'
import type { FieldClock } from './fieldClock'
import type { TraceDisplayMeta } from './lab'
import { axisScale, type ScopeUnits } from './labScope'
import type { LaneFrame } from './laneFrames'
import { cursorAt, useClock } from './scopeClock'
import { CHART_LEFT, CHART_RIGHT, LANE_HEIGHT, LANE_PITCH, LANE_TOP, NARROW, chartHeight, plotColumns, type ScopeView } from './scopeGeometry'
import { readSignal, readingSide, readingTime, type Reading, type ReadingStore } from './scopeReading'
import type { ScopeWindow } from './scopeMath'
import { SignalMark } from './SignalMark'
import './LabScopeReading.css'

const MOUSE_REACH = 12
const TOUCH_REACH = 22
export const LIMIT_STRIP = 90
const CARD_TOP = 2
const MANUAL_CARD_TOP = 20
const TIME_TAG_BOTTOM = 22
const MARK_GAP = 9
const MARK_STEP = 13
const MARK_MARGIN = 6

export function readingRows<T>(signals: T[], width: number) {
  const columns = signals.length > 6 && plotColumns(width) >= 640 ? 2 : 1
  const limit = signals.length <= 6 ? 6 : columns === 2 ? 12 : 6
  const shown = signals.length > limit ? limit - 1 : limit
  return { signals: signals.slice(0, shown), more: Math.max(0, signals.length - shown), columns, names: width >= NARROW }
}

export function timeTagLeft(x: number, tag: number, width: number): number {
  return Math.max(0, Math.min(width - tag, x - tag / 2))
}

export function initialReadingSide(of: 'A' | 'B' | 'pointer', at: number, cursorB: number | null, window: ScopeWindow): 'left' | 'right' {
  return of !== 'B' && cursorB !== null && cursorB >= window[0] && cursorB <= window[1] && cursorB > at ? 'left' : 'right'
}

export function readingKind(reading: Reading): string {
  return `${reading.of === 'B' ? 'B' : 'other'}:${Boolean(reading.isTouch)}`
}

export function markColumns(heights: number[], x: number, side: 'left' | 'right', left: number, right: number): number[] {
  const direction = side === 'right' ? -1 : 1
  const anchor = Math.max(left, Math.min(right, x))
  const available = Math.max(0, Math.floor((direction < 0 ? anchor - left : right - anchor) / MARK_STEP))
  const occupied: number[] = []
  const places = Array<number>(heights.length)
  heights.map((y, index) => ({ y, index })).sort((a, b) => a.y - b.y || a.index - b.index).forEach(({ y, index }) => {
    let column = occupied.findIndex(last => y - last >= MARK_GAP)
    if (column < 0) column = occupied.length
    occupied[column] = y
    const place = column <= available ? anchor + direction * column * MARK_STEP : anchor - direction * (column - available) * MARK_STEP
    places[index] = Math.max(left, Math.min(right, place))
  })
  return places
}

export function markDistance(lanes: number[][], anchor: number, side: 'left' | 'right'): number {
  const direction = side === 'right' ? 1 : -1
  return Math.max(0, ...lanes.flatMap(lane => lane.map(x => direction * (x - anchor))))
}

type Props = { store: ReadingStore; frames: LaneFrame[]; view: ScopeView; width: number; units: ScopeUnits; clock: FieldClock; cursorB: number | null; traceMeta?: Record<string, TraceDisplayMeta> }

export function ScopeReading({ store, frames, view, width, units, clock, cursorB, traceMeta }: Props) {
  const root = useRef<HTMLDivElement>(null)
  const cards = useRef(new Map<string, HTMLDivElement>())
  const values = useRef(new Map<string, HTMLSpanElement>())
  const crossings = useRef(new Map<string, SVGGElement>())
  const bars = useRef(new Map<string, SVGGElement>())
  const pointer = useRef<SVGLineElement>(null)
  const time = useRef<HTMLDivElement>(null)
  const side = useRef<'left' | 'right'>('right')
  const active = useRef(false)
  const kind = useRef('')
  const widths = useRef(new Map<string, number>())
  const timeWidth = useRef(0)
  const distance = useRef(0)
  const rowSignature = JSON.stringify([width, frames.map(frame => [frame.lane.key, frame.lane.signals.map(signal => [signal.id, signal.name])])])
  const structure = useRef(rowSignature)

  const clearMeasurements = () => {
    widths.current.clear()
    timeWidth.current = 0
    distance.current = 0
    cards.current.forEach(card => { card.style.minWidth = '' })
    time.current!.style.minWidth = ''
  }

  const findPlace = () => {
    const element = root.current
    if (!element) return null
    const reading = store.get()
    const at = reading?.of === 'pointer' ? reading.at : reading?.of === 'A' ? cursorAt(clock, view.whole) : cursorB
    if (!reading || at == null || !Number.isFinite(at) || at < view.window[0] || at > view.window[1] || (reading.of === 'A' && clock.get().playing)) {
      element.hidden = true
      if (active.current) clearMeasurements()
      active.current = false
      kind.current = ''
      return null
    }
    const nextKind = readingKind(reading)
    const changed = !active.current || kind.current !== nextKind
    if (changed) {
      side.current = initialReadingSide(reading.of, at, cursorB, view.window)
      active.current = true
      kind.current = nextKind
      clearMeasurements()
    }
    element.hidden = false
    element.dataset.readingOf = reading.of
    const scale = axisScale(units.axis, view.window)
    const left = scale.on(view.window[0])
    const right = scale.on(view.window[1])
    const x = CHART_LEFT + (left === right ? 0.5 : (scale.on(at) - left) / (right - left)) * plotColumns(width)
    return { reading, at, x, changed }
  }

  const writeValues = ({ at, x, reading }: NonNullable<ReturnType<typeof findPlace>>) => {
    const readingView = { window: view.window, columns: plotColumns(width), units, traceMeta }
    let hasRange = false
    let changed = false
    const marks = frames.map((frame, index) => {
      const laneMarks: { id: string; y: number }[] = []
      const top = LANE_TOP + index * LANE_PITCH
      const y = (value: number) => top + LANE_HEIGHT - Math.max(0, Math.min(1, (value - frame.range[0]) / (frame.range[1] - frame.range[0]) || 0)) * LANE_HEIGHT
      frame.lane.signals.forEach(signal => {
        const result = readSignal(signal, frame, at, readingView)
        const text = values.current.get(signal.id)
        if (text && text.textContent !== (result?.text ?? 'No value here')) {
          text.textContent = result?.text ?? 'No value here'
          changed = true
        }
        const crossing = crossings.current.get(signal.id)
        const bar = bars.current.get(signal.id)
        if (!crossing || !bar) return
        crossing.style.display = result ? '' : 'none'
        bar.style.display = result?.isRange ? '' : 'none'
        if (!result) return
        hasRange ||= result.isRange
        const low = y(result.low)
        const high = y(result.high)
        laneMarks.push({ id: signal.id, y: (low + high) / 2 })
        bar.setAttribute('transform', `translate(${x} ${high})`)
        bar.querySelectorAll('line').forEach(line => line.setAttribute('y2', String(low - high)))
      })
      return laneMarks
    })
    const timeElement = time.current!
    const label = readingTime(at, hasRange, readingView)
    if (timeElement.textContent !== label) { timeElement.textContent = label; changed = true }
    const line = pointer.current!
    line.style.display = reading.of === 'pointer' ? '' : 'none'
    line.setAttribute('x1', String(x))
    line.setAttribute('x2', String(x))

    return { marks, changed }
  }

  const measure = (changed: boolean) => {
    if (!changed) return
    const measured = Array.from(cards.current, ([key, card]) => ({ key, width: card.getBoundingClientRect().width }))
    const measuredTime = time.current!.getBoundingClientRect().width
    measured.forEach(({ key, width: cardWidth }) => widths.current.set(key, Math.max(cardWidth, widths.current.get(key) ?? 0)))
    timeWidth.current = Math.max(timeWidth.current, measuredTime)
    cards.current.forEach((card, key) => { card.style.minWidth = `${widths.current.get(key) ?? 0}px` })
    time.current!.style.minWidth = `${timeWidth.current}px`
  }

  const place = ({ x, reading }: NonNullable<ReturnType<typeof findPlace>>, marks: { id: string; y: number }[][]) => {
    const widest = Math.max(0, ...widths.current.values())
    const baseReach = reading.isTouch ? TOUCH_REACH : MOUSE_REACH
    const roomRight = width - CHART_RIGHT - (frames.some(frame => frame.limits.length) ? LIMIT_STRIP : 0)
    const left = CHART_LEFT + MARK_MARGIN
    const right = width - MARK_MARGIN
    const anchor = Math.max(left, Math.min(right, x))
    const columns = (chosen: 'left' | 'right') => marks.map(lane => markColumns(lane.map(mark => mark.y), x, chosen, left, right))
    let positions = columns(side.current)
    distance.current = Math.max(distance.current, markDistance(positions, anchor, side.current))
    let reach = baseReach + distance.current
    const nextSide = readingSide(side.current, { x, card: widest, left: CHART_LEFT, right: roomRight, reach })
    if (nextSide !== side.current) {
      side.current = nextSide
      positions = columns(nextSide)
      distance.current = markDistance(positions, anchor, nextSide)
      reach = baseReach + distance.current
    }
    cards.current.forEach((card, key) => {
      const held = widths.current.get(key) ?? 0
      card.style.left = `${Math.max(0, Math.min(width - held, side.current === 'right' ? x + reach : Math.min(x - reach, roomRight) - held))}px`
    })
    marks.forEach((lane, laneIndex) => {
      lane.forEach((mark, index) => crossings.current.get(mark.id)?.setAttribute('transform', `translate(${positions[laneIndex][index]} ${mark.y})`))
    })
    time.current!.style.left = `${timeTagLeft(x, timeWidth.current, width)}px`
  }

  const show = () => {
    const found = findPlace()
    if (!found) return
    const rowsChanged = structure.current !== rowSignature
    structure.current = rowSignature
    if (rowsChanged && !found.changed) clearMeasurements()
    const written = writeValues(found)
    measure(found.changed || written.changed || rowsChanged)
    place(found, written.marks)
  }
  useClock(clock, show)
  useLayoutEffect(() => store.subscribe(show))

  return <div id="lab-scope-reading" ref={root} className="lab-scope-reading-overlay" aria-hidden="true" hidden data-reading-of="">
    <svg className="lab-scope-reading-marks" viewBox={`0 0 ${width} ${chartHeight(frames.length)}`}>
      <line ref={pointer} data-lab-cursor="pointer" y1={LANE_TOP} y2={LANE_TOP + (frames.length - 1) * LANE_PITCH + LANE_HEIGHT} stroke="var(--color-text-secondary)" strokeWidth={1} />
      {frames.flatMap(frame => {
        const signals = new Map(frame.lane.signals.map(signal => [signal.id, signal]))
        const ordered = frame.lines.flatMap(({ signal }) => signals.has(signal.id) ? [signals.get(signal.id)!] : [])
        const included = new Set(ordered.map(signal => signal.id))
        return [...ordered, ...frame.lane.signals.filter(signal => !included.has(signal.id))].map(signal =>
        <g key={signal.id} data-lab-reading-bar={signal.id} ref={node => { if (node) bars.current.set(signal.id, node); else bars.current.delete(signal.id) }} style={{ display: 'none' }}>
          <line stroke="var(--color-canvas)" strokeWidth={8} /><line stroke={signal.color} strokeWidth={4} />
        </g>)
      })}
      {frames.flatMap(frame => frame.lane.signals.map(signal =>
        <g key={signal.id} data-lab-crossing={signal.id} ref={node => { if (node) crossings.current.set(signal.id, node); else crossings.current.delete(signal.id) }}><SignalMark signal={signal} /></g>))}
    </svg>
    {frames.map((frame, index) => {
      if (!frame.lane.signals.length) return null
      const rows = readingRows(frame.lane.signals, width)
      return <div key={frame.lane.key} data-lab-reading={frame.lane.key} className="lab-scope-reading-card"
        style={{ top: LANE_TOP + index * LANE_PITCH + (frame.isManual ? MANUAL_CARD_TOP : CARD_TOP) }} ref={node => { if (node) cards.current.set(frame.lane.key, node); else cards.current.delete(frame.lane.key) }}>
        <div className="lab-scope-reading-rows" style={{ gridTemplateColumns: `repeat(${rows.columns}, minmax(0, 1fr))` }}>
          {rows.signals.map(signal => <div className="lab-scope-reading-row" data-reading-signal={signal.id} key={signal.id}>
            <svg width="14" height="14" viewBox="-7 -7 14 14"><SignalMark signal={signal} /></svg>
            {rows.names && <span className="lab-scope-reading-name">{signal.name}</span>}
            <span className="lab-scope-reading-value" ref={node => { if (node) values.current.set(signal.id, node); else values.current.delete(signal.id) }}>No value here</span>
          </div>)}
          {rows.more > 0 && <span className="lab-scope-reading-more">{rows.more} more below</span>}
        </div>
      </div>
    })}
    <div ref={time} id="lab-reading-time" className="lab-scope-reading-time" style={{ top: chartHeight(frames.length) - TIME_TAG_BOTTOM }} />
  </div>
}
