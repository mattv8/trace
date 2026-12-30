export type FieldAnalysis = 'op' | 'dc' | 'tran' | 'ac'
export type FieldPlaceKind = 'drop' | 'density' | 'loss' | 'detour' | 'impedance' | 'gap' | 'magnetic' | 'coupling'
export type Point = [number, number]

export interface FieldStack {
  assumed: boolean
  [key: string]: unknown
}

export interface FieldLayer {
  name: string
  depth_mm: number
  thickness_mm: number
  model_z_mm: number
}

export interface FieldLimits {
  highest_hz: number | null
  reproduction_error_pct: number | null
  mesh: Record<string, unknown>
  notes: string[]
}

export interface FieldImpedance {
  net: string
  layer: string
  from_mm: Point
  to_mm: Point
  width_mm: number
  ohm: number
  source: 'formula' | 'kisi'
  uncertainty_pct: number
}

export interface FieldPad {
  ref: string
  pad: string
  net: string
  at_mm: Point
  layers: string[]
  voltage: string | null
  current: string | null
}

export interface FieldConnection {
  id: string
  kind: 'source' | 'load' | 'driver' | 'generator'
  net: string
  pads: [string, string][]
  return_pads: [string, string][]
  chosen: 'bench' | 'copper' | 'only' | 'automatic' | 'override'
  candidates: [string, string][]
}

export interface FieldNetReturn {
  net: string
  layers: string[]
  share_dc: number | null
  share_fast: number | null
  fast_hz: number | null
}

export interface FieldNetState {
  /** Omitted: the net lies outside the scope of this calculation, so it has no value by choice. */
  state: 'ok' | 'approximate' | 'missing' | 'omitted'
  reason?: string | null
  reference?: [string, string] | null
  return?: FieldNetReturn | null
  /** Volts over the full record, positive below the reference pad. For ac minus and plus the amplitude. */
  drop_range?: [lowest: number, highest: number] | null
}

export interface FieldPlaceEnd {
  ref: string | null
  pad: string | null
  at_mm: Point
}

export interface FieldPlace {
  id: string
  kind: FieldPlaceKind
  net: string
  other_net: string | null
  layer: string | null
  at_mm: Point
  value: number
  unit: string
  at: number | null
  text: string
  title: string
  detail: string
  from?: FieldPlaceEnd | null
  to?: FieldPlaceEnd | null
}

export interface FieldHeader {
  result: string
  revision: string
  board_sha256: string
  analysis: FieldAnalysis
  axis: { unit: string }
  stack: FieldStack
  layers: FieldLayer[]
  limits: FieldLimits
  impedance: FieldImpedance[]
  pads: FieldPad[]
  connections: FieldConnection[]
  nets: Record<string, FieldNetState>
  places: FieldPlace[]
}

export interface FieldBasis {
  count: number
  samples: number
  complex: boolean
  values: Float32Array
  /** For ac whether the fields hold at each sample; absent where that makes no difference. */
  covered?: boolean[]
}

/** `raw[pattern][point][component] * scales[pattern]`, to be multiplied by the coefficients of its basis. */
export interface FieldPatterns {
  basis: FieldBasis
  raw: FieldArray
  scales: Float64Array
  points: number
  components: 1 | 2 | 3
}

interface CopperValues {
  id: string
  net: string
  layer: string
  density: FieldPatterns | null
  potential: FieldPatterns | null
  /** The ranked density over the full record in A/mm², as in the places. */
  highest: number | null
}

export interface FieldMesh extends CopperValues {
  form: 'mesh'
  positions: Float32Array
  triangles: Uint32Array
}

/** Square cells counted from the corner `origin_mm`; cell (x, y) is number `x * size[1] + y`. */
export interface FieldGrid {
  origin_mm: Point
  pitch_mm: number
  size: Point
}

export interface FieldRaster extends CopperValues, FieldGrid {
  form: 'raster'
  mask: Uint8Array
}

export type FieldCopper = FieldMesh | FieldRaster

export interface FieldVia {
  net: string
  at_mm: Point
  drill_mm: number
  from: string
  to: string
  current: FieldPatterns
}

