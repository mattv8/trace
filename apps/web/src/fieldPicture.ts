import type { FieldQuantity, FieldScale } from './fieldApi'
import {
  axisPosition, cellAt, coveredEnd, evaluate, evaluateSample, fieldWork, patternsAt, patternsAtHeight, peakOverRun, peakSteps, pointPosition, spotAt,
  type FieldBasis, type FieldCopper, type FieldData, type FieldGrid, type FieldImpedance, type FieldPad, type FieldPatterns, type FieldPeak,
  type FieldSource, type FieldSpot, type FieldVia, type FieldVolume, type FieldWork, type Point,
} from './fieldData'
import { formatSi } from './labScope'

interface ResultKind {
  name: string
  unit: string
  /** From the unit of the file to the unit shown. */
  gain: number
  scale: 'linear' | 'log'
}

export const fieldResults: Record<FieldQuantity, ResultKind> = {
  'voltage-drop': { name: 'Voltage drop', unit: 'mV', gain: 1e3, scale: 'linear' },
  'current-density': { name: 'Current density', unit: 'A/mm²', gain: 1, scale: 'linear' },
  'return-path': { name: 'Return path', unit: 'A/mm²', gain: 1, scale: 'log' },
  'impedance': { name: 'Impedance', unit: 'Ω', gain: 1, scale: 'linear' },
  'magnetic-field': { name: 'Magnetic field', unit: 'µT', gain: 1e6, scale: 'log' },
  'electric-stress': { name: 'Electric stress', unit: 'V/mm', gain: 1, scale: 'linear' },
}

export interface PictureRequest {
  quantity: FieldQuantity
  net: string | null
  /** Above the top copper, or below the bottom copper when negative. The nearest height of the data set is shown. */
  heightMm: number
  scale: FieldScale
}

export interface FieldInstant {
  /** In the unit of the axis. */
  value: number
  phaseDeg: number
}

/** Sizes in the unit of the picture. For `diverging` equal ratios to `middle` are equally far from it. */
export interface PictureScale {
  kind: 'linear' | 'log' | 'diverging'
  low: number
  high: number
  middle: number | null
}

export interface PictureLegend {
  low: string
  high: string
  /** A mark along the bar, `at` 0 to 1: zero between "121 mV above J1.1" and "203 mV below J1.1", or the usual impedance. */
  mark: { at: number; text: string } | null
  /** The same for a narrow strip: the ends as numbers alone, and what they have in common. */
  short: { low: string; high: string; place: string }
}

/** Values and colours, written again for every frame. */
interface Painted {
  values: Float32Array
  /** RGBA. */
  colours: Uint8ClampedArray<ArrayBuffer>
  pixels: Uint32Array
  source: FieldSource
  work: FieldWork
  /** `copper` is opaque with a quiet colour for small values, `sheer` fades out instead. */
  look: 'copper' | 'sheer'
}

/**
 * One mesh, one plane or one height. Values: one per mesh point or cell, NaN where there is no copper.
 * Colours: for cells the pixels of an image `size[0]` wide, first row first. A mesh has none, see `valueColours`.
 */
export interface FieldSurface extends Painted {
  id: string
  net: string | null
  layer: string | null
  geometry: FieldCopper | FieldGrid
  /** The ranked ends of its values over the run, or null when the data set does not have them. */
  ranked: Ends | null
}

/** One value and one colour per barrel, in the order of `vias`. */
export interface FieldBarrels extends Painted {
  vias: FieldVia[]
}

/** The largest values over the run on both sides of zero: `lowest` is not positive, `highest` not negative. */
interface Ends {
  lowest: number
  highest: number
}

export interface ImpedancePiece extends FieldImpedance {
  label: string
  /** 0 to 1 in the diverging colours, 0.5 at the usual impedance of its net. */
  position: number
  /** Its impedance as a multiple of the usual one of its net. */
  ratio: number
}

export interface GapMark {
  place: string
  net: string
  otherNet: string | null
  layer: string | null
  from: Point
  to: Point
  label: string
}

export interface FieldPicture {
  quantity: FieldQuantity
  /** The net it was asked for. */
  net: string | null
  name: string
  unit: string
  missing: 'select-net' | 'not-in-result' | null
  scale: PictureScale
  legend: PictureLegend
  /** How far the values reach into the colours on each side of zero, or of the usual impedance, 0 to 1. */
  reach: { usual: number; opposite: number }
  /** Why time does not change this picture. */
  still: string | null
  surfaces: FieldSurface[]
  barrels: FieldBarrels | null
  pieces: ImpedancePiece[]
  /** The net whose impedance is shown in ohm, or null while every net is compared with itself. */
  impedanceNet: string | null
  gaps: GapMark[]
  /** Nets drawn without a value. */
  netsWithoutValue: string[]
  approximate: boolean
  /** The return path shows the current of several nets in one plane. */
  isShared: boolean
  heightMm: number | null
  data: FieldData
}

const LOG_SPAN = 200
const QUIET_SHARE = 0.02
const SHEER_ALPHA = 225
const SHEER_RISE = 3.2
/** Pieces closer to the usual impedance than the tolerance of a controlled one keep pale colours. */
const LEAST_IMPEDANCE_RATIO = 1.1
/** Thermal gaps and drills can leave the middle of a pad or via without copper. */
const PAD_REACH_MM = 3
const PAD_NAME_REACH_MM = 1
/** From the middle to the corner of the pads of a pin header with 2.54 mm pitch. */
const PAD_CORNER_MM = 1.3
const STEPS_ACROSS_TRACK = 5
const COLOUR_STEPS = 256
const SLICE_MS = 12

const rounded = (value: number) => Number(value.toPrecision(3))
const withUnit = (value: number, unit: string) => `${rounded(value)}\u00a0${unit}`
/** The impedance of a piece as the board labels it. */
export const impedanceText = (ohm: number) => `${Number(ohm.toFixed(1))}\u00a0Ω`
const distance = (a: Point, b: Point) => Math.hypot(a[0] - b[0], a[1] - b[1])
const onLayer = (pad: FieldPad, layer: string) => pad.layers.includes(layer) || pad.layers.includes('*.Cu')

