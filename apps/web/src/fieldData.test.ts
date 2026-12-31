import { describe, expect, it } from 'vitest'
import {
  axisPosition, coefficientsAt, distinctSamples, evaluate, evaluateSample, fieldWork, parseFieldData, patternsAt, patternsAtHeight, peakOverRun, spotAt,
  type FieldAnalysis, type FieldData, type FieldPatterns, type FieldSource, type Point,
} from './fieldData'
import { plainHeader, TestFile, type TestBlock } from './fieldTestFile'

type Header = Record<string, unknown> & {
  axis: { values: TestBlock }
  bases: { current?: unknown; voltage?: unknown }
  copper: ({ density: TestBlock; potential?: TestBlock; triangles?: TestBlock; layer: string } & Record<string, unknown>)[]
  places: ({ at_mm: number[] } & Record<string, unknown>)[]
  nets: { V5: Record<string, unknown> }
  magnetic: { highest?: number[]; [key: string]: unknown } | unknown[]
}

/** One triangle on F.Cu and 2 x 3 cells on In1.Cu, whose cell (0, 1) is a hole. The odd first byte leaves everything unaligned. */
function small(change: (header: Header, file: TestFile) => void = () => {}, analysis: FieldAnalysis = 'tran'): ArrayBuffer {
  const file = new TestFile()
  const complex = analysis === 'ac'
  file.add('u1', [1], [0])
  const header = {
    ...plainHeader, analysis,
    axis: { unit: complex ? 'Hz' : 's', values: file.add('f4', [3], [0, 1, 5]) },
    bases: {
      current: { coefficients: complex
        ? file.add('f4', [2, 3, 2], [1, 0, 3, 4, 0, 0, 0, 1, 0, 0, 2, 0])
        : file.add('f4', [2, 3], [1, 2, 0, 0, 1, -2]) },
      voltage: { coefficients: complex
        ? file.add('f4', [1, 3, 2], [3, 4, 0, -2, 0, 0])
        : file.add('i2', [1, 3], [10, 20, -30], 0.1) },
    },
    copper: [{
      id: 'track', net: 'V5', layer: 'F.Cu', form: 'mesh',
      positions: file.add('f4', [3, 2], [0, 0, 2, 0, 0, 2]),
      triangles: file.add('u2', [1, 3], [0, 1, 2]),
      density: file.add('i2', [2, 3, 2], [30, 0, 30, 0, 60, 0, 0, 80, 0, 80, 0, 0], [0.1, 0.05]),
      potential: file.add('f4', [1, 3], [1, 2, 4]),
    }, {
      id: 'plane', net: 'GND', layer: 'In1.Cu', form: 'raster', origin_mm: [10, 20], pitch_mm: 0.5, size: [2, 3],
      mask: file.add('u1', [2, 3], [1, 0, 1, 1, 1, 1]),
      density: file.add('i2', [2, 2, 3, 2], [1, 0, 9, 9, 2, 0, 3, 0, 4, 0, 5, 0, ...Array(12).fill(0)], 2),
    }],
    vias: [{ net: 'V5', at_mm: [1, 0], drill_mm: 0.3, from: 'F.Cu', to: 'B.Cu', current: file.add('f4', [2], [0.5, -0.25]) }],
    magnetic: {
      origin_mm: [0, 0], pitch_mm: 1, size: [1, 2], heights_mm: [0.5, -0.5],
      values: file.add('f4', [2, 2, 1, 2, 3], [1, 2, 2, 0, 0, 0, 4, 0, 0, 0, 3, 0, ...Array(12).fill(0)]),
    },
    nets: { V5: { state: 'ok', reason: null } },
    places: [{ id: 'p', kind: 'gap', net: 'V5', other_net: 'GND', layer: null, at_mm: [1, 1], value: 25, unit: 'V/mm', at: null, text: 'Sentence' }],
  } as unknown as Header
  change(header, file)
  return file.pack(header)
}

function parsed(buffer: ArrayBuffer): FieldData {
  const result = parseFieldData(buffer)
  if (!result.ok) throw new Error(result.error)
  return result.data
}

function errorOf(buffer: ArrayBuffer): string {
  const result = parseFieldData(buffer)
  return result.ok ? 'accepted' : result.error
}

const plain = (patterns: FieldPatterns): FieldSource => ({ patterns, reference: null, gain: 1 })

function valuesAt(source: FieldSource, position: number, phaseDeg = 0): number[] {
  const out = new Float32Array(source.patterns.points)
  evaluate(source, position, phaseDeg, fieldWork(source.patterns), out)
  return [...out]
}

