import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { SignalMark } from './SignalMark'
import type { SignalShape } from './labChannels'

describe('SignalMark', () => {
  it('draws a centred numbered badge', () => {
    const html = renderToStaticMarkup(<svg><SignalMark signal={{ number: 2, color: 'var(--scope-2)' }} x={12} y={34} /></svg>)
    expect(html).toContain('transform="translate(12 34)"')
    expect(html).toContain('data-signal-mark="2"')
    expect(html).toContain('<rect')
    expect(html).toContain('>2</text>')
    expect(html).toContain('var(--color-canvas)')
  })

  it.each<SignalShape>(['circle', 'square', 'triangle', 'diamond'])('draws the %s shape', shape => {
    const html = renderToStaticMarkup(<svg><SignalMark signal={{ number: null, color: 'var(--scope-5)', shape }} /></svg>)
    expect(html).toContain(`data-signal-mark="${shape}"`)
    expect(html).toContain(shape === 'circle' ? '<circle' : shape === 'square' ? '<rect' : '<polygon')
    expect(html).toContain('stroke-width="1.5"')
    expect(html).toContain('var(--scope-5)')
  })

  it.each(['circle', 'square'] as const)('draws a letter in the outlined %s', shape => {
    const html = renderToStaticMarkup(<svg><SignalMark signal={{ number: null, color: 'var(--scope-5)', shape, letter: 'D' }} /></svg>)
    expect(html).toContain(`data-signal-mark="${shape}-D"`)
    expect(html).toContain(shape === 'circle' ? 'r="5.25"' : 'width="10.5"')
    expect(html).toContain('fill="var(--color-canvas)" stroke="var(--scope-5)" stroke-width="1.5"')
    expect(html).toContain('style="fill:var(--color-text-strong);font-size:9px;font-weight:700"')
    expect(html).toContain('>D</text>')
  })

  it('prefers a channel number to a letter', () => {
    const html = renderToStaticMarkup(<svg><SignalMark signal={{ number: 1, color: 'red', letter: 'D' }} /></svg>)
    expect(html).toContain('data-signal-mark="1"')
    expect(html).not.toContain('>D</text>')
  })
})
