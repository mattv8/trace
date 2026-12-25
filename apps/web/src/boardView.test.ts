import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { BoardGeometry } from './boardGeometry'
import {
  boardTracks, boardView, isBehind, kicadOpacity, needsFocus, resultOpacity, resultTracks, ringRadii, shownCopper, toBoard, toScreen, withoutOverlap,
} from './boardView'
import { testPlace } from './fieldTestView'
import { LayoutImages } from './LayoutCanvas'
import { testLayout } from './layoutTestView'
import type { Assets } from './useLayerAssets'
import { withPlanes, type LayoutView } from './useLayoutView'

const board: BoardGeometry = {
  tracks: [{ net: 'V5', layer: 'F.Cu', width: 1, d: 'M 1 2 L 9 2' }, { net: 'GND', layer: 'B.Cu', width: 0.5, d: 'M 0 0 A 3 3 0 0 1 6.5e0 -1.25' }],
  pads: [], vias: [], zones: [], parts: [],
} as unknown as BoardGeometry
const assets = {
  viewBox: [0, 0, 50, 20], board, states: {},
  assets: Object.fromEntries(testLayout().layers.map(({ name }) => [name, { url: name, empty: false }])),
} as unknown as Assets

/** The opacity of KiCad's images as they are drawn, 0 for a layer without an image. */
function images(view: LayoutView, selectedNet = '', chosen = 0.35): Record<string, number> {
  const markup = renderToStaticMarkup(createElement(LayoutImages, { assets, view, selectedNet, opacity: chosen, pixelsPerMm: 20 }))
  const drawn = [...markup.matchAll(/data-layer-image="([^"]+)"[^>]*opacity="([^"]+)"/g)].map(([, name, opacity]) => [name, Number(opacity)])
  return { ...Object.fromEntries(view.layers.map(layer => [layer.name, 0])), ...Object.fromEntries(drawn) }
}
const result = (more: Partial<Parameters<typeof resultOpacity>[0]> = {}) => resultOpacity({ focus: null, selectedNet: '', net: 'V5', quantity: 'voltage-drop', ...more })
const all = ['B.Cu', 'In1.Cu', 'F.Cu']

describe('opacity with a result on the board', () => {
  it('shows KiCad at the chosen strength, the outline whole and every copper layer coloured', () => {
    expect(images(testLayout())).toEqual({ 'Edge.Cuts': 1, 'F.Silkscreen': 0.35, 'F.Cu': 0.35, 'In1.Cu': 0.35, 'B.Cu': 0.35 })
    expect(images(testLayout(), '', 0.8)['F.Cu']).toBe(0.8)
    expect(shownCopper(testLayout())).toEqual(all)
    expect(result()).toBe(1)
  })
  it('keeps only the focused copper layer coloured', () => {
    const view = testLayout({ focus: 'In1.Cu' })
    expect(images(view)).toEqual({ 'Edge.Cuts': 1, 'F.Silkscreen': 0.2, 'F.Cu': 0.2, 'In1.Cu': 0.35, 'B.Cu': 0.2 })
    expect(shownCopper(view)).toEqual(['In1.Cu'])
    expect(result({ focus: 'In1.Cu' })).toBe(1)
  })
  it('dims the result to 20 % behind another focused layer', () => {
    const view = testLayout({ focus: 'F.Silkscreen' })
    expect(images(view)).toEqual({ 'Edge.Cuts': 1, 'F.Silkscreen': 0.35, 'F.Cu': 0.2, 'In1.Cu': 0.2, 'B.Cu': 0.2 })
    expect(shownCopper(view)).toEqual(all)
    expect(result({ focus: 'F.Silkscreen' })).toBe(0.2)
  })
  it('hides the result with its layer', () => {
    const view = testLayout({ isVisible: name => name !== 'F.Cu' })
    expect(images(view)['F.Cu']).toBe(0)
    expect(shownCopper(view)).toEqual(['B.Cu', 'In1.Cu'])
  })
  it('keeps KiCad unchanged for a selected net, whole for its colours and a quarter for others', () => {
    expect(images(testLayout(), 'V5')).toEqual(images(testLayout()))
    expect(result({ selectedNet: 'V5' })).toBe(1)
    expect(result({ selectedNet: 'V5', net: 'GND' })).toBe(0.25)
    expect(result({ selectedNet: 'V5', net: 'GND', focus: 'F.Silkscreen' })).toBe(0.05)
  })
  it('never dims the plane of a return path or a field picture', () => {
    expect(result({ selectedNet: 'V5', net: 'GND', quantity: 'return-path' })).toBe(1)
    expect(result({ selectedNet: 'V5', net: null, quantity: 'magnetic-field' })).toBe(1)
  })
  it('outlines the selected net instead of covering its colours', () => {
    const markup = renderToStaticMarkup(createElement(LayoutImages, { assets, view: testLayout(), selectedNet: 'V5', opacity: 0.35, pixelsPerMm: 20 }))
    expect(markup).toContain('class="field-net-outline"')
    expect(markup.match(/data-net-highlight/g)).toHaveLength(1)
  })
  it('puts the viewed side on top when flipped, and mirrors the images', () => {
    const view = testLayout({ flipped: true })
    expect(shownCopper(view)).toEqual(['F.Cu', 'In1.Cu', 'B.Cu'])
    expect(renderToStaticMarkup(createElement(LayoutImages, { assets, view, selectedNet: '', opacity: 0.35, pixelsPerMm: 20 }))).toContain('scale(-1 1)')
    expect([isBehind('F.Cu', false), isBehind('B.Cu', false), isBehind('F.Cu', true), isBehind('B.Cu', true)]).toEqual([false, true, true, false])
  })
  it('changes nothing while measuring', () => {
    const view = testLayout({ measuring: true, points: [{ x: 1, y: 1 }] })
    expect(images(view)).toEqual(images(testLayout()))
    expect(shownCopper(view)).toEqual(all)
  })
  it('leaves the edge whole when it is focused itself', () => {
    expect(kicadOpacity('Edge.Cuts', 'Edge.Cuts', 0.1)).toBe(1)
  })
})

