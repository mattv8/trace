import { expect, it } from 'vitest'
import type { FieldVia } from './fieldData'
import { layersOfVias, viaRings, viasOfEdges } from './copperOutline'

it('uses board rings when available and drill values otherwise, caching by identities', () => {
  const vias: FieldVia[] = [{ net: 'a', at_mm: [1, 2], drill_mm: 0.4, from: 'F', to: 'B', current: null as unknown as FieldVia['current'] }]
  const board = [{ net: 'b', x: 3, y: 4, size: 2, drill: 0.5, layers: ['F', 'B'] }]
  const rings = viaRings(vias, board)
  expect(rings).toEqual([{ net: 'b', at: [3, 4], radius: 1 }])
  expect(viaRings(vias, board)).toBe(rings)
  expect(viaRings(vias, [...board])).not.toBe(rings)
  expect(viaRings(vias, [])).toEqual([{ net: 'a', at: [1, 2], radius: 0.4 }])
})

it('matches both edge endpoints within tolerance and the same net, caching by identities', () => {
  const rings = [{ net: 'a', at: [0, 0] as [number, number], radius: 1 }, { net: 'b', at: [5, 0] as [number, number], radius: 1 }]
  const positions = new Float32Array([1.01, 0, 0, 1, 1.03, 0, 5, 0])
  const edges = new Uint32Array([0, 1, 1, 2, 1, 3])
  const mesh = { net: 'a', positions }
  const result = viasOfEdges(edges, mesh, rings)
  expect([...result]).toEqual([0, -1, -1])
  expect(viasOfEdges(edges, mesh, rings)).toBe(result)
  expect(viasOfEdges(edges, mesh, [...rings])).not.toBe(result)
})

it('chooses the nearest listed layer containing each via', () => {
  const outlines = [{ layer: 'B', vias: new Int32Array([0, 1]) }, { layer: 'F', vias: new Int32Array([-1, 0, 2]) }]
  expect([...layersOfVias(outlines, ['F', 'B'])]).toEqual([[0, 'F'], [2, 'F'], [1, 'B']])
})