describe('reading a file', () => {
  it('reads every part, also behind an odd number of bytes', () => {
    const data = parsed(small())
    expect([...data.axis]).toEqual([0, 1, 5])
    expect([...data.bases.voltage!.values].map(value => Number(value.toFixed(5)))).toEqual([1, 2, -3])
    expect(data.copper.map(item => [item.net, item.layer, item.form])).toEqual([['V5', 'F.Cu', 'mesh'], ['GND', 'In1.Cu', 'raster']])
    expect(valuesAt(plain(data.copper[1].density!), 0)).toEqual([2, expect.any(Number), 4, 6, 8, 10])
    expect(data.vias[0].current.points).toBe(1)
    expect(data.header.pads).toEqual([])
    expect(data.header.places[0]).toMatchObject({ title: 'Sentence', detail: '' })
  })

  it('reads an axis of f8 exactly, also when it does not lie on 8 bytes', () => {
    const axis = Float64Array.of(0, 1 / 3, 2 / 3)
    const block = (file: TestFile) => ({ ...file.add('u1', [24], [...new Uint8Array(axis.buffer)]), type: 'f8', shape: [3] })
    const at = (padding: number) => small((header, file) => {
      if (padding) file.add('u1', [padding], Array(padding).fill(0))
      header.axis.values = block(file)
    })
    for (let padding = 0; padding < 8; padding++) expect([...parsed(at(padding)).axis]).toEqual([...axis])
    axis[1] = NaN
    expect(errorOf(at(0))).toContain('axis.values has values that are not finite')
  })

  it('reads one volume or a list of volumes with their own squares', () => {
    const data = parsed(small((header, file) => {
      const coarse = { origin_mm: [0, 0], pitch_mm: 2, size: [1, 1], heights_mm: [5], values: file.add('f4', [2, 1, 1, 1, 3], [0, 0, 7, 0, 0, 0]) }
      header.magnetic = [header.magnetic, coarse]
    }))
    expect(data.magnetic!.map(volume => [volume.pitch_mm, volume.heights_mm])).toEqual([[1, [0.5, -0.5]], [2, [5]]])
    expect(parsed(small(header => { header.magnetic = [] })).magnetic).toBeNull()
    expect(errorOf(small(header => { header.magnetic = [header.magnetic, { ...(header.magnetic as Record<string, unknown>), pitch_mm: 0 }] }))).toContain('magnetic[1].pitch_mm')
  })

  it('accepts a data set without copper or fields', () => {
    const file = new TestFile()
    const data = parsed(file.pack({ ...plainHeader, analysis: 'op', axis: { unit: '', values: file.add('f4', [1], [0]) } }))
    expect([data.copper, data.vias, data.magnetic, data.electric]).toEqual([[], [], null, null])
  })

  it.each<[string, (header: Header, file: TestFile) => void, string]>([
    ['another version', () => {}, 'format version 2'],
    ['an unknown analysis', header => { header.analysis = 'noise' }, 'header.analysis'],
    ['an accessor behind the end', header => { header.copper[0].density.offset = 99999 }, 'copper[0].density reaches past the end'],
    ['a negative offset', header => { header.copper[0].density.offset = -4 }, 'copper[0].density.offset'],
    ['an unknown number type', header => { header.copper[0].density.type = 'f16' }, 'copper[0].density.type'],
    ['patterns that do not match the basis', header => { header.copper[0].density.shape = [1, 3, 2] }, 'expected 2 x 3 x 2'],
    ['a scale list of the wrong length', header => { header.copper[0].density.scale = [1] }, 'copper[0].density.scale'],
    ['a triangle without its point', (header, file) => { header.copper[0].triangles = file.add('u2', [1, 3], [0, 1, 3]) }, 'copper[0].triangles'],
    ['values that are not finite', (header, file) => { header.copper[0].potential = file.add('f4', [1, 3], [1, NaN, 1]) }, 'copper[0].potential has values'],
    ['an axis that turns back', (header, file) => { header.axis.values = file.add('f4', [3], [0, 2, 1]) }, 'axis.values turns back'],
    ['density without a current basis', header => { delete header.bases.current }, 'copper[0].density has no coefficients'],
    ['copper on an unknown layer', header => { header.copper[0].layer = 'In9.Cu' }, 'In9.Cu'],
    ['a place without coordinates', header => { header.places[0].at_mm = [1] }, 'places[0].at_mm'],
    ['a range that is not a pair', header => { header.nets.V5.drop_range = [1] }, 'nets.V5.drop_range'],
    ['ranked heights that do not match', header => { (header.magnetic as { highest?: number[] }).highest = [1e-6] }, 'magnetic.highest does not match'],
    ['a net without a state', header => { header.nets.V5 = {} }, 'nets.V5.state'],
    ['an impedance of zero', header => {
      header.impedance = [{ net: 'V5', layer: 'F.Cu', from_mm: [0, 0], to_mm: [1, 0], width_mm: 0.3, ohm: 0, source: 'formula', uncertainty_pct: 2 }]
    }, 'impedance[0].ohm'],
  ])('refuses %s with a readable reason', (name, change, reason) => {
    const buffer = small(change)
    if (name === 'another version') new DataView(buffer).setUint32(4, 2, true)
    expect(errorOf(buffer)).toContain(reason)
  })

  it('reads a net that is omitted from the scope of the calculation', () => {
    const data = parsed(small(header => { header.nets.V5 = { state: 'omitted', reason: 'outside the scope' } }))
    expect(data.header.nets.V5).toMatchObject({ state: 'omitted', reason: 'outside the scope' })
  })

  it('still refuses a net state it does not know', () => {
    expect(errorOf(small(header => { header.nets.V5 = { state: 'dropped' } }))).toContain('nets.V5.state')
  })

  it('never throws and never accepts a file cut at any length', () => {
    const file = small()
    for (let length = 0; length < file.byteLength; length++) expect(parseFieldData(file.slice(0, length)).ok).toBe(false)
    expect(errorOf(new TextEncoder().encode('<!doctype html>').buffer as ArrayBuffer)).toContain('not a field data file')
  })
})

