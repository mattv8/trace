import { describe, expect, it } from 'vitest'
import {
  largestSteps, limitBandwidth, measure, outline, spectrum, stepAbove, stepBelow, strongestLines, triggerHits, valueAt, valueRange,
  type ScopeWindow,
} from './scopeMath'

const share = (actual: number, expected: number) => Math.abs(actual - expected) / Math.abs(expected)

/** Like a simulator's axis: steps that change by a factor of six. */
function uneven(from: number, to: number, count: number): number[] {
  const axis = Array.from({ length: count }, (_, index) => {
    const part = index / (count - 1)
    return from + (to - from) * (part + 0.7 / (6 * Math.PI) * Math.sin(6 * Math.PI * part))
  })
  axis[count - 1] = to
  return axis
}

/** Straight edges from low to high at the start of each period. */
function square({ periods, period, duty, low, high, edge }: { periods: number; period: number; duty: number; low: number; high: number; edge: number }) {
  const x: number[] = []
  const y: number[] = []
  for (let index = 0; index < periods; index++) {
    const start = index * period
    x.push(start, start + edge, start + duty * period, start + duty * period + edge)
    y.push(low, high, high, low)
  }
  return { x: [...x, periods * period], y: [...y, low] }
}

describe('valueAt', () => {
  it('follows the drawn line and has no value outside the record', () => {
    expect(valueAt([0, 1, 10], [0, 2, 20], 5.5)).toBeCloseTo(11, 12)
    expect(valueAt([0, 1, 10], [0, 2, 20], 10)).toBe(20)
    expect(valueAt([0, 1], [0, 2], -0.1)).toBeNull()
    expect(valueAt([0, 1], [0, 2], 1.1)).toBeNull()
    expect(valueAt([], [], 0)).toBeNull()
  })

  it('reads the value after a step that takes no time', () => {
    expect(valueAt([0, 1, 1, 2], [0, 0, 5, 5], 1)).toBe(5)
  })
})