const peaks = new WeakMap<FieldPatterns, FieldPeak>()
const slices = new WeakMap<FieldVolume, Map<number, FieldPatterns>>()

function painted(source: FieldSource, look: Painted['look']): Painted {
  const { points } = source.patterns
  const pixels = new Uint32Array(points)
  return { source, look, pixels, work: fieldWork(source.patterns), values: new Float32Array(points), colours: new Uint8ClampedArray(pixels.buffer) }
}

const maskOf = (geometry: FieldSurface['geometry']) => 'mask' in geometry ? geometry.mask : undefined

function peakOf({ source, work, geometry }: FieldSurface): FieldPeak {
  const peak = peaks.get(source.patterns) ?? peakOverRun(source, work, maskOf(geometry))
  peaks.set(source.patterns, peak)
  return peak
}

function nearestSpot(item: FieldCopper, at: Point): { spot: FieldSpot; far: number } {
  const count = item.form === 'mesh' ? item.positions.length / 2 : item.mask.length
  let nearest = 0
  let far = Infinity
  for (let point = 0; point < count; point++) {
    if (item.form === 'raster' && !item.mask[point]) continue
    const reach = distance(pointPosition(item, point), at)
    if (reach < far) [nearest, far] = [point, reach]
  }
  return { spot: { points: [nearest], weights: [1] }, far }
}

/** The potential patterns at the reference pad of a net. */
function referenceOf(data: FieldData, net: string): Float64Array | null {
  const [ref, name] = data.header.nets[net]?.reference ?? []
  const pad = data.header.pads.find(entry => entry.ref === ref && entry.pad === name && entry.net === net)
  if (!pad) return null
  return patternsNear(data.copper.filter(item => item.net === net && item.potential && onLayer(pad, item.layer)), pad.at_mm)
}

/** The potential patterns at a place, or of the nearest copper beside it. */
function patternsNear(items: FieldCopper[], at: Point): Float64Array | null {
  for (const item of items) {
    const spot = spotAt(item, at)
    if (spot) return patternsAt(item.potential!, spot)
  }
  const [nearest] = items.map(item => ({ item, ...nearestSpot(item, at) })).sort((a, b) => a.far - b.far)
  return nearest && nearest.far <= PAD_REACH_MM ? patternsAt(nearest.item.potential!, nearest.spot) : null
}

const hasValue = (data: FieldData, net: string) => data.header.nets[net]?.state !== 'missing'

function copperSurface(item: FieldCopper, source: FieldSource, ranked: Ends | null): FieldSurface {
  const { id, net, layer, form } = item
  return { id, net, layer, geometry: item, ranked, ...painted(source, form === 'raster' ? 'sheer' : 'copper') }
}

function dropRange(data: FieldData, net: string, gain: number): Ends | null {
  const range = data.header.nets[net]?.drop_range
  return range ? { lowest: Math.min(0, range[0] * gain), highest: Math.max(0, range[1] * gain) } : null
}

function dropParts(data: FieldData): Pick<FieldPicture, 'surfaces' | 'barrels'> {
  const { gain } = fieldResults['voltage-drop']
  const nets = [...new Set(data.copper.map(item => item.net))].filter(net => hasValue(data, net))
  const references = new Map(nets.map(net => [net, referenceOf(data, net)]))
  const surfaces = data.copper.flatMap(item => {
    const reference = references.get(item.net)
    return reference && item.potential ? [copperSurface(item, { patterns: item.potential, reference, gain }, dropRange(data, item.net, gain))] : []
  })
  const basis = data.bases.voltage
  const barrels = basis && barrelsOf(data.vias, basis, 1, via => {
    const reference = references.get(via.net)
    const ends = reference ? [via.from, via.to].map(layer => potentialAt(data, via.net, layer, via.at_mm)).filter(end => end !== null) : []
    return ends.length ? reference!.map((value, q) => (value - ends.reduce((sum, end) => sum + end[q], 0) / ends.length) * gain) : null
  })
  return { surfaces, barrels }
}

function potentialAt(data: FieldData, net: string, layer: string, at: Point): Float64Array | null {
  return patternsNear(data.copper.filter(item => item.net === net && item.layer === layer && item.potential), at)
}

/** The data set leaves out the density of copper whose net has a value and carries no current. */
function densityOf({ density, ...item }: FieldCopper, basis: FieldBasis | null): FieldPatterns | null {
  if (density || !basis) return density
  const points = 'positions' in item ? item.positions.length / 2 : item.mask.length
  return { basis, raw: new Float32Array(0), scales: new Float64Array(0), points, components: 2 }
}

function densityParts(
  data: FieldData, isShown: (net: string, layers: string[]) => boolean,
): Pick<FieldPicture, 'surfaces' | 'barrels'> {
  const basis = data.bases.current
  const surfaces = data.copper.flatMap(item => {
    const patterns = hasValue(data, item.net) && isShown(item.net, [item.layer]) ? densityOf(item, basis) : null
    const highest = item.density ? item.highest : 0
    return patterns ? [copperSurface(item, { patterns, reference: null, gain: 1 }, highest === null ? null : { lowest: 0, highest })] : []
  })
  const plating = data.header.stack.via_plating_mm
  const barrels = basis && typeof plating === 'number' && plating > 0
    ? barrelsOf(data.vias, basis, 2, via => {
      if (!hasValue(data, via.net) || !isShown(via.net, [via.from, via.to])) return null
      const ring = Math.PI * plating * (via.drill_mm + plating)
      // As a vector along the barrel, so that its length counts.
      return patternsAt(via.current, { points: [0], weights: [1] }).reduce((pairs, ampere, q) => {
        pairs[q * 2] = ampere / ring
        return pairs
      }, new Float64Array(basis.count * 2))
    }) : null
  return { surfaces, barrels }
}

