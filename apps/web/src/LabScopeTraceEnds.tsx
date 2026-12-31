import { memo, useLayoutEffect, useRef } from 'react'
import { axisScale, type ScopeUnits } from './labScope'
import type { LaneFrame } from './laneFrames'
import { LIMIT_STRIP, markColumns } from './LabScopeReading'
import { CHART_LEFT, LANE_HEIGHT, LANE_PITCH, LANE_TOP, plotColumns } from './scopeGeometry'
import type { ScopeWindow } from './scopeMath'
import { readSignal, type ReadingStore } from './scopeReading'
import { SignalMark } from './SignalMark'

const END_INSET = 8
const MARK_RADIUS = 6

export function traceEnds(frame: LaneFrame, index: number, window: ScopeWindow, width: number, units: ScopeUnits) {
  const columns = plotColumns(width)
  const x = window[0] === window[1] ? CHART_LEFT + columns / 2
    : Math.max(CHART_LEFT + MARK_RADIUS, CHART_LEFT + columns - END_INSET - (frame.limits.length ? LIMIT_STRIP : 0))
  const scale = axisScale(units.axis, window)
  const at = scale.back(scale.on(window[0]) + (x - CHART_LEFT) / columns * (scale.on(window[1]) - scale.on(window[0])))
  const top = LANE_TOP + index * LANE_PITCH
  const view = { window, columns, units }
  const marks = frame.lane.signals.flatMap(signal => {
    if (signal.number !== null) return []
    const reading = readSignal(signal, frame, at, view)
    if (!reading) return []
    const value = (reading.low + reading.high) / 2
    const fraction = Math.max(0, Math.min(1, (value - frame.range[0]) / (frame.range[1] - frame.range[0]) || 0))
    return [{ signal, y: top + LANE_HEIGHT * (1 - fraction) }]
  })
  const positions = markColumns(marks.map(mark => mark.y), x, 'right', CHART_LEFT + MARK_RADIUS, x)
  return marks.map((mark, i) => ({ ...mark, x: positions[i] }))
}

export const ScopeTraceEnds = memo(function ScopeTraceEnds({ frames, window, width, units, isHeld, store }: {
  frames: LaneFrame[]; window: ScopeWindow; width: number; units: ScopeUnits; isHeld: boolean; store: ReadingStore
}) {
  const group = useRef<SVGGElement>(null)
  useLayoutEffect(() => {
    const show = () => { if (group.current) group.current.style.display = store.get() ? 'none' : '' }
    show()
    return store.subscribe(show)
  })
  if (isHeld) return null
  return <g ref={group} aria-hidden="true" pointerEvents="none">
    {frames.flatMap((frame, index) => traceEnds(frame, index, window, width, units).map(({ signal, x, y }) =>
      <g key={signal.id} data-lab-trace-end={signal.id} transform={`translate(${x} ${y})`}><SignalMark signal={signal} /></g>))}
  </g>
})
