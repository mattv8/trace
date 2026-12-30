import { describe, expect, it } from 'vitest'
import type { FirmwareMark } from './firmwareLive'
import type { PinEvent } from './labPins'
import { digitalPath, drawEvents, drawMarks, eventsAtMarks, laneX, voltagePath56 } from './pinDrawing'

const at = (at_ns: number, level: PinEvent['level']): PinEvent => ({ at_ns, kind: 'gpio', gpio: 5, level })
const mark = (at_ns: number, ...state: PinEvent[]): FirmwareMark => ({ seq: 0, at_ns, state })

describe('lanes from events', () => {
  it('draws every change that is wide enough, in a style for each kind of level', () => {
    const { lines, busy } = drawEvents([at(0, 1), at(10, 'Z'), at(30, 'X'), at(60, 0)], 100, 3)
    expect(busy).toEqual([])
    expect(lines.map(line => [line.style, digitalPath(line, { fromNs: 0, toNs: 100 })])).toEqual([
      ['solid', 'M 0 4 H 100 V 16'], ['undriven', 'M 100 16 H 300 V 16'], ['unknown', 'M 300 16 H 600 V 28'], ['solid', 'M 600 28 H 1000 V 28'],
    ])
  })

  it('draws a band where three or more changes are too close, with the known levels beside it', () => {
    const { lines, busy } = drawEvents([at(0, 0), at(20, 1), at(21, 0), at(22, 1), at(23, 0), at(24, 1), at(60, 0)], 100, 3)
    expect(busy).toEqual([{ fromNs: 20, toNs: 24 }])
    expect(lines.map(line => line.events.map(event => [event.at_ns, event.level]))).toEqual([[[0, 0], [20, 0]], [[24, 1], [60, 0], [100, 0]]])
  })

  it('keeps two close changes, and many at one instant, as lines', () => {
    expect(drawEvents([at(0, 0), at(20, 1), at(21, 0)], 100, 3).busy).toEqual([])
    expect(drawEvents([at(0, 0), at(0, 1), at(0, 0), at(0, 1)], 100, 3).busy).toEqual([])
  })

  it('draws a voltage in steps', () => {
    const { lines } = drawEvents([{ at_ns: 0, kind: 'analog', pin: 34, mv: 0 }, { at_ns: 50, kind: 'analog', pin: 34, mv: 3300 }], 80, 3)
    expect(voltagePath56(lines[0], { fromNs: 0, toNs: 100 })).toBe('M 0 50 H 500 V 6 H 800')
  })

  it('draws a part of the time from its own start', () => {
    const { lines } = drawEvents([at(90, 1), at(150, 0)], 200, 3)
    expect(digitalPath(lines[0], { fromNs: 100, toNs: 200 })).toBe('M 0 4 H 500 V 28 H 1000 V 28')
    expect(laneX(150, { fromNs: 100, toNs: 200 })).toBe(500)
  })
})

describe('lanes from marks', () => {
  const draw = (marks: FirmwareMark[], narrowest = 3) => drawMarks(marks, eventsAtMarks(marks).get('5-gpio') ?? [], narrowest)

  it('draws a line only where nothing changed between two marks', () => {
    const { lines, busy } = draw([mark(0), mark(100, at(40, 1)), mark(200, at(40, 1)), mark(300, at(280, 0)), mark(400, at(280, 0))])
    expect(busy).toEqual([{ fromNs: 0, toNs: 40 }, { fromNs: 200, toNs: 280 }])
    expect(lines.map(line => line.events.map(event => [event.at_ns, event.level]))).toEqual([[[40, 1], [200, 1]], [[280, 0], [400, 0]]])
  })

  it('takes the same level at another time for a change', () => {
    expect(draw([mark(0, at(0, 1)), mark(100, at(90, 1))]).busy).toEqual([{ fromNs: 0, toNs: 90 }])
  })

  it('joins bands with nothing visible between them', () => {
    const { lines, busy } = draw([mark(0, at(0, 0)), mark(100, at(99, 1)), mark(200, at(199, 0)), mark(300, at(299, 1))])
    expect(busy).toEqual([{ fromNs: 0, toNs: 299 }])
    expect(lines).toHaveLength(1)
  })

  it('draws nothing for a lane that no mark knows', () => {
    expect(draw([mark(0), mark(100)])).toEqual({ lines: [], busy: [] })
  })
})