describe('plane fills under a result', () => {
  it('are shown until the person hides them', () => {
    expect(withPlanes(testLayout()).fillShown('In1.Cu')).toBe(true)
    expect(withPlanes(testLayout({ fillChoice: () => false })).fillShown('In1.Cu')).toBe(false)
    expect(withPlanes(testLayout()).fillShown('F.Cu')).toBe(false)
  })
})

describe('board and screen', () => {
  const size = { width: 1000, height: 400 }
  it.each([false, true])('agree in both directions, mirrored %s', mirrored => {
    const view = boardView(size, [0, 0, 50, 20], { zoom: 2, x: 30, y: -10 }, mirrored)
    const [x, y] = toScreen(view, [10, 5])
    expect(toBoard(view, [x, y])[0]).toBeCloseTo(10)
    expect(toBoard(view, [x, y])[1]).toBeCloseTo(5)
    expect(toScreen(view, [25, 10])).toEqual([530, 190])
    expect(x < 530).toBe(!mirrored)
  })
  it('uses nine tenths of the canvas, as KiCad images do', () => {
    expect(boardView(size, [0, 0, 50, 20], { zoom: 1, x: 0, y: 0 }, false).scale).toBe(18)
  })
  it('reads the ends of tracks and arcs', () => {
    expect(boardTracks(board)).toEqual([
      { net: 'V5', layer: 'F.Cu', widthMm: 1, from: [1, 2], to: [9, 2] },
      { net: 'GND', layer: 'B.Cu', widthMm: 0.5, from: [0, 0], to: [6.5, -1.25] },
    ])
  })
})

describe('tracks', () => {
  it('come from the pieces with an impedance when the board is missing', () => {
    const piece = { net: 'V5', layer: 'F.Cu', from_mm: [1, 2] as [number, number], to_mm: [9, 2] as [number, number], width_mm: 1, ohm: 55, source: 'formula' as const, uncertainty_pct: 2 }
    expect(resultTracks([piece])).toEqual([{ net: 'V5', layer: 'F.Cu', from: [1, 2], to: [9, 2], widthMm: 1 }])
  })
})

describe('marks beside each other', () => {
  it('drops a label that would cover an earlier one', () => {
    const label = (text: string, x: number, order: number) => ({ text, at: [x, 0] as [number, number], order })
    expect(withoutOverlap([label('late', 20, 2), label('first', 0, 1), label('far', 200, 3)], 4).map(item => item.text)).toEqual(['first', 'far'])
  })
  it('makes rings of close pads smaller', () => {
    expect(ringRadii([[0, 0], [10, 0], [100, 0]], 8, 3)).toEqual([4, 4, 8])
    expect(ringRadii([[0, 0], [2, 0]], 8, 3)).toEqual([3, 3])
  })
})

describe('a chosen place', () => {
  it('keeps the view when its copper is shown', () => {
    expect(needsFocus(testPlace({ layer: 'In1.Cu' }), testLayout())).toBe(false)
  })
  it('gets its layer in focus when that is hidden or behind another focus', () => {
    expect(needsFocus(testPlace({ layer: 'In1.Cu' }), testLayout({ isVisible: name => name !== 'In1.Cu' }))).toBe(true)
    expect(needsFocus(testPlace({ layer: 'In1.Cu' }), testLayout({ focus: 'F.Cu' }))).toBe(true)
  })
  it('without a layer, or for a return path, changes nothing', () => {
    const view = testLayout({ focus: 'F.Cu' })
    expect(needsFocus(testPlace({ kind: 'magnetic', layer: null }), view)).toBe(false)
    expect(needsFocus(testPlace({ kind: 'detour', layer: 'In1.Cu' }), view)).toBe(false)
  })
})
