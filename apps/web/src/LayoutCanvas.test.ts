import { describe, expect, it } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { LayoutCanvas, layerOpacity, layerFile, clipToBoard, snapPoint, labelVisible, netShapes, routeShapes, hiddenRouteLayers } from './LayoutCanvas'
import type { LayoutView } from './useLayoutView'
import type { BoardGeometry } from './boardGeometry'
import type { RoutedPathResult, RoutedPathSegment } from './types'
import { planAssetEntries } from './useLayerAssets'
import { testLayout } from './layoutTestView'

const segment = (layer: string, kind?: 'overlap_bridge'): RoutedPathSegment => ({ from_mm: [1, 1], to_mm: [4, 1], layer, width_mm: 0.2, ...(kind ? { kind } : {}) })
const routeOf = (changes: Partial<RoutedPathResult> = {}): RoutedPathResult => ({
  rule_id: 'decouple', from_pad: 'U17.3', to_pad: 'C33.1', net: 'VDD', status: 'fail', reason: null,
  length_mm: 14.2, via_count: 1, layer_changes: 1, layers: ['F.Cu', 'B.Cu'], limits: { max_length_mm: 10, max_vias: 0 },
  geometry: {
    segments: [segment('F.Cu'), segment('B.Cu', 'overlap_bridge')],
    vias: [{ at_mm: [2, 2], diameter_mm: 0.6, drill_mm: 0.3 }],
    pads: [{ ref: 'U17', pin: '3', at_mm: [1, 1], layer: 'F.Cu' }, { ref: 'C33', pin: '1', at_mm: [4, 1], layer: 'F.Cu' }],
  },
  return_path: { status: 'reported', target: { plane: { net: 'GND', layer: 'In2.Cu' } }, access_length_mm: 0.5, via_count: 1, layer_changes: 1, layers: ['In2.Cu'], geometry: { segments: [segment('B.Cu')], vias: [], pads: [{ ref: 'C33', pin: '2', at_mm: [4, 2], layer: 'F.Cu' }] } },
  revision: 'r2', ...changes,
})

describe('layout canvas decisions', () => {
  it('keeps existing entries when another file arrives', () => {
    const first = { identity: 'job', theme: 'dark' as const }
    const second = { identity: 'job', theme: 'dark' as const }
    const plan = planAssetEntries({ a: first, b: second }, ['a', 'b', 'c'], 'job', 'dark')
    expect(plan.keep.a).toBe(first)
    expect(plan.keep.b).toBe(second)
    expect(plan.add).toEqual(['c'])
    expect(plan.drop).toEqual([])
  })
  it('replaces entries for theme or identity changes', () => {
    const entries = { a: { identity: 'job', theme: 'dark' as const } }
    expect(planAssetEntries(entries, ['a'], 'job', 'light')).toEqual({
      keep: {}, add: ['a'], drop: [entries.a],
    })
    expect(planAssetEntries(entries, [], 'new-job', 'dark')).toEqual({
      keep: {}, add: [], drop: [entries.a],
    })
    expect(planAssetEntries(entries, ['a'], 'new-job', 'dark')).toEqual({
      keep: {}, add: ['a'], drop: [entries.a],
    })
  })
  it('chooses the requested fill variant', () => {
    const layer = { name: 'F.Cu', file: 'fill.svg', noFillFile: 'outline.svg', group: 'top' as const }
    expect(layerFile(layer, false)).toBe('outline.svg')
    expect(layerFile(layer, true)).toBe('fill.svg')
  })
  it('prioritizes net dimming over focus and layer opacity', () => {
    expect(layerOpacity('F.Mask', null, false)).toBe(0.6)
    expect(layerOpacity('F.Cu', 'B.Cu', false)).toBe(0.2)
    expect(layerOpacity('Edge.Cuts', 'B.Cu', false)).toBe(1)
    expect(layerOpacity('B.Cu', 'B.Cu', true)).toBe(0.18)
    expect(layerOpacity('F.Paste', null, false)).toBe(0.6)
    expect(layerOpacity('F.Cu', null, false)).toBe(1)
    expect(layerOpacity('B.Cu', 'B.Cu', false)).toBe(1)
    expect(layerOpacity('Edge.Cuts', null, true)).toBe(0.18)
  })
  it('snaps only within the screen-space threshold', () => {
    expect(snapPoint({ x: 1, y: 1 }, [{ x: 2, y: 1 }], 4)).toEqual({ x: 2, y: 1 })
    expect(snapPoint({ x: 1, y: 1 }, [{ x: 4, y: 1 }], 4)).toEqual({ x: 1, y: 1 })
    expect(snapPoint({ x: 1, y: 1 }, [{ x: 3, y: 1 }], 4)).toEqual({ x: 3, y: 1 })
    expect(snapPoint({ x: 1, y: 1 }, [{ x: 2, y: 1 }, { x: 1.5, y: 1 }], 4)).toEqual({ x: 1.5, y: 1 })
    expect(snapPoint({ x: 1, y: 1 }, [], 4)).toEqual({ x: 1, y: 1 })
  })
  it('keeps selected labels and hides oversized others', () => {
    expect(labelVisible(false, true, 100, 1)).toBe(true)
    expect(labelVisible(true, false, 100, 1)).toBe(false)
    expect(labelVisible(false, false, 1, 100)).toBe(false)
    expect(labelVisible(true, false, 1, 1)).toBe(true)
    expect(labelVisible(true, false, 2, 1)).toBe(false)
  })
})

