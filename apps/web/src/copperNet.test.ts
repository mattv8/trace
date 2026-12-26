import { describe, expect, it } from 'vitest'
import { copperNetAt } from './copperNet'
import type { FieldCopper } from './fieldData'

const track = (net: string, layer: string, y: number) => ({
  form: 'mesh', net, layer, positions: Float32Array.of(0, y - 0.1, 10, y - 0.1, 10, y + 0.1, 0, y + 0.1), triangles: Uint32Array.of(0, 1, 2, 0, 2, 3),
}) as unknown as FieldCopper
const plane = { form: 'raster', net: 'GND', layer: 'In1.Cu', origin_mm: [0, 0], pitch_mm: 10, size: [1, 1], mask: Uint8Array.of(1) } as unknown as FieldCopper
const copper = [track('VBUS_OLD', 'F.Cu', 5), track('CLK', 'B.Cu', 5), track('SDA', 'B.Cu', 8), plane]
const [FRONT, BACK] = [['F.Cu', 'In1.Cu', 'B.Cu'], ['B.Cu', 'In1.Cu', 'F.Cu']]

describe('copperNetAt', () => {
  it('takes the nearest visible layer', () => {
    expect(copperNetAt(copper, FRONT, [5, 5], 0.2)).toBe('VBUS_OLD')
    expect(copperNetAt(copper, BACK, [5, 5], 0.2)).toBe('CLK')
    expect(copperNetAt(copper, ['B.Cu'], [5, 5], 0.2)).toBe('CLK')
  })
  it('finds a thin track at every distance within reach, and the plane only beyond it', () => {
    for (const y of [8, 8.12, 8.2, 8.29]) expect(copperNetAt(copper, FRONT, [5, y], 0.2)).toBe('SDA')
    expect(copperNetAt(copper, FRONT, [5, 8.31], 0.2)).toBe('GND')
    expect(copperNetAt(copper, FRONT, [5, 2], 0.2)).toBe('GND')
  })
  it('prefers the nearer of two tracks on a layer', () => {
    const pair = [track('D+', 'F.Cu', 5), track('D-', 'F.Cu', 5.5)]
    expect(copperNetAt(pair, FRONT, [5, 5.2], 0.5)).toBe('D+')
    expect(copperNetAt(pair, FRONT, [5, 5.3], 0.5)).toBe('D-')
  })
  it('finds nothing beside the board or on hidden layers', () => {
    expect(copperNetAt(copper, FRONT, [20, 20], 0.2)).toBeNull()
    expect(copperNetAt(copper, ['F.Cu'], [5, 2], 0.2)).toBeNull()
  })
})
