import { useLayoutEffect, useRef, useState } from 'react'
import { blendFrames, holdFrames, type LaneFrame } from './laneFrames'

export function useLaneFrames(next: LaneFrame[], isHeld: boolean): LaneFrame[] {
  const [animated, setAnimated] = useState<LaneFrame[] | null>(null)
  const previous = useRef(next)
  const wasHeld = useRef(false)
  const latest = useRef(next)
  latest.current = next
  if (isHeld) {
    previous.current = holdFrames(next, !wasHeld.current && animated ? animated : previous.current)
    wasHeld.current = true
  }

  useLayoutEffect(() => {
    if (isHeld) return
    const from = previous.current
    const settle = wasHeld.current
    wasHeld.current = false
    previous.current = next
    if (!settle || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ||
        (next.length === from.length && next.every(frame => {
          const old = from.find(item => item.lane.key === frame.lane.key)
          return old && frame.range[0] === old.range[0] && frame.range[1] === old.range[1] &&
            frame.labels[0] === old.labels[0] && frame.labels[1] === old.labels[1]
        }))) {
      setAnimated(null)
      return
    }
    let frame = 0
    let start: number | null = null
    setAnimated(from)
    const step = (now: number) => {
      start ??= now
      const part = Math.min(1, (now - start) / 160)
      setAnimated(part === 1 ? null : blendFrames(from, latest.current, 1 - (1 - part) ** 2))
      if (part < 1) frame = requestAnimationFrame(step)
    }
    frame = requestAnimationFrame(step)
    return () => cancelAnimationFrame(frame)
  }, [next, isHeld])

  return isHeld ? previous.current : animated ?? next
}
