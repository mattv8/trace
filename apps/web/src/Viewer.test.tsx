// @ts-expect-error Node types are not installed in the web package.
import { readFileSync } from 'node:fs'
import { act, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest'
import { parseFieldData } from './fieldData'
import { FieldBoard } from './FieldBoard'
import { FieldTraces, olderNote } from './FieldTraces'
import { testView, type TestView } from './fieldTestView'
import { testLayout } from './layoutTestView'
import type { Project } from './types'
import type { Assets } from './useLayerAssets'
import Viewer, { overlayInsets, routeAnnouncement } from './Viewer'
import type { RoutedPathResult } from './types'
import { createTestPage } from './reactTestPage'

vi.mock('./webGl', () => ({ hasWebGl: () => true }))

const file = readFileSync(new URL('../../../tests/data/fields/plane-feed.trcf', import.meta.url))
const parsed = parseFieldData(file.buffer.slice(file.byteOffset, file.byteOffset + file.byteLength) as ArrayBuffer)
if (!parsed.ok) throw new Error(parsed.error)
const { data } = parsed
const component = { ref: 'J9', value: 'New', x: 5, y: 5, pins: {} }
const project = { name: 'p', revision: 'v2', history: ['v2', 'v1'], jobs: [], design: { components: [component], width: 50, height: 18 } } as unknown as Project
const withRenders = { ...project, jobs: [{ id: 'j', revision: 'v2', kind: 'preview', status: 'ready', files: ['pcb.svg'] }] } as unknown as Project
const older = 'Fields from Rev. 1, before the latest design change.'
const shared = { project, selected: '', onSelect: () => {}, load: () => new Promise<Blob>(() => {}), selectedNet: '', chosenNet: '', onNet: () => {}, onConnectGenerator: () => {}, onOpenResults: () => {}, canRun: true }
const viewer = (tab: string, more: TestView = {}, layers = testLayout().layers, shown = project) =>
  renderToStaticMarkup(<Viewer {...shared} project={shown} tab={tab} latest layout={testLayout({ layers })} field={testView({ data, ...more })} />)
const board = (more: TestView = {}) => renderToStaticMarkup(<FieldBoard {...shared} field={testView({ data, ...more })} layout={testLayout({ layers: [] })} visible mode="traces" onMode={() => {}} onPlaceNet={() => {}} onOpen={() => {}} onChangeLimit={() => {}} placesHost={null} />)
const times = (html: string, text: string) => html.split(text).length - 1
const drawer = (tab: string, more: TestView = {}) => renderToStaticMarkup(<Viewer {...shared} project={project} tab={tab} latest layersOpen layout={testLayout({ layers: [] })} field={testView({ data, ...more })} />)

it('reserves layers at the right on tablet and at the bottom on phone', () => {
  const canvas = { left: 0, top: 0, right: 768, bottom: 600, width: 768, height: 600 } as DOMRect
  const overlay = { left: 350, top: 80, right: 730, bottom: 500, width: 380, height: 420 } as DOMRect
  vi.stubGlobal('document', { getElementById: (id: string) => id === 'canvas-layers' ? { getBoundingClientRect: () => overlay } : null })
  try {
    vi.stubGlobal('window', { matchMedia: () => ({ matches: false }) })
    expect(overlayInsets(canvas)).toEqual({ top: 0, left: 0, right: 418, bottom: 0 })
    vi.stubGlobal('window', { matchMedia: () => ({ matches: true }) })
    expect(overlayInsets(canvas)).toEqual({ top: 0, left: 0, right: 0, bottom: 520 })
  } finally { vi.unstubAllGlobals() }
})

it('uses a compact model hidden note instead of an empty state', () => {
  const source = readFileSync(new URL('./Viewer.tsx', import.meta.url), 'utf8') as string
  expect(source).toContain('id="model-hidden-note" className="model-hidden-note"')
  expect(source).not.toContain('id="model-hidden-note" className="empty-state"')
})

it('forwards mounted board control clicks', async () => {
  const page = createTestPage()
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  Object.assign(page.globals.document, { getElementById: () => null })
  const startMeasure = vi.fn(), setFlipped = vi.fn()
  const root = createRoot(page.place as unknown as Element)
  try {
    await act(async () => { root.render(<Viewer {...shared} tab="PCB" latest layout={testLayout({ startMeasure, setFlipped })} />) })
    await act(async () => { page.press('Measure'); page.press('Bottom') })
    expect(startMeasure).toHaveBeenCalledOnce()
    expect(setFlipped).toHaveBeenCalledWith(true)
  } finally {
    await act(async () => { root.unmount() })
    vi.unstubAllGlobals()
  }
})

it('keeps the phone route badge outside the metadata row', () => {
  vi.stubGlobal('window', { matchMedia: () => ({ matches: true, addEventListener: () => {}, removeEventListener: () => {} }) })
  try {
    const route = { from_pad: 'U1.1', to_pad: 'C1.1', status: 'fail', geometry: null, return_path: { status: 'not_requested' } } as RoutedPathResult
    const html = renderToStaticMarkup(<Viewer {...shared} tab="PCB" latest layout={testLayout()} route={route} inspectorOpen />)
    expect(html).toMatch(/<\/span><\/span><span class="badge" data-status="fail">Fail<\/span>/)
  } finally { vi.unstubAllGlobals() }
})

it('announces a route clear only within the same project and revision without a selected net', () => {
  const route = { from_pad: 'U1.1', to_pad: 'C1.1' } as RoutedPathResult
  const previous = { route, name: 'p', revision: 'v1' }
  const current = { route: null, name: 'p', revision: 'v1', selectedNet: '' }
  expect(routeAnnouncement(previous, current)).toBe('Route cleared')
  expect(routeAnnouncement(previous, { ...current, name: 'other' })).toBeNull()
  expect(routeAnnouncement(previous, { ...current, revision: 'v2' })).toBeNull()
  expect(routeAnnouncement(previous, { ...current, selectedNet: 'GND' })).toBeNull()
})

describe('a result of an older revision', () => {
  beforeAll(() => { vi.stubGlobal('window', { matchMedia: () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }) }) })
  afterAll(() => vi.unstubAllGlobals())

  it('is named once in Layout and 3D View, with and without renders', () => {
    for (const html of [viewer('PCB', {}, []), viewer('PCB', {}, undefined, withRenders), viewer('3D', {}, []), viewer('PCB', { data: null, state: 'waiting' }, [])]) expect(times(html, older)).toBe(1)
  })
  it('is drawn in Layout without the diagram of the newer design', () => {
    const html = viewer('PCB', {}, [])
    expect(html).toContain('class="field-stage"')
    expect(html).not.toContain('J9')
    expect(html).not.toContain('No renders for this revision')
    expect(html).not.toContain('Design diagram')
  })
  it('leaves a design without renders and without results as it was', () => {
    const html = viewer('PCB', { result: null, state: null, data: null }, [])
    expect(html).not.toContain(older)
    expect(html).toContain('J9')
    expect(html).toContain('No renders for this revision')
  })
  it('is not said of a result of the shown revision', () => {
    expect(viewer('PCB', { result: { ...testView().result!, revision: 'v2' } }, undefined, withRenders)).not.toContain('before the latest design change')
  })
  it('has no text about renders on its copper in Lab', () => {
    expect(times(board(), older)).toBe(1)
    expect(board()).not.toContain('No renders for this revision')
    expect(board({ data: null, state: 'waiting' })).toContain('No renders for this revision')
  })
  it('says from the beginning, above the board and once, that there are no renders', () => {
    const result = { ...testView().result!, revision: 'v2' }
    for (const more of [{ result }, { result, data: null, summary: null, state: 'waiting' as const }]) {
      expect(board(more)).toMatch(/<p class="banner field-board-note" data-tone="info">No renders for this revision/)
      expect(times(board(more), 'No renders for this revision')).toBe(1)
    }
  })
  it('offers no track, pad or via of the shown board as a target', () => {
    const newBoard = { tracks: [{ net: 'NEW', layer: 'F.Cu', width: 0.3, d: 'M1 1L9 1' }], pads: [{ ref: 'J9', number: '1', net: 'NEW', layers: ['F.Cu'], x: 20, y: 5, d: 'M7 7' }], vias: [], parts: [], zones: [] }
    const assets = { board: newBoard, viewBox: [0, 0, 50, 18], assets: {}, states: {} } as unknown as Assets
    const traces = (isOlder: boolean) => renderToStaticMarkup(<FieldTraces {...shared} field={testView({ data })} picture={null} assets={assets} layout={testLayout()} components={[]} viewport={{ zoom: 1, x: 0, y: 0 }} onMark={() => {}} showSelection isOlder={isOlder} />)
    expect(traces(false)).toContain('M1 1L9 1')
    expect(traces(true)).not.toContain('M1 1L9 1')
  })
  it('hides KiCad only in words where it is hidden in the picture', () => {
    const hidden = "KiCad's model is hidden"
    expect(viewer('PCB', {}, undefined, withRenders)).toContain(hidden.replace("'", '&#x27;'))
    for (const html of [viewer('PCB', { data: null, state: 'waiting' }, undefined, withRenders), viewer('PCB', {}, []), viewer('3D', {}, [])]) {
      expect(times(html, older)).toBe(1)
      expect(html).not.toContain('model is hidden')
    }
  })
  it('is called older only if it is', () => {
    const shown = { revision: 'v2', history: ['v3', 'v2', 'v1'] }
    expect(olderNote('v1', shown, false)).toBe(older)
    expect(olderNote('v3', shown, false)).toBe('Fields from Rev. 3. The design shown is Rev. 2.')
    expect(olderNote('gone', shown, true)).toBe("Fields from Unlisted revision. The design shown is Rev. 2. KiCad's model is hidden because it shows another revision.")
  })
})

