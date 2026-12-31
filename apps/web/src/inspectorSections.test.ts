import { createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { describe, expect, it, vi } from 'vitest'
import { canShowFields, defaultInspectorOpen, escapeAction, inspectorSectionNames, readInspectorSections, showsSimulation, showsVisualization, takeRequest, useInspectorFolds } from './inspectorSections'
import { testView } from './fieldTestView'
import { someTasks } from './reactTestPage'
import type { FieldRun } from './useFieldView'
import { routeForTab } from './routedPathUi'
import type { RoutedPathResult } from './types'

const listed = (fields: FieldRun['fields']): FieldRun => ({ id: 'r1', revision: 'v1', created: '2026-01-01T12:00:00Z', settings: { bench: 'same' }, checks: { pass: 0, fail: 0, unknown: 0 }, fields })

it('only lets the Layout route participate in Escape and Inspector', () => {
  const route = {} as RoutedPathResult
  const state = { focusedObjects: false, hasRoute: false, hasSelectedNet: false, hasSelection: false, objectsOpen: false, closeInspector: false }
  expect(escapeAction({ ...state, hasRoute: !!routeForTab('PCB', route) })).toBe('route')
  expect(escapeAction({ ...state, hasRoute: !!routeForTab('Checks', route) })).toBeNull()
  expect(routeForTab('PCB', route)).toBe(route)
})

it('dismisses the focused panel, route, net, selection, then drawers and inspector', () => {
  const all = { focusedObjects: true, hasRoute: true, hasSelectedNet: true, hasSelection: true, objectsOpen: true, closeInspector: true }
  expect(escapeAction(all)).toBe('objects')
  const unfocused = { ...all, focusedObjects: false }
  expect(escapeAction(unfocused)).toBe('route')
  expect(escapeAction({ ...unfocused, hasRoute: false })).toBe('net')
  expect(escapeAction({ ...unfocused, hasRoute: false, hasSelectedNet: false })).toBe('selection')
  const noSelection = { ...unfocused, hasRoute: false, hasSelectedNet: false, hasSelection: false }
  expect(escapeAction(noSelection)).toBe('objects')
  expect(escapeAction({ ...noSelection, objectsOpen: false })).toBe('inspector')
  expect(escapeAction({ ...noSelection, objectsOpen: false, closeInspector: false })).toBeNull()
})

it('dismisses Layers after focused Objects and before other canvas state', () => {
  const all = { focusedObjects: true, layersOpen: true, hasRoute: true, hasSelectedNet: true, hasSelection: true, objectsOpen: true, closeInspector: true }
  expect(escapeAction(all)).toBe('objects')
  expect(escapeAction({ ...all, focusedObjects: false })).toBe('layers')
  const withoutLayers = { ...all, focusedObjects: false, layersOpen: false }
  expect(escapeAction(withoutLayers)).toBe('route')
  expect(escapeAction({ ...withoutLayers, hasRoute: false })).toBe('net')
  expect(escapeAction({ ...withoutLayers, hasRoute: false, hasSelectedNet: false })).toBe('selection')
  const noSelection = { ...withoutLayers, hasRoute: false, hasSelectedNet: false, hasSelection: false }
  expect(escapeAction(noSelection)).toBe('objects')
  expect(escapeAction({ ...noSelection, objectsOpen: false })).toBe('inspector')
})

describe('field sections', () => {
  it('shows a picture for a run that has fields or is calculating them', () => {
    for (const state of ['ready', 'waiting', 'recording', 'calculating'] as const) expect(canShowFields(state, undefined, false)).toBe(true)
    for (const state of ['none', 'failed', 'refused'] as const) expect(canShowFields(state, 'ready', true)).toBe(false)
  })
  it('decides by the listed state while the answer about the run is missing', () => {
    expect(canShowFields(null, 'failed', true)).toBe(false)
    expect(canShowFields(null, 'refused', true)).toBe(false)
    expect(canShowFields(null, 'none', true)).toBe(true)
    expect(canShowFields(null, 'none', false)).toBe(false)
    expect(canShowFields(null, 'ready', false)).toBe(true)
    expect(canShowFields(null, 'calculating', false)).toBe(true)
    expect(canShowFields(null, undefined, false)).toBe(true)
  })
  it('shows the simulation for a run on display, or one of the runs that is not refused', () => {
    expect(showsSimulation(testView({ result: null, runs: [listed('refused')] }))).toBe(false)
    expect(showsSimulation(testView({ result: null, runs: [listed('none')] }))).toBe(true)
    expect(showsSimulation(testView({ runs: [listed('refused')] }))).toBe(true)
  })
  it('shows the visualization only for a run on display that can show fields', () => {
    expect(showsVisualization(testView({ result: null }), true)).toBe(false)
    expect(showsVisualization(testView({ state: 'failed' }), true)).toBe(false)
    expect(showsVisualization(testView({ state: null, runs: [listed('failed')] }), true)).toBe(false)
    expect(showsVisualization(testView({ state: null, runs: [listed('none')] }), false)).toBe(false)
    expect(showsVisualization(testView({ state: null, runs: [listed('none')] }), true)).toBe(true)
  })
})

describe('requests to the inspector', () => {
  it('answers each request once', () => {
    const answered = new WeakSet<object>()
    const request = {}
    expect(takeRequest(null, answered)).toBe(false)
    expect(takeRequest(request, answered)).toBe(true)
    expect(takeRequest(request, answered)).toBe(false)
    expect(takeRequest({}, answered)).toBe(true)
  })
})

describe('inspector folds', () => {
  it('lists Checks and BOM between Net and Status, folded in every situation', () => {
    const order: readonly string[] = inspectorSectionNames
    expect(order.slice(order.indexOf('net'), order.indexOf('status') + 1)).toEqual(['net', 'checks', 'bom', 'status'])
    for (const hasSimulation of [false, true]) for (const hasSelection of [false, true]) {
      expect(defaultInspectorOpen('checks', { hasSimulation, hasSelection })).toBe(false)
      expect(defaultInspectorOpen('bom', { hasSimulation, hasSelection })).toBe(false)
    }
  })
  it('lists Run details first, open in every situation', () => {
    expect(inspectorSectionNames[0]).toBe('labRun')
    for (const hasSimulation of [false, true]) for (const hasSelection of [false, true]) {
      expect(defaultInspectorOpen('labRun', { hasSimulation, hasSelection })).toBe(true)
    }
  })
  it('defaults Status like Project in every situation', () => {
    for (const hasSimulation of [false, true]) for (const hasSelection of [false, true]) {
      const situation = { hasSimulation, hasSelection }
      expect(defaultInspectorOpen('status', situation)).toBe(defaultInspectorOpen('project', situation))
    }
    expect(inspectorSectionNames.indexOf('status')).toBe(inspectorSectionNames.indexOf('project') - 1)
  })
  it('defaults project folds according to the situation', () => {
    expect(defaultInspectorOpen('project', { hasSimulation: false, hasSelection: false })).toBe(true)
    expect(defaultInspectorOpen('project', { hasSimulation: true, hasSelection: false })).toBe(false)
    expect(defaultInspectorOpen('connections', { hasSimulation: false, hasSelection: false })).toBe(false)
    expect(defaultInspectorOpen('simulation', { hasSimulation: true, hasSelection: true })).toBe(true)
  })
  it('lists the route between validity and the component, open by default', () => {
    const order = [...inspectorSectionNames]
    expect(order.indexOf('route')).toBe(order.indexOf('validity') + 1)
    expect(order.indexOf('route')).toBe(order.indexOf('component') - 1)
    expect(defaultInspectorOpen('route', { hasSimulation: false, hasSelection: false })).toBe(true)
    expect(defaultInspectorOpen('route', { hasSimulation: true, hasSelection: true })).toBe(true)
  })
  it('folds Project and Revisions by default while a route is shown', () => {
    const shownRoute = { hasSimulation: false, hasSelection: true }
    expect(defaultInspectorOpen('project', shownRoute)).toBe(false)
    expect(defaultInspectorOpen('revisions', shownRoute)).toBe(false)
  })
  it('handles unavailable storage', () => {
    expect(readInspectorSections('missing')).toEqual({})
  })
  it('keeps only boolean decisions from stored data', () => {
    vi.stubGlobal('localStorage', { getItem: () => '{"project":true,"net":"yes","other":false}' })
    expect(readInspectorSections('key')).toEqual({ project: true })
    vi.stubGlobal('localStorage', { getItem: () => 'nonsense' })
    expect(readInspectorSections('key')).toEqual({})
    vi.unstubAllGlobals()
  })
  it('remembers a decision even when its default changes', async () => {
    const stored = new Map<string, string>()
    const document = { nodeType: 9, addEventListener: () => {}, activeElement: null }
    const place = { nodeType: 1, addEventListener: () => {}, ownerDocument: document, tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml' }
    vi.stubGlobal('window', { document, HTMLIFrameElement: class {} })
    vi.stubGlobal('document', document)
    vi.stubGlobal('localStorage', { getItem: (key: string) => stored.get(key) ?? null, setItem: (key: string, value: string) => stored.set(key, value) })
    const root = createRoot(place as unknown as Element)
    let hasSimulation = false
    let folds!: ReturnType<typeof useInspectorFolds>
    const Reader = () => { folds = useInspectorFolds('key', { hasSimulation, hasSelection: false }); return null }
    const wait = someTasks
    try {
      root.render(createElement(Reader))
      await wait()
      expect(folds.isOpen('project')).toBe(true)
      folds.setOpen('project', true)
      await wait()
      hasSimulation = true
      root.render(createElement(Reader))
      await wait()
      expect(folds.isOpen('project')).toBe(true)
      expect(JSON.parse(stored.get('key')!)).toEqual({ project: true })
    } finally {
      root.unmount()
      await wait()
      vi.unstubAllGlobals()
    }
  })
})
