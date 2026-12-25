import { describe, expect, it } from 'vitest'
import type { FieldConnection } from './fieldData'
import { chosenText, connectionName, connectionRows, connectionSummary, placementChange, sentenceEnds } from './fieldPlacement'

const connection = (more: Partial<FieldConnection>): FieldConnection => ({
  id: 'source:supply', kind: 'source', net: 'V5', pads: [['J1', '1']], return_pads: [], chosen: 'automatic', candidates: [['J1', '1'], ['C1', '1']], ...more,
})
const supply = connection({})
const device = connection({ id: 'load:device', kind: 'load', pads: [['J2', '1']], chosen: 'bench', candidates: [['J2', '1']] })

describe('connections', () => {
  it('names each choice and who made it', () => {
    const text = (more: Partial<FieldConnection>) => chosenText(connection(more))
    expect(text({ chosen: 'bench' })).toBe('set by the bench')
    expect(text({ chosen: 'copper' })).toBe('set by the copper model')
    expect(text({ chosen: 'only' })).toBe('the only pad that fits')
    expect(text({})).toBe('chosen automatically, 2 places possible: J1.1 or C1.1')
    expect(text({ chosen: 'override' })).toBe('chosen by you')
    const usb: FieldConnection['pads'] = ['A4', 'A9', 'B4', 'B9'].map(pad => ['J3', pad])
    expect(text({ pads: usb, candidates: [['J3', 'A4'], ['D1', '5']] })).toBe('chosen automatically, 2 places possible: J3 or D1.5')
    expect(text({ candidates: ['1', '2', '3', '4', '5'].map(pad => ['J1', pad]) })).toBe('chosen automatically, 5 places possible')
    expect(connectionName(supply)).toBe('supply')
    expect(connectionName(connection({ id: 'load:4', kind: 'load' }))).toBe('')
    expect(connectionName(connection({ id: 'driver:U1:supply' }))).toBe('U1 supply')
    expect(connectionName(connection({ id: 'generator', kind: 'generator' }))).toBe('Generator')
  })
  it('counts them in the summary', () => {
    expect(connectionSummary([supply, device])).toBe('Connections: 2, 1 with several possible pads')
    expect(connectionSummary([connection({ candidates: [['J1', '1']] }), device])).toBe('Connections: 2, 1 automatic')
    expect(connectionSummary([device])).toBe('Connections: 1')
  })
  it('has a sentence for one way in and one way out only', () => {
    expect(sentenceEnds([device, supply])).toEqual({ enters: supply, leaves: device })
    expect(sentenceEnds([supply, supply, device])).toBeNull()
    expect(sentenceEnds([supply])).toEqual({ enters: supply })
    expect(sentenceEnds([])).toBeNull()
  })
  it('puts those with a choice first and lets only automatic and own choices change', () => {
    expect(connectionRows([device, supply], undefined).map(row => [row.id, row.canChange])).toEqual([['source:supply', true], ['load:device', false]])
    expect(connectionRows([connection({ chosen: 'copper' })], undefined)[0].canChange).toBe(false)
  })
  it('shows a new choice at once, while the fields are calculated again', () => {
    const [row] = connectionRows([supply], { 'source:supply': ['C1', '1'] })
    expect([row.pads, row.chosen]).toEqual([[['C1', '1']], 'override'])
    const [back] = connectionRows([connection({ chosen: 'override', pads: [['C1', '1']] })], {})
    expect(back.chosen).toBe('automatic')
  })
})

describe('placementChange', () => {
  const options = { detail: 'fine' as const, placement: { 'load:x': ['U1', '3'] as [string, string], 'source:supply': ['J1', '1'] as [string, string] } }
  it('keeps the other choices and remembers', () => {
    expect(placementChange(options, 'source:supply', ['C1', '1'])).toEqual({ placement: { 'load:x': ['U1', '3'], 'source:supply': ['C1', '1'] }, remember: ['placement'] })
    expect(placementChange(null, 'source:supply', ['C1', '1'])).toEqual({ placement: { 'source:supply': ['C1', '1'] }, remember: ['placement'] })
  })
  it('clears one choice, and sends an empty placement for the last', () => {
    expect(placementChange(options, 'source:supply', null)).toEqual({ placement: { 'load:x': ['U1', '3'] }, remember: ['placement'] })
    expect(placementChange({ placement: { 'source:supply': ['C1', '1'] } }, 'source:supply', null)).toEqual({ placement: {}, remember: ['placement'] })
  })
})
