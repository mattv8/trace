import type { Reading } from './scopeReading'
import { lowerBound, upperBound, type ScopeWindow, type Series } from './scopeMath'

export function sampleInWindow(x: Series, [from, to]: ScopeWindow, at: number): number {
  const value = Math.min(to, Math.max(from, at))
  const first = lowerBound(x, from)
  const end = upperBound(x, to)
  if (first >= end) return value
  const after = lowerBound(x, value, first)
  if (after >= end) return x[end - 1]
  if (after === first || x[after] - value < value - x[after - 1]) return x[after]
  return x[after - 1]
}

export function readingFor({ followsMouse, isPinned, at }: { followsMouse: boolean; isPinned: boolean; at: number }): { setClock: boolean; reading: Reading } {
  return followsMouse && !isPinned
    ? { setClock: true, reading: { of: 'A' } }
    : { setClock: false, reading: { of: 'pointer', at } }
}

export function dragReadingFor({ followsMouse, isPinned, isTouch, at }: { followsMouse: boolean; isPinned: boolean; isTouch: boolean; at: number }): { setClock: boolean; reading: Reading } {
  if (isTouch) return { setClock: true, reading: { of: 'A', isTouch: true } }
  if (!followsMouse) return { setClock: true, reading: { of: 'A' } }
  return readingFor({ followsMouse, isPinned, at })
}
