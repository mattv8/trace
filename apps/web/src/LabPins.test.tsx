import { renderToStaticMarkup } from 'react-dom/server'
import { createRoot } from 'react-dom/client'
import { flushSync } from 'react-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { LabPins, sliderTarget } from './LabPins.tsx'
import type { PinEvent } from './labPins'
import { createTestPage, installTestPage, fakePage, someTasks } from './reactTestPage'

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
  it('renders STM32 pins in numeric order with raw hooks and accessible names', () => {
    const pins: PinEvent[] = [16, 10, 5].map(gpio => ({ at_ns: 0, kind: 'gpio', gpio, level: 1 }))
    const html = renderToStaticMarkup(<LabPins {...props} {...ofEvents(pins)} target="stm32f411ceu6" labels={{}} />)
    expect(html).toContain('data-firmware-gpio="5-gpio"')
    expect(html).toContain('data-firmware-gpio="10-gpio"')
    expect(html).toContain('data-firmware-gpio="16-gpio"')
    expect(['5-gpio', '10-gpio', '16-gpio'].map(key => html.indexOf(`data-firmware-gpio="${key}"`))).toEqual(
      ['5-gpio', '10-gpio', '16-gpio'].map(key => html.indexOf(`data-firmware-gpio="${key}"`)).sort((a, b) => a - b))
    for (const pin of ['PA5', 'PA10', 'PB0']) expect(html).toContain(pin)
    expect(html).toContain('aria-label="PA5')
  })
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
  it('shows live pending, optimistic, linked and scaled analog signals', () => {
    const input: PinEvent = { at_ns: 0, kind: 'input', gpio: 25, level: 0 }
    const html = renderToStaticMarkup(<LabPins {...props} {...ofEvents([input, events[1]])} mode="live" axisNs={10 * S} reachedNs={9 * S}
      optimistic={new Map([[25, { at_ns: 9 * S, level: 1 }]])} linkedGpios={new Set([25, 34])}
      draggingAnalog={{ pin: 34, mv: 1650 }} labels={{ '34': { name: 'Sensor', kind: 'analog', scale: { unit: '%', factor: 0.01 }, scopeIndex: 2, liveSettable: true } }} />)
    expect(html).toContain('Last 10 s')
    expect(html).toContain('Last 60 s')
    expect(html).toContain('Shaded: not reported yet.')
    expect(html).toContain('lab-pin-optimistic')
    expect(html).toMatch(/class="lab-pin-optimistic" d="M 900 28 V 4 H 1000"/)
    expect(html).toContain('data-linked="true"')
    expect(html).toContain('20%')
    expect(html).toContain('Voltage, set by you')
    expect(html).toContain('var(--scope-2)')
    expect(html).toContain('lab-pin-guide')
    expect(html).toContain('class="lab-pin-now"')
    expect(html).toContain('<div class="lab-pin-scale num" aria-hidden="true"><span>3.3 V</span><span>0</span></div>')
    expect(html).not.toContain('<text class="lab-pin-scale')
  })
  it('draws optimistic analog lanes and transitions before the first poll event arrives', () => {
    const html = renderToStaticMarkup(<LabPins {...props} {...ofEvents([], 0)} mode="live" axisNs={10 * S} reachedNs={0}
      optimisticAnalog={new Map([[35, { at_ns: 0, mv: 1650 }]])}
      labels={{ '35': { name: 'RV1 Pot', kind: 'analog', scale: { unit: '%', factor: 100 / 3300 }, scopeIndex: 3, liveSettable: true } }} />)
    expect(html).toContain('data-firmware-gpio="35-analog"')
    expect(html).toContain('1650 mV')
    expect(html).toContain('50%')
    expect(html).toContain('style="stroke:var(--scope-3)"')
    expect(html).toContain('class="lab-pin-optimistic"')
    const stepped = renderToStaticMarkup(<LabPins {...props} {...ofEvents([events[1]], 9 * S)} mode="live" axisNs={10 * S} reachedNs={9 * S}
      optimisticAnalog={new Map([[34, { at_ns: 9 * S, mv: 3300 }]])} />)
    expect(stepped).toContain('3300 mV')
    expect(stepped).toMatch(/class="lab-pin-optimistic"[^>]*d="M 900 [^"]* V 6 H 1000"/)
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
  it('uses the analog lane height for busy bands', () => {
    const busy = Array.from({ length: 9000 }, (_, index): PinEvent => ({ at_ns: index * 1_000_000, kind: 'analog', pin: 34, mv: index % 2 ? 3300 : 0 }))
    const html = renderToStaticMarkup(<LabPins {...props} {...ofEvents(busy)} />)
    expect(html).toMatch(/class="lab-pin-busy"[^>]* y="6" height="44"/)
  })
  it('moves with the keys by what is shown, within the record', () => {
    const shown = { placeNs: 500, shownNs: 1000, reachedNs: 1005 }
    expect(['ArrowRight', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', 'a'].map(key => sliderTarget(key, shown))).toEqual([510, 490, 600, 400, 0, 1005, undefined])
    expect(sliderTarget('PageUp', { ...shown, placeNs: 1000 })).toBe(1005)
  })
})

describe('live pin clock', () => {
  const createElement = fakePage.createElement as (name: string) => object
  function preparePage() {
    const page = createTestPage()
    fakePage.createElement = (name: string) => {
      const element = createElement(name)
      if (name === 'select') Object.defineProperty(element, 'options', { get() { return (element as { childNodes: unknown[] }).childNodes } })
      return element
    }
    fakePage.removeEventListener = () => {}
    installTestPage(page)
    return page
  }
  afterEach(async () => {
    await someTasks()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    fakePage.createElement = createElement
    delete fakePage.hidden
    delete fakePage.removeEventListener
  })

  it('advances only the pins and clamps the live axis two seconds ahead', () => {
    const page = preparePage()
    let frame: FrameRequestCallback | undefined
    vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { frame = callback; return 1 })
    vi.stubGlobal('cancelAnimationFrame', () => { frame = undefined })
    vi.spyOn(Date, 'now').mockReturnValue(1500)
    const root = createRoot(page.place as unknown as Element)
    let parentRenders = 0
    function Parent() {
      parentRenders++
      return <LabPins {...props} mode="live" axisNs={70 * S} reachedNs={70 * S} liveReceivedAt={1000} isLiveOn />
    }
    flushSync(() => root.render(<Parent />))
    expect(frame).toBeDefined()
    flushSync(() => frame?.(0))
    expect(page.place.text).toContain('70.5 s')
    expect(parentRenders).toBe(1)
    vi.mocked(Date.now).mockReturnValue(5000)
    flushSync(() => frame?.(0))
    expect(page.place.text).toContain('72 s')
    expect(parentRenders).toBe(1)
    flushSync(() => root.unmount())
  })

  it.each(['hidden', 'reduced motion'])('does not advance with %s', condition => {
    const page = preparePage()
    fakePage.hidden = condition === 'hidden'
    if (condition === 'reduced motion') {
      vi.stubGlobal('window', { ...page.globals.window, matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) })
    }
    const request = vi.fn(() => 1)
    vi.stubGlobal('requestAnimationFrame', request)
    const root = createRoot(page.place as unknown as Element)
    flushSync(() => root.render(<LabPins {...props} mode="live" axisNs={70 * S} reachedNs={70 * S} liveReceivedAt={1000} isLiveOn />))
    expect(request).not.toHaveBeenCalled()
    flushSync(() => root.unmount())
  })
})