export interface FieldVolume extends FieldGrid {
  heights_mm: number[]
  values: FieldPatterns
  /** The ranked value of each height over the full record. */
  highest: number[] | null
}

export interface FieldData {
  header: FieldHeader
  axis: Float64Array
  bases: { current: FieldBasis | null; voltage: FieldBasis | null }
  copper: FieldCopper[]
  vias: FieldVia[]
  /** Each volume has squares that suit its heights. */
  magnetic: FieldVolume[] | null
  electric: FieldVolume[] | null
  /** The field beside the copper on a finer grid, at 0 mm. */
  electricSurface: FieldVolume | null
}

export type FieldParseResult = { ok: true; data: FieldData } | { ok: false; error: string }

type FieldArray = Float64Array | Float32Array | Int16Array | Uint16Array | Uint32Array | Uint8Array
type Json = Record<string, unknown>
type Check = (value: unknown) => boolean

const MAGIC = 'TRCF'
const FORMAT_VERSION = 1
const PREAMBLE_BYTES = 12
const ARRAY_TYPES = { f8: Float64Array, f4: Float32Array, i2: Int16Array, u2: Uint16Array, u4: Uint32Array, u1: Uint8Array }

const isText: Check = value => typeof value === 'string'
const isNumber: Check = value => typeof value === 'number' && Number.isFinite(value)
const isPositive: Check = value => isNumber(value) && (value as number) > 0
const isSize: Check = value => isNumber(value) && (value as number) >= 0
const isCount: Check = value => Number.isSafeInteger(value) && (value as number) >= 0
const isRecord = (value: unknown): value is Json => typeof value === 'object' && value !== null && !Array.isArray(value)
const listOf = (check: Check): Check => value => Array.isArray(value) && value.every(check)
const pairOf = (check: Check): Check => value => Array.isArray(value) && value.length === 2 && value.every(check)
const orNone = (check: Check): Check => value => value === undefined || value === null || check(value)
const oneOf = (...allowed: string[]): Check => value => allowed.includes(value as string)
const shaped = (checks: Record<string, Check>): Check => value =>
  isRecord(value) && Object.entries(checks).every(([key, check]) => check(value[key]))

const PLACE_END: Record<string, Check> = { ref: orNone(isText), pad: orNone(isText), at_mm: pairOf(isNumber) }
const HEADER: Record<string, Check> = {
  result: isText, revision: isText, board_sha256: isText, analysis: oneOf('op', 'dc', 'tran', 'ac'),
}
const LAYER: Record<string, Check> = { name: isText, depth_mm: isNumber, thickness_mm: isPositive, model_z_mm: isNumber }
const LIMITS: Record<string, Check> = {
  highest_hz: orNone(isNumber), reproduction_error_pct: orNone(isNumber), mesh: orNone(isRecord), notes: listOf(isText),
}
const IMPEDANCE: Record<string, Check> = {
  net: isText, layer: isText, from_mm: pairOf(isNumber), to_mm: pairOf(isNumber), width_mm: isPositive, ohm: isPositive,
  source: oneOf('formula', 'kisi'), uncertainty_pct: isNumber,
}
const PAD: Record<string, Check> = {
  ref: isText, pad: isText, net: isText, at_mm: pairOf(isNumber), layers: listOf(isText), voltage: orNone(isText), current: orNone(isText),
}
const CONNECTION: Record<string, Check> = {
  id: isText, kind: isText, net: isText, chosen: isText,
  pads: listOf(pairOf(isText)), return_pads: listOf(pairOf(isText)), candidates: listOf(pairOf(isText)),
}
const NET: Record<string, Check> = {
  state: oneOf('ok', 'approximate', 'missing', 'omitted'), reason: orNone(isText), reference: orNone(pairOf(isText)),
  return: orNone(shaped({ net: isText, layers: listOf(isText) })), drop_range: orNone(pairOf(isNumber)),
}
const PLACE: Record<string, Check> = {
  id: isText, kind: oneOf('drop', 'density', 'loss', 'detour', 'impedance', 'gap', 'magnetic', 'coupling'), net: isText,
  other_net: orNone(isText), layer: orNone(isText), at_mm: pairOf(isNumber), value: isNumber, unit: isText, at: orNone(isNumber),
  text: isText, title: orNone(isText), detail: orNone(isText), from: orNone(shaped(PLACE_END)), to: orNone(shaped(PLACE_END)),
}
const GRID: Record<string, Check> = { origin_mm: pairOf(isNumber), pitch_mm: isPositive, size: pairOf(value => isCount(value) && value !== 0) }
const COPPER: Record<string, Check> = { id: isText, net: isText, layer: isText, form: oneOf('mesh', 'raster'), highest: orNone(isSize) }
const VIA: Record<string, Check> = { net: isText, at_mm: pairOf(isNumber), drill_mm: isPositive, from: isText, to: isText }

