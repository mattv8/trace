import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { LabPins } from './LabPins.tsx'
import type { PinEvent } from './labPins'

const events: PinEvent[] = [
  { at_ns: 1, kind: 'gpio', gpio: 25, level: 1 },
  { at_ns: 2, kind: 'analog', pin: 34, mv: 2000 },
]
const props = { events, endNs: 9_000_000_000, live: false, position: null, onPosition: () => {}, labels: { '25': { name: 'Lamp' } } }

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
    const html = renderToStaticMarkup(<LabPins {...props} live nowNs={2_400_000_000} />)
    expect(html).toContain('data-status="info">Live')
    expect(html).toContain('2.40 s')
    expect(html).not.toContain('aria-label="Replay time"')
  })
  it('renders the empty state', () => {
    expect(renderToStaticMarkup(<LabPins {...props} events={[]} />)).toContain('No pin changes recorded.')
  })
  it('draws Z dotted and X dashed at midline and omits never driven gpio lanes', () => {
    const events: PinEvent[] = [
      { at_ns: 0, kind: 'gpio', gpio: 1, level: 1 },
      { at_ns: 1, kind: 'gpio', gpio: 1, level: 'Z' },
      { at_ns: 2, kind: 'gpio', gpio: 1, level: 'X' },
      { at_ns: 0, kind: 'gpio', gpio: 2, level: 'Z' },
      { at_ns: 0, kind: 'gpio', gpio: 3, level: 'X' },
    ]
    const html = renderToStaticMarkup(<LabPins {...props} events={events} />)
    expect(html).toContain('stroke-dasharray="1 4"')
    expect(html).toContain('stroke-linecap="round"')
    expect(html).toContain('stroke-dasharray="5 3"')
    expect(html).not.toContain('data-firmware-gpio="2-gpio"')
    expect(html).toContain('Not driven by the chip: GPIO2.')
    expect(html).toContain('Level not known: GPIO3.')
    expect(html).toContain('Dashed: not known. Dotted: not driven by the chip.')
    expect(html).toContain('aria-valuetext="9.00 s"')
  })
})
