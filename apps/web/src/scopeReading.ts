import type { TraceDisplayMeta } from './lab'
import type { ScopeSignal } from './labChannels'
import { axisScale, position, quantity, scaleLabel, withoutNoise, type ScopeUnits } from './labScope'
import type { LaneFrame } from './laneFrames'
import { LANE_HEIGHT } from './scopeGeometry'
import { lowerBound, MAX_RAW_SAMPLES_PER_COLUMN, valueAt, valueRange, type ScopeWindow } from './scopeMath'

export type Reading = { of: 'A' | 'B'; isTouch?: boolean } | { of: 'pointer'; at: number; isTouch?: boolean }
export type ReadingStore = { get(): Reading | null; set(next: Reading | null): void; subscribe(listener: () => void): () => void }
export type ReadingView = { window: ScopeWindow; columns: number; units: ScopeUnits; traceMeta?: Record<string, TraceDisplayMeta> }
export type SignalReading = { signal: ScopeSignal; low: number; high: number; isRange: boolean; text: string }

export function createReadingStore(): ReadingStore {
  let reading: Reading | null = null
  const listeners = new Set<() => void>()
  return {
    get: () => reading,
    set: next => {
      if (reading === next || (reading && next && reading.of === next.of && reading.isTouch === next.isTouch && (reading.of !== 'pointer' || (next.of === 'pointer' && reading.at === next.at)))) return
      reading = next
      listeners.forEach(listener => listener())
    },
    subscribe: listener => { listeners.add(listener); return () => { listeners.delete(listener) } },
  }
}

function column(at: number, { window, columns, units }: ReadingView): ScopeWindow {
  const scale = axisScale(units.axis, window)
  const width = (scale.on(window[1]) - scale.on(window[0])) / columns
  if (!(width > 0)) return [at, at]
  const k = Math.floor(scale.on(at) / width)
  return [scale.back(k * width), scale.back((k + 1) * width)]
}

/** Both ends with the digits of their width and one shared prefix, the unit written once after the high end. */
function rangeText([low, high]: ScopeWindow, unit: string, units: ScopeUnits): string {
  const label = (value: number) => scaleLabel(value, [low, high], unit, units)
  const suffix = label(0).slice(1)
  return `${label(low).slice(0, -suffix.length)} to ${label(high)}`
}

export function signalText(signal: Pick<ScopeSignal, 'name' | 'unit'>, value: number, units: ScopeUnits, traceMeta?: Record<string, TraceDisplayMeta>): string {
  const code = Math.round(value)
  const words = traceMeta?.[signal.name]?.stateLabels?.[code]?.replace(/_/g, ' ')
  return words === undefined ? quantity(value, signal.unit, units) : `${code} (${words.charAt(0).toUpperCase() + words.slice(1)})`
}

export function readSignal(signal: ScopeSignal, frame: LaneFrame, at: number, view: ReadingView): SignalReading | null {
  const sampled = valueAt(signal.x, signal.values, at)
  if (sampled === null) return null
  const largest = Math.max(...valueRange(signal.values).map(Math.abs))
  const value = withoutNoise(sampled, largest)
  const [from, to] = column(at, view)
  const start = lowerBound(signal.x, from)
  const end = lowerBound(signal.x, to, start)
  if (end - start > MAX_RAW_SAMPLES_PER_COLUMN) {
    let low = Infinity
    let high = -Infinity
    for (let i = start; i < end; i++) { low = Math.min(low, signal.values[i]); high = Math.max(high, signal.values[i]) }
    low = withoutNoise(low, largest)
    high = withoutNoise(high, largest)
    if ((high - low) * LANE_HEIGHT > 2 * (frame.range[1] - frame.range[0])) {
      const labels = view.traceMeta?.[signal.name]?.stateLabels
      const text = labels
        ? `${signalText(signal, low, view.units, view.traceMeta)} to ${signalText(signal, high, view.units, view.traceMeta)}`
        : rangeText([low, high], signal.unit, view.units)
      return { signal, low, high, isRange: true, text }
    }
  }
  return { signal, low: value, high: value, isRange: false, text: signalText(signal, value, view.units, view.traceMeta) }
}

export function readingTime(at: number, isRange: boolean, view: ReadingView): string {
  const span = view.window[1] - view.window[0]
  if (!isRange) return position(at, span, view.units)
  const [first, last] = column(at, view).map(value => position(value, span, view.units))
  const firstParts = first.match(/^(.*?)(\s+\S+)$/)
  const lastParts = last.match(/^(.*?)(\s+\S+)$/)
  return firstParts && lastParts && firstParts[2] === lastParts[2] ? `${firstParts[1]} to ${last}` : `${first} to ${last}`
}

export function readingSide(previous: 'left' | 'right', { x, card, left, right, reach }: { x: number; card: number; left: number; right: number; reach: number }): 'left' | 'right' {
  const fits = { left: x - reach - card >= left, right: x + reach + card <= right }
  if (fits[previous]) return previous
  const other = previous === 'left' ? 'right' : 'left'
  if (fits[other]) return other
  return x - left >= right - x ? 'left' : 'right'
}
