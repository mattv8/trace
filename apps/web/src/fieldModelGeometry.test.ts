import { describe, expect, it } from 'vitest'
import type { FieldLayer, Point } from './fieldData'
import type { FlowTrack, ImpedancePiece } from './fieldPicture'
import {
  besideTrack, facingLayer, freeBox, layerStrength, pieceLabels, placesOnTracks, sliceHeight, touches,
} from './fieldModelGeometry'

const layer = (name: string, height: number) => ({ name, model_z_mm: height }) as FieldLayer
const LAYERS = [layer('F.Cu', 1.51), layer('In1.Cu', 1.3), layer('B.Cu', 0)]
const track = (from: Point, to: Point, widthMm = 1): FlowTrack => ({ net: 'V5', layer: 'F.Cu', from, to, widthMm })
const piece = (from_mm: Point, to_mm: Point, label: string, other: Partial<ImpedancePiece> = {}) =>
  ({ net: 'V5', layer: 'F.Cu', from_mm, to_mm, label, position: 0.5, ...other }) as ImpedancePiece

describe('sliceHeight', () => {
  it('lies above the front for a height of 0 or more', () => {
    expect(sliceHeight(LAYERS, 0)).toBe(1.51)
    expect(sliceHeight(LAYERS, 0.5)).toBeCloseTo(2.01)
  })

  it('lies below the back for a negative height', () => {
    expect(sliceHeight(LAYERS, -0.5)).toBe(-0.5)
  })
})

describe('layerStrength', () => {
  const isShown = (name: string) => name !== 'B.Cu'

  it('hides what the layer list hides', () => {
    expect(layerStrength('F.Cu', null, isShown)).toBe(1)
    expect(layerStrength('B.Cu', null, isShown)).toBe(0)
  })

  it('shows a focused copper layer alone, even a hidden one', () => {
    expect(layerStrength('B.Cu', 'B.Cu', isShown)).toBe(1)
    expect(layerStrength('F.Cu', 'B.Cu', isShown)).toBe(0)
  })

  it('dims the copper while another kind of layer is in focus', () => {
    expect(layerStrength('F.Cu', 'F.SilkS', isShown)).toBe(0.2)
  })
})

it('tells which pads can be seen from a side', () => {
  expect(facingLayer('bottom')).toBe('B.Cu')
  expect(touches({ layers: ['F.Cu'] }, 'B.Cu')).toBe(false)
  expect(touches({ layers: ['*.Cu'] }, 'B.Cu')).toBe(true)
})

describe('besideTrack', () => {
  it('measures across and along the track', () => {
    expect(besideTrack(track([0, 0], [10, 0]), [4, 0.5])).toEqual({ aside: [0, 0.5], far: 0.5, along: 4 })
  })

  it('stops at the ends', () => {
    expect(besideTrack(track([0, 0], [10, 0]), [13, 4])).toEqual({ aside: [3, 4], far: 5, along: 10 })
  })

  it('takes a track without length as a point', () => {
    expect(besideTrack(track([1, 1], [1, 1]), [1, 3])).toEqual({ aside: [0, 2], far: 2, along: 0 })
  })
})

describe('placesOnTracks', () => {
  it('gives the way from the middle, the width and the way along', () => {
    expect([...placesOnTracks([4, 0.5], [track([0, 0], [10, 0])])]).toEqual([0, 0.5, 1, 4])
  })

  it('marks points beside every track', () => {
    expect(placesOnTracks([4, 0.6], [track([0, 0], [10, 0])])[3]).toBe(-1)
  })

  it('takes the nearest of two tracks', () => {
    const [, , width] = placesOnTracks([4, 0.4], [track([0, 0], [10, 0], 1), track([0, 0.5], [10, 0.5], 2)])
    expect(width).toBe(2)
  })
})

describe('pieceLabels', () => {
  it('writes one label for joined pieces, on the longest', () => {
    const labels = pieceLabels([piece([0, 0], [2, 0], '55 Ω'), piece([5, 0], [15, 0], '55 Ω'), piece([2, 0], [5, 0], '55 Ω')])
    expect(labels.map(label => [label.text, label.at])).toEqual([['55 Ω', [10, 0]]])
  })

  it('separates values, nets and layers, the most unusual first', () => {
    const labels = pieceLabels([
      piece([0, 0], [2, 0], '55 Ω'), piece([2, 0], [4, 0], '118 Ω', { position: 1 }),
      piece([0, 0], [2, 0], '55 Ω', { net: 'V3' }), piece([0, 0], [2, 0], '55 Ω', { layer: 'B.Cu' }),
    ])
    expect(labels).toHaveLength(4)
    expect(labels[0]).toMatchObject({ text: '118 Ω', rank: 0.5 })
  })
})

describe('freeBox', () => {
  const box = (left: number) => ({ left, top: 0, width: 10, height: 10 })

  it('takes the first free place and keeps it', () => {
    const taken = [box(0)]
    expect(freeBox([box(5), box(10)], taken)).toEqual(box(10))
    expect(taken).toHaveLength(2)
  })

  it('gives nothing when every place is taken', () => {
    expect(freeBox([box(5)], [box(0)])).toBeNull()
  })
})
