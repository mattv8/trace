import { afterEach, describe, expect, it, vi } from 'vitest'
import type { FieldQuantity, ImpedanceAnswer } from './fieldApi'
import { parseFieldData, type FieldData } from './fieldData'
import {
  colourOf, fieldHeights, fieldPicture, fieldTrace, isIdle, isPeakReady, legendGradient, needsPreparation, paint, peakRange, pictureSummary, preparePeak,
  labelledPieces, preparePicture, showFlow, showMoment, showPeak, trackFlow, valueColours,
  type FieldColours, type FieldGround, type FieldPicture, type PictureRequest,
} from './fieldPicture'
import { remembered, withKisi } from './fieldKisi'
import { testColours as colours } from './fieldTestColours'
import { plainHeader, TestFile, type TestBlock } from './fieldTestFile'

afterEach(() => vi.restoreAllMocks())

type Header = Record<string, unknown> & {
  pads: { ref: string; pad: string; net: string; at_mm: number[]; layers: string[]; voltage?: string | null; current?: string | null }[]
  copper: ({ net: string; density?: TestBlock; potential?: TestBlock; highest?: number } & Record<string, unknown>)[]
  nets: Record<string, { state: string; reference?: string[]; return?: { net: string; [key: string]: unknown }; [key: string]: unknown }>
  magnetic: { highest?: number[]; [key: string]: unknown } | unknown[]
  impedance: ReturnType<typeof piece>[]
  stack: { assumed: boolean; via_plating_mm?: number }
}

const MICRO = 1e-6
const piece = (net: string, layer: string, ohm: number, from: number, to: number) => ({
  net, layer, ohm, from_mm: [from, 0], to_mm: [to, 0], width_mm: 1, source: 'formula', uncertainty_pct: 2,
})

/**
 * V5 runs 10 mm from J1.1 to J2.1 on F.Cu, 1 mm wide. Samples at 0, 1 and 3 us:
 * J2.1 lies 0, 200 and -100 mV below J1.1; the density is 10, 20 and -5 A/mm2 towards J2.
 * GND returns on In1.Cu, 2 x 2 cells of 5 mm, the last one a hole: 1, 2, 4 A/mm2 times 1, 2, -0.5.
 */
function board(change: (header: Header, file: TestFile) => void = () => {}, analysis = 'tran'): FieldData {
  const file = new TestFile()
  const isAc = analysis === 'ac'
  const track = {
    layer: 'F.Cu', form: 'mesh',
    positions: file.add('f4', [4, 2], [0, -0.5, 10, -0.5, 10, 0.5, 0, 0.5]),
    triangles: file.add('u2', [2, 3], [0, 1, 2, 0, 2, 3]),
  }
  const header = {
    ...plainHeader, analysis,
    axis: { unit: isAc ? 'Hz' : 's', values: file.add('f4', [3], isAc ? [1e6, 1e7, 1e8] : [0, 1 * MICRO, 3 * MICRO]) },
    bases: {
      current: { coefficients: isAc
        ? file.add('f4', [2, 3, 2], [1, 0, 0.6, 0.8, 0, 0, 0, 1, 0, 0, 0, 0])
        : file.add('f4', [2, 3], [1, 2, -0.5, 0, 1, 0]) },
      voltage: { coefficients: isAc
        ? file.add('f4', [2, 3, 2], [5, 0, 5, 0, 5, 0, 0, 0, 0.12, 0.16, 0, 0])
        : file.add('f4', [2, 3], [5, 5, 5, 0, 0.2, -0.1]) },
    },
    copper: [
      { ...track, id: 'v5', net: 'V5', density: file.add('f4', [2, 4, 2], [10, 0, 10, 0, 10, 0, 10, 0, ...Array(8).fill(0)]),
        potential: file.add('f4', [2, 4], [1, 1, 1, 1, 0, -1, -1, 0]) },
      { ...track, id: 'lost', net: 'LOST', layer: 'B.Cu', density: file.add('f4', [2, 4, 2], Array(16).fill(500)),
        potential: file.add('f4', [2, 4], Array(8).fill(500)) },
      { id: 'gnd', net: 'GND', layer: 'In1.Cu', form: 'raster', origin_mm: [0, -5], pitch_mm: 5, size: [2, 2],
        mask: file.add('u1', [2, 2], [1, 1, 1, 0]),
        density: file.add('i2', [2, 2, 2, 2], [-10, 0, 0, 20, -24, 32, 999, 999, ...Array(8).fill(0)], 0.1) },
    ],
    magnetic: {
      origin_mm: [0, -5], pitch_mm: 5, size: [2, 2], heights_mm: [0.5, -0.5],
      // Above: (3, 0, 4) uT in the first cell for each ampere of the first pattern, and 12 uT upwards for the second. Below: 2 uT in the last.
      values: file.add('f4', [2, 2, 2, 2, 3], [
        3, 0, 4, ...Array(9).fill(0), ...Array(9).fill(0), 0, 2, 0,
        0, 12, 0, ...Array(9).fill(0), ...Array(12).fill(0),
      ].map(value => value * MICRO)),
    },
    electric: {
      origin_mm: [0, -5], pitch_mm: 5, size: [2, 2], heights_mm: [0, -1],
      values: file.add('f4', [2, 2, 2, 2, 3], [6, 0, 8, 1, 0, 0, ...Array(6).fill(0), 0, 0, 3, ...Array(9).fill(0), ...Array(24).fill(0)]),
    },
    impedance: [piece('V5', 'F.Cu', 50, 0, 6), piece('V5', 'B.Cu', 100, 6, 10), piece('V5', 'F.Cu', 40, 10, 11), piece('CLK', 'F.Cu', 90, 0, 5)],
    pads: [
      { ref: 'J1', pad: '1', net: 'V5', at_mm: [0, 0], layers: ['F.Cu'], voltage: 'v:J1.1', current: 'i:J1.1' },
      { ref: 'J2', pad: '1', net: 'V5', at_mm: [10, 0], layers: ['*.Cu'], voltage: 'v:J2.1', current: 'i:J2.1' },
    ],
    nets: {
      V5: { state: 'approximate', reference: ['J1', '1'], return: { net: 'GND', layers: ['In1.Cu'], share_dc: 0.2, share_fast: 0.7, fast_hz: 1e7 } },
      GND: { state: 'ok' },
      LOST: { state: 'missing', reason: 'No model.', reference: ['J1', '1'] },
    },
    places: [
      { id: 'g1', kind: 'gap', net: 'V5', other_net: 'GND', layer: 'In1.Cu', at_mm: [1, 1], value: 12, unit: 'V/mm', at: null, text: 'low',
        from: { ref: null, pad: null, at_mm: [0, 1] }, to: { ref: null, pad: null, at_mm: [2, 1] } },
      { id: 'g2', kind: 'gap', net: 'V5', other_net: 'GND', layer: 'In1.Cu', at_mm: [9, 1], value: 25, unit: 'V/mm', at: null, text: 'high' },
    ],
  } as unknown as Header
  change(header, file)
  const result = parseFieldData(file.pack(header))
  if (!result.ok) throw new Error(result.error)
  return result.data
}

