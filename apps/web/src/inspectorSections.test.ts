import { createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { describe, expect, it, vi } from 'vitest'
import { canShowFields, defaultInspectorOpen, readInspectorSections, showsSimulation, showsVisualization, takeRequest, useInspectorFolds } from './inspectorSections'
import { testView } from './fieldTestView'
import type { FieldRun } from './useFieldView'

const listed = (fields: FieldRun['fields']): FieldRun => ({ id: 'r1', revision: 'v1', created: '2026-01-01T12:00:00Z', settings: { bench: 'same' }, checks: { pass: 0, fail: 0, unknown: 0 }, fields })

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
  it('defaults project folds according to the situation', () => {
    expect(defaultInspectorOpen('project', { hasSimulation: false, hasSelection: false })).toBe(true)
    expect(defaultInspectorOpen('project', { hasSimulation: true, hasSelection: false })).toBe(false)
    expect(defaultInspectorOpen('connections', { hasSimulation: false, hasSelection: false })).toBe(false)
    expect(defaultInspectorOpen('simulation', { hasSimulation: true, hasSelection: true })).toBe(true)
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
    const wait = () => new Promise(resolve => setTimeout(resolve, 40))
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
