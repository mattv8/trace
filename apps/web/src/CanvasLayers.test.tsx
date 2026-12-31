import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { CanvasLayers, type CanvasLayersProps } from './CanvasLayers'
import { Visualization } from './Visualization'
import { testView } from './fieldTestView'
import { testLayout } from './layoutTestView'

function props(more: Partial<CanvasLayersProps> = {}): CanvasLayersProps {
  return { tab: '3D', field: testView(), canRun: true, layout: testLayout(), layerStates: {}, latest: true,
    layered: false, fallback: false, hasGlb: true, modelFailed: false, isOlder: false,
    showNets: true, showRefs: true, showSelection: true, onShowNets: () => {}, onShowRefs: () => {},
    onShowSelection: () => {}, onRetryLayer: () => {}, onClose: () => {}, ...more }
}
const render = (more: Partial<CanvasLayersProps> = {}) => renderToStaticMarkup(<CanvasLayers {...props(more)} />)

describe('CanvasLayers', () => {
  it('shows copper rows only while the overlay is on', () => {
    expect(render()).toContain('data-layer="F.Cu"')
    const off = render({ field: testView({ shownIn: () => false }) })
    expect(off).toContain('data-layer-group="copper"')
    expect(off).not.toContain('data-layer="F.Cu"')
    expect(off).toContain('data-model-layer="board"')
  })
  it('distinguishes no results from a failed run', () => {
    expect(render({ field: testView({ result: null }), onOpenLab: () => {} })).toContain('id="layers-open-lab"')
    const failed = render({ field: testView({ state: 'failed' }), onOpenSimulation: () => {} })
    expect(failed).toContain('id="layers-open-simulation"')
    expect(failed).not.toContain('data-layer-group="copper"')
  })
  it('disables older models and omits unavailable models', () => {
    expect(render({ isOlder: true })).toMatch(/aria-label="Show Board"[^>]*disabled/)
    expect(render({ hasGlb: false, modelFailed: true })).not.toContain('data-model-layer=')
    expect(render({ hasGlb: false })).not.toContain('data-model-layer=')
  })
  it('offers Lab for refused-only runs', () => {
    const runs = [{ id: 'refused', fields: 'refused' }] as unknown as ReturnType<typeof testView>['runs']
    const html = render({ field: testView({ result: null, runs }), onOpenLab: () => {}, onOpenSimulation: () => {} })
    expect(html).toContain('This run has no copper results.')
    expect(html).toContain('id="layers-open-lab"')
    expect(html).not.toContain('id="layers-open-simulation"')
  })
  it('renders layout controls and schematic fallback', () => {
    const layout = render({ tab: 'PCB', layered: true })
    expect(layout).toContain('id="layer-panel"')
    expect(layout).toContain('id="layers-simulation-shown"')
    expect(layout).toContain('Selection highlight')
    const schematic = render({ tab: 'Schematic', fallback: true })
    expect(schematic).toContain('Net lines')
    expect(schematic).toContain('Ref labels')
    expect(schematic).toContain('Selection highlight')
    expect(schematic).not.toContain('id="layers-simulation-shown"')
    const modelFallback = render({ tab: '3D', fallback: true })
    for (const label of ['Net lines', 'Ref labels', 'Selection highlight']) expect(modelFallback).toContain(label)
  })
  it('shows simulation marks only while the overlay is shown', () => {
    const html = render({ field: testView({ shownIn: () => false }) })
    expect(html).not.toContain('data-canvas-layer-mark=')
    expect(render()).toContain('data-canvas-layer-mark="flow"')
    expect(html).not.toMatch(/aria-label="Show Board"[^>]*disabled/)
  })
  it('does not collide with Visualization identifiers or radio names', () => {
    const field = testView()
    const html = renderToStaticMarkup(<><CanvasLayers {...props({ field })} /><Visualization field={field} tab="3D" hasKicad /></>)
    const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map(match => match[1])
    expect(new Set(ids).size).toBe(ids.length)
    expect([...html.matchAll(/name="field-result"/g)].length).toBeGreaterThan(0)
    expect(render()).not.toContain('name="field-result"')
  })
})
