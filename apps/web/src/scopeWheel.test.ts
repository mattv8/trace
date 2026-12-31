import { describe, expect, it } from 'vitest'
import { wheelPan } from './scopeWheel'

describe('wheelPan', () => {
  const wheel = (deltaX: number, deltaY: number, shiftKey = false, deltaMode = 0) => ({ deltaX, deltaY, shiftKey, deltaMode })
  it('does not lock an empty first event', () => {
    expect(wheelPan(wheel(0, 0), null)).toEqual({ swipe: null, pixels: 0 })
    expect(wheelPan(wheel(0, 0), 'pan')).toEqual({ swipe: 'pan', pixels: 0 })
  })
  it('locks the first direction for the swipe, including equal directions', () => {
    expect(wheelPan(wheel(4, 4), null)).toEqual({ swipe: 'page', pixels: 4 })
    expect(wheelPan(wheel(4, 1), null)).toEqual({ swipe: 'pan', pixels: 4 })
    expect(wheelPan(wheel(1, 9), 'pan')).toEqual({ swipe: 'pan', pixels: 1 })
    expect(wheelPan(wheel(9, 1), 'page')).toEqual({ swipe: 'page', pixels: 9 })
  })
  it('uses shift and converts line and page distances', () => {
    expect(wheelPan(wheel(0, 2, true, 1), null)).toEqual({ swipe: 'pan', pixels: 32 })
    expect(wheelPan(wheel(1, 5, true, 2), null)).toEqual({ swipe: 'page', pixels: 800 })
  })
})
