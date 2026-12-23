import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabHumanIo } from './LabHumanIo.tsx'
import type { HumanIoPart } from './firmwareLive'
import type { IoReading } from './labHumanIo'

const part: HumanIoPart = { ref: 'SW1', kind: 'button', label: 'Boot', mcu: 'U1', gpio: 0, net: null, active: 0, released: 1, pull: null, via: null, strap: true, traced: true, reason: null }
const reading: IoReading = { part, state: 'off', word: 'Released', line: 'Pulls GPIO0 low' }
const base = { readings: [reading], live: false, pressed: new Set<string>(), blocked: () => '', onPress: vi.fn(), onRelease: vi.fn(), board: null, view: 'tiles' as const, onView: vi.fn(), problem: '' }

describe('LabHumanIo', () => {
  it('shows finished state without a press control', () => {
    const html = renderToStaticMarkup(<LabHumanIo {...base} />)
    expect(html).toContain('Released')
    expect(html).not.toContain('Press Boot')
    expect(html.match(/Buttons work while the device is on\./g)).toHaveLength(1)
    expect(html).toContain('Follows the time axis below.')
  })
  it('shows held, blocked, reset and live guidance', () => {
    const readings = [reading, { ...reading, part: { ...part, ref: 'SW2', label: 'Other' } }, { ...reading, part: { ...part, ref: 'SW3', kind: 'reset' as const } }]
    const html = renderToStaticMarkup(<LabHumanIo {...base} readings={readings} live pressed={new Set(['SW1'])} blocked={p => p.ref === 'SW2' ? 'Busy' : ''} restart={{ available: true, run: vi.fn() }} />)
    expect(html).toContain('Holding Boot')
    expect(html).toContain('aria-disabled="true"')
    expect(html).toContain('Busy')
    expect(html).toContain('Restart')
    expect(html).toContain('Shown about 1 s behind the device.')
  })
  it('shows empty and board alternatives', () => {
    expect(renderToStaticMarkup(<LabHumanIo {...base} readings={[]} />)).toContain('No lamps, buttons or relays found')
    expect(renderToStaticMarkup(<LabHumanIo {...base} view="board" />)).toContain('No board render for this revision.')
    expect(renderToStaticMarkup(<LabHumanIo {...base} view="board" board={<span>Board picture</span>} />)).toContain('Board picture')
  })
  it('exposes held state, strap warning and untraced reason', () => {
    const boot = { ...reading, part: { ...part, label: 'BOOT' } }
    const unknown = { ...reading, part: { ...part, ref: 'D3', kind: 'led' as const, traced: false, reason: 'No path' }, state: 'untraced' as const, word: 'Not traced', line: 'No path' }
    const html = renderToStaticMarkup(<LabHumanIo {...base} live readings={[boot, unknown]} pressed={new Set(['SW1'])} />)
    expect(html).toMatch(/aria-pressed="true"[^>]*aria-label="Press BOOT"[^>]*>Holding BOOT/)
    expect(html).toContain('Can&#x27;t be held at power-on.')
    expect(html).toContain('Not traced')
    expect(html).toContain('No path')
  })
  it('keeps an unavailable restart mounted when not live', () => {
    const reset = { ...reading, part: { ...part, kind: 'reset' as const } }
    const html = renderToStaticMarkup(<LabHumanIo {...base} readings={[reset]} restart={{ available: false, run: vi.fn() }} />)
    expect(html).toMatch(/aria-disabled="true"[^>]*>Restart/)
  })
  it('joins a blocked reason and strap warning in one described line', () => {
    const html = renderToStaticMarkup(<LabHumanIo {...base} live blocked={() => 'Busy.'} />)
    expect(html).toContain('aria-describedby="lab-io-reason-SW1"')
    expect(html).toContain('Busy. Can&#x27;t be held at power-on.</span>')
  })
  it('omits the button note when only a lamp is present', () => {
    const lamp = { ...reading, part: { ...part, kind: 'led' as const } }
    expect(renderToStaticMarkup(<LabHumanIo {...base} readings={[lamp]} />)).not.toContain('Buttons work while the device is on.')
  })
})
