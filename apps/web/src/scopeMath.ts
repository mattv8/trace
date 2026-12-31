export type Series = ArrayLike<number>
/** From and to, in the unit of the axis. */
export type ScopeWindow = [from: number, to: number]
export type TriggerEdge = 'rising' | 'falling'

const BLOCK = 64
export const MAX_RAW_SAMPLES_PER_COLUMN = 4
/** A signal that moves less than this share of its size is constant: the rest is the simulator's rounding. */
const FLAT_SHARE = 1e-6
const LEVEL_BINS = 256
const CROSSING_HYSTERESIS = 0.1
const MIN_FFT_SIZE = 4096
const MAX_FFT_SIZE = 65536
const LEAST_LINE_SHARE = 0.01
const STEP_TOLERANCE = 1e-9

/** The first index whose x is not below the target. */
export function lowerBound(x: Series, target: number, from = 0): number {
  let low = from
  let high = x.length
  while (low < high) {
    const middle = (low + high) >>> 1
    if (x[middle] < target) low = middle + 1
    else high = middle
  }
  return low
}

/** The first index whose x is above the target. */
export function upperBound(x: Series, target: number): number {
  let low = 0
  let high = x.length
  while (low < high) {
    const middle = (low + high) >>> 1
    if (x[middle] <= target) low = middle + 1
    else high = middle
  }
  return low
}

function between(x: Series, y: Series, index: number, at: number): number {
  const width = x[index + 1] - x[index]
  return width > 0 ? y[index] + (at - x[index]) / width * (y[index + 1] - y[index]) : y[index + 1]
}

/** Between two samples the line that the chart draws; at a step without width the value after it; outside the record null. */
export function valueAt(x: Series, y: Series, at: number): number | null {
  const after = upperBound(x, at)
  if (after === 0) return null
  if (x[after - 1] === at) return y[after - 1]
  return after < x.length ? between(x, y, after - 1, at) : null
}

type Extremes = { low: Float64Array; high: Float64Array; lowIndex: Uint32Array; highIndex: Uint32Array }
const extremesOfRecord = new WeakMap<object, Extremes>()
const rangesOfRecord = new WeakMap<object, ScopeWindow>()

/** Lowest and highest value of every 64 samples, kept with the record, so that a redraw need not read each sample again. */
function blockExtremes(y: Series): Extremes {
  const known = extremesOfRecord.get(y)
  if (known) return known
  const count = Math.floor(y.length / BLOCK)
  const extremes = { low: new Float64Array(count), high: new Float64Array(count), lowIndex: new Uint32Array(count), highIndex: new Uint32Array(count) }
  for (let block = 0; block < count; block++) {
    let low = Infinity
    let high = -Infinity
    for (let index = block * BLOCK; index < (block + 1) * BLOCK; index++) {
      const value = y[index]
      if (value < low) { low = value; extremes.lowIndex[block] = index }
      if (value > high) { high = value; extremes.highIndex[block] = index }
    }
    extremes.low[block] = low
    extremes.high[block] = high
  }
  extremesOfRecord.set(y, extremes)
  return extremes
}

export type Outline = { x: number[]; y: number[]; low: number; high: number }

/**
 * Whole axis-aligned columns keep all sparse samples or the first, lowest, highest and last dense samples at their own positions.
 * The range covers only the visible window. The record must not change after the first call.
 */