describe('a result of the shown revision without renders', () => {
  const current = { result: { ...testView().result!, revision: 'v2' } }
  it('is drawn in Layout, with the text about renders beside the canvas', () => {
    const html = viewer('PCB', current, [])
    expect(html).toContain('class="field-stage"')
    expect(html).not.toContain('Design diagram')
    expect(html).not.toContain('Loading render')
    expect(times(html, 'No renders for this revision.')).toBe(1)
    expect(html).not.toContain('class="viewer-notice"')
  })
  it('has the text beside the canvas in Lab too', () => {
    const html = board(current)
    expect(times(html, 'No renders for this revision')).toBe(1)
    expect(html).not.toContain('class="viewer-notice"')
  })
})

describe('canvas render status', () => {
  const render = (state: 'outdated' | 'missing' | 'failed' | 'queued' | 'running' | 'ready' | 'idle', options: { canRun?: boolean; latest?: boolean; renderStarting?: boolean; unreachable?: boolean } = {}) =>
    renderToStaticMarkup(<Viewer {...shared} tab="Schematic" latest layout={testLayout()} renderState={state} onUpdateRenders={() => {}} {...options} />)
  it('shows actionable writer and static viewer pills without reload icons', () => {
    const writer = render('outdated')
    expect(writer).toContain('class="render-update viewer-render-update"')
    expect(writer).toContain('aria-label="Render out of date, update renders for p"')
    expect(writer.match(/<button id="viewer-render-update".*?<\/button>/)?.[0]).not.toContain('<svg')
    expect(render('missing', { canRun: false })).toContain('<span id="viewer-render-update" class="viewer-render-pill"')
    expect(render('failed', { unreachable: true })).toContain('title="Can’t reach server"')
  })
  it('shows progress and hides the pill for current, idle, and older revisions', () => {
    for (const state of ['queued', 'running'] as const) {
      expect(render(state)).toMatch(/id="viewer-render-update".*?class="spinner"/)
    }
    expect(render('outdated', { renderStarting: true })).toContain('data-viewer-render-update="queued"')
    for (const state of ['ready', 'idle'] as const) expect(render(state)).not.toContain('id="viewer-render-update"')
    expect(render('outdated', { latest: false })).not.toContain('id="viewer-render-update"')
  })
})