describe('outline', () => {
  const count = 200_000
  const x = Float64Array.from({ length: count }, (_, index) => index * 1e-9)
  const spikeAt = 123_457
  const y = new Float32Array(count)
  y[spikeAt] = 5

  it('keeps one sample of 5 V among 200 000 at every zoom', () => {
    for (let span = x[count - 1]; span > 2e-9; span /= 1.7) {
      for (const place of [0, 0.31, 1]) {
        const from = Math.max(0, x[spikeAt] - place * span)
        const line = outline(x, y, [from, from + span], 800)
        expect(line.high).toBe(5)
        expect(Math.max(...line.y)).toBe(5)
        expect(line.x.length).toBeLessThanOrEqual(4 * (800 + 2) + 2)
      }
    }
  })

  it('finds the lowest and highest sample of each column, as a plain search does', () => {
    const wave = Float64Array.from({ length: 5000 }, (_, index) => Math.sin(index * 12.9898) * 43758.5453 % 1)
    const axis = Float64Array.from(uneven(0, 1, 5000))
    const columns = 37
    const line = outline(axis, wave, [0, 1], columns)
    for (let column = 0; column < columns; column++) {
      const inside = (at: number) => Math.floor(at * columns) === column
      const samples = [...wave].filter((_, index) => inside(axis[index]))
      const drawn = line.y.filter((_, index) => inside(line.x[index]))
      expect([Math.min(...drawn), Math.max(...drawn)]).toEqual([Math.min(...samples), Math.max(...samples)])
    }
  })

  it('keeps every sample when there are few, and extends to the column edges', () => {
    expect(outline([0, 1, 2, 3], [0, 1, 5, 3], [0, 3], 800)).toMatchObject({ x: [0, 1, 2, 3], y: [0, 1, 5, 3], low: 0, high: 5 })
    const edge = outline([0, 10], [0, 20], [4.001, 6.001], 800)
    expect(edge.x[0]).toBeCloseTo(4, 12)
    expect(edge.x.at(-1)).toBeCloseTo(6.0025, 12)
    expect(outline([5], [3], [5, 5], 800)).toMatchObject({ x: [5], y: [3] })
    expect(outline([0, 1], [0, 1], [2, 3], 800).x).toEqual([])
  })

  it('keeps shared points fixed when a dense uneven record pans', () => {
    const axis = uneven(-10, 20, 10001)
    const wave = axis.map((at, index) => Math.sin(at * 4) + Math.cos(index * 0.7))
    const points = (from: number) => {
      const line = outline(axis, wave, [from, from + 8], 8)
      return line.x.map((at, index) => [at, line.y[index]]).filter(([at]) => at > 1 && at < 7)
    }
    expect(points(0.5)).toEqual(points(0))
    expect(points(1)).toEqual(points(0))
  })

  it('keeps real sample positions on a dense ramp and flat columns', () => {
    const axis = Array.from({ length: 201 }, (_, index) => index / 20)
    const ramp = axis.map(at => 3 * at - 2)
    const line = outline(axis, ramp, [0, 10], 10)
    for (let index = 0; index < line.x.length; index++) {
      expect(axis).toContain(line.x[index])
      expect(line.y[index]).toBe(3 * line.x[index] - 2)
    }
    const flat = outline(axis, axis.map(() => 4), [0, 10], 10)
    expect(flat.x).toContain(0.95)
    expect(flat.x).toContain(1)
  })

  it('reports only visible extrema and retains zero-width steps and record ends', () => {
    const line = outline([-1, 0, 1, 1, 2, 3], [100, 0, 0, 5, 5, -100], [0.5, 2.5], 2)
    expect([line.low, line.high]).toEqual([-47.5, 5])
    expect(line.x.filter(at => at === 1)).toHaveLength(2)
    expect(outline([0, 1], [2, 3], [-1, 2], 3)).toMatchObject({ x: [0, 1], y: [2, 3], low: 2, high: 3 })
    expect(outline([0, 1, 2], [100, 0, -100], [0.5, 1.5], 1)).toMatchObject({ low: -50, high: 50 })
  })

  it('keeps the visible peaks and troughs of both cut edge columns', () => {
    const axis = Array.from({ length: 1000 }, (_, index) => index)
    const wave = axis.map(() => 0)
    wave[10] = -100
    wave[20] = 100
    wave[60] = 5
    wave[70] = -3
    wave[320] = -2
    wave[330] = 7
    wave[380] = -50
    wave[390] = 50
    const line = outline(axis, wave, [55, 355], 3)
    const drawn = line.x.map((at, index) => [at, line.y[index]])
    expect(drawn).toEqual(expect.arrayContaining([[60, 5], [70, -3], [320, -2], [330, 7]]))
    expect([line.low, line.high]).toEqual([-3, 7])
  })

  it('enters and leaves a cut dense column at the true edge values', () => {
    const axis = Array.from({ length: 1000 }, (_, index) => index)
    const wave = axis.map(() => 0)
    wave[55] = 10
    wave[356] = 10
    const line = outline(axis, wave, [55.5, 355.5], 3)
    expect(valueAt(line.x, line.y, 55.5)).toBeCloseTo(5, 12)
    expect(valueAt(line.x, line.y, 355.5)).toBeCloseTo(5, 12)
  })

  it('keeps exact negative column edges and dense block extremes at their own samples', () => {
    const axis = Array.from({ length: 401 }, (_, index) => (index - 200) / 100)
    const wave = axis.map((_, index) => index === 85 ? -20 : index === 170 ? 30 : 1)
    const line = outline(axis, wave, [-1.5, 0.5], 2)
    for (let index = 0; index < line.x.length; index++) {
      const sample = axis.indexOf(line.x[index])
      expect(sample).toBeGreaterThanOrEqual(0)
      expect(line.y[index]).toBe(wave[sample])
    }
    expect(line.x).toContain(-1.15)
    expect(line.x).toContain(-0.3)
    expect([line.low, line.high]).toEqual([-20, 30])
  })
})