function checked<T>(value: unknown, label: string, checks: Record<string, Check>): T {
  if (!isRecord(value)) throw new Error(`${label} is missing or not an object`)
  for (const [key, check] of Object.entries(checks)) {
    if (!check(value[key])) throw new Error(`${label}.${key} is missing or not valid`)
  }
  return value as T
}

function checkedList<T>(value: unknown, label: string, checks: Record<string, Check>): T[] {
  if (value === undefined || value === null) return []
  if (!Array.isArray(value)) throw new Error(`${label} is not a list`)
  return value.map((entry, index) => checked<T>(entry, `${label}[${index}]`, checks))
}

interface Block {
  raw: FieldArray
  scales: Float64Array
  shape: number[]
}

interface PatternShape {
  grid: number[]
  components: 1 | 2 | 3
}

/** Reads the binary part; a null in the expected shape accepts any length. */
class BlockReader {
  constructor(private readonly buffer: ArrayBuffer, private readonly start: number) {}

  read(accessor: unknown, label: string, expected: (number | null)[]): Block {
    const { offset, type, shape, scale = 1 } = checked<{ offset: number; type: keyof typeof ARRAY_TYPES; shape: number[]; scale?: number | number[] }>(
      accessor, label, { offset: isCount, type: oneOf(...Object.keys(ARRAY_TYPES)), shape: listOf(isCount) })
    if (shape.length !== expected.length || expected.some((length, index) => length !== null && length !== shape[index])) {
      throw new Error(`${label} has the shape ${shape.join(' x ')}, expected ${expected.map(length => length ?? 'any').join(' x ')}`)
    }
    if (!(isNumber(scale) || listOf(isNumber)(scale) && (scale as number[]).length === shape[0])) throw new Error(`${label}.scale is not valid`)

    const ArrayType = ARRAY_TYPES[type]
    const count = shape.reduce((product, length) => product * length, 1)
    const from = this.start + offset
    const to = from + count * ArrayType.BYTES_PER_ELEMENT
    if (to > this.buffer.byteLength) throw new Error(`${label} reaches past the end of the file`)
    const aligned = from % ArrayType.BYTES_PER_ELEMENT === 0
    const raw = aligned ? new ArrayType(this.buffer, from, count) : new ArrayType(this.buffer.slice(from, to))
    if ((raw instanceof Float32Array || raw instanceof Float64Array) && !raw.every(Number.isFinite)) throw new Error(`${label} has values that are not finite`)
    return { raw, shape, scales: typeof scale === 'number' ? new Float64Array(shape[0]).fill(scale) : Float64Array.from(scale) }
  }

  numbers(accessor: unknown, label: string, expected: (number | null)[]): Float64Array {
    const { raw, scales } = this.read(accessor, label, expected)
    const stride = raw.length / scales.length
    return Float64Array.from(raw, (value, index) => value * scales[Math.floor(index / stride)])
  }

  patterns(accessor: unknown, label: string, basis: FieldBasis | null, { grid, components }: PatternShape): FieldPatterns {
    if (!basis) throw new Error(`${label} has no coefficients`)
    const { raw, scales } = this.read(accessor, label, [basis.count, ...grid, ...(components === 1 ? [] : [components])])
    return { basis, raw, scales, components, points: grid.reduce((product, length) => product * length, 1) }
  }
}

