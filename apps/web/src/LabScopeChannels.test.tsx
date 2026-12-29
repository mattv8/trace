import type { ComponentProps, FocusEvent, PointerEvent } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import * as boardHint from './boardHint'
import { createFieldClock } from './fieldClock'
import { ScopeChannels, signalButtons } from './LabScopeChannels'
import { AddChannel } from './LabScopeAdd'

const hooks = vi.hoisted(() => ({ active: false }))
vi.mock('react', async importOriginal => {
  const actual = await importOriginal<typeof import('react')>()
  return {
    ...actual,
    useRef: (value: unknown) => hooks.active ? { current: value } : actual.useRef(value),
    useState: (value: unknown) => hooks.active ? [value, () => {}] : actual.useState(value),
    useEffect: (effect: () => void, deps: unknown[]) => { if (!hooks.active) actual.useEffect(effect, deps) },
  }
})

function render(shown: number, count: number) {
  const traces = Array.from({ length: count }, (_, index) => ({ name: `signal-${index}`, unit: 'V', values: [0, 1] }))
  const props = {
    setup: { channels: [], settings: {}, others: traces.slice(0, shown).map(trace => trace.name) },
    onSetup: () => {}, offersFor: () => [], others: traces, onOther: () => {}, traces, signals: [],
    pads: null, isBesideBoard: true, stateOf: () => 'ready', onRetry: () => {}, hint: 'Choose a pad',
    clock: {}, whole: [0, 1], units: {},
  } as unknown as ComponentProps<typeof ScopeChannels>
  return renderToStaticMarkup(<ScopeChannels {...props} />)
}

describe('scope signal visibility', () => {
  it('decides which buttons and disclosure label to show', () => {
    const traces = ['a', 'b', 'c', 'd', 'e', 'f', 'g'].map(name => ({ name, unit: 'V', values: [0] }))
    for (const [shown, isOpen, names, label] of [
      [['a', 'b', 'c', 'd', 'e', 'f'], false, ['a', 'b', 'c', 'd', 'e', 'f'], '1 more signal'],
      [['a'], false, ['a'], '6 more signals'],
      [['a'], true, ['a', 'b', 'c', 'd', 'e', 'f', 'g'], 'Fewer signals'],
      [['a', 'b', 'c', 'd', 'e', 'f'], true, ['a', 'b', 'c', 'd', 'e', 'f', 'g'], 'Fewer signals'],
      [['a', 'b', 'c', 'd', 'e', 'f', 'g'], false, ['a', 'b', 'c', 'd', 'e', 'f', 'g'], null],
      [['a', 'b', 'c', 'd', 'e', 'f', 'g'], true, ['a', 'b', 'c', 'd', 'e', 'f', 'g'], null],
    ] as const) {
      const result = signalButtons(traces, [...shown], isOpen)
      expect(result.traces.map(trace => trace.name)).toEqual(names)
      expect(result.label).toBe(label)
    }
    expect(signalButtons([], [], true)).toEqual({ traces: [], label: null })
  })
  it('folds hidden signals with singular and plural counts', () => {
    expect(render(1, 2)).toContain('1 more signal')
    const html = render(1, 7)
    expect(html).toContain('6 more signals')
    expect(html).toContain('signal-0')
    expect(html).not.toContain('signal-1')
    expect(html.indexOf('id="lab-channel-add"')).toBeLessThan(html.indexOf('signal-0'))
  })
  it('does not offer a fold when every signal is on', () => {
    expect(render(2, 2)).not.toContain('id="lab-more-signals"')
  })
})

it('wires channel and offer pointer and keyboard hints', () => {
  vi.useFakeTimers()
  const actual = boardHint.boardHintProps
  const handlers: ReturnType<typeof actual>[] = []
  const spy = vi.spyOn(boardHint, 'boardHintProps').mockImplementation((...args) => {
    const result = actual(...args)
    handlers.push(result)
    return result
  })
  const store = boardHint.createBoardHintStore()
  const hint = boardHint.hintForPin(['J1', '1'])
  const channel = { number: 1 as const, trace: 'v:J1.1', label: 'J1', unit: 'V', shown: true }
  const offer = { ...channel, trace: 'v:J2.1', label: 'J2' }
  const hintOf = vi.fn(() => hint)
  renderToStaticMarkup(<ScopeChannels setup={{ channels: [channel], settings: {}, others: [] }} onSetup={() => {}} offersFor={() => [offer]}
    others={[]} onOther={() => {}} traces={[]} signals={[]} pads={null} isBesideBoard stateOf={() => 'ready'} onRetry={() => {}}
    hint="" clock={createFieldClock()} whole={[0, 1]} units={{} as ComponentProps<typeof ScopeChannels>['units']} hintStore={store} hintOf={hintOf} />)
  const currentTarget = { matches: () => true }
  const pointer = (pointerType: string) => ({ pointerType, currentTarget }) as unknown as PointerEvent<HTMLElement>
  handlers[1].onPointerEnter(pointer('touch'))
  expect(store.get()).toBeNull()
  handlers[1].onPointerEnter(pointer('mouse'))
  expect(hintOf).toHaveBeenLastCalledWith('v:J1.1', 1)
  expect(store.get()).toBe(hint)
  handlers[1].onPointerLeave(pointer('mouse'))
  vi.advanceTimersByTime(80)
  expect(store.get()).toBeNull()
  const focusProps = handlers[0]
  if (!('onFocus' in focusProps)) throw new Error('Missing focus handlers')
  focusProps.onFocus({ currentTarget } as unknown as FocusEvent<HTMLElement>)
  expect(store.get()).toBe(hint)
  focusProps.onBlur({ currentTarget } as unknown as FocusEvent<HTMLElement>)
  vi.advanceTimersByTime(80)
  expect(store.get()).toBeNull()
  handlers[2].onPointerEnter(pointer('pen'))
  expect(hintOf).toHaveBeenLastCalledWith('v:J2.1')
  expect(store.get()).toBe(hint)
  spy.mockRestore()
  vi.useRealTimers()
})

it('clears the active offer hint when the popover closes', () => {
  const store = boardHint.createBoardHintStore()
  const hint = boardHint.hintForPin(['J2', '1'])
  const offer = { number: 1 as const, trace: 'v:J2.1', label: 'J2', unit: 'V', shown: true }
  hooks.active = true
  try {
    const popover = AddChannel({ setup: { channels: [], settings: {}, others: [] }, offersFor: () => [offer], pads: null, onSetup: () => {}, hintStore: store, hintOf: () => hint })
    const contents = popover.props.children.props.children
    const button = contents[2].props.children[0].props.children
    button.props.onPointerEnter({ pointerType: 'mouse', currentTarget: {} })
    expect(store.get()).toBe(hint)
    popover.props.onToggle({ newState: 'closed' })
    expect(store.get()).toBeNull()
  } finally { hooks.active = false }
})
