import { largestSteps, lowerBound, stepAbove, stepBelow, triggerHits, upperBound, valueRange, type ScopeWindow, type Series, type TriggerEdge } from './scopeMath'

export type ScopeTrace = { name: string; unit: string; values: number[] }

const DIVISIONS = 10
const DEEPEST_ZOOM = 1e-6

export function format(value: number, digits = 5): string {
  return Number(value.toPrecision(digits)).toString()
}

/** The same record with an axis that never falls; a sweep may run from high to low. */
export function ascendingRecord(x: number[], traces: ScopeTrace[]): { x: number[]; traces: ScopeTrace[] } {
  if (x.every((value, index) => index === 0 || value >= x[index - 1])) return { x, traces }
  const order = x.map((_, index) => index).sort((a, b) => x[a] - x[b])
  return { x: order.map(index => x[index]), traces: traces.map(trace => ({ ...trace, values: order.map(index => trace.values[index]) })) }
}

export function groupTraces(x: number[], traces: ScopeTrace[]) {
  const groups: { unit: string; traces: ScopeTrace[] }[] = []
  const omitted: { name: string; reason: string }[] = []
  for (const trace of traces) {
    if (trace.values.length !== x.length || trace.values.some(value => !Number.isFinite(value))) {
      omitted.push({ name: trace.name, reason: trace.values.length !== x.length ? 'sample count differs from axis' : 'non-finite value' })
      continue
    }
    let group = groups.find(item => item.unit === trace.unit)
    if (!group) {
      group = { unit: trace.unit, traces: [] }
      groups.push(group)
    }
    group.traces.push(trace)
  }
  return { groups, omitted }
}

/** Whether a general report is a single finite operating point. */
export function isOperatingPointTable(report: { x: number[] }, general: boolean): boolean {
  return general && report.x.length === 1 && Number.isFinite(report.x[0])
}

/** Counts the traces that the operating-point table can show. */
export function operatingPointTraceCount(report: { x: number[]; traces: ScopeTrace[] }): number {
  return groupTraces(report.x, report.traces).groups.reduce((total, group) => total + group.traces.length, 0)
}

/** On an axis that never falls. */
export function nearestIndex(x: Series, value: number): number {
  const after = lowerBound(x, value)
  if (after === 0) return 0
  return after < x.length && x[after] - value < value - x[after - 1] ? after : after - 1
}

export const SI_UNITS = ['s', 'Hz', 'V', 'A', 'W', 'J', 'T', 'C']

const PREFIXES: [number, string][] = [[1e9, 'G'], [1e6, 'M'], [1e3, 'k'], [1, ''], [1e-3, 'm'], [1e-6, 'µ'], [1e-9, 'n'], [1e-12, 'p']]

export function formatSi(value: number, unit: string, digits = 4): string {
  if (!Number.isFinite(value)) return `${value}\u00a0${unit}`
  if (value === 0) return `0\u00a0${unit}`
  const rounded = Number(value.toPrecision(digits))
  const [scale, prefix] = PREFIXES.find(([factor]) => Math.abs(rounded) >= factor) ?? PREFIXES[PREFIXES.length - 1]
  return `${Number((rounded / scale).toPrecision(digits))}\u00a0${prefix}${unit}`
}

export function initialTraceNames(traces: ScopeTrace[], featured?: string[], ordered = false): string[] {
  if (featured) return featured.filter(name => traces.some(trace => trace.name === name))
  if (ordered) return traces.slice(0, 8).map(trace => trace.name)
  if (traces.length <= 8) return traces.map(trace => trace.name)
  const ranked = [...traces].sort((a, b) => Number(/3v3|gpio|contact/i.test(b.name)) - Number(/3v3|gpio|contact/i.test(a.name)))
  return ranked.slice(0, 8).map(trace => trace.name)
}

/** Points of a polyline in a box of 100 by 100. */
export function tracePoints(x: Series, values: Series, xRange: ScopeWindow, yRange: ScopeWindow): string {
  const scale = (value: number, [min, max]: ScopeWindow) => max === min ? 0.5 : (value - min) / (max - min)
  const percent = (part: number) => Math.round(part * 1e5) / 1e3
  return Array.from(x, (at, index) => `${percent(scale(at, xRange))},${percent(1 - scale(values[index], yRange))}`).join(' ')
}