describe('triggerHits', () => {
  it('finds the halfway point of a load step from 0.1 to 1.1 A', () => {
    const x = [0, 500e-9, 550e-9, 2500e-9, 2550e-9, 4e-6]
    const load = [0.1, 0.1, 1.1, 1.1, 0.1, 0.1]
    expect(triggerHits(x, load, { level: 0.6, edge: 'rising', hysteresis: 0.05 })).toEqual([expect.closeTo(525e-9, 15)])
    expect(triggerHits(x, load, { level: 0.6, edge: 'falling', hysteresis: 0.05 })).toEqual([expect.closeTo(2525e-9, 15)])
    expect(triggerHits(x, load, { level: 1.2, edge: 'rising' })).toEqual([])
  })

  it('counts a noisy edge once', () => {
    const y = [0, 1.2, 0.9, 1.15, 0.85, 1.3, 0.4, 0.9, 1.5]
    const x = y.map((_, index) => index)
    expect(triggerHits(x, y, { level: 1, edge: 'rising', hysteresis: 0.3 })).toEqual([expect.closeTo(1 / 1.2, 12), expect.closeTo(7 + 0.1 / 0.6, 12)])
    expect(triggerHits(x, y, { level: 1, edge: 'rising' })).toHaveLength(4)
  })

  it('has no hit without a crossing or without samples', () => {
    expect(triggerHits([0, 1], [2, 3], { level: 1, edge: 'rising' })).toEqual([])
    expect(triggerHits([], [], { level: 1, edge: 'rising' })).toEqual([])
  })
})

describe('largestSteps', () => {
  const at = (count: number) => Array.from({ length: count }, (_, index) => index)
  it('finds the largest rise and fall, also over several samples', () => {
    expect(largestSteps(at(8), [0, 1, 3, 3, 4, 2, 2.5, -1], 7)).toEqual({ rise: { from: 0, to: 4, end: 4 }, fall: { from: 4, to: -1, end: 7 } })
    expect(largestSteps(at(8), [0, 1, 3, 3, 4, 2, 2.5, -1], 1)).toEqual({ rise: { from: 1, to: 3, end: 2 }, fall: { from: 2.5, to: -1, end: 7 } })
    expect(largestSteps(at(2), [7, 7], 1)).toEqual({ rise: { from: 7, to: 7, end: 0 }, fall: { from: 7, to: 7, end: 0 } })
  })

  it('compares neighbours that are further apart than the reach', () => {
    expect(largestSteps([0, 10, 20], [0, 5, 6], 1).rise).toEqual({ from: 0, to: 5, end: 1 })
  })

  it('agrees with a plain search on an uneven axis', () => {
    const x = uneven(0, 1, 400)
    const y = x.map((_, index) => Math.sin(index * 12.9898) * 43758.5453 % 1)
    const rises = y.flatMap((value, index) => y.slice(0, index).map((start, from) => x[index] - x[from] <= 0.02 || from === index - 1 ? value - start : 0))
    const { rise } = largestSteps(x, y, 0.02)
    expect(rise.to - rise.from).toBe(rises.reduce((most, value) => Math.max(most, value)))
  })
})

it('finds the range of a record of any length', () => {
  expect(valueRange([3, -1, 2])).toEqual([-1, 3])
  expect(valueRange(Float64Array.from({ length: 1000 }, (_, index) => index === 700 ? 9 : 0))).toEqual([0, 9])
})

it('reuses the whole-record range without rereading its trailing samples', () => {
  const samples = Array.from({ length: 65 }, (_, index) => index === 64 ? -4 : index === 1 ? 9 : NaN)
  let reads = 0
  const record = new Proxy(samples, {
    get(target, property, receiver) {
      if (property === '64') reads++
      return Reflect.get(target, property, receiver)
    },
  })
  expect(valueRange(record)).toEqual([-4, 9])
  expect(valueRange(record)).toEqual([-4, 9])
  expect(reads).toBe(1)
})