function returnParts(data: FieldData, net: string | null): Pick<FieldPicture, 'surfaces' | 'barrels'> {
  const plane = net === null ? null : data.header.nets[net]?.return
  if (!plane) return { surfaces: [], barrels: null }
  const { surfaces, barrels } = densityParts(data, (name, layers) => name === plane.net && layers.some(layer => plane.layers.includes(layer)))
  return { surfaces: surfaces.map(surface => ({ ...surface, look: 'sheer' })), barrels }
}

/** Collects the patterns `[pattern][component]` of all vias that have some. */
function barrelsOf(
  vias: FieldVia[], basis: FieldBasis, components: 1 | 2, patternsOf: (via: FieldVia) => Float64Array | null,
): FieldBarrels | null {
  const known = vias.map(via => ({ via, own: patternsOf(via) })).filter(entry => entry.own !== null)
  if (!known.length) return null
  const raw = new Float32Array(basis.count * known.length * components)
  known.forEach(({ own }, point) => own!.forEach((value, index) => {
    raw[(Math.floor(index / components) * known.length + point) * components + index % components] = value
  }))
  const patterns: FieldPatterns = { basis, raw, components, points: known.length, scales: new Float64Array(basis.count).fill(1) }
  return { vias: known.map(entry => entry.via), ...painted({ patterns, reference: null, gain: 1 }, 'copper') }
}

function nearestHeight({ heights_mm }: FieldVolume, heightMm: number): number {
  return heights_mm.reduce((best, height, index) => Math.abs(height - heightMm) < Math.abs(heights_mm[best] - heightMm) ? index : best, 0)
}

interface Slice {
  volume: FieldVolume
  height: number
}

function volumesOf(data: FieldData, field: 'magnetic' | 'electric'): FieldVolume[] {
  if (field === 'magnetic') return data.magnetic ?? []
  return [...(data.electricSurface ? [data.electricSurface] : []), ...(data.electric ?? [])]
}

/** All heights that a field picture can show, lowest first, for the control that chooses one. */
export function fieldHeights(data: FieldData, quantity: FieldQuantity): number[] {
  if (quantity !== 'magnetic-field' && quantity !== 'electric-stress') return []
  const volumes = volumesOf(data, quantity === 'magnetic-field' ? 'magnetic' : 'electric')
  return [...new Set(volumes.flatMap(volume => volume.heights_mm))].sort((a, b) => a - b)
}

function sliceAt(data: FieldData, field: 'magnetic' | 'electric', heightMm: number): Slice | null {
  const far = ({ volume, height }: Slice) => Math.abs(volume.heights_mm[height] - heightMm)
  return volumesOf(data, field)
    .map(volume => ({ volume, height: nearestHeight(volume, heightMm) }))
    .reduce<Slice | null>((best, slice) => best && far(best) <= far(slice) ? best : slice, null)
}

function sliceSurface({ volume, height }: Slice, gain: number): FieldSurface {
  const known = slices.get(volume) ?? new Map<number, FieldPatterns>()
  slices.set(volume, known)
  const patterns = known.get(height) ?? patternsAtHeight(volume, height)
  known.set(height, patterns)
  return {
    id: `height ${volume.heights_mm[height]}`, net: null, layer: null, geometry: volume,
    ranked: volume.highest && { lowest: 0, highest: volume.highest[height] * gain },
    ...painted({ patterns, reference: null, gain }, 'sheer'),
  }
}

export function heightText(heightMm: number): string {
  if (heightMm === 0) return 'at the top copper'
  return `${rounded(Math.abs(heightMm))}\u00a0mm ${heightMm > 0 ? 'above' : 'below'} the board`
}

/** The same as a name of its own, for the controls that choose a height. */
export function heightName(heightMm: number): string {
  const text = heightText(heightMm)
  return text[0].toUpperCase() + text.slice(1)
}

function planeText(net: string): string {
  return /^[ADP]?GND/i.test(net) ? 'in the ground plane' : `in the ${net} plane`
}

interface Extreme {
  size: number
  surface: FieldSurface
}

const endsOf = (surface: FieldSurface): Ends => surface.ranked ?? peakOf(surface)

function largestOf(surfaces: FieldSurface[], sizeOf: (ends: Ends) => number): Extreme | null {
  return surfaces.map(surface => ({ surface, size: sizeOf(endsOf(surface)) }))
    .reduce<Extreme | null>((best, entry) => best && best.size >= entry.size ? best : entry, null)
}

function extremeText(data: FieldData, quantity: FieldQuantity, { surface }: Extreme, heightMm: number | null): string {
  if (quantity === 'voltage-drop') return `below ${referenceName(data, surface)}`
  if (quantity === 'current-density') return 'positions' in surface.geometry ? 'in the trace' : 'in the plane'
  if (quantity === 'return-path') return planeText(surface.net!)
  return quantity === 'magnetic-field' ? heightText(heightMm!) : ''
}

const referenceName = (data: FieldData, surface: FieldSurface) => data.header.nets[surface.net!].reference!.join('.')

/** What the signs of a voltage drop count from. */
function dropPlace(data: FieldData, surfaces: FieldSurface[]): string {
  const [name, ...others] = new Set(surfaces.map(surface => referenceName(data, surface)))
  return !name ? '' : others.length ? 'from reference pads' : `from ${name}`
}

function sizeScale(kind: 'linear' | 'log', highest: number): PictureScale {
  return { kind, low: kind === 'log' ? Number((highest / LOG_SPAN).toPrecision(1)) : 0, high: rounded(highest), middle: null }
}

function usualImpedance(pieces: FieldImpedance[]): number {
  const sorted = [...pieces].sort((a, b) => a.ohm - b.ohm)
  const lengths = sorted.map(piece => distance(piece.from_mm, piece.to_mm))
  const half = lengths.reduce((sum, length) => sum + length, 0) / 2
  let reached = 0
  return sorted[lengths.findIndex(length => (reached += length) >= half)].ohm
}

type ImpedanceParts = Pick<FieldPicture, 'pieces' | 'scale' | 'legend' | 'reach' | 'impedanceNet'>