const spaced = (text: string | null) => text?.replaceAll('\u00a0', ' ') ?? null

function picture(quantity: FieldQuantity, request: Partial<PictureRequest> = {}, data = board()): FieldPicture {
  return fieldPicture(data, { quantity, net: 'V5', heightMm: 0.5, scale: 'auto', ...request })
}

/** What a mesh shows at this value. */
function colourAt(shown: FieldPicture, value: number): number[] {
  const { words, perValue, zero } = valueColours(shown, 'copper', colours('dark'))
  const word = words[Math.max(0, Math.min(words.length - 1, Math.round(value * perValue) + zero))]
  return [0, 8, 16, 24].map(shift => word >>> shift & 255)
}

const legendOf = ({ legend }: FieldPicture) => [legend.low, legend.high, legend.mark && `${spaced(legend.mark.text)} at ${Number(legend.mark.at.toFixed(3))}`].map(spaced)

function valuesAt(shown: FieldPicture, value: number, phaseDeg = 0): number[][] {
  showMoment(shown, { value, phaseDeg })
  return shown.surfaces.map(surface => [...surface.values].map(number => Number(number.toFixed(3))))
}

describe('a sweep beyond the highest valid frequency', () => {
  const sweep = (highest_hz: number) => board(header => { header.limits = { ...plainHeader.limits, highest_hz } }, 'ac')
  const peakOf = (data: FieldData) => {
    const shown = picture('voltage-drop', {}, data)
    showPeak(shown)
    return Math.max(...shown.surfaces[0].values)
  }
  it('has its peak only where the fields hold', () => {
    expect(peakOf(sweep(2e7))).toBeCloseTo(200, 3)
    expect(peakOf(sweep(2e6))).toBeCloseTo(0, 5)
    expect(peakRange(sweep(2e7))).toBe('up to 20\u00a0MHz')
    expect(spaced(pictureSummary(picture('voltage-drop', {}, sweep(2e7)), null))).toContain('Voltage drop up to 20 MHz')
  })
  it('covers the whole run where the limit cuts off nothing, or everything', () => {
    for (const highest of [1e9, 1e5]) {
      expect(peakOf(sweep(highest))).toBeCloseTo(200, 3)
      expect(peakRange(sweep(highest))).toBe('over the run')
    }
  })
})

describe('copper without current', () => {
  it('counts as idle copper, not as a net without a value', () => {
    const data = board(header => { delete header.copper[0].density; header.nets.V5 = { state: 'ok', reference: ['J1', '1'] } })
    const shown = picture('current-density', {}, data)
    expect(shown.netsWithoutValue).toEqual(['LOST'])
    const surface = shown.surfaces.find(item => item.net === 'V5')!
    showMoment(shown, { value: 1 * MICRO, phaseDeg: 0 })
    expect([...surface.values]).toEqual([0, 0, 0, 0])
    expect(isIdle(shown, surface)).toBe(true)
  })
})

describe('idle copper on the 3D model', () => {
  const quietIn = (scheme: 'dark' | 'light', ground: FieldGround) => [...colours(scheme, ground).copper.usual.bytes.subarray(0, 3)]
  it('has a darker grey in light mode only', () => {
    expect(quietIn('dark', 'model')).toEqual(quietIn('dark', 'canvas'))
    expect(quietIn('light', 'model')[0]).toBeLessThan(quietIn('light', 'canvas')[0])
  })
  it('stands in the legend where it differs from Layout', () => {
    const shown = picture('current-density')
    const gradient = (scheme: 'dark' | 'light', ground: FieldGround) => legendGradient(shown, colours(scheme, ground))
    expect(gradient('light', 'model')).toContain(`rgb(${quietIn('light', 'model').join(', ')}) 0% 2%`)
    expect(gradient('light', 'canvas').match(/linear-gradient/g)).toHaveLength(1)
    expect(gradient('dark', 'model')).toBe(gradient('dark', 'canvas'))
    expect(legendGradient(picture('return-path'), colours('light', 'model')).match(/linear-gradient/g)).toHaveLength(1)
  })
})

