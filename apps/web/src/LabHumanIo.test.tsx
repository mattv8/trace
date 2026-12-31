import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabHumanIo } from './LabHumanIo.tsx'
import type { HumanIoPart } from './firmwareLive'
import type { IoReading } from './labHumanIo'
import { createRoot } from 'react-dom/client'
import { flushSync } from 'react-dom'
import { createTestPage, installTestPage, fakePage, FakeNode } from './reactTestPage'

const part: HumanIoPart = { ref: 'SW1', kind: 'button', label: 'Boot', mcu: 'U1', gpio: 0, net: null, active: 0, released: 1, pull: null, via: null, strap: true, traced: true, reason: null }
const reading: IoReading = { part, state: 'off', word: 'Released', line: 'Pulls GPIO0 low' }
const base = { readings: [reading], live: false, pressed: new Set<string>(), blocked: () => '', onPress: vi.fn(), onRelease: vi.fn(), board: null, view: 'tiles' as const, onView: vi.fn(), problem: '' }
const analog: HumanIoPart = { ...part, ref: 'RV1', kind: 'analog', label: 'Pot', gpio: 32, strap: false, analog_kind: 'pot', default_mv: 1650, scale: { unit: '%', factor: 100 / 3300 } }
const analogReading: IoReading = { part: analog, state: 'set', word: '', line: '', mv: 1650, scopeIndex: 1 }