describe('moments', () => {
  it('finds a place on uneven, falling, repeated and single axes', () => {
    const rising = Float64Array.of(0, 1, 5)
    expect([-1, 0, 0.5, 1, 2, 5, 9, NaN].map(value => axisPosition(rising, value))).toEqual([0, 0, 0.5, 1, 1.25, 2, 2, 0])
    expect([9, 4, 1, 0, -1].map(value => axisPosition(Float64Array.of(5, 1, 0), value))).toEqual([0, 0.25, 1, 2, 2])
    expect(axisPosition(Float64Array.of(0, 1, 1, 2), 1.5)).toBe(2.5)
    expect(axisPosition(Float64Array.of(7), 9)).toBe(0)
  })

  it('takes straight lines between samples and the real part of a turned phasor', () => {
    const out = new Float64Array(2)
    coefficientsAt(parsed(small()).bases.current!, 1.25, 0, out)
    expect([...out]).toEqual([1.5, 0.25])
    // (3 + 4j) turned by 0, 90, 180 degrees
    const turned = [0, 90, 180].map(phase => {
      coefficientsAt(parsed(small(undefined, 'ac')).bases.current!, 1, phase, out)
      return Number(out[0].toFixed(9))
    })
    expect(turned).toEqual([3, -4, -3])
  })

  it('combines scaled patterns into sizes, and into the drop below a reference', () => {
    const [track] = parsed(small()).copper
    // Sample 1: 2 * (3, 0) + 1 * (0, 4), then 2 * (6, 0)
    expect(valuesAt(plain(track.density!), 1)).toEqual([Math.fround(Math.hypot(6, 4)), Math.fround(Math.hypot(6, 4)), 12])
    // Sample 1: 2 V times 1, 2, 4, seen from the second point, in mV
    const drop = { patterns: track.potential!, reference: Float64Array.of(2), gain: 1000 }
    const values = valuesAt(drop, 1)
    expect(values).toHaveLength(3)
    values.forEach((value, index) => expect(value).toBeCloseTo([2000, 0, -4000][index], 3))
  })

  it('gives for ac the longest half axis of the turning vector', () => {
    const [track] = parsed(small(undefined, 'ac')).copper
    const source = plain(track.density!)
    for (const sample of [0, 1, 2]) {
      const longest = new Float32Array(3)
      evaluateSample(source, sample, fieldWork(source.patterns), longest)
      const swept = [0, 0, 0]
      for (let phase = 0; phase < 180; phase += 0.05) valuesAt(source, sample, phase).forEach((value, i) => { swept[i] = Math.max(swept[i], value) })
      longest.forEach((value, i) => expect(value).toBeCloseTo(swept[i], 4))
    }
  })
})