describe('Voltage drop', () => {
  it('has signs in a narrow strip, and names what they count from', () => {
    const short = (data = board(), quantity: FieldQuantity = 'voltage-drop') => Object.values(picture(quantity, {}, data).legend.short).map(spaced)
    expect(short()).toEqual(['+100 mV', '−200 mV', 'from J1.1'])
    expect(short(undefined, 'magnetic-field')).toEqual(['0.08', '15.6 µT', '0.5 mm above the board'])
    expect(short(undefined, 'impedance')).toEqual(['40 Ω', '100 Ω', ''])
  })
  it('counts down from the reference pad, over the whole run', () => {
    const shown = picture('voltage-drop')
    expect(shown.scale).toEqual({ kind: 'linear', low: 0, high: 200, middle: null })
    expect(legendOf(shown)).toEqual(['100 mV above J1.1', '200 mV below J1.1', '0 at 0.333'])
    expect(shown.surfaces.map(surface => surface.net)).toEqual(['V5'])
    expect(valuesAt(shown, 0.5 * MICRO)).toEqual([[0, 100, 100, 0]])
    expect(valuesAt(shown, 3 * MICRO)).toEqual([[0, -100, -100, 0]])
    showPeak(shown)
    expect([...shown.surfaces[0].values].map(Math.round)).toEqual([0, 200, 200, 0])
  })

  it('names nets without a value and an approximate net, and never shows their numbers', () => {
    const shown = picture('voltage-drop')
    expect(shown.netsWithoutValue).toEqual(['LOST', 'GND'])
    expect(shown.approximate).toBe(true)
    expect(picture('voltage-drop', { net: null }).approximate).toBe(false)
  })

  it('shows nothing for a net whose reference pad is unknown or far from its copper', () => {
    for (const change of [
      (header: Header) => { header.nets.V5.reference = ['J9', '1'] },
      (header: Header) => { header.pads[0].at_mm = [-4, 0] },
      (header: Header) => { header.pads[0].layers = ['B.Cu'] },
    ]) expect(picture('voltage-drop', {}, board(change)).missing).toBe('not-in-result')
  })

  it('takes the nearest copper when a gap surrounds the reference pad', () => {
    const shown = picture('voltage-drop', {}, board(header => { header.pads[0].at_mm = [-1, 0] }))
    expect(shown.scale.high).toBe(200)
  })

  it('says so when the highest value lies above the reference, as on a ground net', () => {
    const shown = picture('voltage-drop', {}, board(header => { header.nets.V5.reference = ['J2', '1'] }))
    expect(legendOf(shown)).toEqual(['200 mV above J2.1', '100 mV below J2.1', '0 at 0.667'])
  })
})

describe('Current density', () => {
  it('shows the size of the density of all copper with known currents', () => {
    const shown = picture('current-density')
    expect(legendOf(shown)).toEqual(['0', '20 A/mm² in the trace', null])
    expect(shown.surfaces.map(surface => surface.id)).toEqual(['v5', 'gnd'])
    expect(valuesAt(shown, 3 * MICRO)).toEqual([[5, 5, 5, 5], [0.5, 1, 2, NaN]])
    expect(shown.netsWithoutValue).toEqual(['LOST'])
  })
})

describe('Return path', () => {
  it('shows the return plane of the selected net over two hundred to one', () => {
    const shown = picture('return-path')
    expect(shown.scale).toEqual({ kind: 'log', low: 0.04, high: 8, middle: null })
    expect(legendOf(shown)).toEqual(['0.04', '8 A/mm² in the ground plane', null])
    expect(valuesAt(shown, 1 * MICRO)).toEqual([[2, 4, 8, NaN]])
  })

  it('asks for a net, and tells a net without a return plane apart', () => {
    expect(picture('return-path', { net: 'V5' }).net).toBe('V5')
    expect(picture('return-path', { net: null }).missing).toBe('select-net')
    expect(picture('return-path', { net: 'GND' }).missing).toBe('not-in-result')
    expect(pictureSummary(picture('return-path', { net: null }), null)).toBe('Select a net to see its return path.')
  })

  it('names a plane that is not ground', () => {
    const shown = picture('return-path', {}, board(header => {
      header.nets.V5.return!.net = 'V3'
      header.copper[2].net = 'V3'
    }))
    expect(spaced(shown.legend.high)).toBe('8 A/mm² in the V3 plane')
  })
})

describe('copper without current', () => {
  it('is what stays under 2 % of the scale during the whole run', () => {
    const shown = picture('current-density', {}, board(header => { header.copper[0].highest = 20; header.copper[2].highest = 0.3 }))
    expect(shown.surfaces.map(surface => isIdle(shown, surface))).toEqual([false, true])
  })
})

