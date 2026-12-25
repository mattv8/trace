import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { testSummary, testView } from './fieldTestView'
import type { LabReport } from './lab'
import { LabBench } from './LabBench'
import type { BenchBoard } from './LabBench'
import type { Project } from './types'
import type { FieldView } from './useFieldView'
import type { LayoutView } from './useLayoutView'

vi.mock('./webGl', () => ({ hasWebGl: () => false }))

const report = { revision: 'r', settings: { bench: 'a' }, status: 'simulated', axis: 's', x: [0, 1e-6], traces: [{ name: 'out', unit: 'V', values: [0, 1] }], checks: [], events: [], limitations: [] } as unknown as LabReport
const project = { name: 'p', revision: 'r', jobs: [], design: { components: [], width: 50, height: 18 } } as unknown as Project
function render(view: Partial<FieldView>, canHaveFields = true) {
  const board: BenchBoard = { field: testView(view), layout: { layers: [], isVisible: () => true, fillShown: () => true } as unknown as LayoutView, load: () => new Promise(() => {}), selected: '', onSelect: () => {}, selectedNet: '', chosenNet: '', onNet: () => {}, onPlaceNet: () => {}, onOpen: () => {}, visible: false }
  return renderToStaticMarkup(<LabBench board={board} report={report} canHaveFields={canHaveFields} storageKey="p" project={project} canRun onConnectGenerator={() => {}} />)
}
const placesPanel = (html: string) => /<div id="lab-bench-places"[^>]*>/.exec(html)![0]
const nothingYet = { data: null, summary: null }

describe('LabBench', () => {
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
})