function impedanceParts(data: FieldData, net: string | null): ImpedanceParts {
  const all = data.header.impedance
  const nets = [...new Set(all.map(piece => piece.net))]
  const usual = new Map(nets.map(name => [name, usualImpedance(all.filter(piece => piece.net === name))]))
  const main = nets.find(name => name === net) ?? (nets.length === 1 ? nets[0] : null)
  const ratios = all.filter(piece => main === null || piece.net === main).map(piece => piece.ohm / usual.get(piece.net)!)
  const ratio = ratios.reduce((most, share) => Math.max(most, share, 1 / share), LEAST_IMPEDANCE_RATIO)
  const middle = main === null ? 100 : usual.get(main)!
  const scale: PictureScale = { kind: 'diverging', low: middle / ratio, high: middle * ratio, middle }
  const pieces = all.map(piece => {
    const own = piece.ohm / usual.get(piece.net)!
    return { ...piece, label: impedanceText(piece.ohm), ratio: own, position: scalePosition(scale, own * middle) }
  })
  if (main !== null) return { pieces, scale, impedanceNet: main, ...impedanceEnds(scale, ratios) }
  const [low, high, place] = [withUnit(scale.low, '%'), withUnit(scale.high, '%'), "of each net's usual impedance"]
  const legend = { low, high: `${high} ${place}`, mark: { at: 0.5, text: '100\u00a0%' }, short: { low, high, place } }
  return { pieces, scale, legend, impedanceNet: null, reach: { usual: 1, opposite: 1 } }
}

/** The bar of one net ends at impedances that it has, and starts at the usual one where it has none below. */
function impedanceEnds(scale: PictureScale, ratios: number[]): Pick<FieldPicture, 'legend' | 'reach'> {
  const middle = scale.middle!
  const usualText = withUnit(middle, 'Ω')
  const [lowest, highest] = [Math.min(...ratios) * middle, Math.max(...ratios) * middle]
  const [hasBelow, hasAbove] = [rounded(lowest) < rounded(middle), rounded(highest) > rounded(middle)]
  const reach = {
    usual: hasAbove ? 2 * scalePosition(scale, highest) - 1 : 0,
    opposite: hasBelow ? 1 - 2 * scalePosition(scale, lowest) : 0,
  }
  const low = hasBelow ? withUnit(lowest, 'Ω') : `${usualText} usual`
  const high = hasAbove ? withUnit(highest, 'Ω') : hasBelow ? `${usualText} usual` : 'on the whole net'
  return {
    reach,
    legend: {
      low, high, short: { low, high, place: '' },
      mark: hasBelow && hasAbove ? { at: reach.opposite / (reach.usual + reach.opposite), text: usualText } : null,
    },
  }
}

const UNUSUAL_SHARE = 0.1
const MOST_UNUSUAL = 12

/** The pieces whose value stands on the board: all of the shown net, or of all nets the most unusual ones. */
export function labelledPieces({ pieces, impedanceNet }: Pick<FieldPicture, 'pieces' | 'impedanceNet'>): { pieces: ImpedancePiece[]; most: number } {
  if (impedanceNet !== null) return { pieces: pieces.filter(piece => piece.net === impedanceNet), most: Infinity }
  const deviation = ({ ratio }: ImpedancePiece) => Math.abs(ratio - 1)
  return { pieces: pieces.filter(piece => deviation(piece) > UNUSUAL_SHARE).sort((a, b) => deviation(b) - deviation(a)), most: MOST_UNUSUAL }
}

function gapMarks(data: FieldData): GapMark[] {
  return gapsOf(data).map(place => ({
    place: place.id,
    net: place.net,
    otherNet: place.other_net,
    layer: place.layer,
    from: place.from?.at_mm ?? place.at_mm,
    to: place.to?.at_mm ?? place.at_mm,
    label: withUnit(place.value, place.unit),
  }))
}

function partsOf(data: FieldData, { quantity, net, heightMm }: PictureRequest): Pick<FieldPicture, 'surfaces' | 'barrels' | 'heightMm'> {
  const none = { surfaces: [], barrels: null, heightMm: null }
  switch (quantity) {
    case 'voltage-drop': return { ...none, ...dropParts(data) }
    case 'current-density': return { ...none, ...densityParts(data, () => true) }
    case 'return-path': return { ...none, ...returnParts(data, net) }
    case 'impedance': return none
    default: {
      const slice = sliceAt(data, quantity === 'magnetic-field' ? 'magnetic' : 'electric', heightMm)
      return slice
        ? { ...none, surfaces: [sliceSurface(slice, fieldResults[quantity].gain)], heightMm: slice.volume.heights_mm[slice.height] }
        : none
    }
  }
}

const gapsOf = (data: FieldData) => data.header.places.filter(place => place.kind === 'gap')

const missesPeak = ({ source }: FieldSurface) => !peaks.has(source.patterns)
const needsPeak = (data: FieldData, quantity: FieldQuantity) => (surface: FieldSurface) =>
  missesPeak(surface) && !surface.ranked && !(quantity === 'electric-stress' && gapsOf(data).length)

/** Whether `fieldPicture` would have to search the whole run first, because the data set does not name the ends of its scale. */
export function needsPreparation(data: FieldData, request: PictureRequest): boolean {
  return partsOf(data, request).surfaces.some(needsPeak(data, request.quantity))
}

/** Prepares `fieldPicture` for a data set without ranked ends. The page stays usable meanwhile. */
export function preparePicture(data: FieldData, request: PictureRequest, signal?: AbortSignal): Promise<void> {
  return searchPeaks(partsOf(data, request).surfaces.filter(needsPeak(data, request.quantity)), signal)
}

/** Whether `showPeak` can answer at once. */
export function isPeakReady({ surfaces }: FieldPicture): boolean {
  return !surfaces.some(missesPeak)
}

/** Prepares `showPeak`. The page stays usable meanwhile. */
export function preparePeak({ surfaces }: FieldPicture, signal?: AbortSignal): Promise<void> {
  return searchPeaks(surfaces.filter(missesPeak), signal)
}