export function outline(x: Series, y: Series, [from, to]: ScopeWindow, columns: number): Outline {
  const line: Outline = { x: [], y: [], low: Infinity, high: -Infinity }
  const add = (at: number, value: number) => {
    line.x.push(at)
    line.y.push(value)
    if (value < line.low) line.low = value
    if (value > line.high) line.high = value
  }
  if (!(to > from)) {
    const end = upperBound(x, to)
    let index = lowerBound(x, from)
    if (index > 0 && index < x.length && x[index] > from) add(from, between(x, y, index - 1, from))
    for (; index < end; index++) add(x[index], y[index])
    return line
  }
  if (!x.length || to < x[0] || from > x[x.length - 1]) return line
  const extremes = blockExtremes(y)
  const columnWidth = (to - from) / columns
  const start = Math.floor(from / columnWidth) * columnWidth
  const finish = Math.ceil(to / columnWidth) * columnWidth
  const end = upperBound(x, finish)
  const visibleStart = lowerBound(x, from)
  const visibleEnd = upperBound(x, to)
  let index = lowerBound(x, start)
  if (index > 0 && index < x.length && x[index] > start) add(start, between(x, y, index - 1, start))
  while (index < end) {
    const column = Math.floor(x[index] / columnWidth)
    let low = index + 1
    let high = end
    while (low < high) {
      const middle = (low + high) >>> 1
      if (Math.floor(x[middle] / columnWidth) <= column) low = middle + 1
      else high = middle
    }
    const next = low
    if (next - index <= MAX_RAW_SAMPLES_PER_COLUMN) {
      for (; index < next; index++) add(x[index], y[index])
      continue
    }
    // A cut edge column keeps only its visible samples, so an outside sample cannot hide their extremes or bend the line at the edge.
    const seenFrom = Math.max(index, visibleStart)
    const seenTo = Math.min(next, visibleEnd)
    if (seenFrom < seenTo) {
      const [, , lowIndex, highIndex] = rangeExtremes(y, extremes, seenFrom, seenTo)
      if (seenFrom > index && x[seenFrom] > from) add(from, between(x, y, seenFrom - 1, from))
      const selected = [seenFrom, lowIndex, highIndex, seenTo - 1].sort((a, b) => a - b)
      for (let part = 0; part < selected.length; part++) {
        if (part === 0 || selected[part] !== selected[part - 1]) add(x[selected[part]], y[selected[part]])
      }
      if (seenTo < next && x[seenTo - 1] < to) add(to, between(x, y, seenTo - 1, to))
    } else {
      add(x[index], y[index])
      if (next - 1 > index) add(x[next - 1], y[next - 1])
    }
    index = next
  }
  if (end > 0 && end < x.length && x[end - 1] < finish) add(finish, between(x, y, end - 1, finish))
  ;[line.low, line.high] = rangeExtremes(y, extremes, visibleStart, visibleEnd)
  for (const at of [from, to]) {
    const value = valueAt(x, y, at)
    if (value !== null) {
      line.low = Math.min(line.low, value)
      line.high = Math.max(line.high, value)
    }
  }
  return line
}

function rangeExtremes(y: Series, blocks: Extremes, from: number, to: number): [low: number, high: number, lowIndex: number, highIndex: number] {
  let low = Infinity
  let high = -Infinity
  let lowIndex = from
  let highIndex = from
  let index = from
  while (index < to) {
    if (index % BLOCK === 0 && index + BLOCK <= to) {
      const block = index / BLOCK
      if (blocks.low[block] < low) { low = blocks.low[block]; lowIndex = blocks.lowIndex[block] }
      if (blocks.high[block] > high) { high = blocks.high[block]; highIndex = blocks.highIndex[block] }
      index += BLOCK
    } else {
      const value = y[index]
      if (value < low) { low = value; lowIndex = index }
      if (value > high) { high = value; highIndex = index }
      index += 1
    }
  }
  return [low, high, lowIndex, highIndex]
}

/** Where the signal crosses the level. After a hit it must first move back beyond the level by the hysteresis. */
export function triggerHits(x: Series, y: Series, { level, edge, hysteresis = 0 }: { level: number; edge: TriggerEdge; hysteresis?: number }): number[] {
  const sign = edge === 'rising' ? 1 : -1
  const hits: number[] = []
  let armed = false
  for (let index = 0; index < y.length; index++) {
    const distance = (y[index] - level) * sign
    if (armed && distance >= 0) {
      const before = (y[index - 1] - level) * sign
      hits.push(x[index - 1] + before / (before - distance) * (x[index] - x[index - 1]))
      armed = false
    } else if (distance < 0 && distance <= -hysteresis) armed = true
  }
  return hits
}

/** `end` is the sample where the movement ends. */
export type Step = { from: number; to: number; end: number }

/** The largest movement up and the largest down within this reach of the axis, or between two samples that are further apart. */
export function largestSteps(x: Series, y: Series, reach: number): { rise: Step; fall: Step } {
  return { rise: largestStep(x, y, { reach, direction: 1 }), fall: largestStep(x, y, { reach, direction: -1 }) }
}

