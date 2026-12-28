import { Color, Mesh } from 'three'
import { expect, it } from 'vitest'
import { parseFieldData } from './fieldData'
import { ResultLayers } from './fieldModelLayers'
import { fieldPicture } from './fieldPicture'
import { testColours } from './fieldTestColours'
import { plainHeader, TestFile } from './fieldTestFile'

it('switches flow meshes and advances their phase in the current direction', () => {
  const file = new TestFile()
  const header = {
    ...plainHeader,
    axis: { unit: 's', values: file.add('f4', [2], [0, 1]) },
    bases: { current: { coefficients: file.add('f4', [1, 2], [1, -1]) } },
    copper: [{
      id: 'track', net: 'V5', layer: 'F.Cu', form: 'mesh',
      positions: file.add('f4', [4, 2], [0, -1, 10, -1, 10, 1, 0, 1]),
      triangles: file.add('u2', [2, 3], [0, 1, 2, 0, 2, 3]),
      density: file.add('f4', [1, 4, 2], [10, 0, 10, 0, 10, 0, 10, 0]),
    }],
    nets: { V5: { state: 'ok' } },
  }
  const parsed = parseFieldData(file.pack(header))
  if (!parsed.ok) throw new Error(parsed.error)
  const picture = fieldPicture(parsed.data, { quantity: 'current-density', net: 'V5', heightMm: 0, scale: 'auto' })
  const track = { net: 'V5', layer: 'F.Cu', from: [0, 0] as [number, number], to: [10, 0] as [number, number], widthMm: 1 }
  const layers = new ResultLayers(picture, { tracks: [track], vias: [] }, { uPixelRatio: { value: 1 }, uCanvasHeight: { value: 1 }, uMmPerPixel: { value: 1 } })
  const field = testColours('dark')
  const colours = { field, mark: new Color(), dash: new Color(), idle: new Color(), none: new Color() }
  layers.arrange({ side: 'top', isBoardShown: true, isCopperShown: () => true, focus: null, selectedNet: '' }, colours)
  layers.setFlowMotion(true, 'still')
  const meshes = layers.group.children.filter((child): child is Mesh => child instanceof Mesh)
  const [dashes, arrows] = meshes.slice(-2)
  layers.show({ value: 0, phaseDeg: 0 }, false, field)
  expect([dashes.visible, arrows.visible, layers.isMoving]).toEqual([false, true, false])
  layers.setFlowMotion(true, 12)
  expect([dashes.visible, arrows.visible, layers.isMoving]).toEqual([true, false, true])
  layers.moveDashes(0.25, 12)
  expect(dashes.geometry.getAttribute('aPhase').getX(0)).toBeCloseTo(3)
  layers.show({ value: 1, phaseDeg: 0 }, false, field)
  layers.moveDashes(0.25, 12)
  expect(dashes.geometry.getAttribute('aPhase').getX(0)).toBeCloseTo(0)
  layers.setFlowMotion(true, 'still')
  expect([dashes.visible, arrows.visible, layers.isMoving]).toEqual([false, true, false])
  layers.setFlowMotion(false, 12)
  expect([dashes.visible, arrows.visible, layers.isMoving]).toEqual([false, false, false])
  layers.dispose()
})
