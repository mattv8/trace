import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { HumanIoPart } from './firmwareLive'
import { createTestPage } from './reactTestPage'
import { useHold } from './useHold'

const part: HumanIoPart = { ref: 'SW1', kind: 'button', label: 'Boot', mcu: 'U1', gpio: 0, net: null, active: 0, released: 1, pull: null, via: null, strap: false, traced: true, reason: null }
let root: Root | undefined
afterEach(() => {
  if (root) act(() => root?.unmount())
  root = undefined
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function mount() {
  const page = createTestPage()
  Object.assign(page.globals.document, { removeEventListener: () => {} })
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const onPress = vi.fn()
  const onRelease = vi.fn()
  function Button() {
    return <button {...useHold({ part, reason: '', onPress, onRelease })}>Boot</button>
  }
  root = createRoot(page.place as unknown as Element)
  act(() => root!.render(<Button />))
  const button = page.place.all().find(node => node.nodeName === 'BUTTON')!
  const event = { pointerType: 'touch', button: 0, pointerId: 1, preventDefault: vi.fn(), currentTarget: { focus: vi.fn(), setPointerCapture: vi.fn() } }
  return { button, event, onPress, onRelease }
}

describe('useHold', () => {
  it('waits for a touch hold and releases on pointer up', () => {
    vi.useFakeTimers()
    const { button, event, onPress, onRelease } = mount()
    act(() => button.handlers.onPointerDown(event))
    act(() => vi.advanceTimersByTime(79))
    expect(onPress).not.toHaveBeenCalled()
    act(() => vi.advanceTimersByTime(1))
    expect(onPress).toHaveBeenCalledWith(part)
    act(() => button.handlers.onPointerUp(event))
    expect(onRelease).toHaveBeenCalledWith('SW1')
  })

  it('cancels a pending hold and releases an active hold on unmount', () => {
    vi.useFakeTimers()
    const { button, event, onPress, onRelease } = mount()
    act(() => button.handlers.onPointerDown(event))
    act(() => button.handlers.onPointerCancel(event))
    act(() => vi.advanceTimersByTime(80))
    expect(onPress).not.toHaveBeenCalled()
    act(() => button.handlers.onPointerDown(event))
    act(() => vi.advanceTimersByTime(80))
    act(() => root!.unmount())
    root = undefined
    expect(onRelease).toHaveBeenCalledOnce()
    expect(onRelease).toHaveBeenCalledWith('SW1')
  })

  it('presses and releases a short touch tap', () => {
    vi.useFakeTimers()
    const { button, event, onPress, onRelease } = mount()
    act(() => button.handlers.onPointerDown(event))
    act(() => button.handlers.onPointerUp(event))
    expect(onPress).toHaveBeenCalledOnce()
    expect(onRelease).toHaveBeenCalledOnce()
    act(() => vi.advanceTimersByTime(80))
    expect(onPress).toHaveBeenCalledOnce()
  })

  it('presses a mouse immediately and captures its pointer', () => {
    const { button, event, onPress, onRelease } = mount()
    const mouse = { ...event, pointerType: 'mouse' }
    act(() => button.handlers.onPointerDown(mouse))
    expect(onPress).toHaveBeenCalledWith(part)
    expect(mouse.currentTarget.setPointerCapture).toHaveBeenCalledWith(1)
    act(() => button.handlers.onPointerUp(mouse))
    expect(onRelease).toHaveBeenCalledWith('SW1')
  })
})
