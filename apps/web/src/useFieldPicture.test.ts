import { describe, expect, it, vi } from 'vitest'
import * as fieldData from './fieldData'
import { fieldWork, type FieldData, type FieldPatterns } from './fieldData'
import { showPeak, type FieldPicture } from './fieldPicture'
import { testPlace } from './fieldTestView'
import { pictureNet } from './useFieldPicture'

describe('the net of a picture', () => {
  const board = { header: { places: [testPlace({ id: 'plane', net: 'GND' }), testPlace({ id: 'edge', net: 'SIGNAL' })], nets: { GND: {}, SIGNAL: { return: { net: 'GND' } } } } } as unknown as FieldData
  it('is the selected one, else that of the chosen place, else the first with a return path', () => {
    expect(pictureNet({ quantity: 'return-path', shown: { data: board }, place: null }, 'V5')).toBe('V5')
    expect(pictureNet({ quantity: 'return-path', shown: { data: board }, place: 'edge' }, '')).toBe('SIGNAL')
    expect(pictureNet({ quantity: 'return-path', shown: { data: board }, place: 'plane' }, '')).toBe('SIGNAL')
    expect(pictureNet({ quantity: 'impedance', shown: { data: board }, place: 'edge' }, '')).toBe('')
    expect(pictureNet({ quantity: 'return-path', shown: null, place: null }, '')).toBe('')
  })
})

it('reuses barrel peaks on repeated draws', () => {
  const patterns: FieldPatterns = {
    basis: { count: 1, samples: 2, complex: false, values: Float32Array.of(1, -2) },
    raw: Float32Array.of(3), scales: Float64Array.of(1), points: 1, components: 1,
  }
  const barrels = { source: { patterns, reference: null, gain: 1 }, work: fieldWork(patterns), values: new Float32Array(1) }
  const picture = { surfaces: [], barrels } as unknown as FieldPicture
  const scan = vi.spyOn(fieldData, 'peakOverRun')
  try {
    showPeak(picture)
    expect([...barrels.values]).toEqual([-6])
    barrels.values.fill(0)
    showPeak(picture)
    expect([...barrels.values]).toEqual([-6])
    expect(scan).toHaveBeenCalledTimes(1)
  } finally {
    scan.mockRestore()
  }
})
