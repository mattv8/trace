import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabBoard } from './LabBoard.tsx'
import type { Project } from './types'
import type { HumanIoPart } from './firmwareLive'
import type { Assets } from './useLayerAssets'

const assets = vi.hoisted(() => ({ value: { states: {}, assets: {}, viewBox: [0, 0, 100, 50], board: undefined, adapted: false, retry: () => {} } as Assets }))
vi.mock('./useLayerAssets', () => ({ useLayerAssets: () => assets.value }))
const project = { name: 'test', design: { width: 100, height: 50, components: [] } } as unknown as Project
const props = { project, jobId: 'job', files: ['board.kicad_pcb', 'pcb-F_Cu.svg'], load: vi.fn(), readings: [], live: false, pressed: new Set<string>(), blocked: () => '', onPress: vi.fn(), onRelease: vi.fn() }

describe('LabBoard', () => {
  it('shows loading initially and keeps its caption', () => {
    const html = renderToStaticMarkup(<LabBoard {...props} />)
    expect(html).toContain('Loading the board…')
    expect(html).toContain('Drawn from the board layers, not a photo of the board.')
  })
  it('shows failure when no board file is provided', () => {
    expect(renderToStaticMarkup(<LabBoard {...props} files={['pcb-F_Cu.svg']} />)).toContain('The board picture could not be loaded.')
  })
  it('renders live held and blocked marks with their names', () => {
    const part: HumanIoPart = { ref: 'SW1', kind: 'button', label: 'BOOT', mcu: 'U1', gpio: 0, net: null, active: 0, released: 1, pull: null, via: null, strap: false, traced: true, reason: null }
    assets.value = { ...assets.value, states: { 'F.Cu': { status: 'ready' } }, assets: { 'F.Cu': { url: 'test', empty: false, adapted: false } }, board: { tracks: [], vias: [], zones: [], pads: [], parts: [{ ref: 'SW1', x: 2, y: 3, width: 4, height: 5 }, { ref: 'SW2', x: 20, y: 3, width: 4, height: 5 }] } }
    const readings = [
      { part, state: 'on' as const, word: 'Pressed', line: 'Pulls GPIO0 low' },
      { part: { ...part, ref: 'SW2' }, state: 'off' as const, word: 'Released', line: 'Pulls GPIO0 low' },
    ]
    const html = renderToStaticMarkup(<LabBoard {...props} readings={readings} live linkedGpios={new Set([0])} pressed={new Set(['SW1'])} blocked={p => p.ref === 'SW2' ? 'Busy' : ''} />)
    expect(html).toContain('aria-label="Press BOOT, SW1"')
    expect(html).toContain('aria-pressed="true"')
    expect(html).toContain('aria-disabled="true"')
    expect(html).toContain('Busy')
    expect(html).toContain('data-layer-image="F.Cu"')
    expect(html).toMatch(/data-io-mark="SW1"[^>]*data-linked="true"/)
  })
  it('keeps an unavailable reset mark during restart', () => {
    const part: HumanIoPart = { ref: 'SW1', kind: 'reset', label: 'Reset', mcu: 'U1', gpio: null, net: null, active: null, released: null, pull: null, via: null, strap: false, traced: true, reason: null }
    const html = renderToStaticMarkup(<LabBoard {...props} readings={[{ part, state: 'off', word: '', line: 'Switches the device off and on' }]} restart={{ available: false, run: vi.fn() }} />)
    expect(html).toContain('aria-label="Restart, SW1"')
    expect(html).toContain('aria-disabled="true"')
    expect(html).toContain('SW1 Reset')
  })
})