describe('layout canvas rendering', () => {
  const layers = [
    { name: 'F.Cu', file: 'f.svg', group: 'top' as const },
    { name: 'B.Cu', file: 'b.svg', group: 'bottom' as const },
    { name: 'Edge.Cuts', file: 'edge.svg', group: 'board' as const },
  ]
  const board: BoardGeometry = {
    tracks: [{ net: 'GND', layer: 'B.Cu', width: 0.3, d: 'M 1 1 L 2 2' }],
    pads: [], vias: [], zones: [], parts: [],
  }
  const makeView = (changes: Partial<LayoutView> = {}) => testLayout({
    layers, isVisible: (name: string) => name !== 'B.Cu', fillShown: () => false,
    focus: null, flipped: false, labels: false, measuring: false, points: [],
    ...changes,
  })
  const asset = { url: 'blob:test', empty: false, adapted: false }
  const render = (view: LayoutView, selectedNet: string | null = null, withBoard = true) => renderToStaticMarkup(createElement(LayoutCanvas, {
    view, selectedNet, selected: 'R1', showSelection: true, highlightedRefs: [], zoom: 1,
    onSelect: () => {}, onNet: () => {},
    components: [{ ref: 'R1', value: '10k', footprint: '', x: 5, y: 6, rotation: 0, pins: {} }],
    assets: { states: {}, assets: { 'F.Cu': asset, 'B.Cu': asset, 'Edge.Cuts': asset }, board: withBoard ? board : undefined, viewBox: [0, 0, 20, 10], adapted: false, retry: () => {} },
  }))
  it('draws focused hidden layer immediately before board edge', () => {
    const html = render(makeView({ focus: 'B.Cu' }))
    expect(html.indexOf('data-layer-image=\"F.Cu\"')).toBeLessThan(html.indexOf('data-layer-image=\"B.Cu\"'))
    expect(html.indexOf('data-layer-image=\"B.Cu\"')).toBeLessThan(html.indexOf('data-layer-image=\"Edge.Cuts\"'))
    expect(html).toContain('opacity=\"0.2\"')
  })
  it('mirrors the root and shows a net only when selected', () => {
    const html = render(makeView({ flipped: true }), 'GND')
    expect(html).toContain('translate(20 0) scale(-1 1)')
    expect(html).toContain('data-net-highlight=')
    expect(html).toContain('opacity=\"0.18\"')
    expect(render(makeView())).not.toContain('data-net-highlight=')
  })
  it('renders the selected fallback box and its label without board data', () => {
    const html = render(makeView(), null, false)
    expect(html).toContain('viewer-component selected')
    expect(html).toContain('x=\"4\" y=\"5\" width=\"2\" height=\"2\"')
    expect(html).toContain('>R1</text>')
  })
  it('uses all net tracks when every track layer is hidden', () => {
    expect(netShapes(board, 'GND', makeView()).tracks).toEqual(board.tracks)
    const mixed = { ...board, tracks: [...board.tracks, { net: 'GND', layer: 'F.Cu', width: 0.2, d: 'visible' }, { net: 'VCC', layer: 'F.Cu', width: 0.2, d: 'other' }] }
    expect(netShapes(mixed, 'GND', makeView()).tracks.map(track => track.d)).toEqual(['visible'])
    expect(netShapes(mixed, 'GND', makeView({ focus: 'B.Cu' })).tracks).toEqual(mixed.tracks.slice(0, 2))
  })
})