function largestStep(x: Series, y: Series, { reach, direction }: { reach: number; direction: 1 | -1 }): Step {
  let best = 0
  let step: Step = { from: y[0], to: y[0], end: 0 }
  /** Samples within reach that may still be the lowest: each is lower than all after it. */
  const starts: number[] = []
  let first = 0
  for (let index = 0; index < y.length; index++) {
    while (starts.length > first && (y[starts[starts.length - 1]] - y[index]) * direction >= 0) starts.pop()
    starts.push(index)
    while (x[starts[first]] < x[index] - reach && starts[first] < index - 1) first += 1
    const from = y[starts[first]]
    const height = (y[index] - from) * direction
    if (height > best) {
      best = height
      step = { from, to: y[index], end: index }
    }
  }
  return step
}

/** The lowest and the highest value of a whole record. */
export function valueRange(y: Series): ScopeWindow {
  const known = rangesOfRecord.get(y)
  if (known) return [...known]
  const [low, high] = rangeExtremes(y, blockExtremes(y), 0, y.length)
  rangesOfRecord.set(y, [low, high])
  return [low, high]
}

export type ScopeMeasurements = {
  peakToPeak: number
  low: number
  high: number
  mean: number
  rms: number
  /** In periods per axis unit; null without a full period. */
  frequency: number | null
  /** From 10 to 90 %; null without such an edge. */
  riseTime: number | null
  fallTime: number | null
  /** Beyond the settled level, as a share of the step; null without an edge. */
  overshoot: number | null
}

type Part = { x: Float64Array; y: Float64Array }

function cut(x: Series, y: Series, [from, to]: ScopeWindow): Part {
  const start = lowerBound(x, from)
  const end = upperBound(x, to)
  const before = start > 0 && start < x.length && x[start] > from
  const after = end > 0 && end < x.length && x[end - 1] < to
  const lead = Number(before)
  const part = { x: new Float64Array(end - start + lead + Number(after)), y: new Float64Array(end - start + lead + Number(after)) }
  if (before) {
    part.x[0] = from
    part.y[0] = between(x, y, start - 1, from)
  }
  for (let index = start; index < end; index++) {
    part.x[index - start + lead] = x[index]
    part.y[index - start + lead] = y[index]
  }
  if (after) {
    part.x[part.x.length - 1] = to
    part.y[part.y.length - 1] = between(x, y, end - 1, to)
  }
  return part
}

/** Measures the straight lines between the samples, because the simulator's steps are uneven. Null for a window without samples. */
export function measure(x: Series, y: Series, window: ScopeWindow): ScopeMeasurements | null {
  const part = cut(x, y, window)
  const count = part.x.length
  if (count === 0) return null
  let low = part.y[0]
  let high = low
  let area = 0
  let squares = 0
  for (let index = 1; index < count; index++) {
    const a = part.y[index - 1]
    const b = part.y[index]
    const width = part.x[index] - part.x[index - 1]
    if (b < low) low = b
    if (b > high) high = b
    area += (a + b) / 2 * width
    squares += (a * a + a * b + b * b) / 3 * width
  }
  const span = part.x[count - 1] - part.x[0]
  const mean = span > 0 ? area / span : part.y[0]
  const basic = {
    low, high, peakToPeak: high - low, mean, rms: span > 0 ? Math.sqrt(squares / span) : Math.abs(mean),
    frequency: null, riseTime: null, fallTime: null, overshoot: null,
  }
  if (span <= 0 || high - low <= FLAT_SHARE * Math.max(Math.abs(low), Math.abs(high))) return basic

  const settled = settledLevels(part, { low, high, mean })
  const step = settled.high - settled.low
  const riseTime = edgeTime(part, settled.low + 0.1 * step, settled.low + 0.9 * step)
  const fallTime = edgeTime(part, settled.high - 0.1 * step, settled.high - 0.9 * step)
  return {
    ...basic, riseTime, fallTime, frequency: crossingFrequency(part, { level: (settled.low + settled.high) / 2, hysteresis: (high - low) * CROSSING_HYSTERESIS }),
    overshoot: riseTime === null && fallTime === null ? null : Math.max(0, high - settled.high, settled.low - low) / step,
  }
}

