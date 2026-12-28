import { describe, expect, it } from 'vitest'
import type { FieldData } from './fieldData'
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
