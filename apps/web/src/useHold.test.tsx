import { afterEach, describe, expect, it, vi } from 'vitest'
import type { PointerEvent } from 'react'
import type { HumanIoPart } from './firmwareLive'
import { useHold } from './useHold'

vi.mock('react', () => ({
  useRef: (value: unknown) => ({ current: value }),
  useEffect: () => {},
}))

const part: HumanIoPart = { ref: 'SW1', kind: 'button', label: 'Boot', mcu: 'U1', gpio: 0, net: null, active: 0, released: 1, pull: null, via: null, strap: false, traced: true, reason: null }

function pointer(pointerType: string) {
  return { pointerType, button: 0, pointerId: 1, preventDefault: vi.fn(), currentTarget: { focus: vi.fn(), setPointerCapture: vi.fn() } } as unknown as PointerEvent<HTMLElement>
}

afterEach(() => vi.useRealTimers())

describe('useHold', () => {
  it('cancels a touch before the hold delay without sending anything', () => {
    vi.useFakeTimers()
    const onPress = vi.fn()
    const onRelease = vi.fn()
    const handlers = useHold({ part, reason: '', onPress, onRelease })
    const event = pointer('touch')
    handlers.onPointerDown?.(event)
    vi.advanceTimersByTime(40)
    handlers.onPointerCancel?.(event)
    vi.advanceTimersByTime(80)
    expect(onPress).not.toHaveBeenCalled()
    expect(onRelease).not.toHaveBeenCalled()
    expect(event.preventDefault).not.toHaveBeenCalled()
    expect(event.currentTarget.setPointerCapture).not.toHaveBeenCalled()
  })

  it('presses and releases a short touch tap', () => {
    vi.useFakeTimers()
    const onPress = vi.fn()
    const onRelease = vi.fn()
    const handlers = useHold({ part, reason: '', onPress, onRelease })
    const event = pointer('touch')
    handlers.onPointerDown?.(event)
    vi.advanceTimersByTime(40)
    handlers.onPointerUp?.(event)
    expect(onPress).toHaveBeenCalledOnce()
    expect(onRelease).toHaveBeenCalledOnce()
    vi.advanceTimersByTime(80)
    expect(onPress).toHaveBeenCalledOnce()
  })

  it('presses a held touch after the delay and releases it', () => {
    vi.useFakeTimers()
    const onPress = vi.fn()
    const onRelease = vi.fn()
    const handlers = useHold({ part, reason: '', onPress, onRelease })
    const event = pointer('touch')
    handlers.onPointerDown?.(event)
    vi.advanceTimersByTime(79)
    expect(onPress).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1)
    expect(onPress).toHaveBeenCalledWith(part)
    handlers.onPointerUp?.(event)
    expect(onRelease).toHaveBeenCalledWith('SW1')
  })

  it('presses mouse input immediately and captures the pointer', () => {
    const onPress = vi.fn()
    const handlers = useHold({ part, reason: '', onPress, onRelease: vi.fn() })
    const event = pointer('mouse')
    handlers.onPointerDown?.(event)
    expect(onPress).toHaveBeenCalledWith(part)
    expect(event.preventDefault).toHaveBeenCalled()
    expect(event.currentTarget.setPointerCapture).toHaveBeenCalledWith(1)
  })
})
