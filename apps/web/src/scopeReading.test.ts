import { describe, expect, it } from 'vitest'
import { AUTOMATIC, type ScopeSignal } from './labChannels'
import { laneFrames } from './laneFrames'
import { scopeUnits, type ScopeUnits } from './labScope'
import { createReadingStore, readingSide, readingTime, readSignal, signalText } from './scopeReading'

const units = scopeUnits('ms', false)
const signal = (values: number[]): ScopeSignal => ({ id: 'v', name: 'v', unit: 'V', number: null, color: 'red', settings: AUTOMATIC, x: values.map((_, i) => i / 10), values })
const reading = (values: number[], at = 0.2, range: [number, number] = [0, 10]) => {
  const s = signal(values)
  const frame = laneFrames({ lanes: [{ key: 'V', unit: 'V', signals: [s], settings: AUTOMATIC }], limits: [], window: [0, 1], columns: 1, units })[0]
  return readSignal(s, { ...frame, range }, at, { window: [0, 1], columns: 1, units })
}

describe('scope readings', () => {
  it('uses a range only for more than four samples over two pixels', () => {
    expect(reading([0, 1, 0, 1])?.isRange).toBe(false)
    expect(reading([0, 1, 0, 1, 0])?.isRange).toBe(true)
    expect(reading([0, 1, 0, 1, 0], 0.2, [0, 49])?.isRange).toBe(false)
    expect(reading([2, 2, 2, 2, 2])?.isRange).toBe(false)
    expect(reading([0, 1, 0, 1, 0], 2)).toBeNull()
  })
  it('uses state labels and retains side while it fits', () => {
    expect(signalText({ name: 'v', unit: 'V' }, 1, units, { v: { stateLabels: { 1: 'high' } } })).toBe('1 (High)')
    expect(readingSide('right', { x: 30, card: 20, left: 0, right: 100, reach: 10 })).toBe('right')
    expect(readingSide('right', { x: 90, card: 20, left: 0, right: 100, reach: 10 })).toBe('left')
    expect(readingSide('left', { x: 7, card: 30, left: 0, right: 10, reach: 2 })).toBe('left')
    expect(readingTime(0.2, true, { window: [0, 1], columns: 1, units })).toBe('0 to 1 ms')
  })
  it('notifies only for changed readings', () => {
    const store = createReadingStore()
    let calls = 0
    store.subscribe(() => calls++)
    store.set({ of: 'pointer', at: 1 })
    store.set({ of: 'pointer', at: 1 })
    store.set(null)
    expect(calls).toBe(2)
  })
  it('reads converter-like columns on millisecond and second axes', () => {
    const result = reading([-0.61, 11.9, 0, 11.9, 0])
    expect(result?.low).toBe(-0.61)
    expect(result?.high).toBe(11.9)
    expect(result?.text).toBe('-0.6 to 11.9 V')
    const seconds = scopeUnits('s', true)
    const view = { window: [0, 0.001] as [number, number], columns: 10, units: seconds }
    expect(readingTime(0.00025, true, view)).toBe('200 to 300 µs')
    expect(readingTime(0.00095, true, { ...view, columns: 1 })).toBe('0 s to 1 ms')
  })
  it('names the unit once, with digits of the range width, in SI and plain units', () => {
    const range = (unit: string, [low, high]: [number, number], shown: ScopeUnits) => {
      const values = [low, high, low, high, low]
      const s = { ...signal(values), unit }
      const frame = laneFrames({ lanes: [{ key: unit, unit, signals: [s], settings: AUTOMATIC }], limits: [], window: [0, 1], columns: 1, units: shown })[0]
      return readSignal(s, { ...frame, range: [low, high] }, 0.2, { window: [0, 1], columns: 1, units: shown })?.text
    }
    const cases: [string, [number, number], string, string][] = [
      ['A', [1.8558, 1.9459], '1.856 to 1.946\u00a0A', '1.856 to 1.946 A'],
      ['V', [-0.53, 11.88], '-0.5 to 11.9\u00a0V', '-0.5 to 11.9 V'],
      ['A', [0.02, 2.2], '0 to 2.2\u00a0A', '0 to 2.2 A'],
      ['A', [1.793, 2.203], '1.79 to 2.2\u00a0A', '1.79 to 2.2 A'],
      ['V', [3.2411, 3.2498], '3.2411 to 3.2498\u00a0V', '3.2411 to 3.2498 V'],
      ['A', [0.02, 0.09], '20 to 90\u00a0mA', '0.02 to 0.09 A'],
      ['V', [1, 1 + 1e-9], '1 to 1.000000001\u00a0V', '1 to 1.000000001 V'],
    ]
    for (const [unit, ends, si, plain] of cases) {
      expect(range(unit, ends, scopeUnits('s', true))).toBe(si)
      expect(range(unit, ends, scopeUnits('ms', false))).toBe(plain)
    }
  })
  it('uses logarithmic frequency columns and suppresses rounding noise', () => {
    const frequency = scopeUnits('Hz', true)
    const view = { window: [1, 1000] as [number, number], columns: 3, units: frequency }
    expect(readingTime(20, true, view)).toBe('10 to 100 Hz')
    expect(reading([0, 1e-12, 1, 0, 0], 0.1)?.low).toBe(0)
  })
  it('displays state words at both ends of a dense range', () => {
    const s = signal([0, 1, 0, 1, 0])
    const frame = laneFrames({ lanes: [{ key: 'V', unit: 'V', signals: [s], settings: AUTOMATIC }], limits: [], window: [0, 1], columns: 1, units })[0]
    const view = { window: [0, 1] as [number, number], columns: 1, units, traceMeta: { v: { stateLabels: { 0: 'low', 1: 'high' } } } }
    expect(readSignal(s, frame, 0.2, view)?.text).toBe('0 (Low) to 1 (High)')
  })
})
