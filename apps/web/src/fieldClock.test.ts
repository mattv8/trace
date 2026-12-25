import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createFieldClock } from './fieldClock'

let now = 0
let pending: (() => void) | null = null
const frames = {
  now: () => now,
  request: (callback: () => void) => { pending = callback; return 1 },
  cancel: () => { pending = null },
}
function frameAt(milliseconds: number) {
  now = milliseconds
  const callback = pending
  pending = null
  callback?.()
}

const page = Object.assign(new EventTarget(), { hidden: false })
const uneven = Float64Array.of(0, 1e-9, 2e-9, 5e-7, 4e-6)

function playable(axis = uneven, turnsPhase = false) {
  const clock = createFieldClock(frames)
  clock.reset(axis[0])
  clock.follow(axis, turnsPhase)
  return clock
}

beforeEach(() => { now = 0; pending = null; page.hidden = false; vi.stubGlobal('document', page) })
afterEach(() => { vi.unstubAllGlobals() })

it('stops when its axis goes, and never shows a time that is no number', () => {
  const clock = playable()
  clock.play()
  frameAt(500)
  const { value } = clock.get()
  clock.follow(new Float64Array(), false)
  frameAt(600)
  expect(clock.get()).toEqual({ value, phaseDeg: 0, playing: false })
})

describe('Play', () => {
  it('moves evenly through the samples of an uneven axis and loops after 4 s', () => {
    const clock = playable()
    clock.play()
    frameAt(500)
    expect(clock.get().value).toBeCloseTo(0.5e-9, 15)
    frameAt(2000)
    expect(clock.get().value).toBe(uneven[2])
    frameAt(3000)
    expect(clock.get().value).toBe(uneven[3])
    frameAt(5000)
    expect(clock.get().value).toBe(uneven[1])
    expect(clock.get().playing).toBe(true)
  })

  it('covers only the window, also when the cursor is outside it', () => {
    const clock = playable(Float64Array.of(0, 1, 2, 3, 4, 5, 6, 7, 8))
    clock.limit([2, 6])
    clock.play()
    const values = [0, 1000, 2000, 3000, 3999, 4000].map(time => { frameAt(time); return clock.get().value })
    expect(values.slice(0, 4)).toEqual([2, 3, 4, 5])
    expect(values[4]).toBeCloseTo(5.999, 6)
    expect(values[5]).toBeCloseTo(2, 6)
  })

  it('follows a dc sweep that falls, also inside a window', () => {
    const clock = playable(Float64Array.of(5, 4, 2, 1, 0))
    clock.play()
    frameAt(2000)
    expect(clock.get().value).toBe(2)
    clock.limit([1, 4])
    clock.set(4)
    clock.play()
    frameAt(4000)
    expect(clock.get().value).toBe(2)
  })

  it('goes on from the cursor and follows a finer axis that arrives while it plays', () => {
    const clock = playable(Float64Array.of(0, 8))
    clock.set(4)
    clock.play()
    frameAt(1000)
    expect(clock.get().value).toBe(6)
    clock.follow(Float64Array.of(0, 5, 6, 7, 8), false)
    frameAt(2000)
    expect(clock.get().value).toBe(7)
  })

  it('turns the phase once in 4 s for ac and leaves the frequency', () => {
    const clock = playable(Float64Array.of(1e4, 1e6, 1e8), true)
    clock.set(1e6)
    clock.play()
    frameAt(1000)
    expect(clock.get()).toEqual({ value: 1e6, phaseDeg: 90, playing: true })
    frameAt(5000)
    expect(clock.get().phaseDeg).toBe(90)
  })

  it('has nothing to play on a single point', () => {
    const clock = playable(Float64Array.of(3))
    clock.play()
    expect(clock.get()).toEqual({ value: 3, phaseDeg: 0, playing: false })
  })
})

describe('stopping', () => {
  it.each([
    ['pause', (clock: ReturnType<typeof playable>) => clock.pause()],
    ['set', (clock: ReturnType<typeof playable>) => clock.set(1e-9)],
    ['setPhase', (clock: ReturnType<typeof playable>) => clock.setPhase(400)],
    ['a new result', (clock: ReturnType<typeof playable>) => clock.reset(0)],
    ['a hidden page', () => { page.hidden = true; page.dispatchEvent(new Event('visibilitychange')) }],
  ])('%s stops it and no further frame is asked for', (_, stop) => {
    const clock = playable()
    clock.play()
    frameAt(1000)
    stop(clock)
    expect(clock.get().playing).toBe(false)
    expect(pending).toBeNull()
  })
})

describe('the first moment', () => {
  it('does not move a clock whose chart the person has zoomed', () => {
    const clock = playable()
    clock.limit([0, 2e-9])
    clock.suggest(5e-7)
    expect(clock.get().value).toBe(0)
    clock.limit(null)
    clock.suggest(5e-7)
    expect(clock.get().value).toBe(5e-7)
  })
  it('applies until the person moves the clock, and again for the next result', () => {
    const clock = playable()
    clock.suggest(1e-9)
    clock.suggest(5e-7)
    expect(clock.get().value).toBe(5e-7)
    clock.set(2e-9)
    clock.suggest(1e-9)
    expect(clock.get().value).toBe(2e-9)
    clock.reset(0)
    clock.suggest(1e-9)
    expect(clock.get().value).toBe(1e-9)
  })
})

it('tells its listeners only about changes, with a state that stays the same object in between', () => {
  const clock = playable()
  const listener = vi.fn()
  const leave = clock.subscribe(listener)
  const before = clock.get()
  clock.set(0)
  expect(listener).not.toHaveBeenCalled()
  expect(clock.get()).toBe(before)
  clock.set(1e-9)
  expect(listener).toHaveBeenCalledTimes(1)
  leave()
  clock.set(2e-9)
  expect(listener).toHaveBeenCalledTimes(1)
})