/** Works in short slices. Rejects with the reason of the signal when it is aborted. */
async function searchPeaks(surfaces: FieldSurface[], signal?: AbortSignal): Promise<void> {
  let started = performance.now()
  for (const { source, geometry } of surfaces) {
    const steps = peakSteps(source, fieldWork(source.patterns), maskOf(geometry))
    for (let step = steps.next(); ; step = steps.next()) {
      if (step.done) {
        peaks.set(source.patterns, step.value)
        break
      }
      if (performance.now() - started < SLICE_MS) continue
      await new Promise(resolve => setTimeout(resolve))
      signal?.throwIfAborted()
      started = performance.now()
    }
  }
}

function netsWithoutValue(data: FieldData, quantity: FieldQuantity, surfaces: FieldSurface[]): string[] {
  if (quantity !== 'voltage-drop' && quantity !== 'current-density') return []
  const drawn = new Set(surfaces.map(surface => surface.net))
  const nets = [...data.copper.map(item => item.net), ...Object.keys(data.header.nets).filter(net => !hasValue(data, net))]
  return [...new Set(nets)].filter(net => !drawn.has(net))
}

/** Whether the plane under a net also carries the return current of others. */
function sharesPlane({ header: { nets } }: FieldData, net: string | null): boolean {
  const plane = net === null ? undefined : nets[net]?.return?.net
  return !!plane && Object.values(nets).filter(other => other.return?.net === plane).length > 1
}

/** Copper that carries nothing worth showing during the whole run. */
export function isIdle({ scale }: Pick<FieldPicture, 'scale'>, surface: FieldSurface): boolean {
  const { lowest, highest } = endsOf(surface)
  return Math.max(highest, -lowest) < QUIET_SHARE * scale.high
}

/** Everything a result shows. Its scale covers the whole run, so it holds for every moment. */
export function fieldPicture(data: FieldData, request: PictureRequest): FieldPicture {
  const { quantity, net } = request
  const { name, unit, scale: usualScale } = fieldResults[quantity]
  const parts = partsOf(data, request)
  const { surfaces, heightMm } = parts
  const gaps = quantity === 'electric-stress' ? gapMarks(data) : []
  const base = {
    quantity, net, name, unit, gaps, data, ...parts, impedanceNet: null,
    isShared: quantity === 'return-path' && sharesPlane(data, net),
    netsWithoutValue: netsWithoutValue(data, quantity, surfaces),
    approximate: net !== null && data.header.nets[net]?.state === 'approximate',
  }
  if (quantity === 'impedance' && data.header.impedance.length) {
    return { ...base, ...impedanceParts(data, net), missing: null, still: 'From geometry, independent of time' }
  }

  // The peak of a field at a sharp edge has no finite value, so the ranked gaps set the scale.
  const gapEnd = gaps.length ? Math.max(...gapsOf(data).map(place => place.value)) : null
  const usual = gapEnd === null ? largestOf(surfaces, ends => ends.highest) : null
  const against = gapEnd === null ? largestOf(surfaces, ends => -ends.lowest) : null
  const usualSize = gapEnd ?? usual?.size ?? 0
  const againstSize = against?.size ?? 0
  const scale = sizeScale(request.scale === 'auto' ? usualScale : request.scale, Math.max(usualSize, againstSize))
  const isEmpty = !surfaces.length && !gaps.length
  const hasOpposite = againstSize > QUIET_SHARE * usualSize
  const hasUsual = !hasOpposite || usualSize > QUIET_SHARE * againstSize
  const reach = { usual: hasUsual ? scalePosition(scale, usualSize) : 0, opposite: hasOpposite ? scalePosition(scale, againstSize) : 0 }
  const place = usual && usualSize > 0 ? extremeText(data, quantity, usual, heightMm) + (base.isShared ? ', all nets together' : '') : ''
  return {
    ...base, scale, reach, pieces: [], still: null,
    missing: !isEmpty ? null : quantity === 'return-path' && net === null ? 'select-net' : 'not-in-result',
    legend: {
      low: hasOpposite ? `${withUnit(againstSize, unit)} above ${referenceName(data, against!.surface)}` : `${scale.low}`,
      high: hasUsual ? `${withUnit(usualSize, unit)} ${place}`.trimEnd() : '0',
      short: {
        low: hasOpposite ? `+${withUnit(againstSize, unit)}` : `${scale.low}`,
        high: !hasUsual ? '0' : quantity === 'voltage-drop' ? `−${withUnit(usualSize, unit)}` : withUnit(usualSize, unit),
        place: quantity === 'voltage-drop' ? dropPlace(data, [usual, against].flatMap(end => end && end.size > 0 ? [end.surface] : [])) : place,
      },
      mark: hasOpposite && hasUsual ? { at: reach.opposite / (reach.usual + reach.opposite), text: '0' } : null,
    },
  }
}

/** 0 to 1: where a size lies in the colours of the scale. */
function scalePosition({ kind, low, high, middle }: PictureScale, size: number): number {
  if (!(high > 0)) return 0
  const position = kind === 'linear' ? size / high
    : kind === 'log' ? Math.log(size / low) / Math.log(high / low)
      : 0.5 + Math.log(size / middle!) / Math.log(high / middle!) / 2
  return Math.max(0, Math.min(1, position))
}

function clearHoles({ geometry, values }: FieldSurface): void {
  const mask = maskOf(geometry)
  if (mask) for (let i = 0; i < values.length; i++) if (!mask[i]) values[i] = NaN
}

/** Writes the values of a moment. */
export function showMoment({ surfaces, barrels, data }: FieldPicture, { value, phaseDeg }: FieldInstant): void {
  const position = axisPosition(data.axis, value)
  for (const surface of surfaces) {
    evaluate(surface.source, position, phaseDeg, surface.work, surface.values)
    clearHoles(surface)
  }
  if (barrels) evaluate(barrels.source, position, phaseDeg, barrels.work, barrels.values)
}

/** Writes the highest values over the run. Without `preparePeak` it searches the run at once, which can take seconds. */
export function showPeak({ surfaces, barrels }: FieldPicture): void {
  for (const surface of surfaces) {
    surface.values.set(peakOf(surface).values)
    clearHoles(surface)
  }
  barrels?.values.set(peakOverRun(barrels.source, barrels.work).values)
}

