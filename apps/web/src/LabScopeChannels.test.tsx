import type { ComponentProps } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { ScopeChannels, signalButtons } from './LabScopeChannels'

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