it('says when a return path is the current of several nets', () => {
  const shared = picture('return-path', {}, board(header => { header.nets.CLK = { state: 'ok', return: header.nets.V5.return } }))
  expect(spaced(shared.legend.high)).toMatch(/^8 A\/mm² in the ground plane, all nets together$/)
  expect(shared.isShared).toBe(true)
  expect(picture('return-path').isShared).toBe(false)
})

describe('Impedance', () => {
  it('lies around the length-weighted median of the selected net, by ratio', () => {
    const shown = picture('impedance')
    // 40 ohm on 1 mm, 50 ohm on 6 mm, 100 ohm on 4 mm: half of 11 mm is reached at 50 ohm.
    expect(shown.scale).toEqual({ kind: 'diverging', low: 25, high: 100, middle: 50 })
    // The bar ends at 40 ohm, which the net has, and not at the 25 ohm that mirror its 100.
    expect(legendOf(shown)).toEqual(['40 Ω', '100 Ω', '50 Ω at 0.244'])
    expect(shown.pieces.map(entry => [spaced(entry.label), Number(entry.position.toFixed(4))]))
      .toEqual([['50 Ω', 0.5], ['100 Ω', 1], ['40 Ω', 0.339], ['90 Ω', 0.5]])
    expect(shown.still).toBe('From geometry, independent of time')
    expect(spaced(pictureSummary(shown, null))).toBe('Impedance, highest 100 Ω on V5, B.Cu.')
  })

  it('compares each net with itself when none is selected', () => {
    expect(legendOf(picture('impedance', { net: null }))).toEqual(['50 %', "200 % of each net's usual impedance", '100 % at 0.5'])
  })

  it('takes the usual value, colours and legend from the pieces that kisi put in place of its own', () => {
    const precise = { net: 'V5', precise: true, segments: [piece('V5', 'F.Cu', 48, 0, 6), piece('V5', 'B.Cu', 96, 6, 10)] } as unknown as ImpedanceAnswer
    const known = remembered(null, 'a', precise)
    const data = board()
    const shown = picture('impedance', {}, { ...data, header: withKisi(data.header, known, 'a') })
    expect(shown.pieces.filter(item => item.net === 'V5').map(item => [spaced(item.label), item.position])).toEqual([['48 Ω', 0.5], ['96 Ω', 1]])
    expect(legendOf(shown)).toEqual(['48 Ω usual', '96 Ω', null])
    expect(legendGradient(shown, colours('dark'))).toMatch(/^linear-gradient\(90deg, rgb\(138, 138, 138\) 0%, .*rgb\(179, 80, 26\) 100%\)$/)
    expect(shown.pieces.filter(item => item.net === 'CLK').map(item => spaced(item.label))).toEqual(['90 Ω'])
  })

  it('labels the chosen net, or of all nets the pieces more than 10 % off, at most 12', () => {
    const labels = (request: Partial<PictureRequest>, data = board()) => {
      const { pieces, most } = labelledPieces(picture('impedance', request, data))
      return [pieces.map(item => `${item.net} ${spaced(item.label)}`), most]
    }
    expect(labels({ net: 'CLK' })).toEqual([['CLK 90 Ω'], Infinity])
    expect(labels({ net: null })).toEqual([['V5 100 Ω', 'V5 40 Ω'], 12])
    const alone = board(header => { header.impedance = header.impedance.slice(0, 2) })
    expect(labels({ net: null }, alone)).toEqual([['V5 50 Ω', 'V5 100 Ω'], Infinity])
  })

  it('keeps small deviations pale', () => {
    const shown = picture('impedance', { net: 'CLK' })
    const { scale } = shown
    expect(legendOf(shown)).toEqual(['90 Ω usual', 'on the whole net', null])
    expect([scale.low, scale.high].map(ohm => Number(ohm.toFixed(2)))).toEqual([81.82, 99])
  })
})

describe('Magnetic field', () => {
  it('shows the height asked for, above and below the board', () => {
    const above = picture('magnetic-field')
    // At 1 us: 2 * (3, 0, 4) + 1 * (0, 12, 0) = (6, 12, 8), size 15.62
    expect(legendOf(above)).toEqual(['0.08', '15.6 µT 0.5 mm above the board', null])
    expect(valuesAt(above, 1 * MICRO)).toEqual([[15.62, 0, 0, 0]])
    const below = picture('magnetic-field', { heightMm: -0.4 })
    expect(legendOf(below)).toEqual(['0.02', '4 µT 0.5 mm below the board', null])
    expect(valuesAt(below, 1 * MICRO)).toEqual([[0, 0, 0, 4]])
    expect(below.heightMm).toBe(-0.5)
  })

  it('takes the volume with the nearest height out of several', () => {
    const data = board((header, file) => {
      const far = { origin_mm: [0, -5], pitch_mm: 10, size: [1, 1], heights_mm: [2, 5], highest: [2e-6, 1e-6], values: file.add('f4', [2, 2, 1, 1, 3], [0, 0, 2e-6, 0, 0, 1e-6, ...Array(6).fill(0)]) }
      header.magnetic = [header.magnetic, far]
    })
    expect(fieldHeights(data, 'magnetic-field')).toEqual([-0.5, 0.5, 2, 5])
    expect(fieldHeights(data, 'electric-stress')).toEqual([-1, 0])
    expect(fieldHeights(data, 'voltage-drop')).toEqual([])
    expect(legendOf(picture('magnetic-field', { heightMm: 4 }, data))[1]).toBe('1 µT 5 mm above the board')
    expect(legendOf(picture('magnetic-field', { heightMm: 0.6 }, data))[1]).toBe('15.6 µT 0.5 mm above the board')
    expect(fieldTrace(data, 'magnetic', [2, -3], 2)![0]).toBeCloseTo(2e-6, 12)
  })

  it('gives the size at one place for every sample', () => {
    const data = board()
    const trace = [...fieldTrace(data, 'magnetic', [2, -3], 0.5)!].map(tesla => Number((tesla / MICRO).toFixed(3)))
    expect(trace).toEqual([5, 15.621, 2.5])
    expect([...fieldTrace(data, 'electric', [2, -3], 0)!]).toEqual([50, 50, 50])
    expect(fieldTrace(data, 'magnetic', [11, 0], 0.5)).toBeNull()
  })
})