function readHeader(buffer: ArrayBuffer): { header: Json; reader: BlockReader } {
  if (buffer.byteLength < PREAMBLE_BYTES) throw new Error('the file is too short')
  const view = new DataView(buffer)
  if (new TextDecoder().decode(new Uint8Array(buffer, 0, MAGIC.length)) !== MAGIC) throw new Error('this is not a field data file')
  const version = view.getUint32(4, true)
  if (version !== FORMAT_VERSION) throw new Error(`format version ${version} is not supported`)
  const headerLength = view.getUint32(8, true)
  if (PREAMBLE_BYTES + headerLength > buffer.byteLength) throw new Error('the file ends inside its header')

  let header: unknown
  try {
    header = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(new Uint8Array(buffer, PREAMBLE_BYTES, headerLength)))
  } catch {
    throw new Error('the header cannot be read')
  }
  return { header: checked<Json>(header, 'header', HEADER), reader: new BlockReader(buffer, PREAMBLE_BYTES + headerLength) }
}

function readAxis(reader: BlockReader, accessor: unknown): Float64Array {
  const axis = reader.numbers(accessor, 'axis.values', [null])
  if (!axis.length) throw new Error('axis.values is empty')
  const direction = Math.sign(axis[axis.length - 1] - axis[0])
  if (axis.some((value, index) => index > 0 && (value - axis[index - 1]) * direction < 0)) throw new Error('axis.values turns back')
  return axis
}

/** The end of the covered part of a sweep, or null when the run has no such end: all of it is covered, or nothing. */
export function coveredEnd({ header: { analysis, limits }, axis }: Pick<FieldData, 'header' | 'axis'>): number | null {
  const highest = limits.highest_hz
  if (analysis !== 'ac' || highest === null) return null
  return axis.some(value => value <= highest) && axis.some(value => value > highest) ? highest : null
}

function readBasis(reader: BlockReader, raw: unknown, label: string, samples: number, complex: boolean): FieldBasis | null {
  if (raw === undefined || raw === null) return null
  const { coefficients } = checked<{ coefficients: Json }>(raw, label, { coefficients: isRecord })
  const values = Float32Array.from(reader.numbers(coefficients, `${label}.coefficients`, complex ? [null, samples, 2] : [null, samples]))
  return { count: values.length / samples / (complex ? 2 : 1), samples, complex, values }
}

function readCopper(reader: BlockReader, raw: Json, label: string, bases: FieldData['bases']): FieldCopper {
  const { id, net, layer, form } = checked<CopperValues & { form: string }>(raw, label, COPPER)
  const valuesOn = (grid: number[]) => ({
    highest: raw.highest as number | undefined ?? null,
    density: raw.density ? reader.patterns(raw.density, `${label}.density`, bases.current, { grid, components: 2 }) : null,
    potential: raw.potential ? reader.patterns(raw.potential, `${label}.potential`, bases.voltage, { grid, components: 1 }) : null,
  })
  if (form === 'raster') {
    const grid = checked<FieldGrid>(raw, label, GRID)
    const mask = Uint8Array.from(reader.read(raw.mask, `${label}.mask`, grid.size).raw, value => value === 0 ? 0 : 1)
    return { id, net, layer, form, origin_mm: grid.origin_mm, pitch_mm: grid.pitch_mm, size: grid.size, mask, ...valuesOn(grid.size) }
  }
  const positions = Float32Array.from(reader.numbers(raw.positions, `${label}.positions`, [null, 2]))
  const vertices = positions.length / 2
  const triangles = Uint32Array.from(reader.read(raw.triangles, `${label}.triangles`, [null, 3]).raw)
  if (triangles.some(vertex => vertex >= vertices)) throw new Error(`${label}.triangles names a point that does not exist`)
  return { id, net, layer, form: 'mesh', positions, triangles, ...valuesOn([vertices]) }
}