describe('the drawer of Layout and 3D View', () => {
  it('links to Visualization in the inspector while a run is on display', () => {
    for (const tab of ['PCB', '3D']) {
      const html = drawer(tab)
      expect(html).toContain('id="view-open-visualization"')
      expect(html).toContain('Visualization settings in Inspect')
    }
  })
  it.each([
    ['without a run', { result: null, state: null, data: null }],
    ['for a run whose fields failed', { state: 'failed', data: null, summary: undefined }],
    ['for a run that can have none', { state: 'refused', data: null, summary: undefined }],
  ] as [string, TestView][])('has no link %s, as the inspector has no such section', (_, view) => {
    expect(drawer('3D', view)).not.toContain('view-open-visualization')
  })
})

describe('canvas tools', () => {
  it('renders the controls, status, and open layers panel', () => {
    const html = drawer('3D')
    for (const id of ['canvas-tools', 'objects-trigger', 'layers-trigger', 'canvas-layers', 'canvas-status', 'view-open-visualization']) expect(html).toContain(`id="${id}"`)
    expect(html.indexOf('id="canvas-layers"')).toBeGreaterThan(html.indexOf('data-viewer-canvas='))
  })
  it('offers schematic layers for a fallback diagram but not a KiCad SVG', () => {
    const fallback = renderToStaticMarkup(<Viewer {...shared} tab="Schematic" latest layersOpen layout={testLayout({ layers: [] })} />)
    const rendered = { ...project, jobs: [{ id: 'j', revision: 'v2', kind: 'preview', files: ['schematic.svg'] }] } as unknown as Project
    const loading = renderToStaticMarkup(<Viewer {...shared} project={rendered} tab="Schematic" latest layersOpen layout={testLayout({ layers: [] })} />)
    expect(fallback).toContain('id="layers-trigger"')
    expect(loading).not.toContain('id="layers-trigger"')
  })
})
