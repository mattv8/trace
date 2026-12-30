import { describe, expect, it } from 'vitest'
import type { HumanIoPart } from './firmwareLive'
import { readParts } from './labHumanIo'

const pot: HumanIoPart = { ref: 'RV1', kind: 'analog', label: 'Pot', mcu: 'U1', gpio: 32, net: null, active: null, released: null, pull: null, via: null, strap: false, traced: true, reason: null, default_mv: 1000, scale: { unit: '%', factor: 0.03 } }

describe('readParts', () => {
  it('excludes untraced and other-device parts and cycles analog swatches', () => {
    const parts = [pot, ...[2, 3, 4, 5].map(n => ({ ...pot, ref: `RV${n}`, gpio: 31 + n })), { ...pot, ref: 'X', traced: false }, { ...pot, ref: 'Y', mcu: 'U2' }]
    expect(readParts(parts, 'U1', [], 0).map(({ part, scopeIndex }) => [part.ref, scopeIndex])).toEqual([['RV1', 1], ['RV2', 2], ['RV3', 3], ['RV4', 4], ['RV5', 1]])
  })

  it('uses recorded analog voltage at the place, falling back to its default', () => {
    const events = [{ kind: 'analog', pin: 32, mv: 2000, at_ns: 10 }, { kind: 'analog', pin: 32, mv: 3000, at_ns: 20 }]
    expect(readParts([pot], 'U1', null, 0)[0]).toMatchObject({ mv: 1000, scaled: '30%', state: 'set' })
    expect(readParts([pot], 'U1', events, 15)[0]).toMatchObject({ mv: 2000, scaled: '60%', state: 'set' })
  })

  it('does not assign a scope color to an analog part without a GPIO', () => {
    const readings = readParts([{ ...pot, ref: 'RV0', gpio: null }, pot], 'U1', [], 0)
    expect(readings.map(reading => reading.scopeIndex)).toEqual([undefined, 1])
  })
})
