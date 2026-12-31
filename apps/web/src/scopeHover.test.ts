import { expect, it } from 'vitest'
import { dragReadingFor, readingFor, sampleInWindow } from './scopeHover'

it('moves the clock only when A follows the pointer and is unpinned', () => {
  expect(readingFor({ followsMouse: true, isPinned: false, at: 4 })).toEqual({ setClock: true, reading: { of: 'A' } })
  expect(readingFor({ followsMouse: false, isPinned: false, at: 4 })).toEqual({ setClock: false, reading: { of: 'pointer', at: 4 } })
  expect(readingFor({ followsMouse: false, isPinned: true, at: 4 })).toEqual({ setClock: false, reading: { of: 'pointer', at: 4 } })
  expect(readingFor({ followsMouse: true, isPinned: true, at: 4 })).toEqual({ setClock: false, reading: { of: 'pointer', at: 4 } })
})

it.each([
  [false, false, false, true, { of: 'A' }],
  [false, true, false, true, { of: 'A' }],
  [true, false, false, true, { of: 'A' }],
  [true, true, false, false, { of: 'pointer', at: 4 }],
  [false, false, true, true, { of: 'A', isTouch: true }],
  [false, true, true, true, { of: 'A', isTouch: true }],
  [true, false, true, true, { of: 'A', isTouch: true }],
  [true, true, true, true, { of: 'A', isTouch: true }],
])('chooses a drag reading (follows=%s pinned=%s touch=%s)', (followsMouse, isPinned, isTouch, setClock, reading) => {
  expect(dragReadingFor({ followsMouse, isPinned, isTouch, at: 4 })).toEqual({ setClock, reading })
})

it('chooses the nearest sample inside the window, including both edges', () => {
  const x = [0, 2, 5, 8, 10]
  expect(sampleInWindow(x, [1.9, 8.1], 4)).toBe(5)
  expect(sampleInWindow(x, [0.9, 9.1], 0.9)).toBe(2)
  expect(sampleInWindow(x, [0.9, 9.1], 9.1)).toBe(8)
  expect(sampleInWindow(x, [2, 8], 2)).toBe(2)
  expect(sampleInWindow(x, [2, 8], 8)).toBe(8)
  expect(sampleInWindow(x, [0, 10], 9.7)).toBe(10)
  expect(sampleInWindow([5], [0, 10], 3)).toBe(5)
})

it('uses the clamped time when the window has no samples', () => {
  expect(sampleInWindow([0, 10], [3, 7], 5)).toBe(5)
  expect(sampleInWindow([0, 10], [3, 7], 1)).toBe(3)
  expect(sampleInWindow([0, 10], [3, 7], 9)).toBe(7)
  expect(sampleInWindow([], [3, 7], 4)).toBe(4)
})

it('searches large records logarithmically', () => {
  let reads = 0
  const x = new Proxy(Array.from({ length: 100_000 }, (_, index) => index), {
    get(target, key, receiver) {
      if (typeof key === 'string' && /^\d+$/.test(key)) reads++
      return Reflect.get(target, key, receiver)
    },
  })
  expect(sampleInWindow(x, [10_000.5, 90_000.5], 50_000.4)).toBe(50_000)
  expect(reads).toBeLessThan(100)
})