interface ColourTable {
  /** 256 colours, RGBA. */
  bytes: Uint8ClampedArray<ArrayBuffer>
  words: Uint32Array
}

export interface FieldColours {
  sequential: ColourTable
  /** From the middle to the far orange end, for values against the usual direction. */
  opposite: ColourTable
  diverging: ColourTable
  copper: { usual: ColourTable; opposite: ColourTable }
  sheer: { usual: ColourTable; opposite: ColourTable }
  /** The colour of idle copper where the legend has to show it, because it differs from the one in Layout. */
  idle: string | null
}

const SEQUENTIAL = Array.from({ length: 9 }, (_, index) => `--field-seq-${index}`)
const BLUE = ['--field-div-neg-3', '--field-div-neg-2', '--field-div-neg-1']
const ORANGE = ['--field-div-mid', '--field-div-pos-1', '--field-div-pos-2', '--field-div-pos-3']

function parseColour(text: string): number[] {
  const hex = /^#([0-9a-f]{6})$/i.exec(text.trim())
  if (hex) return [0, 2, 4].map(from => parseInt(hex[1].slice(from, from + 2), 16))
  const rgb = /^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)/.exec(text.trim())
  if (!rgb) throw new Error(`Not a colour: ${text}`)
  return rgb.slice(1, 4).map(Number)
}

function colourTable(at: (step: number) => number[]): ColourTable {
  const words = new Uint32Array(COLOUR_STEPS)
  const bytes = new Uint8ClampedArray(words.buffer)
  for (let step = 0; step < COLOUR_STEPS; step++) bytes.set(at(step), step * 4)
  return { bytes, words }
}

/** The stops lie on whole steps, so each of them appears exactly. */
function ramp(stops: number[][]): ColourTable {
  const steps = stops.map((_, index) => Math.round(index * (COLOUR_STEPS - 1) / (stops.length - 1)))
  return colourTable(step => {
    const next = Math.max(1, steps.findIndex(stop => stop >= step))
    const share = (step - steps[next - 1]) / (steps[next] - steps[next - 1])
    return [...stops[next].map((channel, index) => stops[next - 1][index] * (1 - share) + channel * share), 255]
  })
}

const colourAt = ({ bytes }: ColourTable, step: number) => [...bytes.subarray(step * 4, step * 4 + 4)]

function quieted(table: ColourTable, quiet: number[]): ColourTable {
  return colourTable(step => step < QUIET_SHARE * (COLOUR_STEPS - 1) ? [...quiet, 255] : colourAt(table, step))
}

function faded(table: ColourTable): ColourTable {
  return colourTable(step => [
    ...colourAt(table, step).slice(0, 3), Math.min(1, step / (COLOUR_STEPS - 1) * SHEER_RISE) * SHEER_ALPHA,
  ])
}

/** What the copper lies on: the canvas of Layout, or KiCad's model, which is dark in both appearances. */
export type FieldGround = 'canvas' | 'model'

export function fieldColours(resolve: (token: string) => string, ground: FieldGround = 'canvas'): FieldColours {
  const read = (tokens: string[]) => tokens.map(token => parseColour(resolve(token)))
  const sequential = ramp(read(SEQUENTIAL))
  const opposite = ramp(read(ORANGE))
  const diverging = ramp(read([...BLUE, ...ORANGE]))
  const [onCanvas, onModel] = read(['--field-quiet', '--field-quiet-model'])
  const quiet = ground === 'model' ? onModel : onCanvas
  return {
    sequential, opposite, diverging,
    copper: { usual: quieted(sequential, quiet), opposite: quieted(opposite, quiet) },
    sheer: { usual: faded(sequential), opposite: faded(opposite) },
    idle: quiet.join() === onCanvas.join() ? null : `rgb(${quiet.join(', ')})`,
  }
}

/** The colours in the appearance of an element. Read them again when the appearance changes. */
export function readFieldColours(element: HTMLElement, ground: FieldGround = 'canvas'): FieldColours {
  const probe = document.createElement('span')
  probe.style.display = 'none'
  element.appendChild(probe)
  try {
    return fieldColours(token => {
      probe.style.color = `var(${token})`
      return getComputedStyle(probe).color
    }, ground)
  } finally {
    probe.remove()
  }
}

/** How a size becomes one of the 256 colour steps: `size * factor`, or for a logarithmic scale `log(size * inverseLow) * factor`. */
export interface StepScale { isLog: boolean; factor: number; inverseLow: number }

export const LAST_STEP = COLOUR_STEPS - 1

export function stepScale({ kind, low, high }: PictureScale): StepScale {
  const isLog = kind === 'log'
  return {
    isLog,
    factor: high > 0 ? LAST_STEP / (isLog ? Math.log(high / low) : high) : 0,
    inverseLow: isLog && low > 0 ? 1 / low : 0,
  }
}

function colourStep({ isLog, factor, inverseLow }: StepScale, size: number): number {
  const exact = (isLog ? Math.log(size * inverseLow) : size) * factor
  return exact > 0 ? exact < LAST_STEP ? (exact + 0.5) | 0 : LAST_STEP : 0
}

/** Writes the colours of cells and barrels. Meshes get theirs per pixel, from `valueColours` or in the shader. */
export function paint({ surfaces, barrels, scale }: FieldPicture, colours: FieldColours): void {
  for (const surface of surfaces) if ('size' in surface.geometry) paintValues(surface, surface.geometry.size[1], scale, colours)
  if (barrels) paintValues(barrels, 1, scale, colours)
}

function paintValues({ look, values, pixels }: Painted, rows: number, scale: PictureScale, colours: FieldColours): void {
  const usual = colours[look].usual.words
  const opposite = colours[look].opposite.words
  const steps = stepScale(scale)
  const columns = values.length / rows
  for (let column = 0, i = 0; column < columns; column++) {
    for (let row = 0; row < rows; row++, i++) {
      const value = values[i]
      const step = colourStep(steps, value < 0 ? -value : value)
      pixels[row * columns + column] = value !== value ? 0 : value < 0 ? opposite[step] : usual[step]
    }
  }
}

