import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { testSummary, testView, type TestView } from './fieldTestView'
import type { LabReport } from './lab'
import { LabBench } from './LabBench'
import type { BenchBoard } from './LabBench'
import { labBenchEventsBounds } from './panelSizes'
import type { Project } from './types'
import type { LayoutView } from './useLayoutView'
// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs'

vi.mock('./webGl', () => ({ hasWebGl: () => false }))

const styles = readFileSync(new URL('./LabBench.css', import.meta.url), 'utf8') as string
const scopeStyles = readFileSync(new URL('./LabScope.css', import.meta.url), 'utf8') as string
const source = readFileSync(new URL('./LabBench.tsx', import.meta.url), 'utf8') as string
const report = { revision: 'r', settings: { bench: 'a' }, status: 'simulated', axis: 's', x: [0, 1e-6], traces: [{ name: 'out', unit: 'V', values: [0, 1] }], checks: [], events: [], limitations: [] } as unknown as LabReport
const project = { name: 'p', revision: 'r', history: [], jobs: [], design: { components: [], width: 50, height: 18 } } as unknown as Project
function render(view: TestView, canHaveFields = true, visible = false) {
  const board: BenchBoard = { field: testView(view), layout: { layers: [], points: [], isVisible: () => true, fillShown: () => true } as unknown as LayoutView, load: () => new Promise(() => {}), selected: '', onSelect: () => {}, selectedNet: '', chosenNet: '', onNet: () => {}, onPlaceNet: () => {}, onOpen: () => {}, onChangeLimit: () => {}, visible }
  return renderToStaticMarkup(<LabBench board={board} report={report} canHaveFields={canHaveFields} isStarting={false} storageKey="p" project={project} canRun onConnectGenerator={() => {}} />)
}
const placesPanel = (html: string) => /<div id="lab-bench-places"[^>]*>/.exec(html)![0]
const benchGrid = (html: string) => /<div id="lab-bench-grid"[^>]*>/.exec(html)![0]
const nothingYet = { data: null, summary: null }

describe('LabBench', () => {
  it('puts the field status between the board picture and legend', () => {
    const html = render({ ...nothingYet, state: 'waiting' }, true, true)
    expect(html.indexOf('class="field-board-canvas"')).toBeLessThan(html.indexOf('id="lab-field-status"'))
    expect(html.indexOf('id="lab-field-status"')).toBeGreaterThan(-1)
    expect(html.indexOf('id="lab-field-status"')).toBeLessThan(html.indexOf('class="field-board-strip"'))
    expect(html).toContain('data-field-action="stop"')
    expect(render({ data: null, summary: testSummary, state: 'ready' }, true, true)).toContain('Calculated, not measured.')
    expect(render({ ...nothingYet, state: 'failed', reason: 'Calculation failed' }, true, true)).toContain('Try again')
    expect(render({ ...nothingYet, state: 'none' }, false, true)).toContain('This result is not stored, so it has no fields.')
  })
  it('holds the room of the places while the fields are on their way', () => {
    for (const state of [null, 'waiting', 'recording', 'calculating'] as const) {
      const html = render({ ...nothingYet, state })
      expect(html).toContain('They appear when the fields are calculated.')
      expect(placesPanel(html)).not.toContain('hidden')
    }
    const ready = render({ data: null, summary: testSummary, state: 'ready' })
    expect(ready).not.toContain('They appear when')
    expect(placesPanel(ready)).not.toContain('hidden')
  })
  it('hides the places of a result that has none', () => {
    for (const state of ['none', 'failed', 'refused'] as const) expect(placesPanel(render({ ...nothingYet, state }))).toContain('hidden')
    expect(placesPanel(render({ ...nothingYet, state: null }, false))).toContain('hidden')
  })
  it('has no board and no field ids while Lab is hidden, but keeps the scope', () => {
    const html = render({ data: null, summary: testSummary, state: 'ready' })
    expect(html).not.toMatch(/id="(lab-bench-board|field-)/)
    expect(html).toContain('id="lab-scope"')
  })
  it('puts the places before the scope on a desktop, as the Tab order needs', () => {
    const html = render({ data: null, summary: testSummary, state: 'ready' })
    const placesIndex = html.indexOf('id="lab-bench-places"')
    expect(placesIndex).toBeGreaterThan(-1)
    expect(placesIndex).toBeLessThan(html.indexOf('id="lab-scope"'))
  })
  it('marks the grid only while the places are shown', () => {
    expect(benchGrid(render({ ...nothingYet, state: 'waiting' }))).toContain('data-has-places')
    expect(benchGrid(render({ data: null, summary: testSummary, state: 'ready' }))).toContain('data-has-places')
    expect(benchGrid(render({ ...nothingYet, state: 'none' }))).not.toContain('data-has-places')
  })
  it('renders no divider before the bench is measured', () => {
    expect(render({ data: null, summary: testSummary, state: 'ready' })).not.toContain('role="separator"')
  })
  it('shows the height dividers only where the layout has a row for them', () => {
    const base = styles.slice(0, styles.indexOf('@media'))
    expect(base).toMatch(/#lab-board-height-resize \{ display: none;/)
    expect(base).toMatch(/#lab-places-height-resize \{ display: none;/)
    const phone = /@media \(max-width: 719px\) \{[\s\S]*?\n\}/.exec(styles)![0]
    const hidden = /([^\n]*) \{ display: none; \}/.exec(phone)![1]
    for (const id of ['lab-board-height-resize', 'lab-places-height-resize']) expect(hidden).toContain(`#${id}`)
  })
  it('lets resized events grow beyond their usual limit', () => {
    expect(styles).toMatch(/#lab-bench-events\[data-resized\] > #lab-events \{[^}]*max-height: none;/)
  })
  it('limits unsized events to the maximum of their divider from 720px on', () => {
    const desktop = /@media \(min-width: 720px\) \{[\s\S]*?\n\}/.exec(scopeStyles)![0]
    const { max } = labBenchEventsBounds({ containerWidth: 720, viewportWidth: 720 })
    expect(max).toBe(480)
    expect(desktop).toContain(`#lab-events { max-height: ${max}px; overflow-y: auto; }`)
  })
  it('gives the dividers inside the grid no flex gutter', () => {
    for (const id of ['lab-board-height-resize', 'lab-places-height-resize']) {
      const handle = source.split('\n').find(line => line.includes(`<ResizeHandle id="${id}"`))
      expect(handle).toBeDefined()
      expect(handle).not.toContain('flexGutter')
    }
  })
})
