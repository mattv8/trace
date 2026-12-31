import { describe, expect, it } from 'vitest'
import { channelFlags, channelPlace, connectionMarks, impedanceLabels, padRings, ringedPads, spotAt, type RingChoice } from './boardMarks'
import type { BoardView } from './boardView'
import type { FieldChannel } from './fieldApi'
import type { FieldConnection, FieldPad } from './fieldData'
import type { ImpedancePiece } from './fieldPicture'
import { testPlace } from './fieldTestView'

const view: BoardView = { width: 1000, height: 400, scale: 20, x: 0, y: 0, mirrored: false }
const pad = (ref: string, name: string, net: string, at: [number, number]) => ({ ref, pad: name, net, at_mm: at }) as unknown as FieldPad
const pads = [pad('J1', '1', 'V5', [5, 10]), pad('J1', '2', 'GND', [5, 13]), pad('J2', '1', 'V5', [45, 10])]
const connection = (id: string, kind: FieldConnection['kind'], pin: [string, string]): FieldConnection =>
  ({ id, kind, net: 'V5', pads: [pin], return_pads: [['J1', '2']], chosen: 'automatic', candidates: [] })
const connections = [connection('source:supply', 'source', ['J1', '1']), connection('load:device', 'load', ['J2', '1'])]
const channel = (number: FieldChannel['number'], trace: string, shown = true): FieldChannel => ({ number, trace, label: '', unit: 'V', shown })
const nothing: RingChoice = { channels: [], place: null, part: '', net: '', pointed: [] }
const tips = (path: string) => path.match(/[\d.]+/g)!.map(Number)

describe('marks on the board', () => {
  it('rings the pads that can be probed, but not those of the return net', () => {
    const ringed = ringedPads({ pads, connections, places: [] }, nothing)
    expect(padRings(pads, ringed, view).map(ring => ring.key)).toEqual(['J1.1', 'J2.1'])
  })
  it('rings on a dense board only what was asked for', () => {
    const many = [...pads, ...Array.from({ length: 11 }, (_, index) => pad('U1', String(index + 1), index < 2 ? 'CLK' : `N${index}`, [10 + index, 5]))]
    const place = testPlace({ id: 'drop', from: { ref: 'J1', pad: '1', at_mm: [5, 10] }, to: { ref: 'J2', pad: '1', at_mm: [45, 10] } })
    const ringed = (choice: Partial<RingChoice>, all = many) => [...ringedPads({ pads: all, connections, places: [place] }, { ...nothing, ...choice })]
    expect(ringed({}, many.slice(0, -1))).toHaveLength(12)
    expect(ringed({})).toEqual([])
    expect(ringed({ place: 'drop' })).toEqual(['J1.1', 'J2.1'])
    expect(ringed({ channels: [channel(1, 'i:U1.4'), channel(2, 'v:U1.5', false), channel(3, 'b:1,2,0.5')] })).toEqual(['U1.4'])
    expect(ringed({ net: 'CLK' })).toEqual(['U1.1', 'U1.2'])
    expect(ringed({ part: 'J1' })).toEqual(['J1.1'])
    expect(ringed({ pointed: ['J1.2'] })).toEqual(['J1.2'])
    expect(ringed({ pointed: ['J1.1', 'J2.1'] })).toEqual(['J1.1', 'J2.1'])
  })
  it('points into the board where current enters and out where it leaves', () => {
    const [enters, leaves] = connectionMarks(connections, pads, view, 500)
    const [tip, , base] = tips(enters.path), [tipOut, , baseOut] = tips(leaves.path)
    expect(tip > base && base < 100).toBe(true)
    expect(tipOut > baseOut && baseOut > 900).toBe(true)
  })
  it('stacks the flags of one pad and leaves out hidden channels', () => {
    const flags = channelFlags([channel(1, 'v:J1.1'), channel(2, 'i:J1.1'), channel(3, 'v:J2.1', false)], pads, view, 500)
    expect(flags.map(flag => flag.number)).toEqual([1, 2])
    expect(flags[1].at[1]).toBeLessThan(flags[0].at[1])
    expect(flags[0].at[0]).toBeLessThan(100)
  })
  it('finds pads, free places and nothing for a difference', () => {
    expect(channelPlace('i:J2.1', pads)).toEqual([45, 10])
    expect(channelPlace('b:12.5,-3,0.5', pads)).toEqual([12.5, -3])
    expect(channelPlace('d:J2.1-J1.1', pads)).toBeNull()
  })
  it('gives a click to the nearest pad within reach, else to the place', () => {
    expect(spotAt(pads, view, [108, 205], 12).pad?.pad).toBe('1')
    expect(spotAt(pads, view, [104, 240], 60).pad?.pad).toBe('2')
    expect(spotAt(pads, view, [500, 200], 22)).toEqual({ pad: null, at: [25, 10] })
  })
})

describe('impedance values', () => {
  const piece = (layer: string, from: number, to: number, label: string): ImpedancePiece => ({
    net: 'V5', layer, from_mm: [from, 10], to_mm: [to, 10], label,
    width_mm: 0.2, ohm: 50, source: 'formula', uncertainty_pct: 5, position: 0.5, ratio: 1,
  })
  const labels = (...pieces: ReturnType<typeof piece>[]) => impedanceLabels({ pieces, impedanceNet: 'V5' }, ['F.Cu', 'B.Cu'], view)
  it('stand above the front and below copper behind it', () => {
    const [front, behind] = labels(piece('F.Cu', 1, 20, '54.8 Ω'), piece('B.Cu', 25, 35, '118 Ω'))
    expect(front.at[1]).toBeLessThan(200)
    expect(behind.at[1]).toBeGreaterThan(200)
  })
  it('name the most unusual pieces first while no net is chosen', () => {
    const pieces = Array.from({ length: 14 }, (_, index) => ({ ...piece('F.Cu', 1 + index * 3, 3 + index * 3, `${60 + index} Ω`), net: `N${index}`, ratio: 1.2 + index / 10 }))
    const shown = impedanceLabels({ pieces: [...pieces, { ...pieces[0], ratio: 1.05, label: '50 Ω' }], impedanceNet: null }, ['F.Cu'], view)
    expect(shown).toHaveLength(12)
    expect(shown[0].text).toBe('73 Ω')
    expect(shown.map(label => label.text)).not.toContain('50 Ω')
  })
  it('leave out short pieces and repeats close by', () => {
    expect(labels(piece('F.Cu', 1, 20, '54.8 Ω'), piece('F.Cu', 20, 26, '54.8 Ω'), piece('F.Cu', 40, 41, '60 Ω')).map(label => label.text)).toEqual(['54.8 Ω'])
  })
})