/** The colour of every value from minus to plus the high end, in even steps: `words[round(value * perValue) + zero]`. */
export interface ValueColours {
  words: Uint32Array
  perValue: number
  zero: number
}

/** Even steps per colour step, fine enough for the low end of a logarithmic scale. */
const FINE_STEPS = 64

/** Between the points of a mesh the value has to be mixed, not the colour: mixed colours are not in the legend. */
export function valueColours({ scale }: Pick<FieldPicture, 'scale'>, look: Painted['look'], colours: FieldColours): ValueColours {
  const { usual, opposite } = colours[look]
  const steps = stepScale(scale)
  const zero = LAST_STEP * FINE_STEPS
  const perValue = scale.high > 0 ? zero / scale.high : 0
  const words = Uint32Array.from({ length: 2 * zero + 1 }, (_, index) => {
    const step = colourStep(steps, perValue ? Math.abs(index - zero) / perValue : 0)
    return (index < zero ? opposite : usual).words[step]
  })
  return { words, perValue, zero }
}

export function colourOf(piece: ImpedancePiece, { diverging }: FieldColours): string {
  return css(diverging, piece.position)
}

function css({ bytes }: ColourTable, position: number): string {
  const step = Math.round(position * (COLOUR_STEPS - 1)) * 4
  return `rgb(${bytes[step]}, ${bytes[step + 1]}, ${bytes[step + 2]})`
}

/** The colour bar of the legend, low end first. With both sides it changes from one to the other at `legend.mark`. */
export function legendGradient({ scale, reach, surfaces }: Pick<FieldPicture, 'scale' | 'reach' | 'surfaces'>, colours: FieldColours): string {
  const shares = SEQUENTIAL.map((_, index) => index / (SEQUENTIAL.length - 1))
  const zero = reach.opposite / (reach.usual + reach.opposite || 1)
  const percent = (share: number) => `${Number((share * 100).toFixed(2))}%`
  const isDiverging = scale.kind === 'diverging'
  const colourAgainst = (size: number) => isDiverging ? css(colours.diverging, 0.5 - size / 2) : css(colours.opposite, size)
  const colourAlong = (size: number) => isDiverging ? css(colours.diverging, 0.5 + size / 2) : css(colours.sequential, size)
  const against = zero > 0 ? shares.map(share => `${colourAgainst((1 - share) * reach.opposite)} ${percent(share * zero)}`) : []
  const alongReach = isDiverging ? reach.usual : reach.usual || 1
  const along = zero < 1 ? shares.map(share => `${colourAlong(share * alongReach)} ${percent(zero + share * (1 - zero))}`) : []
  const colourful = `linear-gradient(90deg, ${[...against, ...along].join(', ')})`
  if (!colours.idle || !surfaces.some(surface => surface.look === 'copper')) return colourful
  const idle = QUIET_SHARE / (reach.usual + reach.opposite || 1)
  const [from, to] = [Math.max(0, zero - idle), Math.min(1, zero + idle)].map(percent)
  return `linear-gradient(90deg, transparent ${from}, ${colours.idle} ${from} ${to}, transparent ${to}), ${colourful}`
}

/** What the peak covers: "over the run", or of a sweep only the part where the fields hold. */
export function peakRange(data: Pick<FieldData, 'header' | 'axis'> | null): string {
  const end = data && coveredEnd(data)
  return end ? `up to ${formatSi(rounded(end), 'Hz')}` : 'over the run'
}

function momentText(data: FieldData, instant: FieldInstant | null): string {
  const { header } = data
  if (header.analysis === 'op') return ' at the operating point'
  if (!instant) return coveredEnd(data) ? ` ${peakRange(data)}` : ' over the whole run'
  const phase = header.analysis === 'ac' ? `, phase ${Math.round(instant.phaseDeg)}°` : ''
  return ` at ${formatSi(instant.value, header.axis.unit)}${phase}`
}

/** The layers with copper at a place: its own, and those that a via of the net joins to it there. */
function layersAt({ data }: FieldPicture, { net, layer }: FieldSurface, at: Point): string[] {
  if (layer === null) return []
  const joined = data.vias.filter(via => via.net === net && distance(via.at_mm, at) <= PAD_NAME_REACH_MM).flatMap(via => [via.from, via.to])
  return [layer, ...joined]
}

/** The copper of a pad reaches further than its hole: up to the corner of a large pad, with the same value all over. */
function isOnPad({ geometry, values }: FieldSurface, point: number, pad: FieldPad): boolean {
  if (!('form' in geometry) || distance(pad.at_mm, pointPosition(geometry, point)) > PAD_CORNER_MM) return false
  const spot = spotAt(geometry, pad.at_mm)
  if (!spot) return false
  const value = spot.points.reduce((sum, corner, index) => sum + values[corner] * spot.weights[index], 0)
  return rounded(value) === rounded(values[point])
}

function placeText(picture: FieldPicture, surface: FieldSurface, point: number): string {
  const { net, layer, geometry } = surface
  const at = pointPosition(geometry, point)
  const layers = layersAt(picture, surface, at)
  const far = (pad: FieldPad) => distance(pad.at_mm, at)
  const [pad] = picture.data.header.pads
    .filter(entry => entry.net === net && layers.some(name => onLayer(entry, name)) && (far(entry) <= PAD_NAME_REACH_MM || isOnPad(surface, point, entry)))
    .sort((a, b) => far(a) - far(b))
  if (pad) return `at ${pad.ref}.${pad.pad}`
  return `at ${at.map(length => Number(length.toFixed(1))).join(', ')}\u00a0mm${layer === null ? '' : ` on ${layer}`}`
}