describe('route highlight', () => {
  const layers = [
    { name: 'F.Cu', file: 'f.svg', group: 'top' as const },
    { name: 'B.Cu', file: 'b.svg', group: 'bottom' as const },
    { name: 'Edge.Cuts', file: 'edge.svg', group: 'board' as const },
  ]
  const asset = { url: 'blob:test', empty: false, adapted: false }
  const makeView = (changes: Partial<LayoutView> = {}) => testLayout({
    layers, isVisible: (name: string) => name !== 'B.Cu', fillShown: () => false,
    focus: null, flipped: false, labels: false, measuring: false, points: [],
    ...changes,
  })
  const renderRoute = (view: LayoutView, route: RoutedPathResult | null, selectedNet: string | null = null, outline = false) => renderToStaticMarkup(createElement(LayoutCanvas, {
    view, route, selectedNet, selected: '', showSelection: false, highlightedRefs: [], zoom: 1,
    marksOnly: outline, routeOutline: outline,
    onSelect: () => {}, onNet: () => {},
    components: [],
    assets: { states: {}, assets: { 'F.Cu': asset, 'B.Cu': asset, 'Edge.Cuts': asset }, board: { tracks: [], pads: [], vias: [], zones: [], parts: [] }, viewBox: [0, 0, 20, 10], adapted: false, retry: () => {} },
  }))

  it('keeps the segments on visible layers and names the hidden ones', () => {
    const view = makeView()
    expect(routeShapes(routeOf(), view).supply.segments).toEqual([segment('F.Cu')])
    expect(hiddenRouteLayers(routeOf(), view)).toEqual([{ layer: 'B.Cu', segments: 2 }])
  })

  it('draws the whole route when none of it is on a visible layer', () => {
    const view = makeView({ isVisible: () => false })
    const shapes = routeShapes(routeOf(), view)
    expect(shapes.supply.segments).toHaveLength(2)
    expect(shapes.returned.segments).toHaveLength(1)
  })

  it('draws the supply solid, the overlap bridge dotted, the return hollow, and the endpoints', () => {
    const html = renderRoute(makeView({ isVisible: () => true }), routeOf())
    expect(html).toContain('data-route-highlight="true"')
    expect(html).toContain('data-route-highlight="supply"')
    expect(html).toContain('data-route-highlight="return"')
    expect(html).toContain('data-route-halo="true"')
    expect(html).toContain('stroke:var(--route-supply)')
    expect(html).toContain('stroke:var(--route-return)')
    expect(html).toContain('data-route-endpoint="U17.3"')
    expect(html).toMatch(/<text class="mono"[^>]*style="font-size:[^;]+;[^"]*"[^>]*>U17\.3<\/text>/)
    expect(html).toContain('data-route-endpoint="C33.1"')
    expect(html).toContain('data-route-via="supply"')
    expect(html).toContain('stroke-dasharray')
  })

  it('dims the board to 0.18 and draws nothing for a route that is not shown', () => {
    expect(renderRoute(makeView(), routeOf())).toContain('opacity="0.18"')
    expect(renderRoute(makeView(), null)).not.toContain('data-route-highlight')
  })
  it('draws masked outlines and hollow markers over field colours', () => {
    const html = renderRoute(makeView({ isVisible: () => true }), routeOf(), null, true)
    expect(html).toContain('data-route-outline="true"')
    expect(html).toContain('data-route-highlight="supply"')
    expect(html).toContain('data-route-highlight="return"')
    expect(html.match(/<mask /g)).toHaveLength(2)
    const ids = [...html.matchAll(/<mask id="([^"]+)"/g)].map(match => match[1])
    expect(ids).toHaveLength(2)
    expect(ids.every(id => !id.includes(':') && html.includes(`url(#${id})`))).toBe(true)
    expect(html).toContain('stroke="white"')
    expect(html).toContain('stroke="black"')
    expect(html).not.toContain('data-route-halo')
    expect(html).not.toContain('fill:var(--color-canvas)')
    expect(html).toContain('data-route-via="supply"')
    expect(html).toContain('data-route-endpoint="U17.3"')
    expect(html).toContain('fill="none"')
  })
  it('uses two masks for many route segments', () => {
    const base = routeOf()
    const route = routeOf({ geometry: { ...base.geometry!, segments: Array.from({ length: 20 }, () => segment('F.Cu')) } })
    expect(renderRoute(makeView({ isVisible: () => true }), route, null, true).match(/<mask /g)).toHaveLength(2)
  })
})

it('clips part outlines to the board but keeps parts that lie outside it', () => {
  expect(clipToBoard({ x: 2, y: -8, width: 10, height: 20 }, [0, 0, 40, 30])).toEqual({ x: 2, y: 0, width: 10, height: 12 })
  expect(clipToBoard({ x: 50, y: 1, width: 2, height: 2 }, [0, 0, 40, 30])).toEqual({ x: 50, y: 1, width: 2, height: 2 })
})

it('highlights through-hole pads in the colour of a visible copper layer', () => {
  const layers = ['F.Cu', 'B.Cu'].map(name => ({ name, file: '', group: 'top' as const }))
  const board = {
    tracks: [], vias: [], zones: [], parts: [],
    pads: [
      { net: 'N', ref: 'J1', number: '1', layers: ['*.Cu', '*.Mask'], x: 0, y: 0, d: 'M 0 0' },
      { net: 'N', ref: 'R1', number: '1', layers: ['F.Cu', 'F.Mask'], x: 0, y: 0, d: 'M 0 0' },
    ],
  }
  const showing = (visible: string[]) => testLayout({ layers, focus: null, isVisible: (name: string) => visible.includes(name), fillShown: () => false })
  expect(netShapes(board, 'N', showing(['B.Cu'])).pads.map(pad => [pad.ref, pad.layer])).toEqual([['J1', 'B.Cu']])
  expect(netShapes(board, 'N', showing([])).pads.map(pad => [pad.ref, pad.anyLayer])).toEqual([['J1', 'F.Cu'], ['R1', 'F.Cu']])
})
