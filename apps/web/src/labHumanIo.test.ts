import { describe, expect, it } from 'vitest'
import { readParts } from './labHumanIo'
import type { HumanIoPart } from './firmwareLive'
import type { PinEvent } from './labPins'

const part: HumanIoPart = { ref: 'D1', kind: 'led', label: 'Lamp', mcu: 'U1', gpio: 2, net: null, active: 0, released: 1, pull: null, via: null, strap: false, traced: true, reason: null }
const event = (level: 0 | 1 | 'Z' | 'X', kind = 'gpio'): PinEvent => ({ at_ns: 10, kind, gpio: 2, level })

describe('readParts', () => {
  it.each([
    ['led', 0, 'on', 'On'], ['led', 1, 'off', 'Off'], ['led', 'Z', 'unknown', 'Unknown'], ['led', 'X', 'unknown', 'Unknown'],
    ['relay', 0, 'on', 'Closed'], ['relay', 1, 'off', 'Open'],
    ['button', 0, 'on', 'Pressed'], ['button', 1, 'off', 'Released'],
  ] as const)('reads %s at %s', (kind, level, state, word) => {
    expect(readParts([{ ...part, kind }], 'U1', [event(level, kind === 'button' ? 'input' : 'gpio')], 10)[0]).toMatchObject({ state, word })
  })
  it('handles absent events, reset, other MCUs and untraced parts', () => {
    const readings = readParts([part, { ...part, kind: 'button' }, { ...part, kind: 'reset' }, { ...part, mcu: 'U2' }, { ...part, mcu: null, traced: false, reason: 'No path' }], 'U1', [event(0)], 0)
    expect(readings.map(({ state, word }) => [state, word])).toEqual([['unknown', 'Unknown'], ['unknown', 'Not used in this run'], ['off', ''], ['untraced', 'Not traced']])
    expect(readings[3].line).toBe('No path')
  })
  it('says nothing about pins whose events are not loaded', () => {
    const readings = readParts([part, { ...part, kind: 'button' }, { ...part, kind: 'reset' }, { ...part, mcu: null, traced: false }], 'U1', null, 10)
    expect(readings.map(({ state, word }) => [state, word])).toEqual([['unknown', 'Loading…'], ['unknown', 'Loading…'], ['off', ''], ['untraced', 'Not traced']])
  })
  it('does not go on loading, nor say that a button was not used, if the events could not be loaded', () => {
    const readings = readParts([part, { ...part, kind: 'relay' }, { ...part, kind: 'button' }, { ...part, kind: 'reset' }, { ...part, mcu: null, traced: false }], 'U1', 'failed', 10)
    expect(readings.map(({ state, word }) => [state, word])).toEqual([['unknown', 'Unknown'], ['unknown', 'Unknown'], ['unknown', 'Unknown'], ['off', ''], ['untraced', 'Not traced']])
  })
  it.each(['led', 'relay', 'button'] as const)('handles both active levels for %s', kind => {
    for (const active of [0, 1] as const) {
      const p = { ...part, kind, active, released: active === 0 ? 1 as const : 0 as const }
      const source = kind === 'button' ? 'input' : 'gpio'
      expect(readParts([p], 'U1', [event(active, source)], 10)[0].state).toBe('on')
      expect(readParts([p], 'U1', [event(p.released, source)], 10)[0].state).toBe('off')
    }
  })
  it.each(['led', 'relay'] as const)('keeps %s unknown for Z and X', kind => {
    for (const level of ['Z', 'X'] as const) expect(readParts([{ ...part, kind }], 'U1', [event(level)], 10)[0].state).toBe('unknown')
  })
  it('uses the newest event at the time and retains order and line copy', () => {
    const parts: HumanIoPart[] = [
      { ...part, ref: 'D1', active: 1 }, { ...part, ref: 'D2' },
      { ...part, ref: 'K1', kind: 'relay', active: 1 }, { ...part, ref: 'K2', kind: 'relay' },
      { ...part, ref: 'S1', kind: 'button', active: 1, released: 0 }, { ...part, ref: 'S2', kind: 'button' },
      { ...part, ref: 'S3', kind: 'reset' },
    ]
    const readings = readParts(parts, 'U1', [{ ...event(1), at_ns: 20 }, event(0)], 20)
    expect(readings.map(r => r.part.ref)).toEqual(parts.map(p => p.ref))
    expect(readings[0].state).toBe('on')
    expect(readParts([part], 'U1', [event(0)], 9)[0].state).toBe('unknown')
    expect(readings.map(r => r.line)).toEqual(['On when GPIO2 is high', 'On when GPIO2 is low', 'Closed when GPIO2 is high', 'Closed when GPIO2 is low', 'Pulls GPIO2 high', 'Pulls GPIO2 low', 'Switches the device off and on'])
  })
})
