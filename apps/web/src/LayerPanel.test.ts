import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { LayerPanel } from './LayerPanel'
import { layerGroups, type LayoutLayer } from './layoutView'
import type { LayoutView } from './useLayoutView'
import { testLayout } from './layoutTestView'

const layers: LayoutLayer[] = [
  { name: 'Edge.Cuts', file: 'edge', group: 'board' },
  { name: 'F.Cu', file: 'front', group: 'top', noFillFile: 'front-nofill' },
  { name: 'In1.Cu', file: 'inner', group: 'inner', noFillFile: 'inner-nofill' },
  { name: 'B.Cu', file: 'back', group: 'bottom' },
  { name: 'F.Fab', file: 'fab', group: 'documentation' },
]

function fakeView(overrides: Partial<LayoutView> = {}): LayoutView {
  return testLayout({
    layers, groups: layerGroups(layers), legacy: false, isVisible: () => true, setVisible: vi.fn(),
    preset: 'copper', applyPreset: vi.fn(), fillShown: () => false, setFills: vi.fn(), fillLayers: ['F.Cu', 'In1.Cu'],
    focus: null, toggleFocus: vi.fn(), stepFocus: vi.fn(), clearFocus: vi.fn(), canFlip: true, flipped: false, setFlipped: vi.fn(),
    labels: true, setLabels: vi.fn(), measuring: false, points: [], startMeasure: vi.fn(), addPoint: vi.fn(),
    stopMeasure: vi.fn(), reset: vi.fn(), ...overrides,
  })
}

function render(view = fakeView(), states = {}, latest = true) {
  return renderToStaticMarkup(createElement(LayerPanel, { view, states, latest, onRetry: vi.fn() }))
}

describe('LayerPanel', () => {
  it('omits the heading in embedded mode while retaining reset', () => {
    const html = render()
    expect(html).not.toContain('<h3>Layers</h3>')
    expect(html).toContain('Reset view')
  })
  it('renders presets, ordered groups, hooks and display controls', () => {
    const html = render()
    expect(html).toContain('aria-pressed="true">Copper')
    expect(html).toContain('aria-pressed="false">All')
    const groups = ['board', 'top', 'inner', 'bottom', 'documentation'].map(id => html.indexOf(`data-layer-group="${id}"`))
    expect(groups.every(index => index >= 0)).toBe(true)
    expect(groups).toEqual([...groups].sort((a, b) => a - b))
    expect(html).toContain('id="layer-list"')
    expect(html).toContain('id="display-options"')
    expect(html).toContain('data-layer="F.Cu"')
    expect(html).toContain('aria-label="Show Top layers"')
    expect(html).toContain('aria-label="Focus F.Cu"')
    expect(html).toContain('aria-label="Show F.Cu"')
    expect(html).toContain('Reference labels')
    expect(html).toContain('Plane fills')
    expect(html).toContain('aria-label="Show In1.Cu plane fill"')
    expect(html).not.toContain('aria-label="Show B.Cu plane fill"')
  })

  it('shows empty, failed and loading states', () => {
    const html = render(fakeView(), { 'F.Cu': { status: 'empty' }, 'B.Cu': { status: 'failed' }, 'In1.Cu': { status: 'loading' } })
    expect(html).toContain('aria-disabled="true"')
    expect(html).toContain('aria-describedby="layer-status-F.Cu"')
    expect(html).toContain('>Empty</span>')
    expect(html).toContain('>Failed</span>')
    expect(html).toContain('aria-label="Retry B.Cu"')
    expect(html).toContain('class="spinner"')
    expect(html).not.toContain('aria-label="Show F.Cu"')
  })

  it('shows the appropriate legacy note and omits unavailable fills', () => {
    const view = fakeView({ legacy: true, fillLayers: [] })
    expect(render(view)).toContain('This render has fewer layers. Update renders to see them all.')
    const html = render(view, {}, false)
    expect(html).toContain('Renders for this revision have fewer layers.')
    expect(html).not.toContain('Plane fills')
    expect(html).not.toContain('plane fill')
  })

  it('starts a 32-layer inner group collapsed', () => {
    const inner: LayoutLayer[] = Array.from({ length: 32 }, (_, index) => ({ name: `In${index + 1}.Cu`, file: 'inner', group: 'inner' }))
    const html = render(fakeView({ layers: inner, groups: layerGroups(inner), fillLayers: [] }))
    expect(html).toContain('aria-expanded="false"')
    expect(html).toContain('>32</span>')
    expect(html).not.toContain('data-layer="In1.Cu"')
  })

  it('hides presets with no matching layers', () => {
    const onlyTop = layers.filter(layer => layer.name === 'F.Fab')
    const html = render(fakeView({ layers: onlyTop, groups: layerGroups(onlyTop), fillLayers: [] }))
    expect(html).toContain('>All</button>')
    expect(html).not.toContain('>Copper</button>')
    expect(html).not.toContain('>Top</button>')
    expect(html).not.toContain('>Bottom</button>')
  })
})
