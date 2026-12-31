import { describe, expect, it } from 'vitest'
import { AUTOMATIC, type Lane, type ScopeSignal } from './labChannels'
import { laneFrames, holdFrames, blendFrames } from './laneFrames'
import { scopeUnits } from './labScope'

const units = scopeUnits('s', false)
const signal = (id: string, values: number[]): ScopeSignal => ({ id, name: id, unit: 'V', number: null, color: 'red', settings: AUTOMATIC, x: [0, 1, 2, 3], values })
const lane = (signals: ScopeSignal[], settings = AUTOMATIC): Lane => ({ key: 'V', unit: 'V', signals, settings })
const frames = (lanes: Lane[], window: [number, number] = [0, 1], limits: { trace: string; value: number }[] = []) => laneFrames({ lanes, window, limits, columns: 100, units })

describe('lane frames', () => {
  it('matches automatic, limited, manual and mixed lane ranges', () => {
    const a = signal('a', [0, 2, 8, 10])
    const b = signal('b', [-1, 1, 3, 4])
    const automatic = frames([lane([a])])[0].range
    expect(automatic[0]).toBeCloseTo(-0.16)
    expect(automatic[1]).toBeCloseTo(2.16)
    const limited = frames([lane([a])], [0, 1], [{ trace: 'a', value: 4 }, { trace: 'a', value: 50 }])[0].range
    expect(limited[0]).toBeCloseTo(-0.32)
    expect(limited[1]).toBeCloseTo(4.32)
    expect(frames([lane([a], { ...AUTOMATIC, perDivision: 1 })])[0].range).toEqual([-1, 3])
    const mixed = frames([lane([a, b])])[0]
    expect(mixed.range[0]).toBeCloseTo(-1.24)
    expect(mixed.range[1]).toBeCloseTo(2.24)
  })

  it('holds, grows once, and blends while keeping manual and new lanes', () => {
    const a = signal('a', [0, 2, 8, 10])
    const first = frames([lane([a])])[0]
    const next = frames([lane([a])], [2, 3])[0]
    const grown = holdFrames([next], [first])[0]
    expect(grown.labels).toEqual([0, 10])
    expect(holdFrames([first], [grown])[0].range).toEqual(grown.range)
    expect(blendFrames([first], [next], 0)[0].range).toEqual(first.range)
    expect(blendFrames([first], [next], 0.5)[0].range[0]).toBeCloseTo((first.range[0] + next.range[0]) / 2)
    expect(blendFrames([first], [next], 1)).toEqual([next])
    const manual = frames([lane([a], { ...AUTOMATIC, perDivision: 1 })])[0]
    expect(holdFrames([manual], [first])).toEqual([manual])
    expect(holdFrames([next], [])).toEqual([next])
  })

  it('places a travelling square wave behind a ripple and handles empty lanes', () => {
    const square = signal('square', [0, 10, 0, 10])
    const ripple = signal('ripple', [0, 1, 0, 1])
    expect(frames([lane([ripple, square])], [0, 3])[0].lines.map(line => line.signal.id)).toEqual(['square', 'ripple'])
    expect(frames([lane([])])[0].range).toEqual([0, 1])
  })

  it('keeps held order, adds new signals in front and falls back outside a record', () => {
    const a = signal('a', [0, 2, 0, 2])
    const b = signal('b', [0, 1, 0, 1])
    const c = signal('c', [0, 10, 0, 10])
    const held = frames([lane([a, b])], [0, 3])
    const next = frames([lane([b, c, a])], [0, 3])
    expect(holdFrames(next, held)[0].lines.map(line => line.signal.id)).toEqual(['a', 'b', 'c'])
    expect(frames([lane([a])], [4, 5])[0].labels).toEqual([0, 2])
  })
})