function summaryOfSurfaces(picture: FieldPicture, instant: FieldInstant | null): string {
  let [best, bestPoint, size] = [picture.surfaces[0], 0, 0]
  for (const surface of picture.surfaces) {
    surface.values.forEach((value, point) => {
      if (Math.abs(value) > size) [best, bestPoint, size] = [surface, point, Math.abs(value)]
    })
  }
  const start = `${picture.name}${momentText(picture.data, instant)}`
  if (size === 0) return `${start} is zero everywhere.`
  const isOpposite = best.values[bestPoint] < 0
  const ends = picture.surfaces.map(endsOf)
  const end = Math.max(...ends.map(side => isOpposite ? -side.lowest : side.highest))
  const against = isOpposite ? ` above ${referenceName(picture.data, best)},` : ''
  const height = picture.heightMm === null ? '' : `, ${heightText(picture.heightMm)}`
  return `${start}, highest ${withUnit(Math.min(size, end), picture.unit)}${against} ${placeText(picture, best, bestPoint)}${height}.`
}

/** One sentence for people who do not see the picture. Pass the moment shown, or null for the peak over the run. */
export function pictureSummary(picture: FieldPicture, instant: FieldInstant | null): string {
  const { name, pieces, gaps, netsWithoutValue: without } = picture
  if (picture.missing === 'select-net') return 'Select a net to see its return path.'
  if (picture.missing) return `${name}: not in this result.`
  if (pieces.length) {
    const highest = pieces.reduce((best, piece) => piece.ohm > best.ohm ? piece : best)
    return `${name}, highest ${highest.label} on ${highest.net}, ${highest.layer}.`
  }
  if (gaps.length) {
    const [highest] = gapsOf(picture.data).sort((a, b) => b.value - a.value)
    const between = highest.other_net ? ` between ${highest.net} and ${highest.other_net}` : ` at ${highest.net}`
    return `${name}, highest ${withUnit(highest.value, highest.unit)}${between}.`
  }
  const count = without.length ? ` No value: ${without.length} ${without.length === 1 ? 'net' : 'nets'}.` : ''
  return summaryOfSurfaces(picture, instant) + count
}

export interface FlowTrack {
  net: string
  layer: string
  from: Point
  to: Point
  widthMm: number
}

/** Current along the middle of tracks, for moving marks. Positive runs from `from` to `to`. */
export interface FieldFlow<T extends FlowTrack = FlowTrack> {
  /** The tracks that have copper with a known current; the arrays follow their order. */
  tracks: T[]
  /** A/mm². */
  densities: Float32Array
  amperes: Float32Array
  /** The largest density of any track over the run. */
  highest: number
  data: FieldData
  areas: Float64Array
  source: FieldSource
  work: FieldWork
}

/** Density along a track in its middle, as the mean across its width. */
function patternsAlong(data: FieldData, { net, layer, from, to, widthMm }: FlowTrack): Float64Array | null {
  const items = data.copper.filter(item => item.net === net && item.layer === layer && item.density)
  const length = distance(from, to)
  if (!length || !hasValue(data, net)) return null
  const [dx, dy] = [(to[0] - from[0]) / length, (to[1] - from[1]) / length]
  const found = Array.from({ length: STEPS_ACROSS_TRACK }, (_, index) => {
    const aside = ((index + 0.5) / STEPS_ACROSS_TRACK - 0.5) * widthMm
    const point: Point = [(from[0] + to[0]) / 2 - dy * aside, (from[1] + to[1]) / 2 + dx * aside]
    for (const item of items) {
      const spot = spotAt(item, point)
      if (spot) return patternsAt(item.density!, spot)
    }
    return null
  }).filter(patterns => patterns !== null)
  if (!found.length) return null
  return Float64Array.from({ length: found[0].length / 2 }, (_, q) =>
    found.reduce((sum, patterns) => sum + patterns[q * 2] * dx + patterns[q * 2 + 1] * dy, 0) / found.length)
}

export function trackFlow<T extends FlowTrack>(data: FieldData, tracks: T[]): FieldFlow<T> | null {
  const basis = data.bases.current
  const known = tracks.map(track => ({ track, along: patternsAlong(data, track) })).filter(entry => entry.along !== null)
  if (!basis || !known.length) return null
  const raw = Float32Array.from({ length: basis.count * known.length }, (_, index) =>
    known[index % known.length].along![Math.floor(index / known.length)])
  const patterns: FieldPatterns = { basis, raw, scales: new Float64Array(basis.count).fill(1), points: known.length, components: 1 }
  const source = { patterns, reference: null, gain: 1 }
  const work = fieldWork(patterns)
  const { lowest, highest } = peakOverRun(source, work)
  const thickness = new Map(data.header.layers.map(layer => [layer.name, layer.thickness_mm]))
  return {
    data, source, work, highest: Math.max(highest, -lowest),
    tracks: known.map(entry => entry.track),
    areas: Float64Array.from(known, ({ track }) => track.widthMm * thickness.get(track.layer)!),
    densities: new Float32Array(known.length),
    amperes: new Float32Array(known.length),
  }
}

export function showFlow({ data, source, work, areas, densities, amperes }: FieldFlow, { value, phaseDeg }: FieldInstant): void {
  evaluate(source, axisPosition(data.axis, value), phaseDeg, work, densities)
  for (let i = 0; i < amperes.length; i++) amperes[i] = densities[i] * areas[i]
}

/** The size of a field at one place for every sample, in the unit of the file. For ac the amplitude. Null outside the picture. */
export function fieldTrace(data: FieldData, field: 'magnetic' | 'electric', at: Point, heightMm: number): Float32Array | null {
  const slice = sliceAt(data, field, heightMm)
  const cell = slice && cellAt(slice.volume, at)
  if (!slice || cell === null) return null
  const { volume, height } = slice
  const { basis, components } = volume.values
  const point = height * volume.size[0] * volume.size[1] + cell
  const raw = Float32Array.from(patternsAt(volume.values, { points: [point], weights: [1] }))
  const patterns: FieldPatterns = { basis, raw, components, points: 1, scales: new Float64Array(basis.count).fill(1) }
  const work = fieldWork(patterns)
  const now = new Float32Array(1)
  return Float32Array.from({ length: basis.samples }, (_, sample) => {
    evaluateSample({ patterns, reference: null, gain: 1 }, sample, work, now)
    return now[0]
  })
}
