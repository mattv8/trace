import { describe, expect, it } from 'vitest'
import type { BoardView } from './boardView'
import { coveredPixels, outlineOf, shade } from './copperPixels'
import { valueColours } from './fieldPicture'
import { testColours } from './fieldTestColours'

const view: BoardView = { width: 10, height: 10, scale: 1, x: 0, y: 0, mirrored: false }
/** A square from (2, 2) to (6, 6). */
const square = { positions: Float32Array.of(2, 2, 6, 2, 6, 6, 2, 6), triangles: Uint32Array.of(0, 1, 2, 0, 2, 3) }
const places = (pixels: Uint32Array) => [...new Set(pixels)].sort((a, b) => a - b)
const RED = 0xff0000ff

describe('the pixels of copper', () => {
  it('covers the square and nothing else', () => {
    const wanted = [2, 3, 4, 5].flatMap(row => [2, 3, 4, 5].map(column => row * 10 + column))
    expect(places(coveredPixels(square, view, null).pixels)).toEqual(wanted)
  })
  it('mirrors with the board', () => {
    const wanted = [2, 3, 4, 5].flatMap(row => [4, 5, 6, 7].map(column => row * 10 + column))
    expect(places(coveredPixels(square, { ...view, mirrored: true, x: 10 }, null).pixels)).toEqual(wanted)
  })
  it('cuts at the edge of the canvas', () => {
    expect(places(coveredPixels(square, { ...view, x: -4 }, null).pixels)).toEqual([20, 21, 30, 31, 40, 41, 50, 51])
  })
  it('leaves the gaps of dashes free', () => {
    const gaps = new Uint8Array(100).fill(1, 0, 40)
    expect(places(coveredPixels(square, view, gaps).pixels)).toEqual([42, 43, 44, 45, 52, 53, 54, 55])
  })
  it('keeps one colour exact and applies the opacity', () => {
    const image = new Uint32Array(100)
    shade(image, coveredPixels(square, view, null), [2, 2, 2, 2], { words: Uint32Array.of(0, 0, 0, RED), perValue: 1, zero: 1 }, 0.25)
    expect(image[33] >>> 0 & 0xffffff).toBe(0xff)
    expect(Math.abs((image[33] >>> 24) - 255 * 0.25)).toBeLessThanOrEqual(1)
    expect(image[0]).toBe(0)
  })
  it.each(['linear', 'log'] as const)('has the legend colour of the value in the middle of a long triangle, on a %s scale', kind => {
    // One track of 400 mm by 4 mm in two triangles, 0 at its start and 200 at its end.
    const long = { positions: Float32Array.of(0, 0, 400, 0, 400, 4, 0, 4), triangles: Uint32Array.of(0, 1, 2, 0, 2, 3) }
    const wide = { ...view, width: 400, height: 4 }
    const image = new Uint32Array(1600)
    const colours = testColours('dark')
    const scale = { kind, low: kind === 'log' ? 1 : 0, high: 200, middle: null }
    shade(image, coveredPixels(long, wide, null), [0, 200, 200, 0], valueColours({ scale }, 'copper', colours), 1)
    for (const column of [40, 100, 200, 300, 390]) {
      const value = (column + 0.5) / 2
      const share = kind === 'log' ? Math.log(value) / Math.log(200) : value / 200
      const near = [-1, 0, 1].map(aside => colours.sequential.words[Math.round(share * 255) + aside])
      expect(near).toContain(image[2 * 400 + column])
    }
  })
  it('takes the other ramp below zero and the end colours beyond the scale', () => {
    const image = new Uint32Array(100)
    const colours = testColours('dark')
    const table = valueColours({ scale: { kind: 'linear', low: 0, high: 10, middle: null } }, 'copper', colours)
    shade(image, coveredPixels(square, view, null), [-50, -50, -50, -50], table, 1)
    expect(image[33]).toBe(colours.opposite.words[255])
    shade(image, coveredPixels(square, view, null), [50, 50, 50, 50], table, 1)
    expect(image[33]).toBe(colours.sequential.words[255])
  })
  it('finds the outer edges only', () => {
    const outline = outlineOf(square), pairs = []
    for (let i = 0; i < outline.length; i += 2) pairs.push([outline[i], outline[i + 1]].sort((a, b) => a - b).join('-'))
    expect(pairs.sort()).toEqual(['0-1', '0-3', '1-2', '2-3'])
  })
  it('finds them too when the triangles run in different directions', () => {
    expect(outlineOf({ ...square, triangles: Uint32Array.of(0, 1, 2, 0, 3, 2) })).toHaveLength(8)
  })
})