function readVolume(reader: BlockReader, raw: unknown, label: string, basis: FieldBasis | null): FieldVolume | null {
  if (raw === undefined || raw === null) return null
  const { origin_mm, pitch_mm, size, heights_mm, highest = null, values } = checked<Omit<FieldVolume, 'values'> & { values: Json }>(
    raw, label, { ...GRID, heights_mm: value => listOf(isNumber)(value) && (value as number[]).length > 0, highest: orNone(listOf(isSize)) })
  if (highest && highest.length !== heights_mm.length) throw new Error(`${label}.highest does not match its heights`)
  return { origin_mm, pitch_mm, size, heights_mm, highest, values: reader.patterns(values, `${label}.values`, basis, { grid: [heights_mm.length, ...size], components: 3 }) }
}

/** One volume, or a list of volumes with their own squares and heights. */
function readVolumes(reader: BlockReader, raw: unknown, label: string, basis: FieldBasis | null): FieldVolume[] | null {
  const volumes = Array.isArray(raw)
    ? raw.map((entry, index) => readVolume(reader, entry, `${label}[${index}]`, basis))
    : [readVolume(reader, raw, label, basis)]
  const known = volumes.filter(volume => volume !== null)
  return known.length ? known : null
}

function readNets(raw: unknown): Record<string, FieldNetState> {
  if (raw === undefined || raw === null) return {}
  if (!isRecord(raw)) throw new Error('nets is not an object')
  return Object.fromEntries(Object.entries(raw).map(([net, entry]) => [net, checked<FieldNetState>(entry, `nets.${net}`, NET)]))
}

function readData(buffer: ArrayBuffer): FieldData {
  const { header: raw, reader } = readHeader(buffer)
  const { unit, values } = checked<{ unit: string; values: Json }>(raw.axis, 'axis', { unit: isText, values: isRecord })
  const axis = readAxis(reader, values)
  const { current, voltage } = checked<Json>(raw.bases, 'bases', {})
  const complex = raw.analysis === 'ac'
  const bases = {
    current: readBasis(reader, current, 'bases.current', axis.length, complex),
    voltage: readBasis(reader, voltage, 'bases.voltage', axis.length, complex),
  }
  const header: FieldHeader = {
    result: raw.result as string,
    revision: raw.revision as string,
    board_sha256: raw.board_sha256 as string,
    analysis: raw.analysis as FieldAnalysis,
    axis: { unit },
    stack: checked(raw.stack, 'stack', { assumed: value => typeof value === 'boolean' }),
    layers: checkedList(raw.layers, 'layers', LAYER),
    limits: checked(raw.limits, 'limits', LIMITS),
    impedance: checkedList(raw.impedance, 'impedance', IMPEDANCE),
    pads: checkedList(raw.pads, 'pads', PAD),
    connections: checkedList(raw.connections, 'connections', CONNECTION),
    nets: readNets(raw.nets),
    places: checkedList<FieldPlace>(raw.places, 'places', PLACE)
      .map(place => ({ ...place, title: place.title ?? place.text, detail: place.detail ?? '' })),
  }
  const end = coveredEnd({ header, axis })
  const covered = end === null ? undefined : Array.from(axis, value => value <= end)
  for (const basis of [bases.current, bases.voltage]) if (basis) basis.covered = covered

  const copper = checkedList<Json>(raw.copper, 'copper', {}).map((item, index) => readCopper(reader, item, `copper[${index}]`, bases))
  const vias = checkedList<FieldVia>(raw.vias, 'vias', VIA)
    .map((via, index) => ({ ...via, current: reader.patterns(via.current, `vias[${index}].current`, bases.current, { grid: [], components: 1 }) }))

  const known = new Set(header.layers.map(layer => layer.name))
  const used = [...copper.map(item => item.layer), ...vias.flatMap(via => [via.from, via.to]), ...header.impedance.map(piece => piece.layer)]
  const unknown = used.find(name => !known.has(name))
  if (unknown !== undefined) throw new Error(`copper lies on the layer ${unknown}, which is not in layers`)

  return {
    header, axis, bases, copper, vias,
    magnetic: readVolumes(reader, raw.magnetic, 'magnetic', bases.current),
    electric: readVolumes(reader, raw.electric, 'electric', bases.voltage),
    electricSurface: readVolume(reader, raw.electric_surface, 'electric_surface', bases.voltage),
  }
}