describe('measure', () => {
  it('agrees with the formulas of a sine of 2 V around 0.5 V', () => {
    const frequency = 10_000
    const x = uneven(0, 6 / frequency, 6000)
    const result = measure(x, x.map(at => 0.5 + 2 * Math.sin(2 * Math.PI * frequency * at)), [0, 6 / frequency])!
    expect(share(result.peakToPeak, 4)).toBeLessThan(1e-4)
    expect(result.mean).toBeCloseTo(0.5, 4)
    expect(share(result.rms, Math.sqrt(0.25 + 2))).toBeLessThan(1e-4)
    expect(share(result.frequency!, frequency)).toBeLessThan(1e-5)
    expect(share(result.riseTime!, 2 * Math.asin(0.8) / (2 * Math.PI * frequency))).toBeLessThan(0.005)
    expect(result.overshoot!).toBeLessThan(0.001)
  })

  it('agrees with a 30 percent square of 0 to 3.3 V', () => {
    const { x, y } = square({ periods: 5, period: 1e-6, duty: 0.3, low: 0, high: 3.3, edge: 4e-9 })
    const result = measure(x, y, [0, 5e-6])!
    expect(result.mean).toBeCloseTo(0.3 * 3.3, 12)
    // The two edges together hold 2/3 of an edge at full height squared, the flat part 0.3 less one edge.
    expect(result.rms).toBeCloseTo(3.3 * Math.sqrt(0.3 - 0.004 + 0.008 / 3), 12)
    expect([result.low, result.high, result.peakToPeak]).toEqual([0, 3.3, 3.3])
    expect(share(result.frequency!, 1e6)).toBeLessThan(1e-9)
    expect(share(result.riseTime!, 3.2e-9)).toBeLessThan(1e-6)
    expect(result.overshoot).toBe(0)
  })

  it('agrees with an RC step: rise time ln 9 RC, no period, no overshoot', () => {
    const rc = 1e-5
    const x = [-2 * rc, -rc, ...Array.from({ length: 401 }, (_, index) => 10 * rc * (index / 400) ** 2)]
    const y = x.map(at => at <= 0 ? 0 : 3.3 * (1 - Math.exp(-at / rc)))
    const result = measure(x, y, [x[0], 10 * rc])!
    expect(share(result.riseTime!, Math.log(9) * rc)).toBeLessThan(0.005)
    expect(result.fallTime).toBeNull()
    expect(result.frequency).toBeNull()
    expect(result.overshoot!).toBeLessThan(0.002)
    const falling = measure(x, y.map(value => -value), [x[0], 10 * rc])!
    expect(falling.riseTime).toBeNull()
    expect(share(falling.fallTime!, Math.log(9) * rc)).toBeLessThan(0.005)
  })

  it('agrees with the overshoot of a second order step with damping 0.5', () => {
    const damping = 0.5
    const turn = 2 * Math.PI * 1e6
    const damped = turn * Math.sqrt(1 - damping ** 2)
    const x = [-1e-6, 0, ...Array.from({ length: 600 }, (_, index) => 6e-6 * ((index + 1) / 600) ** 1.6)]
    const y = x.map(at => at <= 0 ? 0 : 1 - Math.exp(-damping * turn * at) * (Math.cos(damped * at) + damping / Math.sqrt(1 - damping ** 2) * Math.sin(damped * at)))
    expect(measure(x, y, [-1e-6, 6e-6])!.overshoot!).toBeCloseTo(Math.exp(-Math.PI * damping / Math.sqrt(1 - damping ** 2)), 2)
  })

  it('takes one pulse with a slow tail for one edge, not for a period', () => {
    const release = measure([0, 1, 1.01, 1.2, 1.21, 5], [4.903, 4.903, 5.05, 5.104, 4.94, 4.987], [0, 5])!
    expect(release.frequency).toBeNull()
  })

  it('measures only the visible part and cuts it between samples', () => {
    const result = measure([0, 10], [0, 10], [2, 4])!
    expect(result).toMatchObject({ low: 2, high: 4, mean: 3 })
    expect(result.rms).toBeCloseTo(Math.sqrt(28 / 3), 12)
  })

  it('sees no edge and no period in rounding noise', () => {
    const x = Array.from({ length: 100 }, (_, index) => index)
    const result = measure(x, x.map(index => 5 + (index % 2) * 1e-9), [0, 99])!
    expect(result).toMatchObject({ frequency: null, riseTime: null, overshoot: null })
    expect(measure([1, 2], [1, 2], [3, 4])).toBeNull()
    expect(measure([1], [-2], [1, 1])).toMatchObject({ mean: -2, rms: 2, peakToPeak: 0 })
  })
})