/** How the scope writes numbers: general circuits with SI prefixes, the others in the unit of the report. */
export type ScopeUnits = { axis: string; si: boolean; isTime: boolean }

export function scopeUnits(axis: string, general: boolean): ScopeUnits {
  return { axis, si: general && axis !== 'ms', isTime: axis === 's' || axis === 'ms' }
}

export function quantity(value: number, unit: string, { si }: ScopeUnits): string {
  return si && SI_UNITS.includes(unit) ? formatSi(value, unit) : `${format(value)} ${unit}`
}

const NOISE_SHARE = 1e-9

/** What is only rounding noise beside the signal's own size reads as zero. */
export function withoutNoise(value: number, largest: number): number {
  return Math.abs(value) < largest * NOISE_SHARE ? 0 : value
}

/** A cursor position, with as many digits as it takes to tell two pixels apart. */
export function position(value: number, span: number, { axis, si }: ScopeUnits): string {
  const needed = value && span ? Math.ceil(Math.log10(Math.abs(value) / span)) + 4 : 0
  if (si && SI_UNITS.includes(axis)) return formatSi(value, axis, Math.min(15, Math.max(4, needed)))
  return `${format(value, Math.min(15, Math.max(5, needed)))} ${axis}`
}

/** A label at the edge of a scale: every label has the same prefix, and digits that suit the range. */
export function scaleLabel(value: number, [from, to]: ScopeWindow, unit: string, { si }: ScopeUnits, digits = 2): string {
  const largest = Math.max(Math.abs(from), Math.abs(to))
  const hasPrefix = si && SI_UNITS.includes(unit)
  const [scale, prefix] = (hasPrefix && PREFIXES.find(([factor]) => largest >= factor)) || [1, '']
  const span = (to - from) / scale
  const decimals = span > 0 ? Math.min(15, Math.max(0, digits - 1 - Math.floor(Math.log10(span / 2)))) : 4
  const shown = span > 0 && decimals < 15 ? Number((value / scale).toFixed(decimals)) : Number((value / scale).toPrecision(4))
  return `${shown || 0}${hasPrefix ? '\u00a0' : ' '}${prefix}${unit}`
}

/** How values of the axis lie across the chart: frequencies by decades, everything else evenly. */
export type AxisScale = { isLog: boolean; on: (value: number) => number; back: (position: number) => number }
const EVEN: AxisScale = { isLog: false, on: value => value, back: value => value }
const BY_DECADES: AxisScale = { isLog: true, on: value => Math.log10(value), back: value => 10 ** value }

export function axisScale(axis: string, [from, to]: ScopeWindow): AxisScale {
  return axis === 'Hz' && from > 0 && to >= 10 * from ? BY_DECADES : EVEN
}

/** The whole powers of ten between two exponents. */
export function decadesBetween(from: number, to: number): number[] {
  const first = Math.ceil(from - 1e-9)
  return Array.from({ length: Math.max(0, Math.floor(to + 1e-9) - first + 1) }, (_, index) => first + index)
}

/** A frequency counted per axis unit. */
export function hertz(perUnit: number, axis: string): string {
  return formatSi(perUnit * (axis === 'ms' ? 1000 : 1), 'Hz')
}

/** The part of a record on the screen; null is the whole record. */
export type Shown = ScopeWindow | null

/** The range of a lane with its limits, as far as they lie no further away than the signal moves in the whole record. */
export function withLimits([low, high]: ScopeWindow, limits: number[], reach: number): ScopeWindow {
  const near = limits.filter(limit => limit >= low - reach && limit <= high + reach)
  return [Math.min(low, ...near), Math.max(high, ...near)]
}

/** The part of this length that a cursor outside the window needs. */
export function partWith(at: number, [from, to]: ScopeWindow, whole: ScopeWindow): Shown {
  const span = to - from
  return shownPart(at < from ? at - span / 10 : at > to ? at - span * 0.9 : from, span, whole)
}

/** The end of the zoom: about one step of the simulator, or a millionth of the record. */
export function shortestSpan(x: Series): number {
  let step = Infinity
  for (let index = 1; index < x.length; index++) {
    const width = x[index] - x[index - 1]
    if (width > 0 && width < step) step = width
  }
  return Math.max(step, (x[x.length - 1] - x[0]) * DEEPEST_ZOOM)
}