export function parseFieldData(buffer: ArrayBuffer): FieldParseResult {
  try {
    return { ok: true, data: readData(buffer) }
  } catch (error) {
    return { ok: false, error: `The field data cannot be used: ${error instanceof Error ? error.message : String(error)}.` }
  }
}

/** The place of a value on the axis as a sample number with a fraction, held at both ends. */
export function axisPosition(axis: Float64Array, value: number): number {
  const last = axis.length - 1
  const direction = axis[last] < axis[0] ? -1 : 1
  if (!((value - axis[0]) * direction > 0)) return 0
  if ((value - axis[last]) * direction >= 0) return last
  let low = 0
  let high = last
  while (high - low > 1) {
    const middle = (low + high) >>> 1
    if ((value - axis[middle]) * direction >= 0) low = middle
    else high = middle
  }
  return low + (value - axis[low]) / (axis[high] - axis[low])
}

/** Writes the coefficients at an axis position. For ac they are the real part after turning by the phase. */
export function coefficientsAt(basis: FieldBasis, position: number, phaseDeg: number, out: Float64Array): void {
  const { count, samples, complex, values } = basis
  const low = Math.floor(position)
  const high = Math.min(low + 1, samples - 1)
  const share = position - low
  const cos = Math.cos(phaseDeg * Math.PI / 180)
  const sin = Math.sin(phaseDeg * Math.PI / 180)
  for (let q = 0; q < count; q++) {
    if (complex) {
      const row = q * samples * 2
      const real = values[row + low * 2] * (1 - share) + values[row + high * 2] * share
      const imaginary = values[row + low * 2 + 1] * (1 - share) + values[row + high * 2 + 1] * share
      out[q] = real * cos - imaginary * sin
    } else {
      out[q] = values[q * samples + low] * (1 - share) + values[q * samples + high] * share
    }
  }
}

/** Four patterns at a time, which takes half as long as one by one. */
function combine({ raw, scales }: FieldPatterns, coefficients: Float64Array, out: Float32Array): void {
  const length = out.length
  const whole = scales.length - scales.length % 4
  out.fill(0)
  for (let q = 0; q < whole; q += 4) {
    const [w0, w1, w2, w3] = [coefficients[q] * scales[q], coefficients[q + 1] * scales[q + 1], coefficients[q + 2] * scales[q + 2], coefficients[q + 3] * scales[q + 3]]
    const [r0, r1, r2, r3] = [q * length, (q + 1) * length, (q + 2) * length, (q + 3) * length]
    for (let i = 0; i < length; i++) out[i] += raw[r0 + i] * w0 + raw[r1 + i] * w1 + raw[r2 + i] * w2 + raw[r3 + i] * w3
  }
  for (let q = whole; q < scales.length; q++) {
    const weight = coefficients[q] * scales[q]
    const row = q * length
    for (let i = 0; i < length; i++) out[i] += raw[row + i] * weight
  }
}

/** What a picture shows of some patterns: `(reference - value) * gain` with a reference, otherwise `value * gain`, the length for vectors. */
export interface FieldSource {
  patterns: FieldPatterns
  reference: Float64Array | null
  gain: number
}

/** Buffers for one source, so that a frame allocates nothing. */
export interface FieldWork {
  coefficients: Float64Array
  vectors: Float32Array
  turned: Float32Array
}

export function fieldWork({ basis, points, components }: FieldPatterns): FieldWork {
  return {
    coefficients: new Float64Array(basis.count),
    vectors: new Float32Array(points * components),
    turned: new Float32Array(basis.complex ? points * components : 0),
  }
}

function offsetOf(reference: Float64Array | null, coefficients: Float64Array): number {
  let offset = 0
  if (reference) for (let q = 0; q < reference.length; q++) offset += reference[q] * coefficients[q]
  return offset
}