describe('Electric stress', () => {
  it('takes its scale from the ranked gaps, not from the edges of the picture', () => {
    const shown = picture('electric-stress', { heightMm: 0 })
    expect(legendOf(shown)).toEqual(['0', '25 V/mm', null])
    expect(valuesAt(shown, 0)).toEqual([[50, 5, 0, 0]])
    expect(shown.gaps.map(gap => [gap.place, spaced(gap.label), gap.from, gap.to]))
      .toEqual([['g1', '12 V/mm', [0, 1], [2, 1]], ['g2', '25 V/mm', [9, 1], [9, 1]]])
    expect(spaced(pictureSummary(shown, null))).toBe('Electric stress, highest 25 V/mm between V5 and GND.')
    expect(valuesAt(picture('electric-stress', { heightMm: -1 }), 0)).toEqual([[15, 0, 0, 0]])
  })

  it('takes the finer picture at the copper when the data set has one', () => {
    const data = board((header, file) => {
      header.electric_surface = { origin_mm: [0, -5], pitch_mm: 5, size: [2, 2], heights_mm: [0],
        values: file.add('f4', [2, 1, 2, 2, 3], [0, 3, 4, ...Array(21).fill(0)]) }
    })
    expect(valuesAt(picture('electric-stress', { heightMm: 0 }, data), 0)).toEqual([[25, 0, 0, 0]])
    expect(valuesAt(picture('electric-stress', { heightMm: -1 }, data), 0)).toEqual([[15, 0, 0, 0]])
    expect(fieldTrace(data, 'electric', [2, -3], 0)![0]).toBe(25)
  })

  it('uses the picture itself without gaps', () => {
    expect(picture('electric-stress', { heightMm: 0 }, board(header => { header.places = [] })).scale.high).toBe(50)
  })
})

describe('alternating current', () => {
  it('turns with the phase; the scale is the longest half axis', () => {
    const data = board(undefined, 'ac')
    const drop = picture('voltage-drop', {}, data)
    // 0.12 + 0.16j volts: size 200 mV
    expect(legendOf(drop)).toEqual(['200 mV above J1.1', '200 mV below J1.1', '0 at 0.5'])
    expect([0, 90, 180].map(phase => valuesAt(drop, 1e7, phase)[0][1])).toEqual([120, -160, -120])
    const field = picture('magnetic-field', {}, data)
    // At 1 MHz (3, 0, 4) and (0, 12, 0) are a quarter turn apart: 5 now, 12 later.
    expect([0, 90].map(phase => valuesAt(field, 1e6, phase)[0][0])).toEqual([5, 12])
    expect(field.scale.high).toBe(12)
    expect(Number((fieldTrace(data, 'magnetic', [2, -3], 0.5)![0] / MICRO).toFixed(3))).toBe(12)
    expect(spaced(pictureSummary(field, { value: 1e6, phaseDeg: 90 })))
      .toBe('Magnetic field at 1 MHz, phase 90°, highest 12 µT at 2.5, -2.5 mm, 0.5 mm above the board.')
  })
})