describe('limitBandwidth', () => {
  it('follows the exact answer to a ramp on very uneven steps', () => {
    const tau = 1 / (2 * Math.PI * 1000)
    const x = [0, 1e-9, 0.2 * tau, 1.5 * tau, 7 * tau]
    limitBandwidth(x, x, 1000).forEach((value, index) => expect(value).toBeCloseTo(x[index] - tau * (1 - Math.exp(-x[index] / tau)), 14))
  })

  it('takes 3 dB from a sine at the limit', () => {
    const x = uneven(0, 20, 8000)
    const limited = limitBandwidth(x, x.map(at => Math.sin(2 * Math.PI * at)), 1)
    expect(measure(x, limited, [10, 20])!.rms).toBeCloseTo(0.5, 3)
  })
})

describe('spectrum', () => {
  const amplitude = 1.65
  const { x, y } = square({ periods: 40, period: 1e-7, duty: 0.5, low: 0, high: 2 * amplitude, edge: 0.2e-9 })
  const fine = { x: uneven(0, 4e-6, 20_000), y: [] as number[] }
  fine.y = fine.x.map(at => valueAt(x, y, at)!)

  it('shows a 10 MHz square as lines at 10, 30 and 50 MHz of 4 A / (pi n)', () => {
    const result = spectrum(fine.x, fine.y, [0, 4e-6])!
    expect(result.spacing).toBeCloseTo(250e3, 3)
    const lines = strongestLines(result, 3)
    expect(lines).toHaveLength(3)
    lines.forEach((line, index) => {
      const n = 2 * index + 1
      expect(share(line.frequency, n * 1e7)).toBeLessThan(1e-3)
      expect(share(line.amplitude, 4 * amplitude / (Math.PI * n))).toBeLessThan(0.01)
    })
  })

  it('finds the height of a tone that lies between two lines', () => {
    const window: ScopeWindow = [0, 1]
    for (const frequency of [20, 20.25, 20.5, 20.75]) {
      const axis = uneven(0, 1, 5000)
      const [line] = strongestLines(spectrum(axis, axis.map(at => 4 + 1.8 * Math.sin(2 * Math.PI * frequency * at)), window)!, 1)
      expect(line.frequency).toBeCloseTo(frequency, 1)
      expect(share(line.amplitude, 1.8)).toBeLessThan(0.005)
    }
  })

  it('has nothing to show for a constant or for too few samples', () => {
    expect(strongestLines(spectrum([0, 1, 2, 3], [3, 3, 3, 3], [0, 3])!, 5)).toEqual([])
    expect(spectrum([0, 1], [0, 1], [0, 1])).toBeNull()
    expect(spectrum([], [], [0, 1])).toBeNull()
  })
})

it('steps through 1, 2, 5', () => {
  expect([1, 2, 5, 4e-7, 1.3, 0.03].map(stepAbove)).toEqual([2, 5, 10, 5e-7, 2, 0.05])
  expect([1, 2, 5, 4e-7, 1.3, 0.03].map(stepBelow)).toEqual([0.5, 1, 2, 2e-7, 1, 0.02])
})