/** The two levels where the signal stays longest, one below and one above its mean. Without such a level the lowest or highest value. */
function settledLevels({ x, y }: Part, { low, high, mean }: { low: number; high: number; mean: number }): { low: number; high: number } {
  const time = new Float64Array(LEVEL_BINS)
  const area = new Float64Array(LEVEL_BINS)
  const binHeight = (high - low) / LEVEL_BINS
  const binOf = (value: number) => Math.min(LEVEL_BINS - 1, Math.floor((value - low) / binHeight))
  for (let index = 1; index < x.length; index++) {
    const width = x[index] - x[index - 1]
    const bottom = Math.min(y[index - 1], y[index])
    const top = Math.max(y[index - 1], y[index])
    const first = binOf(bottom)
    const last = binOf(top)
    if (first === last) {
      time[first] += width
      area[first] += width * (bottom + top) / 2
      continue
    }
    for (let bin = first; bin <= last; bin++) {
      const from = Math.max(bottom, low + bin * binHeight)
      const to = Math.max(from, Math.min(top, low + (bin + 1) * binHeight))
      const share = width * (to - from) / (top - bottom)
      time[bin] += share
      area[bin] += share * (from + to) / 2
    }
  }
  const split = Math.min(LEVEL_BINS - 1, Math.max(1, Math.round((mean - low) / binHeight)))
  const evenShare = (x[x.length - 1] - x[0]) / LEVEL_BINS
  const longest = (from: number, to: number, fallback: number) => {
    let best = from
    for (let bin = from + 1; bin < to; bin++) if (time[bin] > time[best]) best = bin
    if (time[best] < 2 * evenShare) return fallback
    if (best === 0) return low
    return best === LEVEL_BINS - 1 ? high : area[best] / time[best]
  }
  return { low: longest(0, split, low), high: longest(split, LEVEL_BINS, high) }
}

function crossingFrequency({ x, y }: Part, { level, hysteresis }: { level: number; hysteresis: number }): number | null {
  for (const edge of ['rising', 'falling'] as const) {
    const hits = triggerHits(x, y, { level, edge, hysteresis })
    if (hits.length > 1) return (hits.length - 1) / (hits[hits.length - 1] - hits[0])
  }
  return null
}

/** The mean time from one level to the other, over all edges that reach both. */
function edgeTime({ x, y }: Part, from: number, to: number): number | null {
  const edge = to > from ? 'rising' : 'falling'
  const starts = triggerHits(x, y, { level: from, edge })
  const ends = triggerHits(x, y, { level: to, edge })
  let total = 0
  let count = 0
  let next = 0
  for (const end of ends) {
    let start: number | null = null
    while (next < starts.length && starts[next] <= end) start = starts[next++]
    if (start === null) continue
    total += end - start
    count += 1
  }
  return count ? total / count : null
}

/** First order low-pass, exact for straight lines between uneven samples. It starts settled. */
export function limitBandwidth(x: Series, y: Series, frequency: number): Float64Array {
  const limited = Float64Array.from(y)
  for (let index = 1; index < limited.length; index++) {
    const turns = 2 * Math.PI * frequency * (x[index] - x[index - 1])
    const reached = -Math.expm1(-turns)
    const slopeShare = turns < 1e-5 ? turns / 2 : 1 - reached / turns
    limited[index] = limited[index - 1] + reached * (y[index - 1] - limited[index - 1]) + slopeShare * (y[index] - y[index - 1])
  }
  return limited
}

/** Amplitudes at 0, spacing, 2 spacing, up to what the number of samples can show. */
export type Spectrum = { spacing: number; amplitudes: Float64Array }