describe('ranked ends in the data set', () => {
  const ranked = (header: Header) => {
    header.nets.V5.drop_range = [-0.121, 0.18]
    header.copper[0].highest = 16
    header.copper[2].highest = 7
    ;(header.magnetic as { highest?: number[] }).highest = [12e-6, 3.2e-6]
  }

  it('set the scale instead of the peaks of the picture', () => {
    const data = board(ranked)
    expect(legendOf(picture('voltage-drop', {}, data))).toEqual(['121 mV above J1.1', '180 mV below J1.1', '0 at 0.402'])
    expect(legendOf(picture('current-density', {}, data))).toEqual(['0', '16 A/mm² in the trace', null])
    expect(legendOf(picture('return-path', {}, data))).toEqual(['0.04', '7 A/mm² in the ground plane', null])
    expect(legendOf(picture('magnetic-field', {}, data))).toEqual(['0.06', '12 µT 0.5 mm above the board', null])
    expect(legendOf(picture('magnetic-field', { heightMm: -0.5 }, data))).toEqual(['0.02', '3.2 µT 0.5 mm below the board', null])
  })

  it('give larger values the end colour, and the sentence never names more', () => {
    const shown = picture('current-density', {}, board(ranked))
    expect(valuesAt(shown, 1 * MICRO)[0]).toEqual([20, 20, 20, 20])
    expect(colourAt(shown, 20)).toEqual([253, 231, 37, 255])
    expect(spaced(pictureSummary(shown, { value: 1 * MICRO, phaseDeg: 0 }))).toContain('highest 16 A/mm² at J1.1')
    const drop = picture('voltage-drop', {}, board(header => { ranked(header); header.nets.V5.drop_range = [-0.09, 0.18] }))
    showMoment(drop, { value: 3 * MICRO, phaseDeg: 0 })
    expect(spaced(pictureSummary(drop, { value: 3 * MICRO, phaseDeg: 0 }))).toContain('highest 90 mV above J1.1, at J2.1')
  })

  it('need no search over the run, except for the Peak view and where one is missing', async () => {
    const request: PictureRequest = { quantity: 'current-density', net: null, heightMm: 0, scale: 'auto' }
    const data = board(ranked)
    expect(needsPreparation(data, request)).toBe(false)
    const shown = fieldPicture(data, request)
    expect(isPeakReady(shown)).toBe(false)
    await preparePeak(shown)
    expect(isPeakReady(shown)).toBe(true)
    showPeak(shown)
    expect([...shown.surfaces[0].values]).toEqual([20, 20, 20, 20])

    const partly = board(header => { ranked(header); delete header.copper[2].highest })
    expect(needsPreparation(partly, request)).toBe(true)
    await preparePicture(partly, request)
    expect(needsPreparation(partly, request)).toBe(false)
    expect(needsPreparation(board(), { ...request, quantity: 'electric-stress' })).toBe(false)
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('a long search', () => {
  it('gives way between slices and stops when it is aborted', async () => {
    let now = 0
    vi.spyOn(performance, 'now').mockImplementation(() => now += 100)
    const pauses = vi.spyOn(globalThis, 'setTimeout')
    const shown = picture('return-path')
    const other = picture('return-path', {}, board(header => { header.copper[2].highest = 8 }))
    await expect(preparePeak(other, AbortSignal.abort(new Error('left')))).rejects.toThrow('left')
    expect(isPeakReady(other)).toBe(false)
    pauses.mockClear()
    await preparePeak(other)
    expect(pauses).toHaveBeenCalledTimes(3)
    showPeak(other)
    showPeak(shown)
    expect([...other.surfaces[0].values]).toEqual([...shown.surfaces[0].values])
  })
})

describe('barrels of vias', () => {
  /** Two vias of 0.3 mm with 25 um plating: a ring of pi * 0.025 * 0.325 = 0.025525 mm2. */
  const withVias = (header: Header, file: TestFile) => {
    header.stack = { assumed: false, via_plating_mm: 0.025 }
    const via = { at_mm: [5, 0], drill_mm: 0.3, from: 'F.Cu', to: 'In1.Cu' }
    header.vias = [
      { ...via, net: 'V5', current: file.add('f4', [2], [0.5, 0]) },
      { ...via, net: 'GND', current: file.add('f4', [2], [-0.25, 0]) },
      { ...via, net: 'LOST', current: file.add('f4', [2], [9, 9]) },
    ]
  }
  const barrelsAt = (quantity: FieldQuantity, value: number, change = withVias) => {
    const shown = picture(quantity, {}, board(change))
    showMoment(shown, { value, phaseDeg: 0 })
    paint(shown, colours('dark'))
    return shown.barrels && shown.barrels.vias.map((via, index) => [via.net, Number(shown.barrels!.values[index].toFixed(2))])
  }

  it('show the density in the plating, whatever the direction', () => {
    // 0.5 A * 2 and 0.25 A * 2 through the ring, and the same at -0.5 times the pattern
    expect(barrelsAt('current-density', 1 * MICRO)).toEqual([['V5', 39.18], ['GND', 19.59]])
    expect(barrelsAt('current-density', 3 * MICRO)).toEqual([['V5', 9.79], ['GND', 4.9]])
  })

  it('show only the vias of the return plane in Return path', () => {
    expect(barrelsAt('return-path', 1 * MICRO)).toEqual([['GND', 19.59]])
  })

  it('show the drop of the copper at their place, half way along the track', () => {
    expect(barrelsAt('voltage-drop', 1 * MICRO)).toEqual([['V5', 100]])
  })

  it('have a colour, a peak, and no value without a known plating', () => {
    const shown = picture('current-density', {}, board(withVias))
    showPeak(shown)
    paint(shown, colours('dark'))
    expect(shown.barrels!.values[0]).toBeCloseTo(39.18, 2)
    expect([...shown.barrels!.colours.subarray(0, 4)]).toEqual([253, 231, 37, 255])
    expect(barrelsAt('current-density', 0, (header, file) => { withVias(header, file); delete header.stack.via_plating_mm })).toBeNull()
  })
})

describe('summary', () => {
  it('names moment, size and pad', () => {
    const shown = picture('voltage-drop', {}, board(header => { delete header.nets.LOST; header.copper = [header.copper[0]] }))
    const at = (value: number) => {
      showMoment(shown, { value, phaseDeg: 0 })
      return spaced(pictureSummary(shown, { value, phaseDeg: 0 }))
    }
    expect(at(1 * MICRO)).toBe('Voltage drop at 1 µs, highest 200 mV at J2.1.')
    expect(at(3 * MICRO)).toBe('Voltage drop at 3 µs, highest 100 mV above J1.1, at J2.1.')
    expect(at(0)).toBe('Voltage drop at 0 s is zero everywhere.')
    showPeak(shown)
    expect(spaced(pictureSummary(shown, null))).toBe('Voltage drop over the whole run, highest 200 mV at J2.1.')
  })

  describe('of copper without a pad in reach', () => {
    /** An inner piece of V5 between two corners, whose highest value is at the lower right one. */
    function summaryWith([left, top, right, bottom]: number[], { last = 1, isJoined = false, elsewhere = 0 } = {}) {
      const shown = picture('voltage-drop', {}, board((header, file) => {
        delete header.nets.LOST
        const inner = {
          ...header.copper[0], id: 'inner', layer: 'In1.Cu', positions: file.add('f4', [4, 2], [left, top, right, top, right, bottom, left, bottom]),
          potential: file.add('f4', [2, 4], [1, 1, 1, 1, -elsewhere, -elsewhere, -last, -elsewhere]),
        }
        header.copper = [inner, header.copper[0]]
        header.pads.push({ ref: 'U1', pad: '3', net: 'V5', at_mm: [6, 2], layers: ['F.Cu'], voltage: null, current: null })
        if (isJoined) header.vias = [{ net: 'V5', at_mm: [6, 2], drill_mm: 0.3, from: 'F.Cu', to: 'In1.Cu', current: file.add('f4', [2], [0, 0]) }]
      }))
      showMoment(shown, { value: 1 * MICRO, phaseDeg: 0 })
      return spaced(pictureSummary(shown, { value: 1 * MICRO, phaseDeg: 0 }))
    }
    it('gives the position, also when a pad elsewhere has the same value', () => {
      expect(summaryWith([3, 1, 6, 2], { last: 1.0001 })).toBe('Voltage drop at 1 µs, highest 200 mV at 6, 2 mm on In1.Cu.')
    })
    it('names a pad on another layer only if a via joins it to that place', () => {
      expect(summaryWith([3, 1, 6, 2], { last: 1.1 })).toContain('at 6, 2 mm on In1.Cu')
      expect(summaryWith([3, 1, 6, 2], { last: 1.1, isJoined: true })).toBe('Voltage drop at 1 µs, highest 220 mV at U1.3.')
    })
    it('names the pad at whose corner the value is, but not one that another value lies between', () => {
      const cornerOfJ2 = [9.15, -0.85, 10.85, 0.85]
      expect(summaryWith(cornerOfJ2, { last: 1.1, elsewhere: 1.1 })).toBe('Voltage drop at 1 µs, highest 220 mV at J2.1.')
      expect(summaryWith(cornerOfJ2, { last: 1.1, elsewhere: 0.5 })).toContain('at 10.9, 0.9 mm on In1.Cu')
    })
  })
  it('names a place on a layer and the nets without a value', () => {
    const shown = picture('current-density')
    showMoment(shown, { value: 0, phaseDeg: 0 })
    expect(spaced(pictureSummary(shown, { value: 0, phaseDeg: 0 }))).toBe('Current density at 0 s, highest 10 A/mm² at J1.1. No value: 1 net.')
    const plane = picture('return-path')
    showMoment(plane, { value: 0, phaseDeg: 0 })
    expect(spaced(pictureSummary(plane, { value: 0, phaseDeg: 0 }))).toBe('Return path at 0 s, highest 4 A/mm² at 7.5, -2.5 mm on In1.Cu.')
  })
})

describe('nothing to show', () => {
  it('says that a result is not in the data set', () => {
    const empty = board(header => Object.assign(header, { copper: [], magnetic: null, electric: null, impedance: [], places: [] }))
    for (const quantity of ['voltage-drop', 'current-density', 'return-path', 'impedance', 'magnetic-field', 'electric-stress'] as const) {
      const shown = picture(quantity, {}, empty)
      expect(shown.missing).toBe('not-in-result')
      expect(pictureSummary(shown, null)).toContain('not in this result')
    }
  })

  it('draws a run without current as quiet copper', () => {
    const shown = picture('return-path', {}, board((header, file) => { header.copper[2].density = file.add('i2', [2, 2, 2, 2], Array(16).fill(0)) }))
    expect(spaced(shown.legend.high)).toBe('0 A/mm²')
    showMoment(shown, { value: 0, phaseDeg: 0 })
    paint(shown, colours('dark'))
    expect([...shown.surfaces[0].colours].filter((_, index) => index % 4 === 3)).toEqual([0, 0, 0, 0])
  })
})

describe('colours', () => {
  const rgb = (hex: string) => [1, 3, 5].map(from => parseInt(hex.slice(from, from + 2), 16))
  const viridis = ['#440154', '#472d7b', '#3b528b', '#2c728e', '#21918c', '#28ae80', '#5ec962', '#addc30', '#fde725']
  const at = (table: FieldColours['sequential'], share: number) => [...table.bytes.subarray(Math.round(share * 255) * 4, Math.round(share * 255) * 4 + 3)]

  it.each(['light', 'dark'] as const)('equal the tokens at every stop, %s', appearance => {
    const { sequential, diverging } = colours(appearance)
    const stops = appearance === 'dark' ? viridis : [...viridis].reverse()
    stops.forEach((stop, index) => expect(at(sequential, index / 8)).toEqual(rgb(stop)))
    const middle = appearance === 'dark' ? '#8a8a8a' : '#c4c4c4'
    ;['#2b5c8a', '#5b8fc0', '#a6c8e6', middle, '#f4b97a', '#e07b39', '#b3501a']
      .forEach((stop, index) => expect(at(diverging, index / 6)).toEqual(rgb(stop)))
  })

  it('paint copper: quiet below 2 %, the other ramp against the usual direction, the end above the scale', () => {
    const shown = picture('voltage-drop')
    expect([3.8, 200, 900, -200].map(value => colourAt(shown, value)))
      .toEqual([[...rgb('#3a3a3a'), 255], [...rgb('#fde725'), 255], [...rgb('#fde725'), 255], [...rgb('#b3501a'), 255]])
  })

  it('let planes fade in Voltage drop and Current density, but not tracks', () => {
    for (const quantity of ['voltage-drop', 'current-density'] as const) {
      const shown = picture(quantity, {}, board((header, file) => {
        header.copper[2].potential = file.add('f4', [2, 2, 2], [1, 1, 1, 1, 0, -1, 0, 0])
        header.nets.GND.reference = ['J3', '1']
        header.pads.push({ ref: 'J3', pad: '1', net: 'GND', at_mm: [2, -3], layers: ['In1.Cu'] })
      }))
      expect(shown.surfaces.map(surface => [surface.net, surface.look])).toEqual([['V5', 'copper'], ['GND', 'sheer']])
    }
  })

  it('paint cells as image rows, clear in holes, fading towards the low end', () => {
    const shown = picture('return-path')
    valuesAt(shown, 1 * MICRO)
    paint(shown, colours('dark'))
    const { colours: pixels, geometry } = shown.surfaces[0]
    // Cells (0,0) (0,1) (1,0) (1,1) hold 2, 4, 8 and a hole; the image starts with (0,0) (1,0).
    expect('size' in geometry && geometry.size).toEqual([2, 2])
    expect([...pixels.subarray(4, 8)]).toEqual([...rgb('#fde725'), 225])
    expect(pixels[15]).toBe(0)
    shown.surfaces[0].values.set([0.04, 0.4, 8, 8])
    paint(shown, colours('dark'))
    expect(pixels[3]).toBe(0)
    expect(pixels[8 + 3]).toBe(225)
  })

  it('give the legend bar and the pieces', () => {
    const dark = colours('dark')
    expect(legendGradient(picture('current-density'), dark)).toMatch(/^linear-gradient\(90deg, rgb\(68, 1, 84\) 0%, .*rgb\(253, 231, 37\) 100%\)$/)
    // 100 mV above and 200 mV below: a third of the bar is orange, up to the middle of its ramp.
    const both = legendGradient(picture('voltage-drop'), dark)
    expect(both).toMatch(/^linear-gradient\(90deg, rgb\(234, 154, 90\) 0%, .*rgb\(138, 138, 138\) 33\.33%, rgb\(68, 1, 84\) 33\.33%, .*rgb\(253, 231, 37\) 100%\)$/)
    const above = picture('voltage-drop', {}, board(header => { header.nets.V5.drop_range = [-0.2, 0] }))
    expect(legendOf(above)).toEqual(['200 mV above J1.1', '0', null])
    expect(legendGradient(above, dark)).toMatch(/^linear-gradient\(90deg, rgb\(179, 80, 26\) 0%, .*rgb\(138, 138, 138\) 100%\)$/)
    const shown = picture('impedance')
    expect(shown.pieces.slice(0, 2).map(entry => colourOf(entry, dark))).toEqual(['rgb(138, 138, 138)', 'rgb(179, 80, 26)'])
    // The bar starts in the colour of the 40 ohm piece.
    const lowest = colourOf(shown.pieces[2], dark)
    expect(lowest).toBe('rgb(165, 199, 228)')
    expect(legendGradient(shown, dark).startsWith(`linear-gradient(90deg, ${lowest} 0%`)).toBe(true)
    expect(legendGradient(shown, dark)).toMatch(/rgb\(138, 138, 138\) 24\.35%, .*rgb\(179, 80, 26\) 100%\)$/)
  })

  it('use the same arrays for every frame', () => {
    const shown = picture('current-density')
    const before = shown.surfaces.flatMap(({ values, colours: bytes }) => [values, bytes])
    valuesAt(shown, 0)
    paint(shown, colours('light'))
    expect(shown.surfaces.flatMap(({ values, colours: bytes }) => [values, bytes]).every((array, index) => array === before[index])).toBe(true)
  })
})

describe('current along a track', () => {
  it('has the size and the sign of the current into the copper at the pad it starts from', () => {
    const track = { net: 'V5', layer: 'F.Cu', from: [0, 0] as [number, number], to: [10, 0] as [number, number], widthMm: 1 }
    const back = { ...track, from: track.to, to: track.from }
    const flow = trackFlow(board(), [track, { ...track, net: 'LOST', layer: 'B.Cu' }, back])!
    expect(flow.tracks).toEqual([track, back])
    expect(flow.highest).toBe(20)
    // The current into J1.1: density times 1 mm times 0.035 mm
    for (const [time, ampere] of [[0, 0.35], [1 * MICRO, 0.7], [3 * MICRO, -0.175]]) {
      showFlow(flow, { value: time, phaseDeg: 0 })
      expect(flow.amperes[0]).toBeCloseTo(ampere, 6)
      expect(flow.amperes[1]).toBeCloseTo(-ampere, 6)
    }
  })

  it('is absent without copper that carries a known current', () => {
    expect(trackFlow(board(), [{ net: 'V5', layer: 'B.Cu', from: [0, 0], to: [1, 0], widthMm: 1 }])).toBeNull()
  })
})
