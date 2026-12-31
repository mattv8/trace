import { afterEach, describe, expect, it, vi } from 'vitest'
import { createRoot, type Root } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabBoard } from './LabBoard.tsx'
import type { Project } from './types'
import type { HumanIoPart } from './firmwareLive'
import { createTestPage } from './reactTestPage'

const project = { name: 'test', design: { width: 100, height: 50, components: [] } } as unknown as Project
const props = { project, jobId: 'job', files: ['board.kicad_pcb', 'pcb-F_Cu.svg'], load: vi.fn(), readings: [], live: false, pressed: new Set<string>(), blocked: () => '', onPress: vi.fn(), onRelease: vi.fn() }
const page = createTestPage()
let root: Root | undefined
const board = `(kicad_pcb
  (footprint "switch" (layer "F.Cu") (at 2 3) (property "Reference" "SW1") (fp_rect (start 0 0) (end 4 5) (layer "F.CrtYd")))
  (footprint "switch" (layer "F.Cu") (at 20 3) (property "Reference" "SW2") (fp_rect (start 0 0) (end 4 5) (layer "F.CrtYd"))))`
const svg = '<svg viewBox="0 0 100 50"><path stroke="#ff0000" d="M0 0L1 1"/></svg>'
const load = async (_id: string, file: string) => new Blob([file === 'board.kicad_pcb' ? board : svg])
function mount(element: React.ReactNode) {
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  vi.stubGlobal('document', { ...page.globals.document, removeEventListener: () => {} })
  root = createRoot(page.place as unknown as Element)
  root.render(element)
}
afterEach(async () => { root?.unmount(); root = undefined; page.place.childNodes = []; await page.someTasks(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('LabBoard', () => {
  it('shows loading initially and keeps its caption', () => {
    const html = renderToStaticMarkup(<LabBoard {...props} />)
    expect(html).toContain('Loading the board…')
    expect(html).toContain('Drawn from the board layers, not a photo of the board.')
  })
  it('shows failure when no board file is provided', () => {
    expect(renderToStaticMarkup(<LabBoard {...props} files={['pcb-F_Cu.svg']} />)).toContain('The board picture could not be loaded.')
  })
  it('renders live held and blocked marks with their names', async () => {
    const part: HumanIoPart = { ref: 'SW1', kind: 'button', label: 'BOOT', mcu: 'U1', gpio: 0, net: null, active: 0, released: 1, pull: null, via: null, strap: false, traced: true, reason: null }
    const readings = [
      { part, state: 'on' as const, word: 'Pressed', line: 'Pulls GPIO0 low' },
      { part: { ...part, ref: 'SW2' }, state: 'off' as const, word: 'Released', line: 'Pulls GPIO0 low' },
    ]
    mount(<LabBoard {...props} load={load} readings={readings} live linkedGpios={new Set([0])} pressed={new Set(['SW1'])} blocked={p => p.ref === 'SW2' ? 'Busy' : ''} />)
    await vi.waitFor(() => expect(page.place.all().some(node => node.handlers?.['data-io-mark'] as unknown === 'SW1')).toBe(true))
    const mark = page.place.all().find(node => node.handlers?.['data-io-mark'] as unknown === 'SW1')!
    const blocked = page.place.all().find(node => node.handlers?.['data-io-mark'] as unknown === 'SW2')!
    expect(mark.handlers).toMatchObject({ 'aria-label': 'Press BOOT, SW1', 'aria-pressed': true, 'data-linked': 'true' })
    expect(blocked.handlers).toMatchObject({ 'aria-disabled': true, 'aria-label': 'Press BOOT, SW2. Busy' })
    expect(page.place.all().some(node => node.handlers?.['data-layer-image'] as unknown === 'F.Cu')).toBe(true)
  })
  it('keeps an unavailable reset mark during restart', async () => {
    const part: HumanIoPart = { ref: 'SW1', kind: 'reset', label: 'Reset', mcu: 'U1', gpio: null, net: null, active: null, released: null, pull: null, via: null, strap: false, traced: true, reason: null }
    mount(<LabBoard {...props} load={load} readings={[{ part, state: 'off', word: '', line: 'Switches the device off and on' }]} restart={{ available: false, run: vi.fn() }} />)
    await vi.waitFor(() => expect(page.place.all().some(node => node.handlers?.['data-io-mark'] as unknown === 'SW1')).toBe(true))
    const mark = page.place.all().find(node => node.handlers?.['data-io-mark'] as unknown === 'SW1')!
    expect(mark.handlers).toMatchObject({ 'aria-label': 'Restart, SW1', 'aria-disabled': true })
    expect(page.place.text).toContain('SW1 Reset')
  })
})