describe('LabHumanIo', () => {
  it('shows an editable analog control only when injection is available', () => {
    const enabled = renderToStaticMarkup(<LabHumanIo {...base} readings={[analogReading]} live injectableAnalog={[32]} onAnalog={() => {}} />)
    expect(enabled).toContain('type="range"')
    expect(enabled).toContain('50%')
    expect(enabled).not.toContain('disabled=""')
    const blocked = renderToStaticMarkup(<LabHumanIo {...base} readings={[analogReading]} live injectableAnalog={[]} onAnalog={() => {}} />)
    expect(blocked).toContain('disabled=""')
    expect(blocked).toContain('GPIO32 is not available for analog input.')
  })

  it('renders the LED color and distinct on and off cues', () => {
    const led = { ...reading, part: { ...part, kind: 'led' as const, color: 'green' as const }, state: 'on' as const }
    const on = renderToStaticMarkup(<LabHumanIo {...base} readings={[led]} />)
    const off = renderToStaticMarkup(<LabHumanIo {...base} readings={[{ ...led, state: 'off' }]} />)
    expect(on).toContain('data-led-color="green"')
    expect(on).toContain('class="lab-io-halo"')
    expect(off).not.toContain('class="lab-io-halo"')
  })

  describe('analog interaction', () => {
    let page: ReturnType<typeof createTestPage>
    let root: ReturnType<typeof createRoot>
    let createElement: typeof fakePage.createElement
    let send: ReturnType<typeof vi.fn<(part: HumanIoPart, mv: number) => void>>
    let drag: ReturnType<typeof vi.fn<(state: { pin: number; mv: number } | null) => void>>
    let slider: FakeNode
    const renderAnalog = (mv = 1650, injectableAnalog = [32]) => {
      flushSync(() => root.render(<LabHumanIo {...base} readings={[{ ...analogReading, mv }]} live injectableAnalog={injectableAnalog} onAnalog={send} onDragAnalog={drag} />))
    }
    const change = (value: number) => flushSync(() => slider.handlers.onChange({ target: { value: String(value) } }))
    const release = () => flushSync(() => slider.handlers.onPointerUp())

    beforeEach(() => {
      page = createTestPage()
      createElement = fakePage.createElement
      fakePage.createElement = (name: string) => {
        const node = new FakeNode(1, name.toUpperCase())
        Object.assign(node.style, { setProperty: () => {} })
        return node
      }
      installTestPage(page)
      send = vi.fn<(part: HumanIoPart, mv: number) => void>()
      drag = vi.fn<(state: { pin: number; mv: number } | null) => void>()
      vi.useFakeTimers()
      root = createRoot(page.place as unknown as Element)
      renderAnalog()
      slider = page.place.all().find(node => node.nodeName === 'INPUT')!
    })
    afterEach(async () => {
      flushSync(() => root.unmount())
      vi.useRealTimers()
      await page.someTasks()
      fakePage.createElement = createElement
      vi.unstubAllGlobals()
    })

    it('does not send on mount and flushes a dragged value on release', () => {
      expect(send).not.toHaveBeenCalled()
      change(1800)
      release()
      expect(send).toHaveBeenLastCalledWith(analog, 1800)
      expect(drag).toHaveBeenLastCalledWith(null)
    })
    it('keeps the requested value until the device acknowledges it', () => {
      change(1800)
      release()
      renderAnalog(1700)
      expect(page.place.text).toContain('1800 mV')
      expect(page.place.text).toContain('Setting…')
      renderAnalog(1800)
      expect(page.place.text).not.toContain('Setting…')
    })
    it('returns to the device value after acknowledgement times out', () => {
      change(1810)
      release()
      renderAnalog(1700)
      expect(page.place.text).toContain('1810 mV')
      flushSync(() => vi.advanceTimersByTime(1500))
      expect(page.place.text).toContain('1700 mV')
    })
    it('throttles rapid changes and sends the latest value', () => {
      change(1900)
      change(2000)
      release()
      expect(send).toHaveBeenCalledTimes(1)
      flushSync(() => vi.advanceTimersByTime(100))
      expect(send).toHaveBeenCalledTimes(2)
      expect(send).toHaveBeenLastCalledWith(analog, 2000)
    })
    it('cancels a pending change when injection becomes unavailable', () => {
      change(2000)
      change(2100)
      renderAnalog(1650, [])
      flushSync(() => vi.advanceTimersByTime(100))
      expect(send).toHaveBeenCalledTimes(1)
      expect(send).toHaveBeenLastCalledWith(analog, 2000)
    })
    it('flushes the latest pending change on unmount', () => {
      change(2200)
      change(2300)
      flushSync(() => root.unmount())
      expect(send).toHaveBeenLastCalledWith(analog, 2300)
    })
  })
  it('shows finished state without a press control', () => {
    const html = renderToStaticMarkup(<LabHumanIo {...base} />)
    expect(html).toContain('Released')
    expect(html).not.toContain('Press Boot')
    expect(html).not.toContain('Buttons work while the device is on.')
    expect(html).toContain('Follows the replay time in Pins.')
    expect(html).toContain('data-replay="true"')
    expect(html).toContain('class="lab-io-readout-body"')
  })
  it('omits replay markers in live mode and marks an empty board', () => {
    const live = renderToStaticMarkup(<LabHumanIo {...base} live />)
    expect(live).not.toContain('data-replay')
    expect(renderToStaticMarkup(<LabHumanIo {...base} readings={[]} />)).toContain('data-empty="true"')
    expect(renderToStaticMarkup(<LabHumanIo {...base} />)).not.toContain('data-empty')
  })
  it('shows held, blocked, reset and live guidance', () => {
    const readings = [reading, { ...reading, part: { ...part, ref: 'SW2', label: 'Other' } }, { ...reading, part: { ...part, ref: 'SW3', kind: 'reset' as const } }]
    const html = renderToStaticMarkup(<LabHumanIo {...base} readings={readings} live pressed={new Set(['SW1'])} blocked={p => p.ref === 'SW2' ? 'Busy' : ''} restart={{ available: true, run: vi.fn() }} />)
    expect(html).toContain('>Holding</span>')
    expect(html).toContain('Chip: released')
    expect(html).toContain('aria-disabled="true"')
    expect(html).toContain('Busy')
    expect(html).toContain('Restart')
    expect(html).toContain('Shown about 1 s behind the device.')
  })
  it('shows empty and board alternatives', () => {
    expect(renderToStaticMarkup(<LabHumanIo {...base} readings={[]} />)).toContain('No lamps, buttons, relays or analog inputs found')
    expect(renderToStaticMarkup(<LabHumanIo {...base} view="board" />)).toContain('No board render for this revision.')
    expect(renderToStaticMarkup(<LabHumanIo {...base} view="board" board={<span>Board picture</span>} />)).toContain('Board picture')
  })
  it('exposes held state and the strap warning', () => {
    const boot = { ...reading, part: { ...part, label: 'BOOT' } }
    const html = renderToStaticMarkup(<LabHumanIo {...base} live readings={[boot]} pressed={new Set(['SW1'])} />)
    expect(html).toMatch(/aria-label="Press BOOT"[^>]*aria-pressed="true"/)
    expect(html).toContain('>Holding</span>')
    expect(html).toContain('Can&#x27;t be held at power-on.')
  })
  it('keeps an unavailable restart mounted when not live', () => {
    const reset = { ...reading, part: { ...part, kind: 'reset' as const } }
    const html = renderToStaticMarkup(<LabHumanIo {...base} readings={[reset]} restart={{ available: false, run: vi.fn() }} />)
    expect(html).toMatch(/aria-label="Restart"[^>]*aria-disabled="true"/)
  })
  it('names reset in replay without presenting it as an unused input', () => {
    const reset = { ...reading, word: '', part: { ...part, kind: 'reset' as const } }
    const html = renderToStaticMarkup(<LabHumanIo {...base} readings={[reset]} />)
    expect(html).toContain('>Reset</span>')
    expect(html).not.toContain('Not used in this run')
  })
  it('joins a blocked reason and strap warning in one described line', () => {
    const html = renderToStaticMarkup(<LabHumanIo {...base} live blocked={() => 'Busy.'} />)
    expect(html).toContain('aria-describedby="lab-io-reason-SW1"')
    expect(html).toContain('Busy. Can&#x27;t be held at power-on.</p>')
  })
  it('omits the button note when only a lamp is present', () => {
    const lamp = { ...reading, part: { ...part, kind: 'led' as const } }
    expect(renderToStaticMarkup(<LabHumanIo {...base} readings={[lamp]} />)).not.toContain('Buttons work while the device is on.')
  })
})