/** A part of this length from this start, moved into the record. */
export function shownPart(from: number, span: number, whole: ScopeWindow): Shown {
  if (!(span < whole[1] - whole[0])) return null
  const start = Math.min(Math.max(from, whole[0]), whole[1] - span)
  return [start, start + span]
}

/** The same place stays under the pointer or cursor. */
export function zoomed(window: ScopeWindow, span: number, at: number, whole: ScopeWindow): Shown {
  const inside = at >= window[0] && at <= window[1] ? at : (window[0] + window[1]) / 2
  return shownPart(inside - (inside - window[0]) / (window[1] - window[0]) * span, span, whole)
}

export function perDivision(window: ScopeWindow): number {
  return (window[1] - window[0]) / DIVISIONS
}

/** The span after one press of + or −, or null when there is none. The largest one is the whole record. */
export function nextSpan(window: ScopeWindow, direction: 'longer' | 'shorter', { whole, shortest }: { whole: ScopeWindow; shortest: number }): number | null {
  const length = whole[1] - whole[0]
  const span = window[1] - window[0]
  if (direction === 'longer') return span < length ? Math.min(length, stepAbove(span / DIVISIONS) * DIVISIONS) : null
  const next = stepBelow(span / DIVISIONS) * DIVISIONS
  return next >= shortest ? next : null
}

/** Where a key takes a cursor: a sample when zoomed in, a drawn column when several share one, a division with Shift; null for other keys. */
export function keyTarget({ key, shiftKey }: { key: string; shiftKey: boolean }, { x, at, window, columns }: { x: Series; at: number; window: ScopeWindow; columns: number }): number | null {
  if (!x.length) return null
  if (key === 'Home') return x[0]
  if (key === 'End') return x[x.length - 1]
  if (key !== 'ArrowLeft' && key !== 'ArrowRight') return null
  const reach = shiftKey ? perDivision(window) : (window[1] - window[0]) / columns
  if (key === 'ArrowRight') return x[Math.min(x.length - 1, Math.max(upperBound(x, at), nearestIndex(x, at + reach)))]
  return x[Math.max(0, Math.min(lowerBound(x, at) - 1, nearestIndex(x, at - reach)))]
}

export type Trigger = { source: string; edge: TriggerEdge; level: number }

const RIPPLE_SHARE = 0.05
const TIE = 1.02
/** What takes longer than this share of the record is a drift and not a step. */
const STEP_SHARE = 0.02
const LEAST_STEP_SHARE = 1e-6

/** The signal with the largest step for the size of its unit, its larger edge or the first of two equal ones, halfway between the two values. */
export function likelyTrigger(signals: { id: string; unit: string; x: Series; values: Series }[]): Trigger | null {
  const ranged = signals.map(signal => ({ ...signal, range: valueRange(signal.values) }))
  let trigger: Trigger | null = null
  let best = LEAST_STEP_SHARE
  for (const { id, unit, x, values } of ranged) {
    const largest = Math.max(...ranged.filter(signal => signal.unit === unit).flatMap(({ range }) => range.map(Math.abs)))
    const { rise, fall } = largestSteps(x, values, (x[x.length - 1] - x[0]) * STEP_SHARE)
    const up = rise.to - rise.from
    const down = fall.from - fall.to
    const isFalling = down > up * TIE || (down * TIE >= up && fall.end < rise.end)
    const { from, to } = isFalling ? fall : rise
    const step = Math.abs(to - from)
    if (!(step / largest > best * TIE)) continue
    best = step / largest
    const decimals = Math.min(100, Math.max(0, 2 - Math.floor(Math.log10(step))))
    trigger = { source: id, edge: isFalling ? 'falling' : 'rising', level: Number(((from + to) / 2).toFixed(decimals)) }
  }
  return trigger
}

/** Ripple does not count as an edge, but a level close to one end of the signal still finds its edges. */
export function matches(x: Series, values: Series, { edge, level }: Pick<Trigger, 'edge' | 'level'>): number[] {
  const [low, high] = valueRange(values)
  const room = edge === 'rising' ? level - low : high - level
  return triggerHits(x, values, { level, edge, hysteresis: Math.max(0, Math.min(room / 2, (high - low) * RIPPLE_SHARE)) })
}
