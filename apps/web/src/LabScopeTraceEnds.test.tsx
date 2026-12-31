import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { ScopeTraceEnds, traceEnds } from './LabScopeTraceEnds'
import { AUTOMATIC, type ScopeSignal } from './labChannels'
import { scopeUnits } from './labScope'
import type { LaneFrame } from './laneFrames'
import { createReadingStore } from './scopeReading'

const units = scopeUnits('s', false)
const signal = (id: string, number: ScopeSignal['number'], x = [0, 1], values = [0, 1]): ScopeSignal =>
  ({ id, name: id, number, unit: 'V', color: 'var(--scope-5)', settings: AUTOMATIC, x, values })
const frame = (signals: ScopeSignal[], limits: number[] = []): LaneFrame =>
  ({ lane: { key: 'V', unit: 'V', signals, settings: AUTOMATIC }, isManual: false, range: [0, 1], labels: [0, 1], limits, lines: [] })
const window: [number, number] = [0, 1]

describe('scope trace ends', () => {
  it('draws only unnumbered signals with a value and hides while held', () => {
    const frames = [frame([signal('channel', 1), signal('other', null), signal('missing', null, [2, 3])])]
    const props = { frames, window, width: 400, units, store: createReadingStore() }
    const html = renderToStaticMarkup(<svg><ScopeTraceEnds {...props} isHeld={false} /></svg>)
    expect(html).toContain('data-lab-trace-end="other"')
    expect(html).not.toContain('data-lab-trace-end="channel"')
    expect(html).not.toContain('data-lab-trace-end="missing"')
    expect(html).toContain('aria-hidden="true"')
    expect(renderToStaticMarkup(<svg><ScopeTraceEnds {...props} isHeld /></svg>)).not.toContain('data-lab-trace-end=')
  })
  it('reads the plain value at the right end and clears the limit strip', () => {
    const plain = traceEnds(frame([signal('plain', null)]), 0, window, 400, units)
    const limited = traceEnds(frame([signal('plain', null)], [0.5]), 0, window, 400, units)
    expect(plain[0].x).toBe(382)
    expect(limited[0].x).toBe(292)
    expect(plain[0].y).toBeCloseTo(12 + 98 * (1 - (382 - 62) / 328))
  })
  it('places a single-sample trace at the middle of the plot', () => {
    const marks = traceEnds(frame([signal('single', null, [2], [0.5])]), 0, [2, 2], 400, units)
    expect(marks).toHaveLength(1)
    expect(marks[0].x).toBe(226)
    expect(marks[0].y).toBe(61)
  })
  it('places a dense range at its midpoint and separates equal heights to the left', () => {
    const x = Array.from({ length: 1001 }, (_, i) => i / 1000)
    const values = x.map((_, i) => i % 2)
    const marks = traceEnds(frame([signal('first', null, x, values), signal('second', null, x, values)]), 0, window, 200, units)
    expect(marks.map(mark => mark.y)).toEqual([61, 61])
    expect(marks[1].x).toBeLessThan(marks[0].x)
  })
  it('never steps right into the limit labels on a narrow plot', () => {
    const marks = traceEnds(frame(Array.from({ length: 9 }, (_, i) => signal(`${i}`, null)), [0.5]), 0, window, 180, units)
    expect(marks).toHaveLength(9)
    expect(marks[0].x).toBe(72)
    expect(marks.every(mark => mark.x === 72)).toBe(true)
    expect(marks.every(mark => mark.x <= marks[0].x)).toBe(true)
  })
})