/** Hann window over the visible part, without its mean. An amplitude is the peak value of a sine. */
export function spectrum(x: Series, y: Series, window: ScopeWindow): Spectrum | null {
  if (x.length < 2) return null
  const from = Math.max(window[0], x[0])
  const span = Math.min(window[1], x[x.length - 1]) - from
  const samples = upperBound(x, from + span) - lowerBound(x, from)
  if (!(span > 0) || samples < 3) return null
  let size = MIN_FFT_SIZE
  while (size < samples && size < MAX_FFT_SIZE) size *= 2
  const real = new Float64Array(size)
  const imaginary = new Float64Array(size)
  const weight = (index: number) => (1 - Math.cos(2 * Math.PI * index / size)) / 2
  let segment = Math.max(0, upperBound(x, from) - 1)
  let weighted = 0
  for (let index = 0; index < size; index++) {
    const at = from + index / size * span
    while (segment < x.length - 2 && x[segment + 1] <= at) segment += 1
    real[index] = between(x, y, segment, at)
    weighted += real[index] * weight(index)
  }
  const mean = weighted / (size / 2)
  for (let index = 0; index < size; index++) real[index] = (real[index] - mean) * weight(index)
  transform(real, imaginary)
  const amplitudes = new Float64Array(Math.min(size / 2, samples >> 1) + 1)
  for (let index = 0; index < amplitudes.length; index++) amplitudes[index] = Math.hypot(real[index], imaginary[index]) * 4 / size
  return { spacing: 1 / span, amplitudes }
}

function swap(values: Float64Array, a: number, b: number) {
  const value = values[a]
  values[a] = values[b]
  values[b] = value
}

/** Fast Fourier transform in place; the length is a power of two. */
function transform(real: Float64Array, imaginary: Float64Array) {
  const count = real.length
  for (let index = 1, mirrored = 0; index < count; index++) {
    let bit = count >> 1
    for (; mirrored & bit; bit >>= 1) mirrored ^= bit
    mirrored ^= bit
    if (index < mirrored) {
      swap(real, index, mirrored)
      swap(imaginary, index, mirrored)
    }
  }
  for (let size = 2; size <= count; size *= 2) {
    const half = size / 2
    for (let offset = 0; offset < half; offset++) {
      const cos = Math.cos(2 * Math.PI * offset / size)
      const sin = -Math.sin(2 * Math.PI * offset / size)
      for (let a = offset; a < count; a += size) {
        const b = a + half
        const re = cos * real[b] - sin * imaginary[b]
        const im = cos * imaginary[b] + sin * real[b]
        real[b] = real[a] - re
        imaginary[b] = imaginary[a] - im
        real[a] += re
        imaginary[a] += im
      }
    }
  }
}

export type SpectrumLine = { frequency: number; amplitude: number }

/** The strongest lines, strongest first. The neighbours of a peak tell where between two lines a tone lies, and its full height there. */
export function strongestLines({ spacing, amplitudes }: Spectrum, count: number): SpectrumLine[] {
  const lines: SpectrumLine[] = []
  for (let index = 2; index < amplitudes.length - 1; index++) {
    const peak = amplitudes[index]
    const left = amplitudes[index - 1]
    const right = amplitudes[index + 1]
    if (peak <= left || peak < right) continue
    const ratio = Math.max(left, right) / peak
    const offset = Math.max(0, (2 * ratio - 1) / (1 + ratio))
    const turn = Math.PI * offset
    const height = offset > 0 ? turn / Math.sin(turn) * (1 - offset * offset) : 1
    lines.push({ frequency: (index + (right > left ? offset : -offset)) * spacing, amplitude: peak * height })
  }
  lines.sort((a, b) => b.amplitude - a.amplitude)
  return lines.filter(line => line.amplitude >= lines[0].amplitude * LEAST_LINE_SHARE).slice(0, count)
}

function stepsAround(value: number): number[] {
  const exponent = Math.floor(Math.log10(value))
  return [exponent - 1, exponent, exponent + 1].flatMap(power => [1, 2, 5].map(digit => Number(`${digit}e${power}`)))
}

/** The next larger of 1, 2, 5, 10, ... */
export function stepAbove(value: number): number {
  return stepsAround(value).find(step => step > value * (1 + STEP_TOLERANCE))!
}

/** The next smaller of 1, 2, 5, 10, ... */
export function stepBelow(value: number): number {
  return stepsAround(value).reverse().find(step => step < value * (1 - STEP_TOLERANCE))!
}