describe('peak over the run', () => {
  it('leaves out samples that repeat, and stays within 0.1 % of the full search', () => {
    const [samples, points] = [1500, 20]
    const wave = (sample: number, q: number) => Math.sin(2 * Math.PI * sample / 50 + q) + 0.3 * Math.cos(4 * Math.PI * sample / 50 * (q + 1))
    const basis = { count: 3, samples, complex: false,
      values: Float32Array.from({ length: 3 * samples }, (_, i) => wave(i % samples, Math.floor(i / samples)) * (1 + 1e-5 * Math.sin(i))) }
    const raw = Float32Array.from({ length: 3 * points }, (_, i) => Math.sin(i * 1.7) * 10)
    const source = plain({ basis, raw, scales: Float64Array.of(1, 1, 1), points, components: 1 })
    expect(distinctSamples(basis).length).toBeLessThan(150)
    const { values } = peakOverRun(source, fieldWork(source.patterns))
    for (let point = 0; point < points; point++) {
      let largest = 0
      for (let sample = 0; sample < samples; sample++) {
        const value = [0, 1, 2].reduce((sum, q) => sum + basis.values[q * samples + sample] * raw[q * points + point], 0)
        largest = Math.max(largest, Math.abs(value))
      }
      expect(Math.abs(values[point]) / largest).toBeCloseTo(1, 3)
    }
  })


  it('equals the largest of all samples, calculated one by one from the numbers in the file', () => {
    const [patterns, samples, points] = [5, 40, 30]
    let seed = 1
    const random = () => { seed = seed * 16807 % 2147483647; return Math.round((seed / 2147483647 - 0.5) * 2000) }
    const coefficients = Array.from({ length: patterns * samples }, random)
    const raw = Array.from({ length: patterns * points }, random)
    const scales = [0.001, 0.002, 0.003, 0.004, 0.005]
    const file = new TestFile()
    const data = parsed(file.pack({
      ...plainHeader,
      axis: { unit: 's', values: file.add('f4', [samples], Array.from({ length: samples }, (_, i) => i * i)) },
      bases: { voltage: { coefficients: file.add('i2', [patterns, samples], coefficients, 0.01) } },
      copper: [{
        id: 'plane', net: 'GND', layer: 'In1.Cu', form: 'raster', origin_mm: [0, 0], pitch_mm: 1, size: [5, 6],
        mask: file.add('u1', [5, 6], Array(points).fill(1)), potential: file.add('i2', [patterns, 5, 6], raw, scales),
      }],
    }))
    const source = plain(data.copper[0].potential!)
    const peak = peakOverRun(source, fieldWork(source.patterns))
    const all: number[] = []
    for (let point = 0; point < points; point++) {
      let largest = 0
      for (let sample = 0; sample < samples; sample++) {
        let value = 0
        for (let q = 0; q < patterns; q++) value += coefficients[q * samples + sample] * 0.01 * raw[q * points + point] * scales[q]
        all.push(value)
        if (Math.abs(value) > Math.abs(largest)) largest = value
      }
      expect(peak.values[point]).toBeCloseTo(largest, 3)
    }
    expect(peak.highest).toBeCloseTo(Math.max(...all), 3)
    expect(peak.lowest).toBeCloseTo(Math.min(...all), 3)
  })
})

describe('places on copper', () => {
  it('finds a point inside, on an edge and outside a mesh, for both windings', () => {
    const [track] = parsed(small()).copper
    if (track.form !== 'mesh') throw new Error('not a mesh')
    // Potential 1 + x / 2 + 3 y / 2
    const potential = (at: Point, item = track) => {
      const spot = spotAt(item, at)
      return spot && patternsAt(item.potential!, spot)[0]
    }
    expect(potential([0.5, 0.5])).toBeCloseTo(2, 6)
    expect(potential([1, 1])).toBeCloseTo(3, 6)
    expect(potential([1.1, 1])).toBeNull()
    expect(potential([0.5, 0.5], { ...track, triangles: Uint32Array.of(0, 2, 1) })).toBeCloseTo(2, 6)
  })

  it('finds cells by their corner and knows holes', () => {
    const plane = parsed(small()).copper[1]
    expect(spotAt(plane, [10.6, 20.2])?.points).toEqual([3])
    expect(spotAt(plane, [10.2, 21.4])?.points).toEqual([2])
    expect(spotAt(plane, [10.2, 20.7])).toBeNull()
    expect(spotAt(plane, [9.9, 20.2])).toBeNull()
  })

  it('takes one height out of a volume', () => {
    const { magnetic } = parsed(small())
    expect([0, 1].map(height => valuesAt(plain(patternsAtHeight(magnetic![0], height)), 0))).toEqual([[3, 0], [4, 3]])
  })
})
