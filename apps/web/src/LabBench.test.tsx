import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { testSummary, testView, type TestView } from './fieldTestView'
import type { LabReport } from './lab'
import { LabBench } from './LabBench'
import type { BenchBoard } from './LabBench'
import type { Project } from './types'
import type { LayoutView } from './useLayoutView'

vi.mock('./webGl', () => ({ hasWebGl: () => false }))

const report = { revision: 'r', settings: { bench: 'a' }, status: 'simulated', axis: 's', x: [0, 1e-6], traces: [{ name: 'out', unit: 'V', values: [0, 1] }], checks: [], events: [], limitations: [] } as unknown as LabReport
const project = { name: 'p', revision: 'r', history: [], jobs: [], design: { components: [], width: 50, height: 18 } } as unknown as Project
function render(view: TestView, canHaveFields = true, visible = false, result = report) {
  const board: BenchBoard = { field: testView(view), layout: { layers: [], points: [], isVisible: () => true, fillShown: () => true } as unknown as LayoutView, load: () => new Promise(() => {}), selected: '', onSelect: () => {}, selectedNet: '', chosenNet: '', onNet: () => {}, onPlaceNet: () => {}, onOpen: () => {}, onChangeLimit: () => {}, visible }
  return renderToStaticMarkup(<LabBench board={board} report={result} canHaveFields={canHaveFields} isStarting={false} storageKey="p" project={project} canRun onConnectGenerator={() => {}} />)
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
  it('puts the scope before the places before the width is measured', () => {
    const html = render({ data: null, summary: testSummary, state: 'ready' })
    const placesIndex = html.indexOf('id="lab-bench-places"')
    expect(placesIndex).toBeGreaterThan(-1)
    expect(html.indexOf('id="lab-scope"')).toBeLessThan(placesIndex)
  })
  it('classifies layouts from report data and field availability', () => {
    const ready = { data: null, summary: testSummary, state: 'ready' } as const
    const dc = (count: number) => ({ ...report, x: [0], traces: Array.from({ length: count }, (_, i) => ({ name: `v${i}`, unit: 'V', values: [1] })) })
    for (const result of [dc(3), dc(8), { ...report, x: [] }]) {
      expect(benchGrid(render(ready, true, false, result))).toContain('data-bench-layout="compact"')
    }
    for (const result of [report, dc(9)]) expect(benchGrid(render(ready, true, false, result))).toContain('data-bench-layout="band"')
    expect(benchGrid(render(ready, true, false, { ...report, events: [{ time_ms: 0, message: 'event' }] } as LabReport))).toContain('data-bench-layout="paired"')
    for (const state of ['none', 'refused', 'failed'] as const) {
      expect(benchGrid(render({ ...nothingYet, state }))).toContain('data-bench-layout="plain"')
    }
  })
  it('marks operating points before fields arrive regardless of bench layout', () => {
    const point = { ...report, x: [0], traces: Array.from({ length: 9 }, (_, i) => ({ name: `v${i}`, unit: 'V', values: [1] })) }
    expect(benchGrid(render({ ...nothingYet, state: 'waiting' }, true, false, point))).toContain('data-field-operating-point')
    expect(benchGrid(render({ ...nothingYet, state: 'waiting' }, true, false, report))).not.toContain('data-field-operating-point')
    expect(benchGrid(render({ ...nothingYet, state: 'waiting' }, true, false, { ...report, x: [] }))).not.toContain('data-field-operating-point')
  })
  it('marks the grid only while the places are shown', () => {
    expect(benchGrid(render({ ...nothingYet, state: 'waiting' }))).toContain('data-has-places')
    expect(benchGrid(render({ data: null, summary: testSummary, state: 'ready' }))).toContain('data-has-places')
    expect(benchGrid(render({ ...nothingYet, state: 'none' }))).not.toContain('data-has-places')
  })
  it('renders no divider before the bench is measured', () => {
    expect(render({ data: null, summary: testSummary, state: 'ready' })).not.toContain('role="separator"')
  })
})
