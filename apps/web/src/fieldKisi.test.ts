import { describe, expect, it } from 'vitest'
import type { ImpedanceAnswer } from './fieldApi'
import type { FieldImpedance, FieldPlace } from './fieldData'
import { kisiKey, remembered, withKisi, type KisiPieces } from './fieldKisi'
import { testPlace, testSummary } from './fieldTestView'

const piece = (net: string, ohm: number, source: FieldImpedance['source'] = 'formula'): FieldImpedance => ({
  net, layer: 'F.Cu', from_mm: [0, 0], to_mm: [10, 0], width_mm: 0.3, ohm, source, uncertainty_pct: 5,
})
const answer = (net: string, ohm: number | null, precise: boolean): ImpedanceAnswer => ({
  state: 'ready', reason: null, net, precise, segments: ohm === null ? [] : [piece(net, ohm, 'kisi')], pairs: [], crosstalk: [], vias: [], elapsed_s: 1,
})
const learned = (...answers: ImpedanceAnswer[]) => answers.reduce<KisiPieces | null>((known, next) => remembered(known, 'a', next), null)
const hop: FieldPlace = testPlace({ id: 'impedance-1', kind: 'impedance', value: 118, unit: 'ohm', at: null, detail: '54.8 Ω on the front', text: 'V5 on the back: 118 Ω.' })
const own = { impedance: [piece('V5', 54.8), piece('CLK', 50), piece('V5', 118.2)], places: [testPlace(), hop, { ...hop, id: 'impedance-2', net: 'CLK' }] }
const ohms = (net: string, pieces: FieldImpedance[]) => pieces.filter(item => item.net === net).map(item => item.ohm)

describe('pieces from kisi', () => {
  it('replace those of the net once they are precise, and no others', () => {
    const { impedance } = withKisi(own, learned(answer('V5', 54.6, true)), 'a')
    expect(ohms('V5', impedance)).toEqual([54.6])
    expect(ohms('CLK', impedance)).toEqual([50])
  })
  it('are left out while they are quick and the data set has its own', () => {
    expect(withKisi(own, learned(answer('V5', 54.6, false)), 'a')).toBe(own)
  })
  it('are used while quick for a net without pieces in the data set', () => {
    const known = learned(answer('USB_DP', 51.4, false))
    expect(ohms('USB_DP', withKisi(own, known, 'a').impedance)).toEqual([51.4])
    expect(ohms('USB_DP', withKisi(own, remembered(known, 'a', answer('USB_DP', 50.8, true)), 'a').impedance)).toEqual([50.8])
  })
  it('stay precise when a late quick answer or one without pieces follows', () => {
    const { impedance } = withKisi(own, learned(answer('V5', 54.6, true), answer('V5', 54.9, false), answer('V5', null, true)), 'a')
    expect(ohms('V5', impedance)).toEqual([54.6])
  })
  it('belong to one result and one stack', () => {
    const known = learned(answer('V5', 54.6, true))
    expect(withKisi(own, known, 'b')).toBe(own)
    expect(Object.keys(remembered(known, 'b', answer('CLK', 49, true))!.nets)).toEqual(['CLK'])
    const thicker = { ...testSummary, stack: { ...testSummary.stack, permittivity: [4.6] } }
    const key = kisiKey('p', 'r1', testSummary)
    expect(key).toBe(kisiKey('p', 'r1', { ...testSummary }))
    expect(new Set([key, kisiKey('p', 'r2', testSummary), kisiKey('q', 'r1', testSummary), kisiKey('p', 'r1', thicker)]).size).toBe(4)
    expect([kisiKey('p', null, testSummary), kisiKey('p', 'r1', null)]).toEqual([null, null])
  })
  it('make an impedance place of that net say where its number comes from', () => {
    const [drop, v5, clk] = withKisi(own, learned(answer('V5', 54.6, true)), 'a').places
    expect(drop).toBe(own.places[0])
    expect([v5.value, v5.detail]).toEqual([118, '54.8 Ω on the front. From the formula, before the precise calculation.'])
    expect(v5.text).toBe('V5 on the back: 118 Ω. From the formula, before the precise calculation.')
    expect(clk).toBe(own.places[2])
    expect(withKisi({ ...own, places: [{ ...hop, detail: '' }] }, learned(answer('V5', 54.6, true)), 'a').places[0].detail).toBe('From the formula, before the precise calculation.')
  })
})
