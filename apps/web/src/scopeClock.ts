import { useLayoutEffect } from 'react'
import type { FieldClock } from './fieldClock'
import type { ScopeWindow } from './scopeMath'

/** The cursor in the unit of the axis, never outside the record. */
export function cursorAt(clock: FieldClock, [first, last]: ScopeWindow): number {
  return Math.min(last, Math.max(first, clock.get().value))
}

/** Runs after each render and each move of the clock. The clock moves up to 60 times a second, so this writes to elements and not through React. */
export function useClock(clock: FieldClock, show: () => void) {
  useLayoutEffect(() => {
    show()
    return clock.subscribe(show)
  })
}
