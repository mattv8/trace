import { afterEach, describe, expect, it, vi } from 'vitest'
import type { BoardView } from './boardView'
import { arrowPlaces, flowMarks, flowMotion, flowSpeed, framesInView } from './flowMarks'

const view: BoardView = { width: 1000, height: 400, scale: 20, x: 0, y: 0, mirrored: false }
const track = { net: 'V5', layer: 'F.Cu', from: [5, 10] as [number, number], to: [25, 10] as [number, number], widthMm: 1 }

function pen() {
  const moves: number[][] = [], offsets: number[] = []
  return {
    moves, offsets, fill: vi.fn(), beginPath() {}, lineTo() {}, setLineDash() {},
    moveTo(x: number, y: number) { moves.push([x, y]) },
    stroke() { offsets.push((this as unknown as { lineDashOffset: number }).lineDashOffset) },
  }
}
const request = (own: ReturnType<typeof pen>, ampere: number, isMoving = true) =>
  ({ pen: own as unknown as CanvasRenderingContext2D, view, ratio: 1, amperes: Float32Array.of(ampere), isMoving: () => isMoving })

describe('current flow', () => {
  it('allows slow motion only during playable reduced-motion results', () => {
    expect(flowMotion({ reduced: false, playing: false, analysis: 'op', sampleCount: 1 })).toBe('normal')
    expect(flowMotion({ reduced: true, playing: false, analysis: 'tran', sampleCount: 2 })).toBe('still')
    expect(flowMotion({ reduced: true, playing: true, analysis: 'op', sampleCount: 2 })).toBe('still')
    expect(flowMotion({ reduced: true, playing: true, analysis: 'dc', sampleCount: 1 })).toBe('still')
    expect(flowMotion({ reduced: true, playing: true, analysis: 'tran', sampleCount: 2 })).toBe(12)
    expect(flowMotion({ reduced: true, playing: true, analysis: 'dc', sampleCount: 2 })).toBe(12)
    expect(flowMotion({ reduced: true, playing: true, analysis: 'ac', sampleCount: 1 })).toBe(6)
  })
  it('keeps reduced dashes anchored and reverses their motion even on a mirrored board', () => {
    const own = pen(), marks = flowMarks([track])
    const mirrored = { ...view, x: 600, mirrored: true }
    marks.drawDashes({ ...request(own, 1), view: mirrored, seconds: 0.1, speed: 6 })
    marks.drawDashes({ ...request(own, -1), view: mirrored, seconds: 0.1, speed: 6 })
    expect(own.moves[0]).toEqual(own.moves[1])
    expect(own.offsets[0]).toBeCloseTo(-0.6)
    expect(own.offsets[1]).toBeCloseTo(0)
  })
  it('starts at the end where current enters', () => {
    const own = pen(), marks = flowMarks([track])
    marks.drawDashes({ ...request(own, 1), seconds: 0.1 })
    marks.drawDashes({ ...request(own, -1), seconds: 0.1 })
    expect(own.moves).toEqual([[100, 200], [500, 200]])
  })
  it('moves dashes on with time', () => {
    const own = pen(), marks = flowMarks([track])
    for (let i = 0; i < 2; i++) marks.drawDashes({ ...request(own, 1), seconds: 0.1 })
    expect(own.offsets[0]).toBeCloseTo(-flowSpeed(1) / 10)
    expect(own.offsets[1]).toBeCloseTo(-flowSpeed(1) / 5)
  })
  it('draws nothing where next to no current runs, or outside the canvas', () => {
    const own = pen()
    flowMarks([track]).drawDashes({ ...request(own, 1, false), seconds: 0.1 })
    flowMarks([{ ...track, from: [60, 10], to: [70, 10] }]).drawDashes({ ...request(own, 1), seconds: 0.1 })
    expect(own.moves).toEqual([])
  })
  it('tells whether another frame is needed', () => {
    const marks = flowMarks([track]), away = flowMarks([{ ...track, from: [60, 10], to: [70, 10] }])
    expect(marks.drawDashes({ ...request(pen(), 1), seconds: 0.1 })).toBe(true)
    expect(marks.drawDashes({ ...request(pen(), 1, false), seconds: 0.1 })).toBe(false)
    expect(away.drawDashes({ ...request(pen(), 1), seconds: 0.1 })).toBe(false)
  })
  it('puts an arrowhead every 2 mm when motion is reduced', () => {
    const own = pen()
    flowMarks([track]).drawArrows(request(own, 1))
    expect(own.fill).toHaveBeenCalledTimes(10)
  })
  it('is faster for more current, by its logarithm', () => {
    const steps = [0.01, 0.1, 1, 10].map(flowSpeed)
    expect(steps).toEqual([...steps].sort((a, b) => a - b))
    expect(steps[3]).toBeLessThan(5 * steps[0])
  })
  it('keeps one arrowhead in the middle of a short track', () => {
    expect(arrowPlaces(10, 40)).toEqual([0.5])
  })
})

describe('frames in view', () => {
  afterEach(() => vi.unstubAllGlobals())

  function screen(isMoving: boolean) {
    const waiting = new Map<number, (now: number) => void>()
    let last = 0
    let look = (_: boolean) => {}
    const disconnect = vi.fn()
    vi.stubGlobal('requestAnimationFrame', (run: (now: number) => void) => { waiting.set(++last, run); return last })
    vi.stubGlobal('cancelAnimationFrame', (frame: number) => waiting.delete(frame))
    vi.stubGlobal('IntersectionObserver', class {
      constructor(tell: (entries: { isIntersecting: boolean }[]) => void) { look = isIntersecting => tell([{ isIntersecting }]) }
      observe() {}
      disconnect = disconnect
    })
    const state = { isMoving, drawn: 0 }
    const frames = framesInView({} as Element, () => { state.drawn++; return state.isMoving })
    const pass = (count: number) => {
      const before = state.drawn
      for (let i = 0; i < count; i++) for (const [frame, run] of [...waiting]) { waiting.delete(frame); run(i) }
      return state.drawn - before
    }
    return { state, frames, pass, waiting, disconnect, look: (isSeen: boolean) => look(isSeen) }
  }

  it('draws every frame while something moves', () => {
    const { frames, pass } = screen(true)
    frames.wake()
    frames.wake()
    expect(pass(10)).toBe(10)
  })
  it('rests while nothing moves, until it is woken', () => {
    const { state, frames, pass } = screen(false)
    frames.wake()
    expect(pass(10)).toBe(1)
    state.isMoving = true
    expect(pass(10)).toBe(0)
    frames.wake()
    expect(pass(10)).toBe(10)
  })
  it('rests out of view, whoever wakes it, and goes on by itself when it is back', () => {
    const { frames, pass, look } = screen(true)
    frames.wake()
    look(false)
    frames.wake()
    expect(frames.isInView).toBe(false)
    expect(pass(10)).toBe(0)
    look(true)
    expect(pass(10)).toBe(10)
  })
  it('does not draw again only because it is in view from the start', () => {
    const { pass, look } = screen(false)
    look(true)
    expect(pass(10)).toBe(0)
  })
  it('leaves nothing behind', () => {
    const { frames, waiting, disconnect } = screen(true)
    frames.wake()
    frames.stop()
    expect(waiting.size).toBe(0)
    expect(disconnect).toHaveBeenCalledOnce()
  })
})
