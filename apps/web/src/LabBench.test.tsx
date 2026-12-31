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
const boardStyles = readFileSync(new URL('./FieldBoard.css', import.meta.url), 'utf8') as string
const scopeStyles = readFileSync(new URL('./LabScope.css', import.meta.url), 'utf8') as string
const source = import.meta.glob<string>('./LabBench.tsx', { query: '?raw', import: 'default', eager: true })['./LabBench.tsx']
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
    const scopeHandles = source.split('\n').filter(line => line.includes('<ResizeHandle id="lab-scope-height-resize"'))
    expect(scopeHandles).toHaveLength(2)
    expect(scopeHandles[0]).not.toContain('flexGutter')
    expect(scopeHandles[1]).toContain('flexGutter')
    for (const handle of scopeHandles) expect(handle).toContain('heir={STATUS_LINE}')
    expect(source).toContain("isCompactSideBySide ? 'Resize board height'")
  })
  it('uses separate row and scope height storage', () => {
    expect(source).toContain("'lab-scope-height-resize:row'")
    expect(source).toContain("'lab-scope-height-resize:scope'")
  })
  it('passes resized board height through the inner container', () => {
    expect(styles).toMatch(/\[data-height-resized\] #lab-bench-board \{[^}]*--h-board-canvas: 100%;/)
    expect(boardStyles).toContain('height: var(--h-board-canvas, clamp(')
    expect(boardStyles).toMatch(/@media \(max-width: 719px\)[\s\S]*height: clamp\(160px/)
  })
  it('captures focus during render before moving places or the height handle', () => {
    expect(source).toContain("const active = typeof document === 'undefined' ? null : document.activeElement as HTMLElement | null")
    expect(source).toContain('const focusedPlace = placesHost?.contains(active) ? active : null')
    expect(source).toContain("const isHeightHandleFocused = active?.id === 'lab-scope-height-resize'")
    expect(source).toContain('if (focusedPlace && document.activeElement !== focusedPlace) focusedPlace.focus({ preventScroll: true })')
    expect(source).toContain("if (isHeightHandleFocused) document.getElementById('lab-scope-height-resize')?.focus({ preventScroll: true })")
  })
  it('defines responsive bento layouts and sticky board', () => {
    for (const layout of ['compact', 'band', 'paired', 'plain']) expect(styles).toContain(`data-bench-layout='${layout}'`)
    expect(styles).toContain('@container (min-width: 1360px)')
    expect(styles).toContain('--lab-places-col: 300px')
    expect(styles).toContain('.lab-bench-places-body')
    const desktop = styles.slice(styles.indexOf('@container (min-width: 960px)'), styles.indexOf('@container (min-width: 1360px)'))
    expect(desktop).toMatch(/\.lab-bench-grid:is\([^\n]+\) \.lab-bench-board-col \{ display: block; grid-area: board; align-self: stretch; min-width: 0; min-height: 0; \}/)
    expect(desktop).toMatch(/\[data-height-resized\] \.lab-bench-board-col \{ height: 100%; \}/)
    expect(desktop).toMatch(/\[data-bench-layout='compact'\] \.lab-bench-board-col \{[^}]*position: sticky/)
    expect(desktop).toMatch(/:not\(\[data-height-resized\]\) #lab-bench-board \{[^}]*position: sticky/)
    expect(styles).toMatch(/\.field-places \{[^}]*align-self: stretch; align-content: start;/)
    expect(styles).toContain('#lab-bench-places { min-height: 300px; }')
    expect(styles).toContain('.lab-bench-pending { min-height: 258px; }')
    expect(styles).toContain("[data-bench-layout='paired'] #lab-bench-places { min-height: 380px; }")
  })
})
