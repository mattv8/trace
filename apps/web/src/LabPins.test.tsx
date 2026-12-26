import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { LabPins, sliderTarget } from './LabPins.tsx'
import type { PinEvent } from './labPins'

const events: PinEvent[] = [
  { at_ns: 1, kind: 'gpio', gpio: 25, level: 1 },
  { at_ns: 2, kind: 'analog', pin: 34, mv: 2000 },
]
const S = 1_000_000_000
function ofEvents(events: PinEvent[], reachedNs = 9 * S) {
  return { picture: { marks: [], events, knownNs: reachedNs }, around: { fromNs: 0, knownNs: Infinity, state: [], events, next: 0, more: false } }
}
const props = {
  recordState: 'known' as const, ...ofEvents(events), mode: 'ended' as const, axisNs: 9 * S, reachedNs: 9 * S, range: { fromNs: 0, toNs: 9 * S }, position: null, partNs: 0,
  recordMarks: [], isRevealed: true, isNextKnown: true, isLoading: false, hasProblem: false, isPartCut: false,
  onPosition: () => {}, onPart: () => {}, onRetry: () => {}, labels: { '25': { name: 'Lamp' } },
}

describe('LabPins', () => {
  it('renders finished replay lanes and their readout', () => {
    const html = renderToStaticMarkup(<LabPins {...props} />)
    expect(html).toContain('>Play</button>')
    expect(html).toContain('aria-label="Replay time"')
    expect(html).toContain('data-firmware-gpio="25-gpio"')
    expect(html).toContain('data-firmware-gpio="34-analog"')
    expect(html).toContain('High')
    expect(html).toContain('2000 mV')
    expect(html).toContain('Lamp')
  })
  it('renders live time without replay controls', () => {
    const html = renderToStaticMarkup(<LabPins {...props} mode="live" axisNs={2.4 * S} reachedNs={2.4 * S} range={{ fromNs: 0, toNs: 2.4 * S }} />)
    expect(html).toContain('data-status="info">Live')
    expect(html).toContain('Chip time 2.40 s')
    expect(html).not.toContain('The last 60 s')
    expect(html).not.toContain('aria-label="Replay time"')
  })
  it('renders the empty state', () => {
    expect(renderToStaticMarkup(<LabPins {...props} {...ofEvents([])} />)).toContain('No pin changes recorded.')
    const nothing = renderToStaticMarkup(<LabPins {...props} {...ofEvents([])} mode="open" reachedNs={0} />)
    expect(nothing).toContain('Nothing is recorded yet.')
    expect(nothing).not.toContain('<button')
  })
  it('draws Z dotted and X dashed at midline and omits never driven gpio lanes', () => {
    const events: PinEvent[] = [
      { at_ns: 0, kind: 'gpio', gpio: 1, level: 1 },
      { at_ns: 1, kind: 'gpio', gpio: 1, level: 'Z' },
      { at_ns: 2, kind: 'gpio', gpio: 1, level: 'X' },
      { at_ns: 0, kind: 'gpio', gpio: 2, level: 'Z' },
      { at_ns: 0, kind: 'gpio', gpio: 3, level: 'X' },
    ]
    const html = renderToStaticMarkup(<LabPins {...props} {...ofEvents(events)} />)
    expect(html).toContain('stroke-dasharray="1 4"')
    expect(html).toContain('stroke-linecap="round"')
    expect(html).toContain('stroke-dasharray="5 3"')
    expect(html).not.toContain('data-firmware-gpio="2-gpio"')
    expect(html).toContain('Not driven by the chip: GPIO2.')
    expect(html).toContain('Level not known: GPIO3.')
    expect(html).toContain('Dashed: not known. Dotted: not driven by the chip.')
    expect(html).toContain('aria-valuetext="9.00 s of 9.00 s"')
  })
  it('draws an open run only up to the chip time that was reached', () => {
    const html = renderToStaticMarkup(<LabPins {...props} {...ofEvents(events, 3 * S)} mode="open" reachedNs={3 * S} />)
    expect(html).toContain('3.00 s of 3.00 s so far')
    expect(html).toContain('H 333.3333333333333 V 4')
    expect(html).not.toContain('H 1000')
    expect(html).toContain('The run goes on. Empty: not reached yet.')
  })
  it('draws nothing beyond the piece of the record that is loaded', () => {
    const html = renderToStaticMarkup(<LabPins {...props} {...ofEvents(events, 3 * S)} isRevealed={false} mode="open" />)
    expect(html).toContain('H 333.3333333333333 V 4')
    expect(html).not.toContain('H 1000')
    const ahead = renderToStaticMarkup(<LabPins {...props} isRevealed={false} mode="open" reachedNs={3 * S} />)
    expect(ahead).toContain('H 333.3333333333333 V 4')
    expect(ahead).not.toContain('H 1000')
  })
  it('says nothing about a place that is not loaded', () => {
    const html = renderToStaticMarkup(<LabPins {...props} around={null} isLoading />)
    expect(html).toContain('aria-busy="true"')
    expect(html.match(/Loading…/g)).toHaveLength(4)
    expect(html).not.toContain('High')
  })
  it('offers to load a part again', () => {
    expect(renderToStaticMarkup(<LabPins {...props} around={null} hasProblem />)).toContain('This part of the record could not be loaded.')
  })
  it('names a band, and a shorter part only if there is one', () => {
    const busy = Array.from({ length: 9000 }, (_, index): PinEvent => ({ at_ns: index * 1_000_000, kind: 'gpio', gpio: 25, level: index % 2 }))
    const html = renderToStaticMarkup(<LabPins {...props} {...ofEvents(busy)} />)
    expect(html).toContain('class="lab-pin-busy"')
    expect(html).toContain('Filled: changes too fast to draw at this width. Choose a shorter part under Show.')
    const shortest = renderToStaticMarkup(<LabPins {...props} {...ofEvents(busy.map(event => ({ ...event, at_ns: event.at_ns / 100 })), 0.09 * S)} axisNs={0.1 * S} range={{ fromNs: 0, toNs: 0.1 * S }} reachedNs={0.09 * S} />)
    expect(shortest).toContain('Filled: changes too fast to draw at this width.')
    expect(shortest).not.toContain('Choose a shorter part')
  })
  it('moves with the keys by what is shown, within the record', () => {
    const shown = { placeNs: 500, shownNs: 1000, reachedNs: 1005 }
    expect(['ArrowRight', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', 'a'].map(key => sliderTarget(key, shown))).toEqual([510, 490, 600, 400, 0, 1005, undefined])
    expect(sliderTarget('PageUp', { ...shown, placeNs: 1000 })).toBe(1005)
  })
})