/** Writes one value per point for a moment: signed for one component, the length for vectors. */
export function evaluate(source: FieldSource, position: number, phaseDeg: number, work: FieldWork, out: Float32Array): void {
  const { patterns, reference, gain } = source
  const { coefficients, vectors } = work
  coefficientsAt(patterns.basis, position, phaseDeg, coefficients)
  combine(patterns, coefficients, vectors)
  if (patterns.components === 1) {
    const offset = offsetOf(reference, coefficients)
    const sign = reference ? -gain : gain
    for (let i = 0; i < out.length; i++) out[i] = offset * gain + vectors[i] * sign
  } else if (patterns.components === 2) {
    for (let i = 0, j = 0; i < out.length; i++, j += 2) {
      out[i] = Math.sqrt(vectors[j] * vectors[j] + vectors[j + 1] * vectors[j + 1]) * gain
    }
  } else {
    for (let i = 0, j = 0; i < out.length; i++, j += 3) {
      out[i] = Math.sqrt(vectors[j] * vectors[j] + vectors[j + 1] * vectors[j + 1] + vectors[j + 2] * vectors[j + 2]) * gain
    }
  }
}

/** The same for one sample, but for ac the largest value over the phase: the longest half axis of the turning vector. */
export function evaluateSample(source: FieldSource, sample: number, work: FieldWork, out: Float32Array): void {
  const { patterns, reference, gain } = source
  if (!patterns.basis.complex) return evaluate(source, sample, 0, work, out)
  const { coefficients, vectors, turned } = work
  coefficientsAt(patterns.basis, sample, 0, coefficients)
  combine(patterns, coefficients, vectors)
  const offset = offsetOf(reference, coefficients)
  coefficientsAt(patterns.basis, sample, 90, coefficients)
  combine(patterns, coefficients, turned)
  const turnedOffset = offsetOf(reference, coefficients)

  const { components } = patterns
  for (let i = 0; i < out.length; i++) {
    let aa = 0
    let bb = 0
    let ab = 0
    for (let j = i * components; j < (i + 1) * components; j++) {
      const a = vectors[j] - offset
      const b = turned[j] - turnedOffset
      aa += a * a
      bb += b * b
      ab += a * b
    }
    out[i] = Math.sqrt((aa + bb + Math.sqrt((aa - bb) * (aa - bb) + 4 * ab * ab)) / 2) * gain
  }
}

export interface FieldPeak {
  /** Per point the value with the largest size, with its sign. */
  values: Float32Array
  lowest: number
  highest: number
}

const REPEAT_SHARE = 0.0005
const differing = new WeakMap<FieldBasis, number[]>()

/** The covered samples without those that repeat an earlier one within 0.05 % of the range of every coefficient, as in periodic signals. */
export function distinctSamples(basis: FieldBasis): number[] {
  const known = differing.get(basis)
  if (known) return known
  const { count, samples, complex, values, covered } = basis
  const parts = complex ? 2 : 1
  const steps = Array.from({ length: count }, (_, q) =>
    values.subarray(q * samples * parts, (q + 1) * samples * parts).reduce((most, value) => Math.max(most, Math.abs(value)), 0) * REPEAT_SHARE || 1)
  const seen = new Set<string>()
  const distinct = Array.from({ length: samples }, (_, sample) => sample).filter(sample => {
    if (covered && !covered[sample]) return false
    const key = steps.map((step, q) => {
      const at = (q * samples + sample) * parts
      return complex ? `${Math.round(values[at] / step)} ${Math.round(values[at + 1] / step)}` : Math.round(values[at] / step)
    }).join()
    return !seen.has(key) && seen.add(key)
  })
  differing.set(basis, distinct)
  return distinct
}

/** Finds the largest values over all covered samples, one sample per step. Between samples a value moves in a straight line, so none is larger. */
export function* peakSteps(source: FieldSource, work: FieldWork, mask?: Uint8Array): Generator<void, FieldPeak> {
  const { basis, points, components } = source.patterns
  const peak: FieldPeak = { values: new Float32Array(points), lowest: 0, highest: 0 }
  const now = new Float32Array(points)
  for (const sample of distinctSamples(basis)) {
    evaluateSample(source, sample, work, now)
    collectPeak(peak, now, mask)
    yield
  }
  // An amplitude swings to both sides within a period.
  if (basis.complex && components === 1) peak.lowest = -peak.highest
  return peak
}

