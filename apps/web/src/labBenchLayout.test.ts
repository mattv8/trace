import { describe, expect, it } from 'vitest'
import { benchLayout, isCompactBenchScope } from './labBenchLayout'

const traces = (count: number) => Array.from({ length: count }, (_, index) => ({ name: `p${index}`, unit: 'V', values: [index] }))
const report = (x: number[], count = 0, events: unknown[] = []) => ({ x, traces: traces(count), events })

describe('compact bench scope', () => {
  it('accepts empty and non-finite axes', () => {
    for (const x of [[], [NaN], [0, Infinity]]) expect(isCompactBenchScope(report(x))).toBe(true)
  })

  it('accepts at most eight valid operating-point traces', () => {
    for (const count of [0, 3, 8]) expect(isCompactBenchScope(report([0], count))).toBe(true)
    expect(isCompactBenchScope(report([0], 9))).toBe(false)
    const withInvalid = report([0], 9)
    withInvalid.traces[8].values = [NaN]
    expect(isCompactBenchScope(withInvalid)).toBe(true)
  })

  it('does not treat a waveform as compact', () => {
    expect(isCompactBenchScope(report([0, 1]))).toBe(false)
  })
})

describe('bench layout', () => {
  it('uses plain without places, even for events or an operating point', () => {
    expect(benchLayout({ report: report([0], 3, [{}]), showsPlaces: false })).toBe('plain')
    expect(benchLayout({ report: report([0, 1], 0, [{}]), showsPlaces: false })).toBe('plain')
  })

  it('pairs events with places for operating points and waveforms', () => {
    for (const x of [[0], [0, 1]]) {
      expect(benchLayout({ report: report(x, 0, [{}]), showsPlaces: true })).toBe('paired')
    }
  })

  it('uses compact for small operating points and empty or invalid axes', () => {
    for (const value of [report([0], 8), report([]), report([NaN]), report([0, Infinity])]) {
      expect(benchLayout({ report: value, showsPlaces: true })).toBe('compact')
    }
  })

  it('uses a band for waveforms and larger operating points', () => {
    for (const value of [report([0, 1]), report([0], 9)]) {
      expect(benchLayout({ report: value, showsPlaces: true })).toBe('band')
    }
  })
})
