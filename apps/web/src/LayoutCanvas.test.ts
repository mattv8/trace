import { describe, expect, it } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { LayoutCanvas, layerOpacity, layerFile, clipToBoard, snapPoint, labelVisible, netShapes } from './LayoutCanvas'
import type { LayoutView } from './useLayoutView'
import type { BoardGeometry } from './boardGeometry'
import { planAssetEntries } from './useLayerAssets'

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
  })
  it('snaps only within the screen-space threshold', () => {
    expect(snapPoint({ x: 1, y: 1 }, [{ x: 2, y: 1 }], 4)).toEqual({ x: 2, y: 1 })
    expect(snapPoint({ x: 1, y: 1 }, [{ x: 4, y: 1 }], 4)).toEqual({ x: 1, y: 1 })
  })
  it('keeps selected labels and hides oversized others', () => {
    expect(labelVisible(false, true, 100, 1)).toBe(true)
    expect(labelVisible(true, false, 100, 1)).toBe(false)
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
  const makeView = (changes: Partial<LayoutView> = {}) => ({
    layers, isVisible: (name: string) => name !== 'B.Cu', fillShown: () => false,
    focus: null, flipped: false, labels: false, measuring: false, points: [],
    ...changes,
  } as LayoutView)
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
  const showing = (visible: string[]) => ({ layers, focus: null, isVisible: (name: string) => visible.includes(name), fillShown: () => false }) as unknown as LayoutView
  expect(netShapes(board, 'N', showing(['B.Cu'])).pads.map(pad => [pad.ref, pad.layer])).toEqual([['J1', 'B.Cu']])
  expect(netShapes(board, 'N', showing([])).pads.map(pad => [pad.ref, pad.anyLayer])).toEqual([['J1', 'F.Cu'], ['R1', 'F.Cu']])
})