function collectPeak(peak: FieldPeak, now: Float32Array, mask?: Uint8Array): void {
  const { values } = peak
  let { lowest, highest } = peak
  for (let i = 0; i < now.length; i++) {
    if (mask && !mask[i]) continue
    const value = now[i]
    if (Math.abs(value) > Math.abs(values[i])) values[i] = value
    if (value > highest) highest = value
    if (value < lowest) lowest = value
  }
  peak.lowest = lowest
  peak.highest = highest
}

export function peakOverRun(source: FieldSource, work: FieldWork, mask?: Uint8Array): FieldPeak {
  const steps = peakSteps(source, work, mask)
  for (;;) {
    const step = steps.next()
    if (step.done) return step.value
  }
}

/** The patterns of one height, copied together so that they are read in a row. */
export function patternsAtHeight({ size, heights_mm, values }: FieldVolume, height: number): FieldPatterns {
  const points = size[0] * size[1]
  const length = points * values.components
  const raw = values.raw.slice(0, length * values.scales.length)
  for (let q = 0; q < values.scales.length; q++) {
    const from = (q * heights_mm.length + height) * length
    raw.set(values.raw.subarray(from, from + length), q * length)
  }
  return { ...values, raw, points }
}

/** Points of an item with weights that add up to one. */
export interface FieldSpot {
  points: number[]
  weights: number[]
}

const EDGE_TOLERANCE = 1e-4

export function cellAt({ origin_mm, pitch_mm, size }: FieldGrid, [x, y]: Point): number | null {
  const column = Math.floor((x - origin_mm[0]) / pitch_mm)
  const row = Math.floor((y - origin_mm[1]) / pitch_mm)
  return column >= 0 && column < size[0] && row >= 0 && row < size[1] ? column * size[1] + row : null
}

export function spotAt(item: FieldCopper, point: Point): FieldSpot | null {
  if (item.form === 'raster') {
    const cell = cellAt(item, point)
    return cell !== null && item.mask[cell] ? { points: [cell], weights: [1] } : null
  }
  const { positions, triangles } = item
  for (let t = 0; t < triangles.length; t += 3) {
    const [a, b, c] = [triangles[t], triangles[t + 1], triangles[t + 2]]
    const [ax, ay] = [positions[a * 2], positions[a * 2 + 1]]
    const [ux, uy] = [positions[b * 2] - ax, positions[b * 2 + 1] - ay]
    const [vx, vy] = [positions[c * 2] - ax, positions[c * 2 + 1] - ay]
    const area = ux * vy - uy * vx
    if (area === 0) continue
    const [px, py] = [point[0] - ax, point[1] - ay]
    const second = (px * vy - py * vx) / area
    const third = (ux * py - uy * px) / area
    if (Math.min(second, third, 1 - second - third) >= -EDGE_TOLERANCE) {
      return { points: [a, b, c], weights: [1 - second - third, second, third] }
    }
  }
  return null
}

export function pointPosition(item: FieldCopper | FieldGrid, index: number): Point {
  if ('positions' in item) return [item.positions[index * 2], item.positions[index * 2 + 1]]
  const { origin_mm, pitch_mm, size } = item
  return [origin_mm[0] + (Math.floor(index / size[1]) + 0.5) * pitch_mm, origin_mm[1] + (index % size[1] + 0.5) * pitch_mm]
}

/** The patterns at one spot, `[pattern][component]`, in the unit of the file. */
export function patternsAt({ raw, scales, points, components }: FieldPatterns, spot: FieldSpot): Float64Array {
  const result = new Float64Array(scales.length * components)
  for (let i = 0; i < result.length; i++) {
    const q = Math.floor(i / components)
    spot.points.forEach((point, corner) => {
      result[i] += raw[(q * points + point) * components + i % components] * scales[q] * spot.weights[corner]
    })
  }
  return result
}
