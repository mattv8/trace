import { expect, it } from 'vitest'
import type { FieldMesh, Point } from './fieldData'
import type { FlowTrack } from './fieldPicture'
import { LEAST_TRACK_PX, shownWidth, trackGaps, widened } from './trackWidths'

const track = (net: string, from: Point, to: Point, layer = 'F'): FlowTrack => ({ net, from, to, layer, widthMm: 1 })
const mesh = (net: string, layer: string, positions: number[]): FieldMesh => ({
  id: net, net, layer, form: 'mesh', positions: new Float32Array(positions), triangles: new Uint32Array(),
  density: null, potential: null, highest: null,
})

it('measures crossing and parallel tracks, excluding same nets and other layers', () => {
  const a = track('a', [0, 0], [4, 0])
  expect([...trackGaps([a, track('b', [2, -2], [2, 2])], [])]).toEqual([0, 0])
  expect([...trackGaps([a, track('b', [0, 2], [4, 2])], [])]).toEqual([1, 1])
  expect([...trackGaps([a, track('a', [0, 0], [4, 0]), track('b', [0, 0], [4, 0], 'B')], [])]).toEqual([3, 3, 3])
})

it('measures nearby foreign mesh vertices, clamps gaps, and reuses the cached array', () => {
  const tracks = [track('a', [0, 0], [4, 0])]
  const copper = [mesh('b', 'F', [2, 1.5]), mesh('a', 'F', [2, 0]), mesh('c', 'B', [2, 0])]
  const gaps = trackGaps(tracks, copper)
  expect([...gaps]).toEqual([1])
  expect(trackGaps(tracks, copper)).toBe(gaps)
  expect(trackGaps([...tracks], copper)).not.toBe(gaps)
  expect([...trackGaps(tracks, [mesh('b', 'F', [2, 20])])]).toEqual([3])
  expect([...trackGaps(tracks, [mesh('b', 'F', [2, 0])])]).toEqual([0])
})

it('limits displayed width to available room and widens only points on matching tracks', () => {
  expect(LEAST_TRACK_PX).toBe(4.5)
  const lens = { pixelsPerMm: 2, ratio: 1 }
  expect(shownWidth(1, 3, lens)).toBe(4.5)
  expect(shownWidth(1, 1.25, lens)).toBe(2.5)
  expect(shownWidth(3, 0, lens)).toBe(6)
  const points = mesh('a', 'F', [2, 0.5, 2, -0.5, 2, 2])
  expect([...widened(points, [track('a', [0, 0], [4, 0])], new Float64Array([3]), lens)]).toEqual([2, 1.125, 2, -1.125, 2, 2])
})

it('preserves exact gaps for a seeded multi-track multi-mesh fixture', () => {
  let seed = 19
  const next = () => { seed = (seed * 1664525 + 1013904223) >>> 0; return (seed >>> 24) % 16 }
  const tracks = Array.from({ length: 8 }, (_, i) => {
    const x = next(), y = next()
    return track(`n${i % 3}`, [x, y], [x + 2, y], i % 2 ? 'B' : 'F')
  })
  const copper = Array.from({ length: 4 }, (_, i) => mesh(`n${i % 3}`, i % 2 ? 'B' : 'F', [next(), next(), next(), next()]))
  expect([...trackGaps(tracks, copper)]).toEqual([3, 2.6055512754639896, 3, 0.5, 1.5, 0, 0, 0])
})

it('skips dense same-net copper while measuring foreign vertices', () => {
  const tracks = Array.from({ length: 300 }, () => track('a', [0, 0], [2, 0]))
  const positions = Array.from({ length: 30000 }, () => [1, 0]).flat()
  const start = performance.now()
  const gaps = trackGaps(tracks, [mesh('a', 'F', positions), mesh('b', 'F', [1, 1.5, 100, 100])])
  expect([...gaps]).toEqual(Array(300).fill(1))
  expect(performance.now() - start).toBeLessThan(2000)
})
