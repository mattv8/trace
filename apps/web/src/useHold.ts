import { useEffect, useRef, type HTMLAttributes } from 'react'
import type { HumanIoPart } from './firmwareLive'

export function useHold<T extends HTMLElement | SVGElement>({ part, reason, onPress, onRelease }: {
  part: HumanIoPart; reason: string
  onPress(part: HumanIoPart): void; onRelease(ref: string): void
}): HTMLAttributes<T> {
  const active = useRef(false)
  const releaseRef = useRef(onRelease)
  releaseRef.current = onRelease
  const release = () => {
    if (!active.current) return
    active.current = false
    releaseRef.current(part.ref)
  }
  useEffect(() => {
    const loseFocus = () => release()
    const hide = () => { if (document.hidden) release() }
    window.addEventListener('blur', loseFocus)
    document.addEventListener('visibilitychange', hide)
    return () => {
      window.removeEventListener('blur', loseFocus)
      document.removeEventListener('visibilitychange', hide)
      release()
    }
  }, [part.ref, reason])
  const press = () => {
    if (reason || active.current) return
    active.current = true
    onPress(part)
  }
  return {
    onPointerDown: event => { if (reason || event.button !== 0) return; event.preventDefault(); event.currentTarget.focus(); event.currentTarget.setPointerCapture(event.pointerId); press() },
    onPointerUp: release, onPointerCancel: release, onLostPointerCapture: release, onBlur: release,
    onKeyDown: event => {
      if (event.key === ' ' || event.key === 'Enter') {
        event.preventDefault()
        if (event.repeat || reason) return
        press()
        if (event.key === 'Enter') release()
      }
    },
    onKeyUp: event => { if (event.key === ' ') { event.preventDefault(); release() } },
    onContextMenu: event => event.preventDefault(),
  }
}
