import type { FieldSamples } from './fieldApi'
import type { FieldAnalysis } from './fieldData'
import type { FieldInstant } from './fieldPicture'
import { formatSi } from './labScope'

export interface TimeRange {
  analysis: FieldAnalysis
  unit: string
  from: number
  to: number
}

const PREFIXES: [factor: number, prefix: string][] = [[1, ''], [1e-3, 'm'], [1e-6, 'µ'], [1e-9, 'n'], [1e-12, 'p']]
const DIGITS = 4
const LARGE_STEP = 0.1
const WAVE_COLUMNS = 300

/** The moment in the unit of the whole run, so that the unit stays the same while time moves. */
function inUnitOf(end: number, value: number, unit: string): string {
  const [factor, prefix] = PREFIXES.find(([size]) => Math.abs(end) >= size) ?? PREFIXES[PREFIXES.length - 1]
  const wholeDigits = Math.floor(Math.log10(Math.abs(end) / factor || 1)) + 1
  return `${Number((value / factor).toFixed(Math.max(0, DIGITS - wholeDigits)))}\u00a0${prefix}${unit}`
}

/** The moment, and what it is part of, which a narrow strip leaves out. */
export function timeParts({ analysis, unit, from, to }: TimeRange, { value, phaseDeg }: FieldInstant): { now: string; whole: string } {
  if (analysis === 'ac') return { now: `${formatSi(value, unit)}, phase ${Math.round(phaseDeg)}°`, whole: '' }
  if (analysis === 'dc') return { now: formatSi(value, unit), whole: `, from ${formatSi(from, unit)} to ${formatSi(to, unit)}` }
  return { now: inUnitOf(to, value, unit), whole: ` of ${formatSi(to, unit)}` }
}

export function timeText(range: TimeRange, instant: FieldInstant): string {
  const { now, whole } = timeParts(range, instant)
  return now + whole
}

/** The sample a key leads to, or null for a key that does not move. `position` may lie between two samples. */
export function stepTarget({ key, shiftKey }: { key: string; shiftKey: boolean }, position: number, last: number): number | null {
  const step = shiftKey ? Math.max(1, Math.round(last * LARGE_STEP)) : 1
  switch (key) {
    case 'ArrowRight': case 'ArrowUp': return Math.min(last, Math.floor(position) + step)
    case 'ArrowLeft': case 'ArrowDown': return Math.max(0, Math.ceil(position) - step)
    case 'Home': return 0
    case 'End': return last
    default: return null
  }
}

/** A trace over its samples in a box of 100 by 100. Every column shows the lowest and highest sample in it. */
export function wavePath({ values, imaginary }: Pick<FieldSamples, 'values' | 'imaginary'>): string {
  const last = values.length - 1
  if (last < 1) return ''
  const sizes = imaginary ? values.map((value, index) => Math.hypot(value, imaginary[index])) : values
  const low = sizes.reduce((least, value) => Math.min(least, value), Infinity)
  const high = sizes.reduce((most, value) => Math.max(most, value), -Infinity)
  const point = (index: number) => {
    const height = high === low ? 0.5 : (high - sizes[index]) / (high - low)
    return `${Number((index / last * 100).toFixed(2))},${Number((height * 100).toFixed(1))}`
  }
  return `M${drawnSamples(sizes).map(point).join('L')}`
}

function drawnSamples(sizes: Float32Array): number[] {
  const all = sizes.length
  if (all <= 2 * WAVE_COLUMNS) return Array.from(sizes, (_, index) => index)
  return Array.from({ length: WAVE_COLUMNS }, (_, column) => {
    const from = Math.floor(column * all / WAVE_COLUMNS), to = Math.floor((column + 1) * all / WAVE_COLUMNS)
    let lowest = from, highest = from
    for (let index = from; index < to; index++) {
      if (sizes[index] < sizes[lowest]) lowest = index
      if (sizes[index] > sizes[highest]) highest = index
    }
    return [Math.min(lowest, highest), Math.max(lowest, highest)]
  }).flat()
}
