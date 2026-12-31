import { laneRange, type Lane, type ScopeSignal } from './labChannels'
import { axisScale, withLimits, type ScopeUnits } from './labScope'
import type { ScopeLimit } from './scopeGeometry'
import { outline, valueRange, type Outline, type ScopeWindow } from './scopeMath'

export type LaneLine = { signal: ScopeSignal; line: Outline }
export type LaneFrame = {
  lane: Lane
  isManual: boolean
  /** Values at the bottom and top of the lane. */
  range: ScopeWindow
  /** Values that the lane's two labels name. */
  labels: ScopeWindow
  /** Limits of its traces from high to low, each once. */
  limits: number[]
  /** From the back to the front: what paints most stands behind. */
  lines: LaneLine[]
}

function wholeRange(lane: Lane): ScopeWindow {
  const records = lane.signals.map(signal => valueRange(signal.values)).filter(([low, high]) => Number.isFinite(low) && Number.isFinite(high))
  return records.length ? [Math.min(...records.map(([low]) => low)), Math.max(...records.map(([, high]) => high))] : [0, 1]
}

function travel({ line }: LaneLine): number {
  return line.y.reduce((sum, value, index) => index ? sum + Math.abs(value - line.y[index - 1]) : sum, 0)
}

export function laneFrames({ lanes, limits, window, columns, units }: { lanes: Lane[]; limits: ScopeLimit[]; window: ScopeWindow; columns: number; units: ScopeUnits }): LaneFrame[] {
  const scale = axisScale(units.axis, window)
  const shownWindow: ScopeWindow = [scale.on(window[0]), scale.on(window[1])]
  return lanes.map(lane => {
    const isManual = lane.settings.perDivision !== null || lane.settings.offset !== null
    const own = [...new Set(limits.filter(limit => lane.signals.some(signal => signal.id === limit.trace)).map(limit => limit.value))].sort((a, b) => b - a)
    if (!lane.signals.length) return { lane, isManual, range: [0, 1], labels: [0, 1], limits: own, lines: [] }
    const whole = wholeRange(lane)
    const lines = lane.signals.map(signal => ({ signal, line: outline(scale.isLog ? Float64Array.from(signal.x, scale.on) : signal.x, signal.values, shownWindow, columns) }))
    const visible = lines.map(({ signal, line }) => Number.isFinite(line.low) && Number.isFinite(line.high) ? [line.low, line.high] : valueRange(signal.values))
      .filter(([low, high]) => Number.isFinite(low) && Number.isFinite(high))
    const shown: ScopeWindow = visible.length ? [Math.min(...visible.map(([low]) => low)), Math.max(...visible.map(([, high]) => high))] : whole
    const range = laneRange(lane.settings, withLimits(shown, own, whole[1] - whole[0]))
    lines.sort((a, b) => travel(b) - travel(a))
    return { lane, isManual, range, labels: isManual ? range : shown, limits: own, lines }
  })
}

/** The next frames at the height and order of the held ones. A signal that would leave its lane takes it once to the range of the whole record. */
export function holdFrames(next: LaneFrame[], held: LaneFrame[]): LaneFrame[] {
  return next.map(frame => {
    const previous = held.find(item => item.lane.key === frame.lane.key)
    if (!previous || frame.isManual) return frame
    const escaped = frame.labels[0] < previous.range[0] || frame.labels[1] > previous.range[1]
    const whole = escaped ? wholeRange(frame.lane) : null
    const range = whole ? laneRange(frame.lane.settings, withLimits(whole, frame.limits, whole[1] - whole[0])) : previous.range
    const oldOrder = new Map(previous.lines.map(({ signal }, index) => [signal.id, index]))
    const lines = [...frame.lines].sort((a, b) => (oldOrder.get(a.signal.id) ?? Infinity) - (oldOrder.get(b.signal.id) ?? Infinity))
    return { ...frame, range, labels: whole ?? previous.labels, lines }
  })
}

/** Between two heights, from 0 to 1. The lines and their order are those of `to`. */
export function blendFrames(from: LaneFrame[], to: LaneFrame[], part: number): LaneFrame[] {
  if (part >= 1) return to
  const mix = (a: ScopeWindow, b: ScopeWindow): ScopeWindow => [a[0] + (b[0] - a[0]) * part, a[1] + (b[1] - a[1]) * part]
  return to.map(frame => {
    const previous = from.find(item => item.lane.key === frame.lane.key)
    return !previous || frame.isManual ? frame : { ...frame, range: mix(previous.range, frame.range), labels: mix(previous.labels, frame.labels) }
  })
}
